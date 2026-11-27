"""Unit tests: parsing, normalisation, caching and the tool layer. No network.

Every test here runs against ``httpx.MockTransport``, so the suite is
deterministic and works offline. Live coverage lives in ``test_live.py``.
"""

from __future__ import annotations

import asyncio
from datetime import date, datetime, timezone

import httpx
import pytest

from mcp_cbr_rate.cbr import (
    BASE_CURRENCY,
    ENCODING,
    MAX_HISTORY_DAYS,
    RUB,
    CbrClient,
    CbrError,
    DailyFeed,
    convert,
    find_rate,
    moscow_today,
    normalize_currency,
    parse_daily,
    parse_date,
    parse_directory,
    parse_dynamic,
    to_cbr_date,
    to_number,
)
from mcp_cbr_rate.core import UpstreamError, err
from mcp_cbr_rate.i18n import MESSAGES, SUPPORTED_LOCALES, Locale, detect_locale

from .helpers import (
    ERROR_DOCUMENT,
    EUR,
    STANDARD_ROWS,
    USD,
    cbr_handler,
    daily_xml,
    directory_entry,
    directory_xml,
    dynamic_xml,
    make_client,
    record,
    result_data,
    session,
    standard_client,
    valute,
    xml_response,
)


# ----------------------------------------------------------------- i18n


def test_every_locale_defines_the_same_keys():
    reference = set(MESSAGES["en"])
    for code in SUPPORTED_LOCALES:
        assert set(MESSAGES[code]) == reference, f"{code} is missing or has extra keys"


def test_no_locale_leaves_a_message_empty():
    for code in SUPPORTED_LOCALES:
        for key, value in MESSAGES[code].items():
            assert value.strip(), f"{code}.{key} is blank"


def test_english_is_the_default_locale(monkeypatch):
    for name in ("MCP_LOCALE", "LANGUAGE", "LANG"):
        monkeypatch.delenv(name, raising=False)
    assert detect_locale() == "en"
    assert Locale().code == "en"


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ru_RU.UTF-8", "ru"),
        ("ru", "ru"),
        ("RU", "ru"),
        ("es-419", "es"),
        ("es_ES", "es"),
        ("en_US.UTF-8", "en"),
        ("en", "en"),
    ],
)
def test_detect_locale_understands_posix_values(monkeypatch, raw, expected):
    monkeypatch.delenv("MCP_LOCALE", raising=False)
    monkeypatch.setenv("LANGUAGE", raw)
    assert detect_locale() == expected


def test_detect_locale_prefers_mcp_locale(monkeypatch):
    monkeypatch.setenv("MCP_LOCALE", "es")
    monkeypatch.setenv("LANGUAGE", "ru")
    assert detect_locale() == "es"


def test_unsupported_locale_falls_back_to_english(monkeypatch):
    for name in ("MCP_LOCALE", "LANGUAGE", "LANG"):
        monkeypatch.delenv(name, raising=False)
    assert Locale("de").code == "en"
    assert detect_locale(("de_DE",)) == "en"


def test_locale_translates_and_formats():
    assert "no currency" in Locale("en").t("err.empty_currency").lower()
    assert "не передана" in Locale("ru").t("err.empty_currency").lower()
    assert "no se indicó" in Locale("es").t("err.empty_currency").lower()
    assert Locale("en").t("msg.same_currency", currency="EUR").count("EUR") == 1


def test_locale_never_raises():
    locale = Locale("en")
    assert locale.t("no.such.key") == "no.such.key"
    # A template with a placeholder but no value must not blow up.
    assert "{currency}" in locale.t("msg.same_currency")


# ---------------------------------------------------------------- dates


@pytest.mark.parametrize(
    "raw",
    [
        "2026-11-26",
        "26.11.2026",
        "26/11/2026",
        "2026/11/26",
        "26-11-2026",
        "2026-11-26T10:30:00Z",
        "  2026-11-26  ",
    ],
)
def test_parse_date_accepts_every_documented_shape(raw):
    assert parse_date(raw) == date(2026, 11, 26)


def test_parse_date_accepts_real_date_objects():
    assert parse_date(date(2026, 11, 26)) == date(2026, 11, 26)
    assert parse_date(datetime(2026, 11, 26, 5, 0, tzinfo=timezone.utc)) == date(2026, 11, 26)


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_parse_date_treats_blank_as_unspecified(raw):
    assert parse_date(raw) is None


@pytest.mark.parametrize(
    "raw",
    ["abc", "2026-13-01", "32/13/2026", "31/02/2026", "2026", "26.11", "1850-01-01"],
)
def test_parse_date_rejects_nonsense(raw):
    with pytest.raises(CbrError) as excinfo:
        parse_date(raw)
    assert excinfo.value.code == "invalid_date"


def test_to_cbr_date_pads_to_two_and_four_digits():
    assert to_cbr_date(date(2026, 11, 26)) == "26/11/2026"
    assert to_cbr_date(date(2026, 1, 5)) == "05/01/2026"


def test_moscow_today_is_a_date():
    assert isinstance(moscow_today(), date)


