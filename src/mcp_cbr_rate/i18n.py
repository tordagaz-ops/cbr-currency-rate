"""Localization: English (default), Spanish, Russian.

The active language is resolved at start-up from, in order:
``MCP_LOCALE``, ``LANGUAGE``, ``LANG``. Anything unsupported falls back to
English, so the server never fails because of a locale.
"""

from __future__ import annotations

import os
import re
from typing import Iterable

__all__ = ["DEFAULT_LOCALE", "SUPPORTED_LOCALES", "Locale", "detect_locale"]

DEFAULT_LOCALE = "en"
SUPPORTED_LOCALES = ("en", "es", "ru")

MESSAGES: dict[str, dict[str, str]] = {
    "en": {
        "server.instructions": (
            "Official Bank of Russia (CBR) exchange rates. get_currency_rate "
            "returns the official rate of one currency against the rouble, "
            "convert_currency converts an amount between any two currencies, "
            "list_currency_rates returns the whole daily table, get_rate_history "
            "returns a series over a date range, and search_currencies finds an "
            "ISO code by name. Rates are the CBR's official numbers, published "
            "once per business day around 11:30 Moscow time; weekends and "
            "holidays reuse the previous business day. No API key."
        ),
        "tool.get_currency_rate.title": "Get official CBR exchange rate",
        "tool.convert_currency.title": "Convert currency at the official rate",
        "tool.list_currency_rates.title": "List daily CBR rates",
        "tool.get_rate_history.title": "Get exchange-rate history",
        "tool.search_currencies.title": "Find a currency code",
        "tool.get_currency_rate.description": (
            "Return the official Bank of Russia rate for one currency: roubles "
            "per unit, the inverse, the quoted nominal and both the English and "
            "Russian names. 'date' is optional and accepts 2026-11-26, "
            "26.11.2026 or 26/11/2026; without it the latest published day is "
            "used. Weekends and holidays fall back to the previous business day "
            "and the response says which day was used. 'RUB' is accepted and "
            "always equals 1. Example: currency='USD'."
        ),
        "tool.convert_currency.description": (
            "Convert an amount from one currency to another using the official "
            "Bank of Russia rates, crossing through the rouble. Both currencies "
            "must be quoted by the CBR (or be 'RUB'). Returns the converted "
            "amount together with the effective rate. Example: amount=1000, "
            "from_currency='USD', to_currency='RUB'."
        ),
        "tool.list_currency_rates.description": (
            "Return the Bank of Russia daily rate table: every quoted currency "
            "with its nominal, value and per-unit rate. Pass currency_codes to "
            "narrow the list, for example ['USD', 'EUR', 'CNY']. Without it the "
            "whole table is returned, sorted by ISO code. Example: "
            "currency_codes=['USD', 'EUR']."
        ),
        "tool.get_rate_history.description": (
            "Return a series of official rates for one currency between "
            "start_date and end_date, both inclusive. Ranges are capped at 366 "
            "days. Only business days are published, so weekends and holidays "
            "are absent rather than repeated. Example: currency='USD', "
            "start_date='2026-11-01', end_date='2026-11-26'."
        ),
        "tool.search_currencies.description": (
            "Search the Bank of Russia currency directory by ISO code, numeric "
            "code, English name or Russian name, and report which of the "
            "matches the daily feed actually quotes. Use this when you are not "
            "sure of a currency code before calling the rate tools. Example: "
            "query='yuan'."
        ),
        "param.currency": (
            "Currency as an ISO 4217 alpha code such as 'USD', 'EUR' or 'CNY'. "
            "'RUB' is accepted as the base currency. A numeric code such as "
            "'840' also works."
        ),
        "param.currency_codes": (
            "Optional list of ISO codes to return, for example ['USD', 'EUR']. "
            "Omit it to get every currency the CBR quotes."
        ),
        "param.from_currency": "Currency to convert from, such as 'USD'.",
        "param.to_currency": "Currency to convert to, such as 'RUB' or 'EUR'.",
        "param.amount": "Amount of money to convert, in units of from_currency.",
        "param.date": (
            "Date of the rate. Accepts 2026-11-26, 26.11.2026 or 26/11/2026. "
            "Omit it for the latest published day; weekends and holidays fall "
            "back to the previous business day."
        ),
        "param.start_date": "First day of the range, inclusive. Accepts 2026-11-01 or 01.11.2026.",
        "param.end_date": "Last day of the range, inclusive.",
        "param.query": (
            "Text to look for in a currency's ISO code, numeric code, English "
            "name or Russian name, for example 'yuan', 'CNY' or '840'."
        ),
        "param.limit": (
            "Maximum number of matches to return, between 1 and 100. Defaults "
            "to 20."
        ),
        "err.empty_currency": (
            "No currency was given. Pass an ISO code such as 'USD'."
        ),
        "err.invalid_currency": (
            "'{currency}' is not a currency code. Use a three-letter ISO code "
            "such as 'USD' or 'EUR'."
        ),
        "err.unknown_currency": (
            "The Bank of Russia does not quote '{currency}' on {date}. Only "
            "currencies it publishes have an official rate; call "
            "search_currencies with the currency's name to find a valid code."
        ),
        "err.base_currency": (
            "'RUB' is the base currency: the CBR quotes everything against the "
            "rouble, so the rouble has no history series of its own. Convert "
            "the other currency to RUB instead."
        ),
        "err.invalid_date": (
            "'{value}' is not a usable date. Pass a real calendar date such as "
            "2026-11-26, 26.11.2026 or 26/11/2026."
        ),
        "err.empty_amount": "No amount was given. Pass a number such as 1000.",
        "err.invalid_amount": (
            "'{value}' is not a number. Pass an amount such as 1000 or 250.75."
        ),
        "err.bad_date_range": (
            "start_date ({start}) is after end_date ({end}). Swap them and try "
            "again."
        ),
        "err.range_too_long": (
            "The range spans {days} days, but the Bank of Russia history "
            "endpoint is limited to {limit} days per request. Narrow the range "
            "or split it into several calls."
        ),
        "err.no_data": (
            "The Bank of Russia has published no rates for {date} or for the "
            "{lookback} days before it. The date may be too far in the future "
            "or the feed may be temporarily unavailable."
        ),
        "err.no_rate": (
            "One of the currencies has no published value for the requested "
            "day, so the conversion cannot be computed."
        ),
        "err.timeout": (
            "The Bank of Russia did not answer in time. Try again in a moment."
        ),
        "err.network_error": (
            "Could not reach the Bank of Russia. Check the connection and try "
            "again."
        ),
        "err.upstream_unavailable": (
            "The Bank of Russia is temporarily unavailable. Try again later."
        ),
        "err.upstream_rejected": (
            "The Bank of Russia rejected the request. Check the argument values."
        ),
        "err.bad_payload": (
            "The Bank of Russia returned a document in an unexpected format."
        ),
        "msg.adjusted_date": (
            "The Bank of Russia published no rates for {requested}, so these "
            "are the rates of {published}, the most recent published day."
        ),
        "msg.history_empty": (
            "No rates were published between {start} and {end}. Weekends and "
            "holidays are not published, so a range of one or two days can be "
            "empty."
        ),
        "msg.no_matches": (
            "No currency in the Bank of Russia directory matched '{query}'. "
            "Try part of the currency's name or its ISO code."
        ),
        "msg.same_currency": (
            "Both sides are {currency}, so the amount is returned unchanged."
        ),
    },
    "es": {
        "server.instructions": (
            "Tipos de cambio oficiales del Banco de Rusia (CBR). "
            "get_currency_rate devuelve el tipo de cambio oficial de una moneda "
            "frente al rublo, convert_currency convierte un importe entre dos "
            "monedas cualesquiera, list_currency_rates devuelve la tabla diaria "
            "completa, get_rate_history devuelve una serie en un intervalo de "
            "fechas y search_currencies busca un código ISO por nombre. Son los "
            "valores oficiales del CBR, publicados una vez por día hábil hacia "
            "las 11:30 de Moscú; los fines de semana y festivos reutilizan el "
            "día hábil anterior. Sin clave de API."
        ),
        "tool.get_currency_rate.title": "Obtener el tipo de cambio oficial del CBR",
        "tool.convert_currency.title": "Convertir moneda al tipo de cambio oficial",
        "tool.list_currency_rates.title": "Listar los tipos de cambio diarios del CBR",
        "tool.get_rate_history.title": "Obtener el historial del tipo de cambio",
        "tool.search_currencies.title": "Buscar un código de moneda",
        "tool.get_currency_rate.description": (
            "Devuelve el tipo de cambio oficial del Banco de Rusia para una "
            "moneda: rublos por unidad, el inverso, el nominal cotizado y los "
            "nombres en inglés y ruso. 'date' es opcional y acepta 2026-11-26, "
            "26.11.2026 o 26/11/2026; sin ella se usa el último día publicado. "
            "Los fines de semana y festivos usan el día hábil anterior y la "
            "respuesta indica qué día se utilizó. 'RUB' se acepta y vale "
            "siempre 1. Ejemplo: currency='USD'."
        ),
        "tool.convert_currency.description": (
            "Convierte un importe de una moneda a otra con los tipos oficiales "
            "del Banco de Rusia, pasando por el rublo. Ambas monedas deben estar "
            "cotizadas por el CBR (o ser 'RUB'). Devuelve el importe convertido "
            "junto con el tipo aplicado. Ejemplo: amount=1000, "
            "from_currency='USD', to_currency='RUB'."
        ),
        "tool.list_currency_rates.description": (
            "Devuelve la tabla diaria del Banco de Rusia: todas las monedas "
            "cotizadas con su nominal, su valor y su tipo por unidad. Usa "
            "currency_codes para acotar la lista, por ejemplo ['USD', 'EUR', "
            "'CNY']. Sin ese filtro se devuelve la tabla completa ordenada por "
            "código ISO. Ejemplo: currency_codes=['USD', 'EUR']."
        ),
        "tool.get_rate_history.description": (
            "Devuelve una serie de tipos oficiales de una moneda entre "
            "start_date y end_date, ambos incluidos. El intervalo máximo es de "
            "366 días. Solo se publican días hábiles, así que los fines de "
            "semana y festivos faltan en lugar de repetirse. Ejemplo: "
            "currency='USD', start_date='2026-11-01', end_date='2026-11-26'."
        ),
        "tool.search_currencies.description": (
            "Busca en el directorio de monedas del Banco de Rusia por código "
            "ISO, código numérico, nombre en inglés o nombre en ruso, e indica "
            "cuáles de las coincidencias cotiza realmente la tabla diaria. "
            "Úsalo si no estás seguro de un código antes de pedir tipos de "
            "cambio. Ejemplo: query='yuan'."
        ),
        "param.currency": (
            "Moneda como código ISO 4217 de tres letras, por ejemplo 'USD', "
            "'EUR' o 'CNY'. Se acepta 'RUB' como moneda base. También funciona "
            "un código numérico como '840'."
        ),
        "param.currency_codes": (
            "Lista opcional de códigos ISO a devolver, por ejemplo ['USD', "
            "'EUR']. Omítela para obtener todas las monedas que cotiza el CBR."
        ),
        "param.from_currency": "Moneda de origen, por ejemplo 'USD'.",
        "param.to_currency": "Moneda de destino, por ejemplo 'RUB' o 'EUR'.",
        "param.amount": "Importe a convertir, en unidades de from_currency.",
        "param.date": (
            "Fecha del tipo de cambio. Acepta 2026-11-26, 26.11.2026 o "
            "26/11/2026. Omítela para el último día publicado; los fines de "
            "semana y festivos usan el día hábil anterior."
        ),
        "param.start_date": (
            "Primer día del intervalo, incluido. Acepta 2026-11-01 o 01.11.2026."
        ),
        "param.end_date": "Último día del intervalo, incluido.",
        "param.query": (
            "Texto a buscar en el código ISO, el código numérico, el nombre en "
            "inglés o el nombre en ruso de una moneda, por ejemplo 'yuan', "
            "'CNY' o '840'."
        ),
        "param.limit": (
            "Número máximo de coincidencias a devolver, entre 1 y 100. Por "
            "defecto 20."
        ),
        "err.empty_currency": (
            "No se indicó ninguna moneda. Pasa un código ISO como 'USD'."
        ),
        "err.invalid_currency": (
            "'{currency}' no es un código de moneda. Usa un código ISO de tres "
            "letras como 'USD' o 'EUR'."
        ),
        "err.unknown_currency": (
            "El Banco de Rusia no cotiza '{currency}' el {date}. Solo tienen "
            "tipo oficial las monedas que publica; llama a search_currencies "
            "con el nombre de la moneda para encontrar un código válido."
        ),
        "err.base_currency": (
            "'RUB' es la moneda base: el CBR cotiza todo frente al rublo, así "
            "que el rublo no tiene serie histórica propia. Convierte la otra "
            "moneda a RUB."
        ),
        "err.invalid_date": (
            "'{value}' no es una fecha utilizable. Pasa una fecha real como "
            "2026-11-26, 26.11.2026 o 26/11/2026."
        ),
        "err.empty_amount": "No se indicó ningún importe. Pasa un número como 1000.",
        "err.invalid_amount": (
            "'{value}' no es un número. Pasa un importe como 1000 o 250.75."
        ),
        "err.bad_date_range": (
            "start_date ({start}) es posterior a end_date ({end}). Intercámbialas "
            "y vuelve a intentarlo."
        ),
        "err.range_too_long": (
            "El intervalo abarca {days} días, pero el endpoint de historial del "
            "Banco de Rusia admite como máximo {limit} días por consulta. "
            "Redúcelo o divídelo en varias llamadas."
        ),
        "err.no_data": (
            "El Banco de Rusia no ha publicado tipos para {date} ni para los "
            "{lookback} días anteriores. Puede que la fecha esté demasiado en el "
            "futuro o que el servicio esté momentáneamente caído."
        ),
        "err.no_rate": (
            "Una de las monedas no tiene valor publicado para el día pedido, "
            "así que no se puede calcular la conversión."
        ),
        "err.timeout": (
            "El Banco de Rusia no respondió a tiempo. Inténtalo de nuevo en un "
            "momento."
        ),
        "err.network_error": (
            "No se pudo contactar con el Banco de Rusia. Comprueba la conexión e "
            "inténtalo de nuevo."
        ),
        "err.upstream_unavailable": (
            "El Banco de Rusia no está disponible temporalmente. Inténtalo más "
            "tarde."
        ),
        "err.upstream_rejected": (
            "El Banco de Rusia rechazó la solicitud. Revisa los argumentos."
        ),
        "err.bad_payload": (
            "El Banco de Rusia devolvió un documento con un formato inesperado."
        ),
        "msg.adjusted_date": (
            "El Banco de Rusia no publicó tipos para {requested}, así que estos "
            "son los de {published}, el último día publicado."
        ),
        "msg.history_empty": (
            "No se publicaron tipos entre {start} y {end}. Los fines de semana y "
            "festivos no se publican, así que un intervalo de uno o dos días "
            "puede quedar vacío."
        ),
        "msg.no_matches": (
            "Ninguna moneda del directorio del Banco de Rusia coincide con "
            "'{query}'. Prueba con parte del nombre o con el código ISO."
        ),
        "msg.same_currency": (
            "Ambos lados son {currency}, así que el importe se devuelve sin "
            "cambios."
        ),
    },
    "ru": {
        "server.instructions": (
            "Официальные курсы Банка России. get_currency_rate возвращает "
            "официальный курс одной валюты к рублю, convert_currency "
            "пересчитывает сумму между двумя валютами, list_currency_rates "
            "возвращает всю таблицу за день, get_rate_history — ряд за период, "
            "а search_currencies находит код по названию. Это официальные "
            "значения ЦБ РФ, которые публикуются раз в рабочий день около "
            "11:30 по Москве; в выходные и праздники действует предыдущий "
            "рабочий день. Ключ API не нужен."
        ),
        "tool.get_currency_rate.title": "Официальный курс ЦБ РФ",
        "tool.convert_currency.title": "Пересчёт по официальному курсу",
        "tool.list_currency_rates.title": "Таблица курсов ЦБ РФ за день",
        "tool.get_rate_history.title": "Динамика курса",
        "tool.search_currencies.title": "Поиск кода валюты",
        "tool.get_currency_rate.description": (
            "Возвращает официальный курс Банка России для одной валюты: рублей "
            "за единицу, обратный курс, номинал котировки и названия на "
            "английском и русском. Параметр 'date' необязателен и принимает "
            "2026-11-26, 26.11.2026 или 26/11/2026; без него берётся последний "
            "опубликованный день. В выходные и праздники используется "
            "предыдущий рабочий день, и ответ указывает, какой день взят. "
            "'RUB' принимается и всегда равен 1. Пример: currency='USD'."
        ),
        "tool.convert_currency.description": (
            "Пересчитывает сумму из одной валюты в другую по официальным курсам "
            "Банка России через рубль. Обе валюты должны котироваться ЦБ (или "
            "быть 'RUB'). Возвращает результат и применённый курс. Пример: "
            "amount=1000, from_currency='USD', to_currency='RUB'."
        ),
        "tool.list_currency_rates.description": (
            "Возвращает таблицу курсов Банка России за день: все котируемые "
            "валюты с номиналом, значением и курсом за единицу. Параметр "
            "currency_codes сужает список, например ['USD', 'EUR', 'CNY']. Без "
            "него возвращается вся таблица, отсортированная по коду ISO. "
            "Пример: currency_codes=['USD', 'EUR']."
        ),
        "tool.get_rate_history.description": (
            "Возвращает ряд официальных курсов одной валюты с start_date по "
            "end_date включительно. Период ограничен 366 днями. Публикуются "
            "только рабочие дни, поэтому выходные и праздники отсутствуют, а не "
            "повторяются. Пример: currency='USD', start_date='2026-11-01', "
            "end_date='2026-11-26'."
        ),
        "tool.search_currencies.description": (
            "Ищет в справочнике валют Банка России по коду ISO, цифровому коду, "
            "английскому или русскому названию и показывает, какие из "
            "найденных валют действительно котируются в ежедневной таблице. "
            "Используйте, если не уверены в коде валюты. Пример: query='юань'."
        ),
        "param.currency": (
            "Валюта в виде трёхбуквенного кода ISO 4217, например 'USD', 'EUR' "
            "или 'CNY'. 'RUB' принимается как базовая валюта. Цифровой код "
            "вроде '840' тоже работает."
        ),
        "param.currency_codes": (
            "Необязательный список кодов ISO для выборки, например ['USD', "
            "'EUR']. Если не указан, возвращаются все валюты, которые котирует "
            "ЦБ."
        ),
        "param.from_currency": "Исходная валюта, например 'USD'.",
        "param.to_currency": "Целевая валюта, например 'RUB' или 'EUR'.",
        "param.amount": "Сумма для пересчёта в единицах from_currency.",
        "param.date": (
            "Дата курса. Принимает 2026-11-26, 26.11.2026 или 26/11/2026. Если "
            "не указана, берётся последний опубликованный день; в выходные и "
            "праздники используется предыдущий рабочий день."
        ),
        "param.start_date": (
            "Первый день периода включительно. Принимает 2026-11-01 или "
            "01.11.2026."
        ),
        "param.end_date": "Последний день периода включительно.",
        "param.query": (
            "Текст для поиска по коду ISO, цифровому коду, английскому или "
            "русскому названию валюты, например 'юань', 'CNY' или '840'."
        ),
        "param.limit": (
            "Сколько совпадений вернуть, от 1 до 100. По умолчанию 20."
        ),
        "err.empty_currency": (
            "Валюта не передана. Укажите код ISO, например 'USD'."
        ),
        "err.invalid_currency": (
            "«{currency}» не является кодом валюты. Используйте трёхбуквенный "
            "код ISO, например 'USD' или 'EUR'."
        ),
        "err.unknown_currency": (
            "Банк России не котирует «{currency}» на {date}. Официальный курс "
            "есть только у публикуемых валют; вызовите search_currencies с "
            "названием валюты, чтобы найти верный код."
        ),
        "err.base_currency": (
            "«RUB» — базовая валюта: ЦБ котирует всё к рублю, поэтому у рубля "
            "нет собственного ряда динамики. Пересчитайте другую валюту в RUB."
        ),
        "err.invalid_date": (
            "«{value}» не является корректной датой. Укажите реальную дату, "
            "например 2026-11-26, 26.11.2026 или 26/11/2026."
        ),
        "err.empty_amount": "Сумма не передана. Укажите число, например 1000.",
        "err.invalid_amount": (
            "«{value}» не является числом. Укажите сумму, например 1000 или "
            "250.75."
        ),
        "err.bad_date_range": (
            "start_date ({start}) позже end_date ({end}). Поменяйте их местами "
            "и повторите."
        ),
        "err.range_too_long": (
            "Период составляет {days} дней, а сервис динамики Банка России "
            "допускает не более {limit} дней за запрос. Сократите период или "
            "разбейте его на несколько вызовов."
        ),
        "err.no_data": (
            "Банк России не публиковал курсы на {date} и на {lookback} дней до "
            "этой даты. Возможно, дата слишком далеко в будущем или сервис "
            "временно недоступен."
        ),
        "err.no_rate": (
            "У одной из валют нет опубликованного значения за запрошенный "
            "день, поэтому пересчёт невозможен."
        ),
        "err.timeout": (
            "Банк России не ответил вовремя. Повторите попытку чуть позже."
        ),
        "err.network_error": (
            "Не удалось связаться с Банком России. Проверьте соединение и "
            "повторите."
        ),
        "err.upstream_unavailable": (
            "Сервис Банка России временно недоступен. Повторите попытку позже."
        ),
        "err.upstream_rejected": (
            "Банк России отклонил запрос. Проверьте значения аргументов."
        ),
        "err.bad_payload": (
            "Банк России вернул документ неожиданного формата."
        ),
        "msg.adjusted_date": (
            "Банк России не публиковал курсы на {requested}, поэтому приведены "
            "курсы на {published} — последний опубликованный день."
        ),
        "msg.history_empty": (
            "С {start} по {end} курсы не публиковались. Выходные и праздники не "
            "публикуются, поэтому период в один-два дня может оказаться пустым."
        ),
        "msg.no_matches": (
            "В справочнике Банка России нет валюты, подходящей под «{query}». "
            "Попробуйте часть названия или код ISO."
        ),
        "msg.same_currency": (
            "Обе валюты — {currency}, поэтому сумма возвращается без изменений."
        ),
    },
}

