"""Bank of Russia exchange rates: parsing plus a cached client.

The Central Bank of Russia publishes three public XML feeds, all encoded in
``windows-1251``:

* ``XML_daily.asp?date_req=DD/MM/YYYY``       -- every quoted currency for one day
* ``XML_valFull.asp?d=0``                     -- the currency directory
* ``XML_dynamic.asp?...&VAL_NM_RQ=R01235``    -- one currency over a date range

Quirks handled here, each one confirmed against the live service:

* Decimals are written with a comma (``82,3130``), not a full stop.
* ``Nominal`` is not always 1 (JPY is quoted per 100, VND per 10 000) and
  ``VunitRate`` is the value already divided by the nominal, so only the latter
  can be used for arithmetic.
* An unusable ``date_req`` still answers ``HTTP 200`` with
  ``<ValCurs>Error in parameters</ValCurs>``: no date attribute, no rows.
* A date with nothing published yields a dated document with zero rows.
* Weekends and holidays silently roll back to the previous business day.
* ``RUB`` is absent from the feed because the rouble *is* the base currency.

Everything above is turned into :class:`CbrError` codes, never exceptions the
server would have to guess about.
"""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

from .core import HttpClient, TTLCache

__all__ = [
    "ACCEPT",
    "BASE_CURRENCY",
    "BASE_URL",
    "CbrClient",
    "CbrError",
    "DailyFeed",
    "DirectoryEntry",
    "HistoryPoint",
    "MAX_HISTORY_DAYS",
    "Rate",
    "RUB",
    "convert",
    "find_rate",
    "moscow_today",
    "normalize_currency",
    "parse_date",
    "parse_daily",
    "parse_directory",
    "parse_dynamic",
    "to_cbr_date",
    "to_number",
]

BASE_URL = "https://www.cbr.ru"

DAILY_PATH = "/scripts/XML_daily.asp"
DIRECTORY_PATH = "/scripts/XML_valFull.asp"
DYNAMIC_PATH = "/scripts/XML_dynamic.asp"

ENCODING = "windows-1251"
ACCEPT = "application/xml, text/xml;q=0.9, */*;q=0.8"

#: The rouble: every quote in the feed is "roubles per N units of X".
BASE_CURRENCY = "RUB"

#: Upper bound for a single history request, in days.
MAX_HISTORY_DAYS = 366

#: How far back to look for the most recent published day.
LOOKBACK_DAYS = 7

DAILY_TTL = 600.0
DIRECTORY_TTL = 86_400.0
DYNAMIC_TTL = 1_800.0

#: The CBR publishes in Moscow time; "today" must mean the same thing to them.
MOSCOW = timezone(timedelta(hours=3))

_MIN_YEAR = 1990


class CbrError(Exception):
    """A CBR request or document that cannot be used as the caller asked.

    ``code`` is stable and drives the localized message; ``context`` carries
    extra fields the server may echo back to the model.
    """

    def __init__(self, code: str, detail: str = "", **context: Any) -> None:
        super().__init__(f"{code}: {detail}" if detail else code)
        self.code = code
        self.detail = detail
        self.context = context


# --------------------------------------------------------------------- dates


def moscow_today() -> date:
    """Today's date in Moscow, which is the timezone the CBR publishes in."""
    return datetime.now(MOSCOW).date()


_SPLIT = re.compile(r"[^0-9]+")


