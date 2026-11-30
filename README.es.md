# CBR Currency Rate — servidor MCP

[![MCP](https://img.shields.io/badge/MCP-compatible-1f6feb)](https://modelcontextprotocol.io)
[![Python](https://img.shields.io/badge/python-3.10%2B-3776ab)](https://www.python.org/)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)
[![ci](https://github.com/tordagaz-ops/cbr-currency-rate/actions/workflows/ci.yml/badge.svg)](https://github.com/tordagaz-ops/cbr-currency-rate/actions/workflows/ci.yml)

Pregúntale a tu asistente de IA «¿cuál es el cambio oficial del dólar hoy y cuál
era hace un mes?» y obtén las cifras que publicó realmente el Banco Central, no
un número plausible inventado a partir de datos de entrenamiento.

Este servidor envuelve los *feeds* XML públicos del **Banco de Rusia** (CBR) — sin
clave, sin cuenta y sin registro — y los expone como cinco herramientas MCP de
solo lectura: consultar un cambio, convertir importes, leer la tabla diaria
completa, obtener una serie histórica y buscar en el directorio de monedas.

**Idiomas:** [English](README.md) · Español · [Русский](README.ru.md)

---

## Por qué existe

Los tipos de cambio son justo el tipo de dato que un modelo de lenguaje inventa
con total seguridad. Y lo peor es que las cifras inventadas parecen correctas: un
dólar a 82 rublos resulta creíble de una forma en que 8 200 no lo es.

Este servidor responde desde el *feed* oficial y explicita los casos que se
prestan a error:

- **El rublo es la base, no una fila.** El CBR cotiza todo *contra* el rublo, así
  que `RUB` nunca aparece en el *feed*. Se acepta en todas partes y siempre vale
  `1.0`.
- **Los nominales no siempre son 1.** El yen se cotiza por 100 y el dong por
  10 000. Decir «55,12 rublos» por el yen en lugar de «0,55 rublos por yen» es el
  error clásico; aquí cada fila trae el valor cotizado **y** el cambio por
  unidad.
- **Un fin de semana no es un cero.** El CBR publica solo en días hábiles. Una
  consulta de un día no publicado retrocede al último día publicado, y la
  respuesta lo dice con `date_adjusted` y un `message` en lugar de fingir que ese
  día tuvo cambio.
- **El rublo no tiene serie histórica.** Pedir el histórico de `RUB` devuelve
  `error: "base_currency"` con una explicación, no una lista vacía.

## Herramientas

### `get_currency_rate`

| Argumento | Tipo | Por defecto | Descripción |
| --- | --- | --- | --- |
| `currency` | string | — | Código ISO: `USD`, `EUR`, `CNY`… o numérico como `840` |
| `date` | string | último | `2026-11-26`, `26.11.2026` o `26/11/2026` |

```json
{
  "currency": "USD",
  "name": "US Dollar",
  "name_en": "US Dollar",
  "name_ru": "Доллар США",
  "numeric_code": "840",
  "nominal": 1,
  "quoted_value_rub": 82.313,
  "rub_per_unit": 82.313,
  "units_per_rub": 0.01214875,
  "date": "2026-11-26",
  "requested_date": "2026-11-26",
  "date_adjusted": false,
  "base_currency": "RUB",
  "source": "Bank of Russia",
  "source_url": "https://www.cbr.ru/currency_base/daily/"
}
```

`quoted_value_rub` es lo que imprimió el CBR — rublos por `nominal` unidades.
`rub_per_unit` es ese valor dividido por el nominal, que es el número con el que
se puede operar. Para el yen:

```json
{ "currency": "JPY", "nominal": 100, "quoted_value_rub": 55.1234, "rub_per_unit": 0.551234 }
```

### `convert_currency`

| Argumento | Tipo | Por defecto | Descripción |
| --- | --- | --- | --- |
| `amount` | number | — | Importe a convertir |
| `from_currency` | string | — | Código ISO de origen |
| `to_currency` | string | — | Código ISO de destino |
| `date` | string | último | Fecha de los cambios usados |

```json
{
  "amount": 1000,
  "from_currency": "USD",
  "to_currency": "EUR",
  "result": 865.36,
  "rate": 0.86536,
  "from": { "currency": "USD", "name": "US Dollar", "nominal": 1, "quoted_value_rub": 82.313, "rub_per_unit": 82.313 },
  "to":   { "currency": "EUR", "name": "Euro", "nominal": 1, "quoted_value_rub": 95.1234, "rub_per_unit": 95.1234 },
  "date": "2026-11-26",
  "requested_date": "2026-11-26",
  "date_adjusted": false,
  "base_currency": "RUB",
  "source": "Bank of Russia"
}
```

Ambos lados se cruzan por el rublo, así que se puede convertir entre dos monedas
cualesquiera cotizadas, no solo pares con `RUB`.

### `list_currency_rates`

| Argumento | Tipo | Por defecto | Descripción |
| --- | --- | --- | --- |
| `currency_codes` | array de string | todas | Acota a códigos concretos, p. ej. `["USD", "EUR", "CNY"]` |
| `date` | string | último | Fecha de la tabla |

```json
{
  "count": 2,
  "total": 54,
  "rates": [
    { "currency": "EUR", "name": "Euro", "numeric_code": "978", "nominal": 1, "quoted_value_rub": 95.1234, "rub_per_unit": 95.1234 },
    { "currency": "USD", "name": "US Dollar", "numeric_code": "840", "nominal": 1, "quoted_value_rub": 82.313, "rub_per_unit": 82.313 }
  ],
  "date": "2026-11-26",
  "requested_date": "2026-11-26",
  "date_adjusted": false,
  "base_currency": "RUB",
  "source": "Bank of Russia"
}
```

Los códigos pedidos que no se cotizan vuelven en `missing`, de modo que una errata
en el filtro nunca devuelve en silencio una lista más corta.

### `get_rate_history`

| Argumento | Tipo | Por defecto | Descripción |
| --- | --- | --- | --- |
| `currency` | string | — | Código ISO |
| `start_date` | string | `end_date - 29 días` | Primer día, incluido |
| `end_date` | string | hoy (Moscú) | Último día, incluido |

```json
{
  "currency": "USD",
  "name": "US Dollar",
  "start_date": "2026-11-01",
  "end_date": "2026-11-26",
  "count": 18,
  "points": [
    { "date": "2026-11-03", "nominal": 1, "quoted_value_rub": 82.0, "rub_per_unit": 82.0 },
    { "date": "2026-11-05", "nominal": 1, "quoted_value_rub": 83.0, "rub_per_unit": 83.0 }
  ],
  "first": 82.0,
  "last": 83.0,
  "min_rub_per_unit": 82.0,
  "max_rub_per_unit": 83.0,
  "change": 1.0,
  "change_percent": 1.2195,
  "base_currency": "RUB",
  "source": "Bank of Russia"
}
```

Solo aparecen los días publicados, así que los fines de semana y festivos son
**huecos, no repeticiones** — `count` es el número de días hábiles, no la
longitud del calendario. El intervalo máximo es de 366 días por consulta;
`error: "range_too_long"` indica por cuánto se excede.

### `search_currencies`

| Argumento | Tipo | Por defecto | Descripción |
| --- | --- | --- | --- |
| `query` | string | `""` | Texto que se busca en el código ISO, el código numérico, el nombre inglés y el nombre ruso |
| `limit` | integer | `20` | 1–100 |

```json
{
  "query": "yuan",
  "count": 1,
  "matches": 1,
  "scanned": 79,
  "results": [
    { "currency": "CNY", "name_en": "Chinese yuan", "name_ru": "Китайский юань", "numeric_code": "156", "nominal": 1, "quoted": true }
  ],
  "source": "Bank of Russia"
}
```

`quoted` separa las ~79 monedas del directorio de las ~54 que realmente tienen
cambio diario, así el modelo nunca sugiere un código que las otras herramientas
rechazarían. Un `query` vacío lista el directorio por orden de código.

## Inicio rápido

Prueba estas llamadas en orden — cubren todas las herramientas:

1. `search_currencies` con `query: "yuan"` → descubre que el código es `CNY`.
2. `get_currency_rate` con `currency: "CNY"` → el cambio oficial de hoy.
3. `convert_currency` con `amount: 5000`, `from_currency: "CNY"`,
   `to_currency: "RUB"`.
4. `get_rate_history` con `currency: "USD"` → los últimos 30 días publicados.
5. `list_currency_rates` con `currency_codes: ["USD", "EUR"]` → ambas a la vez.

## Instalación

```bash
pip install git+https://github.com/tordagaz-ops/cbr-currency-rate
```

o desde un clon:

```bash
git clone https://github.com/tordagaz-ops/cbr-currency-rate
cd cbr-currency-rate
pip install .
```

## Conectarlo

### Claude Desktop / Claude Code

```json
{
  "mcpServers": {
    "cbr-currency-rate": {
      "command": "python",
      "args": ["-m", "mcp_cbr_rate"],
      "env": { "MCP_LOCALE": "es" }
    }
  }
}
```

### Dónde está publicado

- [Glama](https://glama.ai/mcp/servers/tordagaz-ops/cbr-currency-rate) — indexado, con su propia página.
- Smithery y MCPize — todavía no está publicado. La línea `npx @smithery/cli` aparecerá aquí
  en cuanto lo esté; mientras tanto use los comandos de abajo.

### Transporte HTTP

```bash
MCP_TRANSPORT=http MCP_HOST=0.0.0.0 MCP_PORT=8000 python -m mcp_cbr_rate
# endpoint: http://localhost:8000/mcp
```

### Docker

```bash
docker build -t cbr-currency-rate .
docker run -i --rm cbr-currency-rate
```

## Conversación de ejemplo

> **Tú:** ¿Cuál es el cambio oficial del dólar hoy?
>
> **Asistente:** *(llama a `get_currency_rate` con `currency: "USD"`)*
> 82,3130 rublos por dólar, según el Banco de Rusia para el 26 de noviembre de 2026.

> **Tú:** ¿Y el yen?
>
> **Asistente:** *(llama a `get_currency_rate` con `currency: "JPY"`)*
> 0,551234 rublos por yen — el CBR lo cotiza por 100 yenes a 55,1234.

> **Tú:** Convierte 5 000 yuanes a rublos.
>
> **Asistente:** *(llama a `convert_currency`)*
> 5 000 CNY son 57 061,50 rublos al cambio oficial de hoy.

> **Tú:** ¿Cómo se ha movido el euro este mes?
>
> **Asistente:** *(llama a `get_rate_history` con `currency: "EUR"`)*
> Dieciocho días publicados, de 95,12 a 96,40 — un 1,34 % más en el periodo.

> **Tú:** ¿Cuál es el cambio del sábado?
>
> **Asistente:** *(llama a `get_currency_rate` con la fecha de un sábado)*
> El CBR no publica ese día; estos son los del último día publicado, y la
> respuesta lo marca con `date_adjusted: true`.

## Errores

Los fallos son datos, nunca excepciones ni trazas:

```json
{ "error": "unknown_currency", "message": "…", "currency": "GBP", "date": "2026-11-26" }
```

| `error` | Significado | Qué hacer |
| --- | --- | --- |
| `empty_currency` | No se indicó moneda | Pasa un código ISO |
| `invalid_currency` | No parece un código | Usa `USD`, `EUR`… |
| `unknown_currency` | El CBR no la cotiza | Llama a `search_currencies` |
| `base_currency` | Se pidió el histórico de `RUB` | Convierte otra moneda a `RUB` |
| `invalid_date` | No es una fecha real | Pasa `2026-11-26` |
| `empty_amount` | No se indicó importe | Pasa un número |
| `invalid_amount` | No es un número | Pasa `1000` o `250.75` |
| `bad_date_range` | `start_date` posterior a `end_date` | Intercámbialas |
| `range_too_long` | Más de 366 días | Acota o divide el intervalo |
| `no_data` | Nada publicado para esa fecha ni la semana anterior | Elige una fecha anterior |
| `no_rate` | Una moneda no tiene valor ese día | Reintenta más tarde |
| `timeout` | El origen tarda demasiado | Reintenta |
| `network_error` | Falló la conexión | Reintenta |
| `upstream_unavailable` | El CBR devolvió 5xx tras los reintentos | Reintenta más tarde |
| `upstream_rejected` | El CBR rechazó la solicitud | Revisa los argumentos |
| `bad_payload` | Documento con formato inesperado | Repórtalo como error |

Toda respuesta correcta con fecha incluye además `date` (lo que se publicó de
verdad), `requested_date` (lo que se pidió) y `date_adjusted` (si difieren), más
un `message` que explica el desplazamiento cuando ocurre.

## Comportamiento y límites

- **Caché.** La tabla de un día se cachea 10 minutos, el directorio de monedas 24
  horas y los intervalos de histórico 30 minutos. Las peticiones idénticas
  simultáneas comparten una sola llamada al origen.
- **Reintentos.** 408/425/429/5xx se reintentan con espera aleatoria y
  `Retry-After`; el resto de 4xx no.
- **Solo días hábiles.** El CBR publica una vez por día hábil, hacia las 11:30 de
  Moscú, y sus *feeds* solo contienen el cambio de ese día. Antes de la
  publicación, el servidor retrocede hasta siete días e indica qué día usó.
- **Zonas horarias.** «Hoy» significa hoy en Moscú, porque ese es el calendario en
  el que publica el CBR.
- **Codificación.** Los *feeds* están en `windows-1251`, no en UTF-8; la
  descodificación es explícita y no adivinada, así que los nombres rusos nunca
  llegan con caracteres corruptos.
- **Cobertura.** Los metales preciosos y el propio rublo no están en la tabla
  diaria, ni las monedas que el CBR ha dejado de cotizar.
- **Solo lectura.** Sin cuenta, sin pagos y sin clave.

## Idiomas

Ajusta `MCP_LOCALE` a `en`, `es` o `ru`. Controla títulos de herramientas,
descripciones, textos de parámetros y todos los mensajes de error. Por defecto
inglés; si `MCP_LOCALE` no está definido, el servidor usa `LANGUAGE` / `LANG` y
luego inglés.

Los nombres de las monedas siguen el idioma: nombres rusos en ruso y los nombres
ingleses del CBR en el resto (el CBR no publica una lista de nombres en español, e
inventarla sería peor que usar el inglés).

## Desarrollo

```bash
python -m venv .venv
.venv/Scripts/activate        # Windows; source .venv/bin/activate en otros sistemas
pip install -e ".[dev]"

pytest -m "not live and not e2e"   # unitarios: parseo, fechas, feeds simulados
pytest -m e2e                      # extremo a extremo: proceso stdio real
pytest -m live                     # en vivo: contra los feeds reales del CBR
pytest                             # todo
```

Estructura:

```
src/mcp_cbr_rate/
  server.py   conexión FastMCP, firmas de las herramientas, mapeo de errores
  cbr.py      parseo XML, normalización de nominales, cliente con caché
  i18n.py     cadenas en / es / ru
  core.py     cliente HTTP con reintentos, caché TTL, gestión de idioma
```

## Atribución

Los tipos de cambio provienen de los *feeds* XML públicos del Banco Central de la
Federación de Rusia (Банк России) y siguen siendo datos suyos. Este proyecto es un
envoltorio independiente, sin afiliación ni respaldo del Banco de Rusia.

Los cambios son las cifras oficiales contables del CBR, no cotizaciones de
mercado. Esto no es asesoramiento financiero.

## Gratis, y se agradecen las donaciones

Este servidor es gratuito: todas las herramientas se pueden llamar sin pago, sin
registro y sin clave de API. Si te ahorra tiempo o dinero, puedes enviar una
donación -- llega directamente al desarrollador, sin plataforma de por medio.

| Red | Activo | Dirección |
| --- | --- | --- |
| Base | USDC / ETH | `0x832e9e0FC60c35A07cf80846A9eD27aa7cb4F637` |
| Ethereum | ETH | `0x832e9e0FC60c35A07cf80846A9eD27aa7cb4F637` |

Nada en el código depende de las donaciones: sin telemetría, sin comprobación de
licencia, sin demo que caduque. Todo el código está bajo licencia MIT.

## Relacionado

El mismo mercado, con más alcance: **[FundingScope](https://fundingscope.45.15.176.8.nip.io/tools)** es un servidor MCP alojado para
la otra mitad de la imagen — diferenciales de financiación entre exchanges ordenados por
rentabilidad anualizada, base del perpetuo frente al spot, interés abierto, deslizamiento VWAP
sobre el libro real para un nocional dado, seguridad de tokens y tasas del Banco de Rusia, todo
en un solo endpoint con clave de prueba gratuita. Este servidor sigue siendo gratuito,
autónomo y sin clave; aquel es para cuando una sola llamada debe responder la pregunta completa.

## Licencia

MIT — consulta [LICENSE](LICENSE).