# -------------------------------------------------------------- numbers


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("82,3130", 82.313),
        ("1", 1.0),
        ("0,00031212", 0.00031212),
        ("-5,5", -5.5),
        ("1 234,5", 1234.5),
        ("1\u00a0234,5", 1234.5),
        (5, 5.0),
        (5.25, 5.25),
    ],
)
def test_to_number_reads_cbr_decimals(raw, expected):
    assert to_number(raw) == pytest.approx(expected)


@pytest.mark.parametrize("raw", [None, "", "   ", "abc", True, False])
def test_to_number_returns_none_for_unusable_values(raw):
    assert to_number(raw) is None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [("usd", "USD"), (" Usd ", "USD"), ("eur", "EUR"), ("840", "840")],
)
def test_normalize_currency_upper_cases_codes(raw, expected):
    assert normalize_currency(raw) == expected


@pytest.mark.parametrize("raw", [None, "", "   "])
def test_normalize_currency_rejects_empty(raw):
    with pytest.raises(CbrError) as excinfo:
        normalize_currency(raw)
    assert excinfo.value.code == "empty_currency"


def test_normalize_currency_rejects_oversized_input():
    with pytest.raises(CbrError) as excinfo:
        normalize_currency("x" * 40)
    assert excinfo.value.code == "invalid_currency"


# --------------------------------------------------------- daily parsing


def test_parse_daily_returns_the_publication_date_and_rows():
    published, rates = parse_daily(daily_xml(rows=STANDARD_ROWS))
    assert published == date(2026, 11, 26)
    assert [rate.currency for rate in rates] == ["USD", "EUR", "CNY", "JPY", "VND"]


def test_parse_daily_reads_comma_decimals():
    _, rates = parse_daily(daily_xml(rows=STANDARD_ROWS))
    usd = rates[0]
    assert usd.quoted_value == pytest.approx(82.313)
    assert usd.rub_per_unit == pytest.approx(82.313)
    assert usd.nominal == 1.0


def test_parse_daily_normalises_per_100_and_per_10000_nominals():
    _, rates = parse_daily(daily_xml(rows=STANDARD_ROWS))
    by_code = {rate.currency: rate for rate in rates}
    assert by_code["JPY"].nominal == 100
    assert by_code["JPY"].rub_per_unit == pytest.approx(0.551234)
    assert by_code["VND"].nominal == 10000
    assert by_code["VND"].rub_per_unit == pytest.approx(0.00031212)


def test_parse_daily_computes_the_unit_rate_when_it_is_absent():
    row = (
        '<Valute ID="R01235"><NumCode>840</NumCode><CharCode>USD</CharCode>'
        "<Nominal>2</Nominal><Name>Доллар США</Name><Value>100,0000</Value></Valute>"
    )
    _, rates = parse_daily(daily_xml(rows=[row]))
    assert rates[0].rub_per_unit == pytest.approx(50.0)


def test_parse_daily_carries_the_unit_id_and_numeric_code():
    _, rates = parse_daily(daily_xml(rows=STANDARD_ROWS))
    assert rates[0].unit_id == "R01235"
    assert rates[0].numeric_code == "840"


def test_parse_daily_zero_pads_short_numeric_codes():
    row = valute("R01010", "36", "AUD", 1, "Австралийских долларов", 55.5)
    _, rates = parse_daily(daily_xml(rows=[row]))
    assert rates[0].numeric_code == "036"


def test_parse_daily_skips_rows_without_a_currency_code():
    row = (
        '<Valute ID="R99999"><NumCode>999</NumCode><Nominal>1</Nominal>'
        "<Name>Без кода</Name><Value>1,0</Value></Valute>"
    )
    _, rates = parse_daily(daily_xml(rows=[row, USD]))
    assert [rate.currency for rate in rates] == ["USD"]


def test_parse_daily_accepts_a_dated_but_empty_document():
    published, rates = parse_daily(daily_xml(published="01.12.2026", rows=()))
    assert published == date(2026, 12, 1)
    assert rates == ()


def test_parse_daily_reads_the_russian_names():
    _, rates = parse_daily(daily_xml(rows=[USD]))
    assert rates[0].name_ru == "Доллар США"


def test_parse_daily_detects_the_error_body():
    with pytest.raises(CbrError) as excinfo:
        parse_daily(ERROR_DOCUMENT)
    assert excinfo.value.code == "invalid_date"


@pytest.mark.parametrize("document", ["", "   ", "not xml at all", "<ValCurs>"])
def test_parse_daily_rejects_unusable_documents(document):
    with pytest.raises(CbrError) as excinfo:
        parse_daily(document)
    assert excinfo.value.code == "bad_payload"


def test_parse_daily_survives_the_windows_1251_declaration():
    # ElementTree refuses a str that still declares an encoding, and the CBR
    # always declares windows-1251: the parser must strip it.
    text = daily_xml(rows=[USD])
    assert "windows-1251" in text
    published, rates = parse_daily(text)
    assert published == date(2026, 11, 26)
    assert rates[0].name_ru == "Доллар США"


