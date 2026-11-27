"""MCP server: official Bank of Russia exchange rates.

Five read-only tools over three cached public XML feeds:

* ``get_currency_rate``   -- one currency against the rouble, for one day
* ``convert_currency``    -- an amount between any two quoted currencies
* ``list_currency_rates`` -- the whole daily table, optionally filtered
* ``get_rate_history``    -- a series over a date range, with first/last/change
* ``search_currencies``   -- find a code in the CBR directory

Note: annotations are evaluated eagerly here on purpose. Tool signatures are
built inside :func:`build_server` and reference the locale lookup closure, which
``from __future__ import annotations`` would turn into unresolvable strings.
"""

import math
import os
from datetime import timedelta
from typing import Annotated, Any

from mcp.server.fastmcp import FastMCP
from mcp.types import ToolAnnotations
from pydantic import Field

from .cbr import (
    BASE_CURRENCY,
    LOOKBACK_DAYS,
    MAX_HISTORY_DAYS,
    CbrClient,
    CbrError,
    DailyFeed,
    DirectoryEntry,
    Rate,
    convert,
    find_rate,
    moscow_today,
    normalize_currency,
    parse_date,
)
from .core import UpstreamError, err, round_or_none
from .i18n import Locale

__all__ = ["build_server", "main"]

SERVER_NAME = "cbr-currency-rate"

SOURCE_NAME = "Bank of Russia"
SOURCE_URL = "https://www.cbr.ru/currency_base/daily/"

#: Days returned by ``get_rate_history`` when no range is given.
DEFAULT_HISTORY_DAYS = 30

#: Results returned by ``search_currencies`` unless told otherwise.
DEFAULT_SEARCH_LIMIT = 20
MAX_SEARCH_LIMIT = 100

_ERROR_KEYS = (
    "timeout",
    "network_error",
    "upstream_unavailable",
    "upstream_rejected",
    "bad_payload",
)

_CBR_KEYS = (
    "empty_currency",
    "invalid_currency",
    "unknown_currency",
    "base_currency",
    "invalid_date",
    "empty_amount",
    "invalid_amount",
    "bad_date_range",
    "range_too_long",
    "no_data",
    "no_rate",
    "bad_payload",
)


def _upstream_payload(exc: UpstreamError, locale: Locale, **extra: Any) -> dict[str, Any]:
    """Translate a transport failure into a stable, localized payload."""
    code = exc.code if exc.code in _ERROR_KEYS else "upstream_unavailable"
    fields: dict[str, Any] = dict(extra)
    if exc.status is not None:
        fields["upstream_status"] = exc.status
    if exc.detail:
        fields["detail"] = exc.detail[:200]
    return err(code, locale.t(f"err.{code}", **fields), **fields)


def _cbr_payload(exc: CbrError, locale: Locale, **extra: Any) -> dict[str, Any]:
    """Translate a CBR-specific refusal into a stable, localized payload."""
    code = exc.code if exc.code in _CBR_KEYS else "upstream_unavailable"
    fields: dict[str, Any] = dict(exc.context)
    fields.update(extra)
    if code == "invalid_date" and "value" not in fields:
        # Raised while parsing an upstream document rather than user input.
        fields["value"] = "the requested date"
    return err(code, locale.t(f"err.{code}", **fields), **fields)


def _date_or_error(
    raw: Any, locale: Locale, field: str = "date"
) -> tuple[Any, dict[str, Any] | None]:
    """Parse an optional date argument, returning a localized error instead."""
    try:
        return parse_date(raw), None
    except CbrError:
        shown = str(raw)[:32]
        return None, err(
            "invalid_date",
            locale.t("err.invalid_date", value=shown),
            **{field: shown},
        )


def _display_name(rate: Rate, locale: Locale) -> str:
    """Russian names in Russian, English names elsewhere (Spanish has none)."""
    if locale.code == "ru":
        return rate.name_ru
    return rate.name_en or rate.name_ru