def parse_date(value: Any) -> date | None:
    """Accept ``2026-11-26``, ``26.11.2026``, ``26/11/2026`` and return a date.

    An empty value means "the latest published day" and returns ``None``. A
    value that is not a real calendar date raises :class:`CbrError`.
    """
    if value is None:
        return None
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value

    text = str(value).strip()
    if not text:
        return None
    # Drop a trailing time part, e.g. "2026-11-26T00:00:00Z".
    text = re.split(r"[T ]", text, maxsplit=1)[0]

    parts = [part for part in _SPLIT.split(text) if part]
    if len(parts) != 3:
        raise CbrError("invalid_date", f"unrecognised date {value!r}")

    if len(parts[0]) == 4:
        year, month, day = parts
    else:
        day, month, year = parts
    if any(len(part) > 4 for part in (year, month, day)):
        raise CbrError("invalid_date", f"unrecognised date {value!r}")

    try:
        parsed = date(int(year), int(month), int(day))
    except ValueError as exc:
        raise CbrError("invalid_date", f"{value!r} is not a real calendar date") from exc
    if parsed.year < _MIN_YEAR:
        raise CbrError("invalid_date", f"{value!r} predates the CBR feed")
    return parsed


def to_cbr_date(value: date) -> str:
    """Render a date the way ``date_req`` expects: ``DD/MM/YYYY``."""
    return f"{value.day:02d}/{value.month:02d}/{value.year:04d}"


def _parse_cbr_date(text: str | None) -> date | None:
    """Read ``DD.MM.YYYY`` (the format the CBR *writes*), or ``None``."""
    if not text:
        return None
    parts = text.strip().split(".")
    if len(parts) != 3:
        return None
    try:
        return date(int(parts[2]), int(parts[1]), int(parts[0]))
    except ValueError:
        return None


# ------------------------------------------------------------------- numbers


def to_number(value: Any) -> float | None:
    """Read a CBR number: comma decimals, optional thousands spaces."""
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return float(value)

    text = str(value).strip().replace("\u00a0", "").replace(" ", "")
    if not text:
        return None
    try:
        return float(text.replace(",", "."))
    except ValueError:
        return None


def normalize_currency(value: Any) -> str:
    """Upper-case an ISO code (or a numeric code) and reject empties."""
    if value is None:
        raise CbrError("empty_currency", "currency is required")
    text = str(value).strip().upper().replace(" ", "")
    if not text:
        raise CbrError("empty_currency", "currency is required")
    if len(text) > 16:
        raise CbrError("invalid_currency", f"{text[:16]!r} is not a currency code")
    return text


# ----------------------------------------------------------------- datatypes


@dataclass(frozen=True, slots=True)
class Rate:
    """One currency as quoted for one day."""

    currency: str
    numeric_code: str | None
    name_ru: str
    name_en: str | None
    nominal: float
    quoted_value: float | None
    rub_per_unit: float | None
    unit_id: str | None

    @property
    def units_per_rub(self) -> float | None:
        if not self.rub_per_unit:
            return None
        return 1.0 / self.rub_per_unit


#: The base currency, which no feed quotes. Rate is unity by definition.
RUB = Rate(
    currency=BASE_CURRENCY,
    numeric_code="643",
    name_ru="Российский рубль",
    name_en="Russian ruble",
    nominal=1.0,
    quoted_value=1.0,
    rub_per_unit=1.0,
    unit_id=None,
)


@dataclass(frozen=True, slots=True)
class DailyFeed:
    """The rates published for a requested day.

    ``requested`` is what the caller asked for; ``published`` is the day the
    CBR actually answered with. They differ on weekends, holidays and dates
    that are not released yet.
    """

    requested: date
    published: date
    rates: tuple[Rate, ...]

    @property
    def adjusted(self) -> bool:
        return self.published != self.requested


@dataclass(frozen=True, slots=True)
class DirectoryEntry:
    """A row of the currency directory (``XML_valFull``)."""

    unit_id: str
    currency: str | None
    numeric_code: str | None
    name_ru: str
    name_en: str | None
    nominal: float


@dataclass(frozen=True, slots=True)
class HistoryPoint:
    """One observation of a currency's rate."""

    date: date
    nominal: float
    quoted_value: float | None
    rub_per_unit: float | None


# ------------------------------------------------------------------ XML bits


_DECLARATION = re.compile(r"^\s*<\?xml[^>]*\?>", re.IGNORECASE)
_ERROR_BODY = "error in parameters"