# ----------------------------------------------------- directory parsing


def test_parse_directory_reads_english_names():
    entries = parse_directory(
        directory_xml(
            rows=[
                directory_entry("R01235", "USD", "840", "Доллар США", "US Dollar"),
                directory_entry("R01010", "AUD", "036", "Австралийский доллар", "Australian Dollar"),
            ]
        )
    )
    assert entries["R01235"].name_en == "US Dollar"
    assert entries["R01235"].currency == "USD"
    assert entries["R01010"].numeric_code == "036"


def test_parse_directory_accepts_the_valute_child_tag_too():
    # The daily feed uses <Valute>; the directory uses <Item>. Both are read.
    entries = parse_directory(
        directory_xml(rows=[directory_entry("R01235", "USD", "840", tag="Valute")])
    )
    assert entries["R01235"].currency == "USD"


def test_parse_directory_zero_pads_a_short_numeric_code():
    entries = parse_directory(
        directory_xml(rows=[directory_entry("R01010", "AUD", "36", "Доллар", "Dollar")])
    )
    assert entries["R01010"].numeric_code == "036"


def test_parse_directory_keeps_the_published_nominal():
    entries = parse_directory(
        directory_xml(rows=[directory_entry("R01820", "JPY", "392", "Иена", "Japanese yen", 100)])
    )
    assert entries["R01820"].nominal == 100


def test_parse_directory_ignores_rows_without_an_identifier():
    entries = parse_directory(
        directory_xml(rows=["<Item><Name>Без кода</Name></Item>", directory_entry()])
    )
    assert list(entries) == ["R01235"]


def test_parse_directory_rejects_an_empty_document():
    with pytest.raises(CbrError) as excinfo:
        parse_directory(directory_xml(rows=()))
    assert excinfo.value.code == "bad_payload"


# ------------------------------------------------------ dynamic parsing


def test_parse_dynamic_reads_records_in_date_order():
    document = dynamic_xml(rows=[record("05.11.2026", value=83.0), record("03.11.2026", value=82.0)])
    points = parse_dynamic(document)
    # The CBR usually answers in order, but sorting makes it a guarantee.
    assert [point.date for point in points] == [date(2026, 11, 3), date(2026, 11, 5)]
    assert points[1].rub_per_unit == pytest.approx(83.0)


def test_parse_dynamic_normalises_the_nominal():
    points = parse_dynamic(dynamic_xml(rows=[record("03.11.2026", nominal=100, value=55.5)]))
    assert points[0].nominal == 100
    assert points[0].rub_per_unit == pytest.approx(0.555)


def test_parse_dynamic_returns_nothing_for_an_empty_range():
    assert parse_dynamic(dynamic_xml(rows=())) == ()


def test_parse_dynamic_detects_the_error_body():
    with pytest.raises(CbrError) as excinfo:
        parse_dynamic("<ValCurs>\r\nError in parameters\r\n</ValCurs>")
    assert excinfo.value.code == "invalid_date"


# ------------------------------------------------ lookup and arithmetic


def _feed(*rows):
    """A parsed feed built from raw rows, for lookup and arithmetic tests."""
    published, rates = parse_daily(daily_xml(rows=rows))
    return DailyFeed(requested=published, published=published, rates=rates)


def test_find_rate_matches_the_alpha_code():
    rate = find_rate(_feed(USD, EUR), "EUR")
    assert rate.currency == "EUR"


def test_find_rate_matches_the_numeric_code():
    assert find_rate(_feed(USD, EUR), "978").currency == "EUR"


def test_find_rate_matches_the_unit_id():
    assert find_rate(_feed(USD, EUR), "R01239").currency == "EUR"


def test_find_rate_knows_the_base_currency():
    rate = find_rate(_feed(USD), "RUB")
    assert rate.currency == BASE_CURRENCY
    assert rate.rub_per_unit == 1.0
    assert rate.units_per_rub == 1.0


def test_find_rate_reports_what_is_available():
    with pytest.raises(CbrError) as excinfo:
        find_rate(_feed(USD, EUR), "GBP")
    assert excinfo.value.code == "unknown_currency"
    assert excinfo.value.context["available"] == ["USD", "EUR"]


def test_units_per_rub_is_the_inverse():
    rate = find_rate(_feed(USD), "USD")
    assert rate.units_per_rub == pytest.approx(1 / 82.313)


def test_convert_crosses_through_the_rouble():
    feed = _feed(USD, EUR)
    assert convert(1000, find_rate(feed, "USD"), find_rate(feed, "EUR")) == pytest.approx(
        1000 * 82.313 / 95.1234
    )


def test_convert_to_the_base_currency_multiplies():
    feed = _feed(USD)
    assert convert(1000, find_rate(feed, "USD"), RUB) == pytest.approx(82313.0)


def test_convert_from_the_base_currency_divides():
    feed = _feed(USD)
    assert convert(82313, RUB, find_rate(feed, "USD")) == pytest.approx(1000.0)


