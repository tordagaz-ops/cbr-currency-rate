"""Live tests against the real Bank of Russia feeds.

Run with ``pytest -m live``. They are deselected by default so the suite stays
fast and offline; each one is written to be meaningful on any business day and
skips rather than fails when the upstream is unavailable.
"""

from __future__ import annotations

import asyncio
from datetime import timedelta

import pytest

from mcp_cbr_rate.cbr import (
    DAILY_PATH,
    ENCODING,
    CbrClient,
    CbrError,
    convert,
    find_rate,
    moscow_today,
    parse_daily,
)
from mcp_cbr_rate.core import HttpClient, UpstreamError

pytestmark = pytest.mark.live


def _run(coro):
    """Run a coroutine, skipping the test if the CBR is unreachable."""
    try:
        return asyncio.run(coro)
    except UpstreamError as exc:  # pragma: no cover - network flakiness
        pytest.skip(f"Bank of Russia unreachable: {exc.code}")
    except CbrError as exc:  # pragma: no cover - upstream format change
        pytest.skip(f"Bank of Russia returned an unusable document: {exc.code}")


def _client() -> CbrClient:
    return CbrClient()


def test_live_daily_feed_contains_the_dollar():
    async def run():
        client = _client()
        try:
            return await client.daily()
        finally:
            await client.aclose()

    feed = _run(run())
    assert len(feed.rates) >= 30
    assert "USD" in {rate.currency for rate in feed.rates}
    assert feed.published <= moscow_today()


def test_live_rates_are_plainly_plausible():
    async def run():
        client = _client()
        try:
            return await client.daily()
        finally:
            await client.aclose()

    feed = _run(run())
    dollar = find_rate(feed, "USD")
    # The rouble has never been anywhere near these bounds.
    assert 10 < dollar.rub_per_unit < 400
    assert dollar.nominal == 1
    assert dollar.units_per_rub == pytest.approx(1 / dollar.rub_per_unit, rel=1e-9)


def test_live_per_100_nominals_are_normalised():
    async def run():
        client = _client()
        try:
            return await client.daily()
        finally:
            await client.aclose()

    feed = _run(run())
    yen = find_rate(feed, "JPY")
    assert yen.nominal == 100
    assert yen.quoted_value > 1  # roubles for 100 yen
    assert yen.rub_per_unit == pytest.approx(yen.quoted_value / 100, rel=1e-6)


def test_live_english_names_are_joined_in():
    async def run():
        client = _client()
        try:
            return await client.daily()
        finally:
            await client.aclose()

    feed = _run(run())
    dollar = find_rate(feed, "USD")
    assert dollar.name_en
    assert "dollar" in dollar.name_en.lower()
    assert dollar.name_ru


def test_live_directory_is_complete_and_english():
    async def run():
        client = _client()
        try:
            return await client.directory()
        finally:
            await client.aclose()

    directory = _run(run())
    assert len(directory) >= 50
    by_code = {entry.currency: entry for entry in directory.values() if entry.currency}
    assert "USD" in by_code
    assert by_code["USD"].name_en
    assert by_code["USD"].unit_id.startswith("R")


def test_live_history_is_ordered_and_inclusive():
    end = moscow_today()
    start = end - timedelta(days=20)

    async def run():
        client = _client()
        try:
            return await client.history("USD", start, end)
        finally:
            await client.aclose()

    points = _run(run())
    assert len(points) >= 5  # weekends are absent, weekdays are not
    days = [point.date for point in points]
    assert days == sorted(days)
    assert all(start <= day <= end for day in days)
    assert all(point.rub_per_unit for point in points)


def test_live_history_survives_a_weekend_only_range():
    today = moscow_today()
    # Walk back to the most recent Saturday, then ask for just that weekend.
    offset = (today.weekday() - 5) % 7
    saturday = today - timedelta(days=offset)
    sunday = saturday + timedelta(days=1)

    async def run():
        client = _client()
        try:
            return await client.history("USD", saturday, sunday)
        finally:
            await client.aclose()

    points = _run(run())
    # A two-day range can never yield more than two observations, and must not
    # repeat a day to fill the gap.
    assert len(points) <= 2
    assert all(saturday <= point.date <= sunday for point in points)


def test_live_a_non_business_day_never_invents_a_rate():
    # Sundays are never published. The CBR answers with the most recent day it
    # did publish, and the feed must never claim a date it has no data for.
    today = moscow_today()
    offset = (today.weekday() - 6) % 7
    sunday = today - timedelta(days=offset)

    async def run():
        client = _client()
        try:
            return await client.daily(sunday)
        finally:
            await client.aclose()

    feed = _run(run())
    assert feed.requested == sunday
    assert feed.published <= sunday
    assert feed.published <= today
    if feed.rates:
        assert feed.adjusted is True
        assert feed.published < sunday


def test_live_a_future_date_never_claims_future_data():
    today = moscow_today()
    future = today + timedelta(days=400)

    async def run():
        client = _client()
        try:
            return await client.daily(future)
        finally:
            await client.aclose()

    feed = _run(run())
    assert feed.requested == future
    if feed.rates:  # the look-back found nothing newer than today
        assert feed.published <= today


def test_live_conversion_matches_the_published_rates():
    async def run():
        client = _client()
        try:
            feed = await client.daily()
            return convert(1.0, find_rate(feed, "USD"), find_rate(feed, "EUR"))
        finally:
            await client.aclose()

    cross = _run(run())
    assert 0.1 < cross < 10


def test_live_an_impossible_date_reports_rather_than_crashes():
    async def run():
        http = HttpClient("https://www.cbr.ru")
        try:
            return await http.get_text(
                DAILY_PATH, {"date_req": "abc"}, encoding=ENCODING
            )
        finally:
            await http.aclose()

    text = _run(run())
    with pytest.raises(CbrError) as excinfo:
        parse_daily(text)
    assert excinfo.value.code == "invalid_date"


def test_live_decoding_is_windows_1251():
    async def run():
        http = HttpClient("https://www.cbr.ru")
        try:
            return await http.get_text(DAILY_PATH, {}, encoding=ENCODING)
        finally:
            await http.aclose()

    text = _run(run())
    published, rates = parse_daily(text)
    assert rates
    assert any("\u0400" <= char <= "\u04ff" for rate in rates for char in rate.name_ru)