#: Child tags that can describe a currency: ``Item`` in the directory,
#: ``Valute`` in the daily feed.
_DIRECTORY_TAGS = ("Valute", "Item")


def _root(text: str) -> ET.Element:
    """Parse a CBR document, tolerating (and stripping) the XML declaration.

    ``ElementTree`` refuses a ``str`` that still declares an encoding, and the
    CBR always declares ``windows-1251``, so the prolog is removed first.
    """
    if not text or not text.strip():
        raise CbrError("bad_payload", "empty document")
    cleaned = _DECLARATION.sub("", text, count=1).strip()
    try:
        return ET.fromstring(cleaned)
    except (ET.ParseError, ValueError) as exc:
        raise CbrError("bad_payload", f"malformed XML: {exc}") from exc


def _text(node: ET.Element, tag: str) -> str | None:
    value = node.findtext(tag)
    if value is None:
        return None
    value = value.strip()
    return value or None


def _zero_pad(code: str | None) -> str | None:
    """Numeric ISO codes appear as ``840`` in one feed and ``036`` in the other."""
    if code is None:
        return None
    return code.zfill(3) if code.isdigit() else code


def parse_daily(text: str) -> tuple[date, tuple[Rate, ...]]:
    """Parse ``XML_daily`` into its publication date and its rows."""
    root = _root(text)
    published = _parse_cbr_date(root.get("Date"))
    if published is None:
        body = " ".join("".join(root.itertext()).split())
        if _ERROR_BODY in body.lower():
            raise CbrError("invalid_date", "the CBR rejected the date parameter")
        raise CbrError("bad_payload", "daily feed carries no publication date")

    rates: list[Rate] = []
    for node in root.findall("Valute"):
        currency = (_text(node, "CharCode") or "").upper()
        name_ru = _text(node, "Name")
        if not currency or not name_ru:
            continue
        nominal = to_number(_text(node, "Nominal")) or 1.0
        quoted = to_number(_text(node, "Value"))
        unit_rate = to_number(_text(node, "VunitRate"))
        if unit_rate is None and quoted is not None and nominal:
            unit_rate = quoted / nominal
        rates.append(
            Rate(
                currency=currency,
                numeric_code=_zero_pad(_text(node, "NumCode")),
                name_ru=name_ru,
                name_en=None,
                nominal=nominal,
                quoted_value=quoted,
                rub_per_unit=unit_rate,
                unit_id=(node.get("ID") or "").strip() or None,
            )
        )
    return published, tuple(rates)


def parse_directory(text: str) -> dict[str, DirectoryEntry]:
    """Parse ``XML_valFull`` into ``{unit_id: entry}``.

    The document is ``<Valuta><Item ID="...">`` -- note ``Item``, not the
    ``Valute`` element used by the daily feed -- so both tags are accepted.
    """
    root = _root(text)
    entries: dict[str, DirectoryEntry] = {}
    for node in root:
        if node.tag not in _DIRECTORY_TAGS:
            continue
        unit_id = (node.get("ID") or "").strip()
        name_ru = _text(node, "Name")
        if not unit_id or not name_ru:
            continue
        entries[unit_id] = DirectoryEntry(
            unit_id=unit_id,
            currency=(_text(node, "ISO_Char_Code") or "").upper() or None,
            numeric_code=_zero_pad(_text(node, "ISO_Num_Code")),
            name_ru=name_ru,
            name_en=_text(node, "EngName"),
            nominal=to_number(_text(node, "Nominal")) or 1.0,
        )
    if not entries:
        raise CbrError("bad_payload", "currency directory is empty")
    return entries