def test_convert_refuses_a_currency_without_a_rate():
    feed = _feed(USD)
    broken = find_rate(feed, "USD")
    object.__setattr__(broken, "rub_per_unit", None)
    with pytest.raises(CbrError) as excinfo:
        convert(1.0, broken, RUB)
    assert excinfo.value.code == "no_rate"


# --------------------------------------------------------------- client


def _calls_for(**kwargs):
    calls: list[tuple[str, dict]] = []
    client = make_client(cbr_handler(calls=calls, **kwargs))
    return client, calls


def test_client_sends_the_documented_date_format():
    calls: list[tuple[str, dict]] = []
    client = make_client(cbr_handler(daily=daily_xml(rows=STANDARD_ROWS), calls=calls))

    async def run():
        return await client.daily(date(2026, 11, 26))

    asyncio.run(run())
    daily_calls = [params for path, params in calls if path.endswith("XML_daily.asp")]
    assert daily_calls == [{"date_req": "26/11/2026"}]


def test_client_asks_for_xml_not_json():
    seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request.headers.get("accept", ""))
        return xml_response(daily_xml(rows=STANDARD_ROWS))

    client = make_client(handler)

    async def run():
        return await client.daily(date(2026, 11, 26))

    asyncio.run(run())
    assert "xml" in seen[0]


def test_client_decodes_windows_1251():
    client = standard_client()

    async def run():
        return await client.daily(date(2026, 11, 26))

    feed = asyncio.run(run())
    assert feed.rates[0].name_ru == "Доллар США"
    assert ENCODING == "windows-1251"


def test_client_caches_a_repeated_day():
    calls: list[tuple[str, dict]] = []
    client = make_client(cbr_handler(daily=daily_xml(rows=STANDARD_ROWS), calls=calls))

    async def run():
        first = await client.daily(date(2026, 11, 26))
        second = await client.daily(date(2026, 11, 26))
        return first, second

    first, second = asyncio.run(run())
    assert first == second
    assert len([path for path, _ in calls if path.endswith("XML_daily.asp")]) == 1


def test_client_requests_distinct_days_separately():
    calls: list[tuple[str, dict]] = []
    client = make_client(cbr_handler(daily=daily_xml(rows=STANDARD_ROWS), calls=calls))

    async def run():
        await client.daily(date(2026, 11, 26))
        await client.daily(date(2026, 11, 25))

    asyncio.run(run())
    dates = [params["date_req"] for path, params in calls if path.endswith("XML_daily.asp")]
    assert dates == ["26/11/2026", "25/11/2026"]


def test_client_caches_the_directory():
    calls: list[tuple[str, dict]] = []
    client = make_client(
        cbr_handler(directory=directory_xml(rows=[directory_entry()]), calls=calls)
    )

    async def run():
        await client.directory()
        await client.directory()

    asyncio.run(run())
    assert len([path for path, _ in calls if path.endswith("XML_valFull.asp")]) == 1


def test_client_joins_english_names_into_the_daily_feed():
    client = standard_client()

    async def run():
        return await client.daily(date(2026, 11, 26))

    feed = asyncio.run(run())
    by_code = {rate.currency: rate for rate in feed.rates}
    assert by_code["USD"].name_en == "US Dollar"
    assert by_code["JPY"].name_en == "Japanese yen"


def test_client_still_works_when_the_directory_fails():
    client = make_client(
        cbr_handler(
            daily=daily_xml(rows=STANDARD_ROWS),
            directory=xml_response("<oops", status=200),
        )
    )

    async def run():
        return await client.daily(date(2026, 11, 26))

    feed = asyncio.run(run())
    assert feed.rates[0].name_en is None
    assert feed.rates[0].currency == "USD"


def test_client_falls_back_to_the_previous_published_day():
    client = make_client(
        cbr_handler(
            daily={
                "26/11/2026": daily_xml(published="26.11.2026", rows=()),
                "25/11/2026": daily_xml(published="25.11.2026", rows=STANDARD_ROWS),
            }
        )
    )

    async def run():
        return await client.daily(date(2026, 11, 26))

    feed = asyncio.run(run())
    assert feed.published == date(2026, 11, 25)
    assert feed.requested == date(2026, 11, 26)
    assert feed.adjusted is True
    assert len(feed.rates) == 5


def test_client_stops_looking_after_a_week():
    calls: list[tuple[str, dict]] = []
    client = make_client(cbr_handler(daily={}, calls=calls))

    async def run():
        return await client.daily(date(2026, 11, 26))

    feed = asyncio.run(run())
    assert feed.rates == ()
    assert feed.published == date(2026, 11, 26)
    assert feed.adjusted is False
    assert len([path for path, _ in calls if path.endswith("XML_daily.asp")]) == 8


def test_client_prefers_the_daily_feed_for_the_unit_id():
    client = standard_client()

    async def run():
        return await client.unit_id_for("USD")

    assert asyncio.run(run()) == "R01235"


def test_client_falls_back_to_the_directory_for_the_unit_id():
    # Nothing quoted today, but the directory still knows the identifier.
    client = make_client(
        cbr_handler(
            daily={},
            directory=directory_xml(rows=[directory_entry("R01235", "USD", "840")]),
        )
    )

    async def run():
        return await client.unit_id_for("USD")

    assert asyncio.run(run()) == "R01235"