def _rate_payload(rate: Rate, locale: Locale) -> dict[str, Any]:
    return {
        "currency": rate.currency,
        "name": _display_name(rate, locale),
        "name_en": rate.name_en,
        "name_ru": rate.name_ru,
        "numeric_code": rate.numeric_code,
        "nominal": rate.nominal,
        "quoted_value_rub": round_or_none(rate.quoted_value),
        "rub_per_unit": round_or_none(rate.rub_per_unit),
        "units_per_rub": round_or_none(rate.units_per_rub, 8),
    }


def _compact_rate(rate: Rate, locale: Locale) -> dict[str, Any]:
    """A shorter row for list-style payloads."""
    return {
        "currency": rate.currency,
        "name": _display_name(rate, locale),
        "numeric_code": rate.numeric_code,
        "nominal": rate.nominal,
        "quoted_value_rub": round_or_none(rate.quoted_value),
        "rub_per_unit": round_or_none(rate.rub_per_unit),
    }


def _feed_envelope(feed: DailyFeed, locale: Locale) -> dict[str, Any]:
    """Dates, provenance and the weekend/future-date note."""
    payload: dict[str, Any] = {
        "date": feed.published.isoformat(),
        "requested_date": feed.requested.isoformat(),
        "date_adjusted": feed.adjusted,
        "base_currency": BASE_CURRENCY,
        "source": SOURCE_NAME,
        "source_url": SOURCE_URL,
    }
    if feed.adjusted:
        payload["message"] = locale.t(
            "msg.adjusted_date",
            requested=feed.requested.isoformat(),
            published=feed.published.isoformat(),
        )
    return payload


def _no_data(feed: DailyFeed, locale: Locale) -> dict[str, Any]:
    return err(
        "no_data",
        locale.t("err.no_data", date=feed.requested.isoformat(), lookback=LOOKBACK_DAYS),
        date=feed.requested.isoformat(),
        lookback_days=LOOKBACK_DAYS,
    )


def _amount(raw: Any, locale: Locale) -> tuple[float | None, dict[str, Any] | None]:
    if raw is None:
        return None, err("empty_amount", locale.t("err.empty_amount"))
    if isinstance(raw, bool):
        return None, err("invalid_amount", locale.t("err.invalid_amount", value=str(raw)[:32]))
    try:
        value = float(str(raw).strip().replace(",", ".").replace(" ", ""))
    except (TypeError, ValueError):
        return None, err("invalid_amount", locale.t("err.invalid_amount", value=str(raw)[:32]))
    if not math.isfinite(value):
        return None, err("invalid_amount", locale.t("err.invalid_amount", value=str(raw)[:32]))
    return value, None


def _entry_payload(entry: DirectoryEntry, quoted: frozenset[str]) -> dict[str, Any]:
    return {
        "currency": entry.currency,
        "name_en": entry.name_en,
        "name_ru": entry.name_ru,
        "numeric_code": entry.numeric_code,
        "nominal": entry.nominal,
        "quoted": entry.unit_id in quoted,
    }


def _match_score(entry: DirectoryEntry, needle: str) -> int | None:
    """0 for an exact code hit, then prefix, then substring; ``None`` = no match."""
    code = (entry.currency or "").lower()
    if needle == code or needle == (entry.numeric_code or ""):
        return 0
    haystack = " ".join(
        part
        for part in (entry.currency, entry.numeric_code, entry.name_en, entry.name_ru, entry.unit_id)
        if part
    ).lower()
    if not haystack:
        return None
    if code.startswith(needle):
        return 1
    if needle in haystack:
        return 2
    return None


def _currency_or_error(raw: Any, locale: Locale) -> tuple[str | None, dict[str, Any] | None]:
    try:
        return normalize_currency(raw), None
    except CbrError as exc:
        return None, _cbr_payload(exc, locale, currency=str(raw)[:16])