_LOCALE_RE = re.compile(r"^([a-z]{2,3})")


def detect_locale(candidates: Iterable[str | None] | None = None) -> str:
    """Resolve the requested locale, defaulting to English.

    Accepts values such as ``ru_RU.UTF-8``, ``es-419`` or ``EN`` and reduces
    them to a supported two-letter code.
    """
    if candidates is None:
        candidates = (
            os.getenv("MCP_LOCALE"),
            os.getenv("LANGUAGE"),
            os.getenv("LANG"),
        )
    for raw in candidates:
        if not raw:
            continue
        match = _LOCALE_RE.match(raw.strip().lower())
        if match and match.group(1) in SUPPORTED_LOCALES:
            return match.group(1)
    return DEFAULT_LOCALE


class Locale:
    """Lookup helper that never raises: falls back to English, then to the key."""

    def __init__(self, code: str | None = None) -> None:
        if code in SUPPORTED_LOCALES:
            self.code = code
        elif code:
            # An explicit, unsupported code falls back to detection (then English).
            self.code = detect_locale((code,))
        else:
            # No explicit choice: honour MCP_LOCALE / LANGUAGE / LANG.
            self.code = detect_locale()
        self._table = MESSAGES[self.code]
        self._fallback = MESSAGES[DEFAULT_LOCALE]

    def t(self, key: str, **kwargs: object) -> str:
        template = self._table.get(key) or self._fallback.get(key) or key
        if not kwargs:
            return template
        try:
            return template.format(**kwargs)
        except (KeyError, IndexError):
            return template

    def __repr__(self) -> str:  # pragma: no cover - debugging aid
        return f"Locale({self.code!r})"