def test_client_refuses_a_series_for_the_base_currency():
    client = standard_client()

    async def run():
        return await client.unit_id_for("RUB")

    with pytest.raises(CbrError) as excinfo:
        asyncio.run(run())
    assert excinfo.value.code == "base_currency"


def test_client_retries_a_transient_failure():
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        if not request.url.path.endswith("XML_daily.asp"):
            return xml_response(directory_xml(rows=[directory_entry()]))
        attempts["count"] += 1
        if attempts["count"] == 1:
            return httpx.Response(503)
        return xml_response(daily_xml(rows=STANDARD_ROWS))

    client = make_client(handler, attempts=2)

    async def run():
        return await client.daily(date(2026, 11, 26))

    assert asyncio.run(run()).rates[0].currency == "USD"
    assert attempts["count"] == 2


def test_client_does_not_retry_a_client_error():
    attempts = {"count": 0}

    def handler(request: httpx.Request) -> httpx.Response:
        attempts["count"] += 1
        return httpx.Response(404, text="gone")

    client = make_client(handler, attempts=3)

    async def run():
        return await client.daily(date(2026, 11, 26))

    with pytest.raises(UpstreamError) as excinfo:
        asyncio.run(run())
    assert excinfo.value.code == "upstream_rejected"
    assert attempts["count"] == 1


def test_client_reports_malformed_xml_as_a_bad_payload():
    client = make_client(cbr_handler(daily="<ValCurs><oops"))

    async def run():
        return await client.daily(date(2026, 11, 26))

    with pytest.raises(CbrError) as excinfo:
        asyncio.run(run())
    assert excinfo.value.code == "bad_payload"


def test_client_caches_history_ranges():
    calls: list[tuple[str, dict]] = []
    client = make_client(
        cbr_handler(
            daily=daily_xml(rows=STANDARD_ROWS),
            dynamic={("01/11/2026", "26/11/2026", "R01235"): dynamic_xml(rows=[record()])},
            calls=calls,
        )
    )

    async def run():
        first = await client.history("USD", date(2026, 11, 1), date(2026, 11, 26))
        second = await client.history("USD", date(2026, 11, 1), date(2026, 11, 26))
        return first, second

    first, second = asyncio.run(run())
    assert first == second
    assert len([path for path, _ in calls if path.endswith("XML_dynamic.asp")]) == 1


# ----------------------------------------------------------- tool layer


def test_get_currency_rate_returns_the_full_record():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            result = await mcp.call_tool("get_currency_rate", {"currency": "USD", "date": "2026-11-26"})
            return result_data(result)

    data = asyncio.run(run())
    assert data["currency"] == "USD"
    assert data["rub_per_unit"] == pytest.approx(82.313)
    assert data["nominal"] == 1
    assert data["quoted_value_rub"] == pytest.approx(82.313)
    assert data["units_per_rub"] == pytest.approx(1 / 82.313, rel=1e-6)
    assert data["name"] == "US Dollar"
    assert data["name_ru"] == "Доллар США"
    assert data["numeric_code"] == "840"
    assert data["base_currency"] == "RUB"
    assert data["source"] == "Bank of Russia"
    assert data["date"] == "2026-11-26"
    assert data["requested_date"] == "2026-11-26"
    assert data["date_adjusted"] is False


def test_get_currency_rate_accepts_a_numeric_code():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(await mcp.call_tool("get_currency_rate", {"currency": "978"}))

    assert asyncio.run(run())["currency"] == "EUR"


def test_get_currency_rate_lower_cases_input():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(await mcp.call_tool("get_currency_rate", {"currency": "eur"}))

    assert asyncio.run(run())["currency"] == "EUR"


def test_get_currency_rate_handles_the_base_currency():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(await mcp.call_tool("get_currency_rate", {"currency": "RUB"}))

    data = asyncio.run(run())
    assert data["currency"] == "RUB"
    assert data["rub_per_unit"] == 1.0
    assert data["units_per_rub"] == 1.0


def test_get_currency_rate_rejects_an_unknown_currency():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(await mcp.call_tool("get_currency_rate", {"currency": "GBP"}))

    data = asyncio.run(run())
    assert data["error"] == "unknown_currency"
    assert "GBP" in data["message"]
    assert "USD" in data["available"]


def test_get_currency_rate_rejects_an_empty_currency():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(await mcp.call_tool("get_currency_rate", {"currency": "  "}))

    assert asyncio.run(run())["error"] == "empty_currency"


def test_get_currency_rate_rejects_a_bad_date():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(
                await mcp.call_tool("get_currency_rate", {"currency": "USD", "date": "32/13/2026"})
            )

    data = asyncio.run(run())
    assert data["error"] == "invalid_date"
    assert "32/13/2026" in data["message"]