def build_server(locale: Locale | None = None, client: CbrClient | None = None) -> FastMCP:
    """Create the FastMCP server with descriptions rendered in ``locale``."""
    locale = locale or Locale()
    cbr = client or CbrClient()
    t = locale.t

    server = FastMCP(name=SERVER_NAME, instructions=t("server.instructions"))

    # ---------------------------------------------------------------- tools
    @server.tool(
        name="get_currency_rate",
        description=t("tool.get_currency_rate.description"),
        annotations=ToolAnnotations(
            title=t("tool.get_currency_rate.title"),
            readOnlyHint=True,
            openWorldHint=True,
        ),
    )
    async def get_currency_rate(
        currency: Annotated[str, Field(description=t("param.currency"))],
        date: Annotated[str | None, Field(description=t("param.date"))] = None,
    ) -> dict[str, Any]:
        try:
            code = normalize_currency(currency)
        except CbrError as exc:
            return _cbr_payload(exc, locale, currency=str(currency)[:16])

        day, failure = _date_or_error(date, locale)
        if failure is not None:
            return failure

        try:
            feed = await cbr.daily(day)
        except UpstreamError as exc:
            return _upstream_payload(exc, locale, currency=code)
        except CbrError as exc:
            return _cbr_payload(exc, locale, currency=code)

        if not feed.rates:
            return _no_data(feed, locale)

        try:
            rate = find_rate(feed, code)
        except CbrError as exc:
            return _cbr_payload(exc, locale, date=feed.published.isoformat())

        payload = _rate_payload(rate, locale)
        payload.update(_feed_envelope(feed, locale))
        return payload

    @server.tool(
        name="convert_currency",
        description=t("tool.convert_currency.description"),
        annotations=ToolAnnotations(
            title=t("tool.convert_currency.title"),
            readOnlyHint=True,
            openWorldHint=True,
        ),
    )
    async def convert_currency(
        amount: Annotated[float, Field(description=t("param.amount"))],
        from_currency: Annotated[str, Field(description=t("param.from_currency"))],
        to_currency: Annotated[str, Field(description=t("param.to_currency"))],
        date: Annotated[str | None, Field(description=t("param.date"))] = None,
    ) -> dict[str, Any]:
        source_code, failure = _currency_or_error(from_currency, locale)
        if failure is not None:
            return failure
        target_code, failure = _currency_or_error(to_currency, locale)
        if failure is not None:
            return failure

        value, failure = _amount(amount, locale)
        if failure is not None:
            return failure

        day, failure = _date_or_error(date, locale)
        if failure is not None:
            return failure

        try:
            feed = await cbr.daily(day)
        except UpstreamError as exc:
            return _upstream_payload(exc, locale)
        except CbrError as exc:
            return _cbr_payload(exc, locale)

        if not feed.rates:
            return _no_data(feed, locale)

        try:
            source = find_rate(feed, source_code)
            target = find_rate(feed, target_code)
            result = convert(value, source, target)
            rate = convert(1.0, source, target)
        except CbrError as exc:
            return _cbr_payload(exc, locale, date=feed.published.isoformat())

        payload: dict[str, Any] = {
            "amount": value,
            "from_currency": source.currency,
            "to_currency": target.currency,
            "result": round_or_none(result, 6),
            "rate": round_or_none(rate, 8),
            "from": _compact_rate(source, locale),
            "to": _compact_rate(target, locale),
        }
        payload.update(_feed_envelope(feed, locale))
        if source.currency == target.currency:
            # The identity conversion is the answer here; the date adjustment is
            # still visible in ``date``/``requested_date``/``date_adjusted`` and
            # must not evict the sentence that explains the rate of 1.
            payload["message"] = t("msg.same_currency", currency=source.currency)
        return payload

    @server.tool(
        name="list_currency_rates",
        description=t("tool.list_currency_rates.description"),
        annotations=ToolAnnotations(
            title=t("tool.list_currency_rates.title"),
            readOnlyHint=True,
            openWorldHint=True,
        ),
    )
    async def list_currency_rates(
        currency_codes: Annotated[
            list[str] | None, Field(description=t("param.currency_codes"))
        ] = None,
        date: Annotated[str | None, Field(description=t("param.date"))] = None,
    ) -> dict[str, Any]:
        day, failure = _date_or_error(date, locale)
        if failure is not None:
            return failure

        try:
            feed = await cbr.daily(day)
        except UpstreamError as exc:
            return _upstream_payload(exc, locale)
        except CbrError as exc:
            return _cbr_payload(exc, locale)

        if not feed.rates:
            return _no_data(feed, locale)

        rows: list[Rate] = []
        missing: list[str] = []
        if currency_codes:
            requested: list[str] = []
            for raw in currency_codes:
                try:
                    requested.append(normalize_currency(raw))
                except CbrError as exc:
                    return _cbr_payload(exc, locale, currency=str(raw)[:16])
            for code in dict.fromkeys(requested):
                try:
                    rows.append(find_rate(feed, code))
                except CbrError:
                    missing.append(code)
            if not rows:
                return err(
                    "unknown_currency",
                    t(
                        "err.unknown_currency",
                        currency=", ".join(missing),
                        date=feed.published.isoformat(),
                    ),
                    currency=", ".join(missing),
                    date=feed.published.isoformat(),
                    available=sorted(rate.currency for rate in feed.rates),
                )
        else:
            rows = sorted(feed.rates, key=lambda rate: rate.currency)

        payload: dict[str, Any] = {
            "count": len(rows),
            "total": len(feed.rates),
            "rates": [_compact_rate(rate, locale) for rate in rows],
        }
        if missing:
            payload["missing"] = missing
        payload.update(_feed_envelope(feed, locale))
        return payload

    @server.tool(
        name="get_rate_history",
        description=t("tool.get_rate_history.description"),
        annotations=ToolAnnotations(
            title=t("tool.get_rate_history.title"),
            readOnlyHint=True,
            openWorldHint=True,
        ),
    )
    async def get_rate_history(
        currency: Annotated[str, Field(description=t("param.currency"))],
        start_date: Annotated[str | None, Field(description=t("param.start_date"))] = None,
        end_date: Annotated[str | None, Field(description=t("param.end_date"))] = None,
    ) -> dict[str, Any]:
        try:
            code = normalize_currency(currency)
        except CbrError as exc:
            return _cbr_payload(exc, locale, currency=str(currency)[:16])

        end, failure = _date_or_error(end_date, locale, field="end_date")
        if failure is not None:
            return failure
        start, failure = _date_or_error(start_date, locale, field="start_date")
        if failure is not None:
            return failure

        end = end or moscow_today()
        start = start or end - timedelta(days=DEFAULT_HISTORY_DAYS - 1)
        if start > end:
            return err(
                "bad_date_range",
                t(
                    "err.bad_date_range",
                    start=start.isoformat(),
                    end=end.isoformat(),
                ),
                start_date=start.isoformat(),
                end_date=end.isoformat(),
            )

        span = (end - start).days + 1
        if span > MAX_HISTORY_DAYS:
            return err(
                "range_too_long",
                t("err.range_too_long", days=span, limit=MAX_HISTORY_DAYS),
                days=span,
                limit=MAX_HISTORY_DAYS,
            )

        try:
            points = await cbr.history(code, start, end)
        except UpstreamError as exc:
            return _upstream_payload(exc, locale, currency=code)
        except CbrError as exc:
            return _cbr_payload(exc, locale, currency=code)

        name_ru, name_en = await cbr.names_for(code)

        payload: dict[str, Any] = {
            "currency": code,
            "name": name_ru if locale.code == "ru" else (name_en or name_ru),
            "name_en": name_en,
            "name_ru": name_ru,
            "start_date": start.isoformat(),
            "end_date": end.isoformat(),
            "count": len(points),
            "points": [
                {
                    "date": point.date.isoformat(),
                    "nominal": point.nominal,
                    "quoted_value_rub": round_or_none(point.quoted_value),
                    "rub_per_unit": round_or_none(point.rub_per_unit),
                }
                for point in points
            ],
            "base_currency": BASE_CURRENCY,
            "source": SOURCE_NAME,
            "source_url": SOURCE_URL,
        }

        values = [point.rub_per_unit for point in points if point.rub_per_unit]
        if values:
            first, last = values[0], values[-1]
            payload["first"] = round_or_none(first)
            payload["last"] = round_or_none(last)
            payload["min_rub_per_unit"] = round_or_none(min(values))
            payload["max_rub_per_unit"] = round_or_none(max(values))
            payload["change"] = round_or_none(last - first)
            payload["change_percent"] = round_or_none((last - first) / first * 100.0, 4)
        else:
            payload["message"] = t(
                "msg.history_empty", start=start.isoformat(), end=end.isoformat()
            )
        return payload

    @server.tool(
        name="search_currencies",
        description=t("tool.search_currencies.description"),
        annotations=ToolAnnotations(
            title=t("tool.search_currencies.title"),
            readOnlyHint=True,
            openWorldHint=True,
        ),
    )
    async def search_currencies(
        query: Annotated[str, Field(description=t("param.query"))] = "",
        limit: Annotated[
            int, Field(description=t("param.limit"), ge=1, le=MAX_SEARCH_LIMIT)
        ] = DEFAULT_SEARCH_LIMIT,
    ) -> dict[str, Any]:
        needle = str(query or "").strip().lower()

        try:
            directory = await cbr.directory()
        except UpstreamError as exc:
            return _upstream_payload(exc, locale)
        except CbrError as exc:
            return _cbr_payload(exc, locale)

        quoted = await cbr.quoted_unit_ids()

        # The directory also lists retired currencies, so a code can appear more
        # than once; keep the identifier the daily feed currently quotes.
        best: dict[str, DirectoryEntry] = {}
        for entry in directory.values():
            code = entry.currency
            if not code:
                continue
            current = best.get(code)
            if current is None or (entry.unit_id in quoted and current.unit_id not in quoted):
                best[code] = entry
        entries = list(best.values())

        if needle:
            scored: list[tuple[int, str, DirectoryEntry]] = []
            for entry in entries:
                score = _match_score(entry, needle)
                if score is not None:
                    scored.append((score, entry.currency or "", entry))
            scored.sort(key=lambda row: (row[0], row[1]))
            matched = [entry for _, _, entry in scored]
        else:
            matched = sorted(entries, key=lambda entry: entry.currency or "")

        limit = max(1, min(MAX_SEARCH_LIMIT, int(limit)))
        results = [_entry_payload(entry, quoted) for entry in matched[:limit]]

        payload: dict[str, Any] = {
            "query": needle,
            "count": len(results),
            "matches": len(matched),
            "scanned": len(entries),
            "results": results,
            "source": SOURCE_NAME,
            "source_url": "https://www.cbr.ru/currency_base/",
        }
        if needle and not matched:
            payload["message"] = t("msg.no_matches", query=needle[:32])
        return payload

    return server


def main() -> None:
    """Entry point: stdio by default, streamable HTTP when ``MCP_TRANSPORT=http``."""
    locale = Locale()
    server = build_server(locale)
    transport = os.getenv("MCP_TRANSPORT", "stdio").strip().lower().replace("_", "-")
    if transport in {"http", "streamable-http"}:
        server.settings.host = os.getenv("MCP_HOST", "0.0.0.0")
        server.settings.port = int(os.getenv("MCP_PORT", "8000"))
        server.run(transport="streamable-http")
    else:
        server.run(transport="stdio")


if __name__ == "__main__":  # pragma: no cover
    main()
