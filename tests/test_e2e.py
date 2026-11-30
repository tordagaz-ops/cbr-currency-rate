"""End-to-end tests: a real ``python -m mcp_cbr_rate`` process over stdio.

These prove the published entry point works as an MCP server. Tests that would
need the live feed are marked ``live`` so the default run stays offline; the
rest exercise argument handling, which is answered before any request is made.
"""

from __future__ import annotations

import json

import pytest

from .mcp_stdio import StdioServer

pytestmark = [pytest.mark.e2e, pytest.mark.live]

TOOL_NAMES = {
    "get_currency_rate",
    "convert_currency",
    "list_currency_rates",
    "get_rate_history",
    "search_currencies",
}


def body(raw: dict) -> dict:
    """Unwrap a structured result, tolerating FastMCP's ``{"result": ...}`` form."""
    if isinstance(raw, dict) and set(raw) == {"result"} and isinstance(raw["result"], dict):
        return raw["result"]
    return raw


@pytest.fixture()
def server():
    with StdioServer() as running:
        running.initialize()
        yield running


def test_handshake_returns_protocol_and_server_info(server):
    result = server.initialize()
    assert "protocolVersion" in result["result"]
    assert result["result"]["serverInfo"]["name"] == "cbr-currency-rate"


def test_server_advertises_five_read_only_tools(server):
    tools = {tool["name"]: tool for tool in server.list_tools()}
    assert set(tools) == TOOL_NAMES

    for tool in tools.values():
        assert tool["annotations"]["readOnlyHint"] is True
        assert tool["description"]
        assert tool["inputSchema"]["type"] == "object"

    rate = tools["get_currency_rate"]["inputSchema"]
    assert rate["required"] == ["currency"]
    assert "date" in rate["properties"]

    convert = tools["convert_currency"]["inputSchema"]
    assert set(convert["required"]) == {"amount", "from_currency", "to_currency"}

    history = tools["get_rate_history"]["inputSchema"]
    assert history["required"] == ["currency"]

    search = tools["search_currencies"]["inputSchema"]
    assert search["properties"]["limit"]["minimum"] == 1
    assert search["properties"]["limit"]["maximum"] == 100


def test_instructions_are_exposed_during_handshake(server):
    assert server.initialize()["result"].get("instructions")


def test_empty_currency_is_rejected_without_a_network_call(server):
    data = body(server.payload("get_currency_rate", {"currency": "   "}))
    assert data["error"] == "empty_currency"
    assert data["message"]


def test_oversized_currency_is_rejected_without_a_network_call(server):
    data = body(server.payload("get_currency_rate", {"currency": "x" * 40}))
    assert data["error"] == "invalid_currency"


def test_impossible_date_is_rejected_without_a_network_call(server):
    data = body(server.payload("get_currency_rate", {"currency": "USD", "date": "32/13/2026"}))
    assert data["error"] == "invalid_date"
    assert "32/13/2026" in data["message"]


def test_history_rejects_an_inverted_range_without_a_network_call(server):
    data = body(
        server.payload(
            "get_rate_history",
            {"currency": "USD", "start_date": "2026-11-26", "end_date": "2026-11-01"},
        )
    )
    assert data["error"] == "bad_date_range"


def test_history_rejects_a_range_over_the_limit(server):
    data = body(
        server.payload(
            "get_rate_history",
            {"currency": "USD", "start_date": "2015-01-01", "end_date": "2026-11-26"},
        )
    )
    assert data["error"] == "range_too_long"
    assert data["limit"] == 366


def test_history_rejects_the_base_currency_without_a_network_call(server):
    data = body(server.payload("get_rate_history", {"currency": "RUB"}))
    assert data["error"] == "base_currency"


def test_limit_above_the_maximum_is_rejected_by_the_schema(server):
    result = server.call_tool("search_currencies", {"query": "usd", "limit": 500})
    assert result.get("isError") is True


def test_missing_required_argument_is_rejected_by_the_schema(server):
    result = server.call_tool("get_currency_rate", {})
    assert result.get("isError") is True


def test_locale_switches_through_the_environment():
    with StdioServer(env={"MCP_LOCALE": "ru"}) as server:
        server.initialize()
        tools = {tool["name"]: tool for tool in server.list_tools()}
        description = tools["get_currency_rate"]["description"]
        assert any("\u0400" <= char <= "\u04ff" for char in description)

        data = body(server.payload("get_currency_rate", {"currency": "   "}))
        assert data["error"] == "empty_currency"
        assert any("\u0400" <= char <= "\u04ff" for char in data["message"])


def test_english_is_the_default_locale():
    with StdioServer() as server:
        server.initialize()
        tools = {tool["name"]: tool for tool in server.list_tools()}
        description = tools["get_currency_rate"]["description"].lower()
        assert "bank of russia" in description
        assert not any("\u0400" <= char <= "\u04ff" for char in description)


@pytest.mark.live
def test_live_rate_for_the_dollar(server):
    data = body(server.payload("get_currency_rate", {"currency": "USD"}))
    assert "error" not in data, data
    assert data["currency"] == "USD"
    assert 10 < data["rub_per_unit"] < 400
    assert data["date"] == data["requested_date"] or data["date_adjusted"] is True


@pytest.mark.live
def test_live_daily_table_is_complete(server):
    data = body(server.payload("list_currency_rates", {}))
    assert "error" not in data, data
    assert data["count"] >= 30
    assert data["count"] == data["total"]
    assert "USD" in {row["currency"] for row in data["rates"]}
    json.dumps(data, allow_nan=False)


@pytest.mark.live
def test_live_conversion_matches_the_rate(server):
    rate = body(server.payload("get_currency_rate", {"currency": "USD"}))
    converted = body(
        server.payload(
            "convert_currency",
            {"amount": 100, "from_currency": "USD", "to_currency": "RUB"},
        )
    )
    assert "error" not in converted, converted
    assert converted["result"] == pytest.approx(100 * rate["rub_per_unit"], rel=1e-4)


@pytest.mark.live
def test_live_history_returns_ordered_points(server):
    data = body(server.payload("get_rate_history", {"currency": "USD"}))
    assert "error" not in data, data
    assert data["count"] >= 1
    days = [point["date"] for point in data["points"]]
    assert days == sorted(days)
    assert all(data["start_date"] <= day <= data["end_date"] for day in days)


@pytest.mark.live
def test_live_search_finds_the_yuan(server):
    data = body(server.payload("search_currencies", {"query": "yuan", "limit": 5}))
    assert "error" not in data, data
    assert data["count"] >= 1
    assert "CNY" in {row["currency"] for row in data["results"]}