def test_get_currency_rate_explains_a_shifted_date():
    client = make_client(
        cbr_handler(
            daily={
                "26/11/2026": daily_xml(published="26.11.2026", rows=()),
                "25/11/2026": daily_xml(published="25.11.2026", rows=STANDARD_ROWS),
            }
        )
    )

    async def run() -> dict:
        async with session("en", client) as mcp:
            return result_data(
                await mcp.call_tool("get_currency_rate", {"currency": "USD", "date": "2026-11-26"})
            )

    data = asyncio.run(run())
    assert data["date"] == "2026-11-25"
    assert data["requested_date"] == "2026-11-26"
    assert data["date_adjusted"] is True
    assert "2026-11-25" in data["message"]


def test_get_currency_rate_reports_a_totally_empty_feed():
    client = make_client(cbr_handler(daily={}))

    async def run() -> dict:
        async with session("en", client) as mcp:
            return result_data(
                await mcp.call_tool("get_currency_rate", {"currency": "USD", "date": "2026-11-26"})
            )

    data = asyncio.run(run())
    assert data["error"] == "no_data"
    assert data["date"] == "2026-11-26"


def test_get_currency_rate_maps_a_throttled_upstream():
    client = make_client(lambda request: httpx.Response(429), attempts=1)

    async def run() -> dict:
        async with session("en", client) as mcp:
            return result_data(await mcp.call_tool("get_currency_rate", {"currency": "USD"}))

    data = asyncio.run(run())
    assert data["error"] == "upstream_unavailable"
    assert data["upstream_status"] == 429


def test_get_currency_rate_maps_a_rejected_upstream():
    client = make_client(lambda request: httpx.Response(500, text="boom"), attempts=1)

    async def run() -> dict:
        async with session("en", client) as mcp:
            return result_data(await mcp.call_tool("get_currency_rate", {"currency": "USD"}))

    data = asyncio.run(run())
    assert data["error"] == "upstream_unavailable"


def test_get_currency_rate_names_currencies_in_russian():
    async def run() -> dict:
        async with session("ru", standard_client()) as mcp:
            return result_data(await mcp.call_tool("get_currency_rate", {"currency": "USD"}))

    assert asyncio.run(run())["name"] == "Доллар США"


def test_convert_currency_crosses_two_foreign_currencies():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(
                await mcp.call_tool(
                    "convert_currency",
                    {"amount": 1000, "from_currency": "USD", "to_currency": "EUR"},
                )
            )

    data = asyncio.run(run())
    assert data["from_currency"] == "USD"
    assert data["to_currency"] == "EUR"
    assert data["result"] == pytest.approx(1000 * 82.313 / 95.1234, rel=1e-6)
    assert data["rate"] == pytest.approx(82.313 / 95.1234, rel=1e-6)


def test_convert_currency_to_the_rouble():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(
                await mcp.call_tool(
                    "convert_currency",
                    {"amount": 1000, "from_currency": "USD", "to_currency": "RUB"},
                )
            )

    assert asyncio.run(run())["result"] == pytest.approx(82313.0)


def test_convert_currency_from_the_rouble():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(
                await mcp.call_tool(
                    "convert_currency",
                    {"amount": 82313, "from_currency": "RUB", "to_currency": "USD"},
                )
            )

    assert asyncio.run(run())["result"] == pytest.approx(1000.0, rel=1e-6)


def test_convert_currency_handles_a_per_100_nominal():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(
                await mcp.call_tool(
                    "convert_currency",
                    {"amount": 10000, "from_currency": "JPY", "to_currency": "RUB"},
                )
            )

    # 10 000 yen at 0.551234 roubles each.
    assert asyncio.run(run())["result"] == pytest.approx(5512.34, rel=1e-4)


def test_convert_currency_notes_identical_currencies():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(
                await mcp.call_tool(
                    "convert_currency",
                    {"amount": 10, "from_currency": "USD", "to_currency": "USD"},
                )
            )

    data = asyncio.run(run())
    assert data["result"] == pytest.approx(10.0)
    assert "USD" in data["message"]


def test_convert_currency_keeps_the_identity_note_on_a_stale_day():
    # Regression: when the feed fell back to an earlier publication, the "stale
    # rates" note used to overwrite the sentence that explains the rate of 1.
    old = standard_client(daily=daily_xml(published="01.01.2020", rows=STANDARD_ROWS))

    async def run() -> dict:
        async with session("en", old) as mcp:
            return result_data(
                await mcp.call_tool(
                    "convert_currency",
                    {"amount": 10, "from_currency": "USD", "to_currency": "USD"},
                )
            )

    data = asyncio.run(run())
    assert data["result"] == pytest.approx(10.0)
    assert data["date_adjusted"] is True
    assert "USD" in data["message"]
    assert "2020" not in data["message"]


def test_convert_currency_rejects_a_nonsense_amount():
    # The schema types ``amount`` as a number, so a non-numeric string is either
    # rejected by validation or answered with an ``invalid_amount`` payload.
    async def run() -> bool:
        async with session("en", standard_client()) as mcp:
            try:
                result = await mcp.call_tool(
                    "convert_currency",
                    {"amount": "many", "from_currency": "USD", "to_currency": "RUB"},
                )
            except Exception:  # noqa: BLE001 - either behaviour is a pass
                return True
            if getattr(result, "isError", False):
                return True
            return result_data(result).get("error") in {"invalid_amount", "empty_amount"}

    assert asyncio.run(run()) is True