def parse_dynamic(text: str) -> tuple[HistoryPoint, ...]:
    """Parse ``XML_dynamic``. A date range with no observations is not an error."""
    root = _root(text)
    records = root.findall("Record")
    if not records:
        body = " ".join("".join(root.itertext()).split())
        if _ERROR_BODY in body.lower():
            raise CbrError("invalid_date", "the CBR rejected the date range")
        return ()

    points: list[HistoryPoint] = []
    for node in records:
        day = _parse_cbr_date(node.get("Date"))
        if day is None:
            continue
        nominal = to_number(_text(node, "Nominal")) or 1.0
        quoted = to_number(_text(node, "Value"))
        unit_rate = to_number(_text(node, "VunitRate"))
        if unit_rate is None and quoted is not None and nominal:
            unit_rate = quoted / nominal
        points.append(
            HistoryPoint(
                date=day,
                nominal=nominal,
                quoted_value=quoted,
                rub_per_unit=unit_rate,
            )
        )
    # Weekends and holidays are simply missing, so the range can have gaps.
    points.sort(key=lambda point: point.date)
    return tuple(points)


def find_rate(feed: DailyFeed, code: str) -> Rate:
    """Look ``code`` up in a feed, matching the alpha code, number or unit id."""
    if code == BASE_CURRENCY:
        return RUB
    for rate in feed.rates:
        if code in (rate.currency, rate.numeric_code, rate.unit_id):
            return rate
    raise CbrError(
        "unknown_currency",
        f"{code} is not quoted on {feed.published.isoformat()}",
        currency=code,
        available=[rate.currency for rate in feed.rates],
    )


def convert(amount: float, source: Rate, target: Rate) -> float:
    """Convert through the rouble, which is what both rates are quoted in."""
    if not source.rub_per_unit or not target.rub_per_unit:
        raise CbrError("no_rate", "one of the currencies has no published value")
    return amount * source.rub_per_unit / target.rub_per_unit


# -------------------------------------------------------------------- client


