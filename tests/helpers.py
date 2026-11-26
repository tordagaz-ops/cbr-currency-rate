"""Shared test helpers: canned CBR documents, a mocked transport, MCP sessions.

The fixtures reproduce the real wire format closely enough to be meaningful:
the XML declaration, ``windows-1251`` bytes, comma decimals, non-unit
nominals, and the bare ``<ValCurs>Error in parameters</ValCurs>`` body the CBR
returns for an unusable date.
"""

from __future__ import annotations

import json
from contextlib import asynccontextmanager
from typing import Any, Callable, Iterable

import httpx
from mcp.shared.memory import create_connected_server_and_client_session

from mcp_cbr_rate.cbr import BASE_URL, CbrClient
from mcp_cbr_rate.core import HttpClient
from mcp_cbr_rate.i18n import Locale
from mcp_cbr_rate.server import build_server

DAILY_PATH = "/scripts/XML_daily.asp"
DIRECTORY_PATH = "/scripts/XML_valFull.asp"
DYNAMIC_PATH = "/scripts/XML_dynamic.asp"

#: What the CBR answers (still HTTP 200) when ``date_req`` is unusable: a
#: ``<ValCurs>`` with no date attribute and no rows, only that sentence.
ERROR_DOCUMENT = "<ValCurs>\r\nError in parameters\r\n</ValCurs>"


# ------------------------------------------------------------------ fixtures


def _number_text(value: float) -> str:
    """Render a number the way the CBR does: comma decimals, no padding zeros."""
    text = f"{value:.8f}".rstrip("0").rstrip(".")
    return (text or "0").replace(".", ",")


def valute(
    unit_id: str = "R01235",
    num_code: str = "840",
    char_code: str = "USD",
    nominal: int | float = 1,
    name: str = "Доллар США",
    value: str | float = 82.313,
    unit_rate: str | float | None = None,
) -> str:
    """One ``<Valute>`` row. ``VunitRate`` defaults to ``value / nominal``."""
    quoted = float(str(value).replace(",", "."))
    per_unit = unit_rate
    if per_unit is None:
        per_unit = quoted / float(nominal)
    return (
        f'<Valute ID="{unit_id}">'
        f"<NumCode>{num_code}</NumCode>"
        f"<CharCode>{char_code}</CharCode>"
        f"<Nominal>{nominal}</Nominal>"
        f"<Name>{name}</Name>"
        f"<Value>{value if isinstance(value, str) else _number_text(quoted)}</Value>"
        "<VunitRate>"
        f"{per_unit if isinstance(per_unit, str) else _number_text(float(per_unit))}"
        "</VunitRate>"
        "</Valute>"
    )


def daily_xml(
    published: str = "26.11.2026",
    rows: Iterable[str] = (),
    name: str = "Foreign Currency Market",
) -> str:
    body = "".join(rows)
    return (
        '<?xml version="1.0" encoding="windows-1251"?>\r\n'
        f'<ValCurs Date="{published}" name="{name}">\r\n'
        f"{body}"
        "\r\n</ValCurs>"
    )


def directory_xml(rows: Iterable[str] = (), root: str = "Valuta") -> str:
    """The directory document, shaped like the real ``<Valuta><Item>`` one."""
    return (
        '<?xml version="1.0" encoding="windows-1251"?>\r\n'
        f'<{root} name="Foreign Currency Market Lib">\r\n'
        + "".join(rows)
        + f"\r\n</{root}>"
    )


def directory_entry(
    unit_id: str = "R01235",
    char_code: str = "USD",
    num_code: str = "840",
    name_ru: str = "Доллар США",
    name_en: str = "US Dollar",
    nominal: int | float = 1,
    tag: str = "Item",
) -> str:
    return (
        f'<{tag} ID="{unit_id}">'
        f"<Name>{name_ru}</Name>"
        f"<EngName>{name_en}</EngName>"
        f"<Nominal>{nominal}</Nominal>"
        f'<ParentCode>{unit_id}    </ParentCode>'
        f"<ISO_Num_Code>{num_code}</ISO_Num_Code>"
        f"<ISO_Char_Code>{char_code}</ISO_Char_Code>"
        f"</{tag}>"
    )


def dynamic_xml(rows: Iterable[str] = (), unit_id: str | None = "R01235") -> str:
    identifier = f' ID="{unit_id}"' if unit_id else ""
    body = "".join(rows)
    return (
        '<?xml version="1.0" encoding="windows-1251"?>\r\n'
        f'<ValCurs{identifier} DateRange1="01.11.2026" DateRange2="26.11.2026" '
        'name="Foreign Currency Market Dynamic">\r\n'
        f"{body}"
        "\r\n</ValCurs>"
    )


def record(
    day: str = "03.11.2026",
    nominal: int | float = 1,
    value: str | float = 82.0,
    unit_id: str = "R01235",
) -> str:
    quoted = float(str(value).replace(",", "."))
    return (
        f'<Record Date="{day}" Id="{unit_id}">'
        f"<Nominal>{nominal}</Nominal>"
        f"<Value>{value if isinstance(value, str) else _number_text(quoted)}</Value>"
        f"<VunitRate>{_number_text(quoted / float(nominal))}</VunitRate>"
        "</Record>"
    )