def test_convert_currency_rejects_an_unknown_currency():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(
                await mcp.call_tool(
                    "convert_currency",
                    {"amount": 1, "from_currency": "USD", "to_currency": "GBP"},
                )
            )

    assert asyncio.run(run())["error"] == "unknown_currency"


def test_list_currency_rates_returns_the_whole_table():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(await mcp.call_tool("list_currency_rates", {"date": "2026-11-26"}))

    data = asyncio.run(run())
    assert data["count"] == 5
    assert data["total"] == 5
    assert [row["currency"] for row in data["rates"]] == ["CNY", "EUR", "JPY", "USD", "VND"]
    assert set(data["rates"][0]) == {
        "currency",
        "name",
        "numeric_code",
        "nominal",
        "quoted_value_rub",
        "rub_per_unit",
    }


def test_list_currency_rates_filters_by_code():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(
                await mcp.call_tool(
                    "list_currency_rates", {"currency_codes": ["usd", "eur"], "date": "2026-11-26"}
                )
            )

    data = asyncio.run(run())
    assert [row["currency"] for row in data["rates"]] == ["USD", "EUR"]
    assert "missing" not in data


def test_list_currency_rates_reports_partial_misses():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(
                await mcp.call_tool("list_currency_rates", {"currency_codes": ["USD", "GBP"]})
            )

    data = asyncio.run(run())
    assert [row["currency"] for row in data["rates"]] == ["USD"]
    assert data["missing"] == ["GBP"]


def test_list_currency_rates_fails_when_nothing_matches():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(
                await mcp.call_tool("list_currency_rates", {"currency_codes": ["GBP", "CHF"]})
            )

    data = asyncio.run(run())
    assert data["error"] == "unknown_currency"
    assert "GBP" in data["message"]


def test_get_rate_history_returns_a_series_with_statistics():
    client = make_client(
        cbr_handler(
            daily=daily_xml(rows=STANDARD_ROWS),
            dynamic={
                ("01/11/2026", "26/11/2026", "R01235"): dynamic_xml(
                    rows=[
                        record("03.11.2026", value=82.0),
                        record("05.11.2026", value=83.0),
                    ]
                )
            },
        )
    )

    async def run() -> dict:
        async with session("en", client) as mcp:
            return result_data(
                await mcp.call_tool(
                    "get_rate_history",
                    {"currency": "USD", "start_date": "2026-11-01", "end_date": "2026-11-26"},
                )
            )

    data = asyncio.run(run())
    assert data["currency"] == "USD"
    assert data["count"] == 2
    assert [point["date"] for point in data["points"]] == ["2026-11-03", "2026-11-05"]
    assert data["first"] == pytest.approx(82.0)
    assert data["last"] == pytest.approx(83.0)
    assert data["change"] == pytest.approx(1.0)
    assert data["change_percent"] == pytest.approx(1.2195, abs=1e-4)
    assert data["min_rub_per_unit"] == pytest.approx(82.0)
    assert data["max_rub_per_unit"] == pytest.approx(83.0)


def test_get_rate_history_explains_an_empty_range():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(
                await mcp.call_tool(
                    "get_rate_history",
                    {"currency": "USD", "start_date": "2026-11-21", "end_date": "2026-11-22"},
                )
            )

    data = asyncio.run(run())
    assert data["count"] == 0
    assert "2026-11-21" in data["message"]


def test_get_rate_history_rejects_an_inverted_range():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(
                await mcp.call_tool(
                    "get_rate_history",
                    {"currency": "USD", "start_date": "2026-11-26", "end_date": "2026-11-01"},
                )
            )

    assert asyncio.run(run())["error"] == "bad_date_range"


def test_get_rate_history_rejects_a_range_that_is_too_long():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(
                await mcp.call_tool(
                    "get_rate_history",
                    {"currency": "USD", "start_date": "2020-01-01", "end_date": "2026-11-26"},
                )
            )

    data = asyncio.run(run())
    assert data["error"] == "range_too_long"
    assert data["limit"] == MAX_HISTORY_DAYS


def test_get_rate_history_refuses_the_base_currency():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(
                await mcp.call_tool(
                    "get_rate_history",
                    {"currency": "RUB", "start_date": "2026-11-01", "end_date": "2026-11-26"},
                )
            )

    assert asyncio.run(run())["error"] == "base_currency"


def test_get_rate_history_rejects_a_bad_date():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(
                await mcp.call_tool(
                    "get_rate_history", {"currency": "USD", "start_date": "not a date"}
                )
            )

    data = asyncio.run(run())
    assert data["error"] == "invalid_date"
    assert "start_date" in data


def test_search_currencies_finds_a_currency_by_name():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(await mcp.call_tool("search_currencies", {"query": "yuan"}))

    data = asyncio.run(run())
    assert data["count"] == 1
    assert data["results"][0]["currency"] == "CNY"
    assert data["results"][0]["quoted"] is True