class CbrClient:
    """Three cached CBR feeds, with names joined across the daily feed and directory."""

    def __init__(self, http: HttpClient | None = None) -> None:
        self._http = (
            http
            if http is not None
            else HttpClient(BASE_URL, headers={"Accept": ACCEPT})
        )
        self._daily: TTLCache = TTLCache(max_entries=64)
        self._dynamic: TTLCache = TTLCache(max_entries=128)
        self._directory: TTLCache = TTLCache(max_entries=2)

    async def aclose(self) -> None:
        await self._http.aclose()

    # ------------------------------------------------------------- transport
    async def _fetch(self, path: str, params: dict[str, Any] | None = None) -> str:
        return await self._http.get_text(
            path, params, encoding=ENCODING, headers={"Accept": ACCEPT}
        )

    async def _feed(self, day: date) -> tuple[date, tuple[Rate, ...]]:
        text = await self._fetch(DAILY_PATH, {"date_req": to_cbr_date(day)})
        return parse_daily(text)

    # --------------------------------------------------------------- sources
    async def daily(self, day: date | None = None) -> DailyFeed:
        """Rates for ``day``, falling back to the most recent published day.

        The CBR rolls weekends back on its own but answers a future date (or a
        day not released yet) with an empty document, so a short look-back
        keeps the tool useful instead of returning nothing.
        """
        target = day or moscow_today()

        async def factory() -> DailyFeed:
            published, rates = await self._feed(target)
            if not rates:
                for offset in range(1, LOOKBACK_DAYS + 1):
                    published, rates = await self._feed(target - timedelta(days=offset))
                    if rates:
                        break
                else:
                    # Nothing at all was published: do not claim an earlier day.
                    published = target
            return DailyFeed(target, published, await self._with_english_names(rates))

        return await self._daily.get_or_set(target.isoformat(), DAILY_TTL, factory)

    async def _directory_raw(self) -> dict[str, DirectoryEntry]:
        async def factory() -> dict[str, DirectoryEntry]:
            return parse_directory(await self._fetch(DIRECTORY_PATH, {"d": "0"}))

        return await self._directory.get_or_set("valfull", DIRECTORY_TTL, factory)

    async def directory(self) -> dict[str, DirectoryEntry]:
        """The currency directory keyed by the CBR unit id (``R01235``)."""
        return await self._directory_raw()

    async def directory_by_code(self) -> dict[str, DirectoryEntry]:
        """The same directory keyed by ISO alpha code."""
        entries = await self._directory_raw()
        return {entry.currency: entry for entry in entries.values() if entry.currency}

    async def _with_english_names(self, rates: tuple[Rate, ...]) -> tuple[Rate, ...]:
        """Join English names in; a directory hiccup must not sink the request."""
        if not rates:
            return rates
        try:
            by_code = await self.directory_by_code()
        except Exception:  # noqa: BLE001 - enrichment is strictly optional
            return rates
        if not by_code:
            return rates

        enriched: list[Rate] = []
        for rate in rates:
            entry = by_code.get(rate.currency)
            if entry is None or not entry.name_en:
                enriched.append(rate)
                continue
            enriched.append(
                Rate(
                    currency=rate.currency,
                    numeric_code=rate.numeric_code,
                    name_ru=rate.name_ru,
                    name_en=entry.name_en,
                    nominal=rate.nominal,
                    quoted_value=rate.quoted_value,
                    rub_per_unit=rate.rub_per_unit,
                    unit_id=rate.unit_id,
                )
            )
        return tuple(enriched)

    async def unit_id_for(self, code: str) -> str:
        """Resolve an ISO code to the ``VAL_NM_RQ`` identifier history needs.

        The daily feed wins over the directory: the directory also lists
        retired currencies, so it can hold several identifiers for one code,
        while the feed only ever carries the one currently in force.
        """
        if code == BASE_CURRENCY:
            raise CbrError(
                "base_currency",
                "the rouble is the base currency and has no series of its own",
            )
        try:
            rate = find_rate(await self.daily(), code)
        except CbrError:
            rate = None
        if rate is not None and rate.unit_id:
            return rate.unit_id

        entry = (await self.directory_by_code()).get(code)
        if entry is not None:
            return entry.unit_id
        raise CbrError("unknown_currency", f"no series for {code}", currency=code)

    async def history(self, code: str, start: date, end: date) -> tuple[HistoryPoint, ...]:
        """Observations between ``start`` and ``end``, both inclusive."""
        unit_id = await self.unit_id_for(code)

        async def factory() -> tuple[HistoryPoint, ...]:
            text = await self._fetch(
                DYNAMIC_PATH,
                {
                    "date_req1": to_cbr_date(start),
                    "date_req2": to_cbr_date(end),
                    "VAL_NM_RQ": unit_id,
                },
            )
            return parse_dynamic(text)

        key = f"{unit_id}|{start.isoformat()}|{end.isoformat()}"
        return await self._dynamic.get_or_set(key, DYNAMIC_TTL, factory)

    async def names_for(self, code: str) -> tuple[str | None, str | None]:
        """``(name_ru, name_en)`` for an ISO code, from the directory."""
        if code == BASE_CURRENCY:
            return RUB.name_ru, RUB.name_en
        try:
            entry = (await self.directory_by_code()).get(code)
        except Exception:  # noqa: BLE001 - names are cosmetic
            return None, None
        if entry is None:
            return None, None
        return entry.name_ru, entry.name_en

    async def directory_raw_safe(self) -> dict[str, DirectoryEntry]:
        try:
            return await self._directory_raw()
        except Exception:  # noqa: BLE001 - discovery degrades, tools still work
            return {}

    async def quoted_unit_ids(self) -> frozenset[str]:
        """Unit ids the daily feed currently quotes, for discovery.

        The directory lists retired currencies too, so a result is only usable
        by the other tools when its identifier appears here.
        """
        try:
            feed = await self.daily()
        except Exception:  # noqa: BLE001 - discovery degrades, tools still work
            return frozenset()
        return frozenset(rate.unit_id for rate in feed.rates if rate.unit_id)