# Standard rows used across tests: a unit nominal, a per-100 nominal, and a
# per-10 000 nominal, which is where naive parsing goes wrong.
USD = valute("R01235", "840", "USD", 1, "Доллар США", 82.313)
EUR = valute("R01239", "978", "EUR", 1, "Евро", 95.1234)
CNY = valute("R01375", "156", "CNY", 1, "Китайский юань", 11.4123)
JPY = valute("R01820", "392", "JPY", 100, "Японских иен", 55.1234)
VND = valute("R01150", "704", "VND", 10000, "Вьетнамских донгов", 3.1212)

STANDARD_ROWS = (USD, EUR, CNY, JPY, VND)


# ------------------------------------------------------------------ transport


def xml_response(
    document: str, *, status: int = 200, encoding: str = "windows-1251"
) -> httpx.Response:
    return httpx.Response(
        status,
        content=document.encode(encoding),
        headers={"Content-Type": f"application/xml; charset={encoding}"},
    )


def _empty_document(path: str, key: Any) -> str:
    if path.endswith("XML_daily.asp"):
        dotted = str(key or "").replace("/", ".")
        return daily_xml(published=dotted, rows=())
    if path.endswith("XML_dynamic.asp"):
        return dynamic_xml(rows=())
    return directory_xml(rows=())


def _resolve(source: Any, key: Any) -> Any:
    if source is None:
        return None
    if callable(source):
        return source(key)
    if isinstance(source, dict):
        return source.get(key)
    return source


def cbr_handler(
    *,
    daily: Any = None,
    directory: Any = None,
    dynamic: Any = None,
    calls: list[tuple[str, dict[str, Any]]] | None = None,
) -> Callable[[httpx.Request], httpx.Response]:
    """A ``MockTransport`` handler answering the three CBR paths.

    Each source may be a plain document, a ``{key: document}`` mapping, or a
    callable taking the request key. A mapping that does not cover the requested
    key answers with an empty document, which is what the CBR itself does for a
    date it has nothing for.
    """

    def handler(request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        path = request.url.path
        if calls is not None:
            calls.append((path, params))

        if path.endswith("XML_daily.asp"):
            source, key = daily, params.get("date_req")
        elif path.endswith("XML_dynamic.asp"):
            source, key = dynamic, (
                params.get("date_req1"),
                params.get("date_req2"),
                params.get("VAL_NM_RQ"),
            )
        elif path.endswith("XML_valFull.asp"):
            source, key = directory, params.get("d")
        else:  # pragma: no cover - guards against a typo in the URL
            return httpx.Response(404)

        document = _resolve(source, key)
        if document is None:
            return xml_response(_empty_document(path, key))
        if isinstance(document, httpx.Response):
            return document
        return xml_response(document)

    return handler


def make_client(handler: Callable[[httpx.Request], httpx.Response], *, attempts: int = 2) -> CbrClient:
    """A :class:`CbrClient` wired to a mock transport, with retries kept short."""
    http = HttpClient(
        BASE_URL,
        transport=httpx.MockTransport(handler),
        attempts=attempts,
        base_delay=0.01,
        max_delay=0.02,
    )
    return CbrClient(http)


def standard_client(**kwargs: Any) -> CbrClient:
    """The everyday fixture: five currencies, matching directory, no history."""
    defaults: dict[str, Any] = {
        "daily": daily_xml(rows=STANDARD_ROWS),
        "directory": directory_xml(
            rows=[
                directory_entry("R01235", "USD", "840", "Доллар США", "US Dollar"),
                directory_entry("R01239", "EUR", "978", "Евро", "Euro"),
                directory_entry("R01375", "CNY", "156", "Китайский юань", "Chinese yuan"),
                directory_entry("R01820", "JPY", "392", "Японских иен", "Japanese yen", 100),
                directory_entry(
                    "R01150", "VND", "704", "Вьетнамских донгов", "Vietnamese dong", 10000
                ),
            ]
        ),
    }
    defaults.update(kwargs)
    return make_client(cbr_handler(**defaults))


# ------------------------------------------------------------------ MCP glue


def result_data(result: Any) -> dict[str, Any]:
    """Decode a CallToolResult into the plain dict the model receives."""
    structured = getattr(result, "structuredContent", None)
    if isinstance(structured, dict) and structured:
        if set(structured) == {"result"} and isinstance(structured["result"], dict):
            return structured["result"]
        return structured
    text = "".join(
        getattr(block, "text", "")
        for block in getattr(result, "content", [])
        if getattr(block, "type", "") == "text"
    )
    return json.loads(text)


@asynccontextmanager
async def session(locale: str = "en", client: CbrClient | None = None):
    """An in-memory MCP session against a freshly built server."""
    server = build_server(Locale(locale), client if client is not None else standard_client())
    async with create_connected_server_and_client_session(server) as connected:
        yield connected