def test_search_currencies_puts_an_exact_code_first():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(await mcp.call_tool("search_currencies", {"query": "usd"}))

    data = asyncio.run(run())
    assert data["results"][0]["currency"] == "USD"


def test_search_currencies_finds_a_currency_by_numeric_code():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(await mcp.call_tool("search_currencies", {"query": "392"}))

    assert asyncio.run(run())["results"][0]["currency"] == "JPY"


def test_search_currencies_explains_an_empty_result():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(await mcp.call_tool("search_currencies", {"query": "zzzz"}))

    data = asyncio.run(run())
    assert data["count"] == 0
    assert "zzzz" in data["message"]


def test_search_currencies_applies_the_limit():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(await mcp.call_tool("search_currencies", {"query": "", "limit": 2}))

    data = asyncio.run(run())
    assert data["count"] == 2
    assert data["matches"] == 5


def test_search_currencies_lists_everything_without_a_query():
    async def run() -> dict:
        async with session("en", standard_client()) as mcp:
            return result_data(await mcp.call_tool("search_currencies", {}))

    data = asyncio.run(run())
    assert [row["currency"] for row in data["results"]] == ["CNY", "EUR", "JPY", "USD", "VND"]


def test_search_currencies_prefers_the_currency_that_is_still_quoted():
    # The directory lists retired currencies too, so one ISO code can appear
    # twice; only the identifier in the daily feed is usable downstream.
    client = make_client(
        cbr_handler(
            daily=daily_xml(rows=[USD]),
            directory=directory_xml(
                rows=[
                    directory_entry("R99999", "USD", "840", "Доллар США (старый)", "Retired dollar"),
                    directory_entry("R01235", "USD", "840", "Доллар США", "US Dollar"),
                ]
            ),
        )
    )

    async def run() -> dict:
        async with session("en", client) as mcp:
            return result_data(await mcp.call_tool("search_currencies", {"query": "usd"}))

    data = asyncio.run(run())
    assert data["count"] == 1
    assert data["results"][0]["name_en"] == "US Dollar"
    assert data["results"][0]["quoted"] is True


def test_tools_are_read_only_and_well_described():
    async def run():
        async with session("en", standard_client()) as mcp:
            return await mcp.list_tools()

    tools = {tool.name: tool for tool in asyncio.run(run()).tools}
    assert set(tools) == {
        "get_currency_rate",
        "convert_currency",
        "list_currency_rates",
        "get_rate_history",
        "search_currencies",
    }
    for tool in tools.values():
        assert tool.annotations is not None
        assert tool.annotations.readOnlyHint is True
        assert tool.annotations.openWorldHint is True
        assert tool.description
        assert len(tool.description) > 80


def test_tool_schemas_expose_the_documented_arguments():
    async def run():
        async with session("en", standard_client()) as mcp:
            return await mcp.list_tools()

    tools = {tool.name: tool for tool in asyncio.run(run()).tools}
    assert tools["get_currency_rate"].inputSchema["required"] == ["currency"]
    assert "date" in tools["get_currency_rate"].inputSchema["properties"]
    assert set(tools["convert_currency"].inputSchema["required"]) == {
        "amount",
        "from_currency",
        "to_currency",
    }
    assert tools["list_currency_rates"].inputSchema["properties"]["currency_codes"]
    limit = tools["search_currencies"].inputSchema["properties"]["limit"]
    assert limit["maximum"] == 100
    assert limit["minimum"] == 1


def test_tool_descriptions_follow_the_locale():
    async def run(locale: str) -> str:
        async with session(locale, standard_client()) as mcp:
            tools = await mcp.list_tools()
            return next(t for t in tools.tools if t.name == "get_currency_rate").description or ""

    english = asyncio.run(run("en"))
    russian = asyncio.run(run("ru"))
    spanish = asyncio.run(run("es"))
    assert english != russian
    assert english != spanish
    assert "официальный" in russian.lower()
    assert "oficial" in spanish.lower()


def test_error_messages_follow_the_locale():
    async def run(locale: str) -> dict:
        async with session(locale, standard_client()) as mcp:
            return result_data(await mcp.call_tool("get_currency_rate", {"currency": "GBP"}))

    english = asyncio.run(run("en"))
    russian = asyncio.run(run("ru"))
    assert english["error"] == russian["error"] == "unknown_currency"
    assert english["message"] != russian["message"]


def test_errors_never_leak_a_traceback():
    client = make_client(lambda request: httpx.Response(500, text="boom"), attempts=1)

    async def run() -> dict:
        async with session("en", client) as mcp:
            return result_data(await mcp.call_tool("get_currency_rate", {"currency": "USD"}))

    data = asyncio.run(run())
    assert "Traceback" not in data["message"]
    assert data["error"] in {
        "upstream_unavailable",
        "upstream_rejected",
        "network_error",
        "timeout",
    }


def test_canonical_error_shape():
    payload = err("boom", "message", extra=1)
    assert payload == {"error": "boom", "message": "message", "extra": 1}
