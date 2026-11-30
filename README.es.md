# cfdi-kit

Convierte una carpeta de facturas CFDI del SAT (XML) en Excel, DataFrames de pandas, un resumen mensual de ingresos, gastos e IVA y un reporte HTML de un solo archivo. Todo corre en tu computadora; ningún dato de tus facturas sale de ella.

[![CI](https://github.com/DiegoTepichin/cfdi-kit/actions/workflows/ci.yml/badge.svg)](https://github.com/DiegoTepichin/cfdi-kit/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)

[Read in English](README.md)

![Reporte HTML generado por cfdi-kit a partir de las facturas sintéticas de ejemplo](https://raw.githubusercontent.com/DiegoTepichin/cfdi-kit/main/docs/report.png)

*`cfdi-kit report` sobre las facturas sintéticas de [`examples/demo`](examples/demo).*

## Por qué

Cada factura en México es un XML. Revisar un mes implica abrir archivos uno por uno, capturar montos a mano en Excel o subir tu información fiscal a un servicio en la nube. `cfdi-kit` lee cientos de CFDIs en un segundo, directo de la carpeta o del ZIP que descargas del portal del SAT, sin que salgan de tu equipo.

## Instalación

```bash
pip install cfdi-kit
```

o sin instalar, con [uv](https://docs.astral.sh/uv/):

```bash
uvx cfdi-kit --help
```

Requiere Python 3.11 o superior.

## Inicio rápido

Pruébalo con las facturas de ejemplo (una persona freelance ficticia, RFC `CACX7605101P8`, un año de facturas):

```bash
git clone https://github.com/DiegoTepichin/cfdi-kit && cd cfdi-kit
uv run cfdi-kit summary examples/demo --rfc CACX7605101P8 --basis cash
```

```text
CACX7605101P8 · cash basis · MXN

  Month     Income  VAT charged  VAT withheld   Expenses  VAT creditable   Net VAT
-------  ---------  -----------  ------------  ---------  --------------  --------
2026-01  61,000.00     9,760.00      4,160.01   2,500.00          400.00  5,199.99
2026-02  26,500.00     4,240.00          0.00   2,400.00          384.00  3,856.00
2026-03  74,000.00    11,840.00      7,893.36  28,700.00        4,592.00   -645.36
...
```

Con tus propias facturas:

```bash
cfdi-kit parse ~/Downloads/facturas -o facturas.xlsx --rfc TU_RFC    # Excel con 3 hojas
cfdi-kit summary ~/Downloads/facturas --rfc TU_RFC                   # tabla mensual
cfdi-kit report ~/Downloads/facturas --rfc TU_RFC -o reporte.html    # reporte HTML
cfdi-kit validate ~/Downloads/facturas                               # validaciones
```

Todos los comandos aceptan cualquier combinación de archivos `.xml`, carpetas (se buscan de forma recursiva) y archivos `.zip`. Los archivos ilegibles se listan y se omiten; los UUID repetidos se cuentan una sola vez.

## Qué lee

| | Soportado |
|---|---|
| CFDI | 4.0 y 3.3 (tipos I, E, T, N y P) |
| Complementos | Timbre Fiscal Digital 1.1, Pagos 2.0 y 1.0, Nómina 1.2 |
| Dinero | `Decimal` de principio a fin; moneda extranjera convertida con el tipo de cambio de la factura o del pago |

CFDI 3.2 y anteriores se reportan como no soportados.

## Comandos

### `parse`: Excel o CSV

`cfdi-kit parse RUTAS -o salida.xlsx [--rfc RFC]` escribe tres hojas: `invoices` (una fila por CFDI, con impuestos, totales en MXN y descripciones de los catálogos del SAT), `line_items` (conceptos) y `payments` (cada factura liquidada en un complemento de pago). Con `-o salida.csv` escribe solo la tabla de facturas. `--rfc` agrega la columna `direction` (`issued` emitida / `received` recibida). El texto de las facturas viene de terceros: en Excel se guarda como texto, nunca como fórmula; en CSV, el texto que empieza con `=`, `+`, `-`, `@`, tabulador o salto de línea lleva un apóstrofo al inicio.

### `summary`: ingresos, gastos e IVA por mes

`cfdi-kit summary RUTAS --rfc RFC [--basis accrual|cash] [-o archivo]`

- **accrual** (por defecto): cada factura cuenta en su fecha de emisión.
- **cash** (flujo de efectivo): las facturas `PUE` cuentan en su fecha de emisión; las `PPD`, cuando un complemento de pago las liquida, en la fecha del pago. El desglose de impuestos de Pagos 2.0 se usa tal cual; los pagos de Pagos 1.0 se prorratean contra la factura original si está en la carpeta.

Las notas de crédito (`E`) restan. La nómina (`N`) se reporta en columnas aparte. *Net VAT* es el IVA trasladado, menos el IVA que te retuvieron tus clientes, menos el IVA acreditable.

### `report`: un archivo HTML

`cfdi-kit report RUTAS --rfc RFC [--basis] [-o reporte.html]` escribe un solo archivo sin scripts ni recursos externos: totales, gráfica de ingresos contra gastos, tabla mensual, principales clientes y proveedores, facturas PPD con saldo pendiente y todas las observaciones de la validación. Respeta el tema claro u oscuro del sistema.

### `validate`: encuentra errores antes de que lleguen a tu contabilidad

```text
$ cfdi-kit validate broken.xml
error    total-mismatch                broken.xml  Total is 99999.99 but SubTotal - Descuento + taxes is 34796.65
1 error(s), 0 warning(s)
```

Revisa: timbre faltante; total, subtotal o descuento que no cuadran (se permite un centavo de redondeo por concepto); impuestos de la factura contra los de los conceptos; RFC mal formados; facturas PPD con forma de pago distinta de 99; moneda extranjera sin tipo de cambio y UUID duplicados. Termina con código 1 si encuentra errores, para usarlo en scripts.

### `risk`: revisa a tus proveedores contra la lista 69-B del SAT

El SAT publica a los contribuyentes que presume emiten facturas por operaciones inexistentes (artículo 69-B del Código Fiscal de la Federación). Descarga el archivo una vez y revisa a tus proveedores sin conexión:

```bash
curl -o Listado_completo_69-B.csv http://omawww.sat.gob.mx/cifras_sat/Documents/Listado_completo_69-B.csv
cfdi-kit risk RUTAS --list Listado_completo_69-B.csv [--rfc RFC]
```

```text
$ cfdi-kit risk examples/demo --list examples/demo-69b.csv --rfc CACX7605101P8
Definitivo           KIJ0906199R1   2026-01-04  AF67D461-E416-3207-D094-499602F0EE99      1,044.00 MXN  KERNEL INDUSTIA JUGUETERA
Presunto             MAG041126GT8   2026-02-17  D1711CBD-2106-119E-C40D-31B5397A7623        522.00 MXN  MINERA AGUILAR
...
29 match(es) against the 69-B list dated 2025-12-31, 18 presumed or definitive
```

`examples/demo-69b.csv` es una lista sintética para las facturas de demostración, no la del SAT. Con el archivo real (14,234 filas, con fecha del 31 de diciembre de 2025), las mismas 63 facturas de la demo se revisan en unos 0.3 segundos.

- El comando lee un archivo local y tus facturas; nunca se conecta a internet. Descarga tú la lista y anota su fecha: se imprime con cada resultado.
- Cada factura cuyo **emisor** está en la lista se muestra con el estatus del SAT: `Definitivo`, `Presunto`, `Desvirtuado` o `Sentencia Favorable`. Con `--rfc`, solo se revisan las facturas que recibiste.
- El archivo del SAT puede listar un RFC en varias filas (trámites distintos, por ejemplo `Definitivo` y `Sentencia Favorable`). Las filas no están en orden cronológico, así que el resultado muestra la más grave y una fila posterior nunca absuelve a una anterior.
- El comando termina con estado 1 si alguna coincidencia es `Presunto` o `Definitivo`.
- `report --risk-list ARCHIVO` agrega la misma tabla al reporte HTML.

Una coincidencia es una coincidencia con una lista pública, no una acusación. La lista cambia, los contribuyentes pueden desvirtuar y la herramienta no sustituye a un contador.

### `anonymize`: comparte facturas que fallan sin revelar quién eres

Cuando una factura rompe `cfdi-kit`, el reporte de bug más útil incluye el XML, pero el XML te identifica a ti, a tus clientes y a tus proveedores. `anonymize` escribe una copia del conjunto que sigue fallando (o funcionando) igual:

```bash
cfdi-kit anonymize RUTAS -o CARPETA
```

```text
$ cfdi-kit anonymize examples/demo tests/fixtures/invalid -o shared
anonymized 64 CFDI(s) with a random key that was not saved: the next run gives different pseudonyms
1 of them fail to parse; rejected values became ANONYMIZED-INVALID so the failure still reproduces
skipped 2 input(s) that are not CFDI XML or cannot be read
seals and certificates were replaced: no copy has a valid digital seal
amounts, dates and catalog codes are kept and can still identify a business: this is pseudonymization, not anonymity; review the copies before sharing them
```

- **Lista de permitidos, no de prohibidos.** Cada copia se reconstruye a partir de una lista fija de elementos y atributos de CFDI 3.3 / 4.0, Timbre Fiscal Digital, Pagos 1.0 / 2.0 y Nómina 1.2. Todo lo demás se elimina: Addenda, otros complementos, comentarios, texto, namespaces y atributos desconocidos, el certificado y los nodos de emisor y receptor de la nómina.
- **Se conservan tras revisar su formato:** montos, fechas y códigos de catálogo (`FormaPago`, `UsoCFDI`, `ClaveProdServ`, ...). Un valor con formato incorrecto, como texto libre en un campo de catálogo, se vuelve `ANONYMIZED-INVALID`. Una factura que el parser rechaza también se reescribe, así que la copia falla con el mismo error sin llevar el valor original. Lo que no es XML o no es un CFDI se omite.
- **Se seudonimizan:** RFC (misma longitud y formato válido; `XAXX010101000` y `XEXX010101000` se conservan), nombres, UUID, series, folios, descripciones, unidades, números de identificación, códigos postales, cuentas bancarias y números de operación. El mismo valor recibe el mismo seudónimo en todo el conjunto, así que los complementos de pago y los CFDI relacionados siguen apuntando a sus facturas, y `summary` y `validate` dan los mismos resultados sobre las copias.
- **Sellos:** `Sello`, `SelloCFD` y `SelloSAT` se vuelven `ANONYMIZED-SEAL-NOT-VALID` y los números de certificado se vuelven ceros. Ninguna copia tiene un sello digital válido, y cada archivo lo dice en un comentario al inicio.
- **Clave:** los seudónimos son HMAC-SHA256 con una clave secreta. Define `CFDI_KIT_ANONYMIZE_KEY` (32 bytes o más, ver `.env.example`) para obtener los mismos seudónimos en cada corrida; sin ella, cada corrida usa una clave aleatoria que nunca se guarda, así que dos corridas no se pueden enlazar. La clave nunca se acepta como argumento ni se imprime. Guárdala en privado: quien la tenga puede comprobar una suposición, como un RFC conocido, contra las copias.
- **Nada más de los originales:** las copias se llaman `cfdi-00001.xml`, `cfdi-00002.xml`, ...; los mensajes solo dan conteos. La carpeta de salida debe ser nueva o estar vacía y fuera de toda carpeta de entrada, y las entradas nunca se modifican.

Esto es seudonimización, no anonimato garantizado. Los montos, fechas y códigos de catálogo se conservan, y un total o una fecha pueden bastar para reconocer a un negocio. Abre las copias y revísalas antes de compartirlas.

## API de Python

```python
import os
from pathlib import Path

import cfdi_kit

result = cfdi_kit.load(["examples/demo"])  # archivos, carpetas o ZIPs
print(len(result.cfdis), "invoices,", len(result.errors), "errors")

cfdi = result.cfdis[0]
cfdi.uuid, cfdi.issuer.rfc, cfdi.total, cfdi.iva_transferred  # tipado, Decimal

invoices = cfdi_kit.invoices_frame(result.cfdis, rfc="CACX7605101P8")  # pandas
invoices.groupby("direction")["total_mxn"].sum()

summary = cfdi_kit.summarize(result.cfdis, "CACX7605101P8", cfdi_kit.Basis.CASH)
cfdi_kit.summary_frame(summary)

issues = cfdi_kit.validate(result.cfdis)

snapshot = cfdi_kit.load_snapshot(Path("Listado_completo_69-B.csv"))  # tu propia descarga
matches = cfdi_kit.find_matches(result.cfdis, snapshot, rfc="CACX7605101P8")

key = os.environ["CFDI_KIT_ANONYMIZE_KEY"].encode()  # 32 bytes o más
anonymizer = cfdi_kit.Anonymizer(key)
cfdi_kit.anonymize_paths(["examples/demo"], Path("shared"), anonymizer)
```

También: `parse_file`, `parse_bytes`, `concepts_frame`, `payments_frame`, `to_csv` y `to_excel`. El paquete incluye anotaciones de tipos (`py.typed`).

## Límites

- Solo lee el XML. No verifica los sellos digitales ni consulta al SAT si una factura fue cancelada; quita las canceladas antes de resumir.
- El resumen es una ayuda para revisar un periodo. No es una declaración y no sustituye a tu contador.
- No emite, timbra, cancela ni descarga facturas, ni descarga por ti la lista 69-B.

## Desarrollo

```bash
uv sync
uv run pytest
uv run ruff check . && uv run ruff format --check . && uv run mypy .
uv run python examples/generate_demo.py examples/demo   # regenera las facturas de ejemplo
```

Los fixtures de prueba y las facturas de ejemplo son sintéticos y usan los RFC de prueba públicos del SAT. Ver [CONTRIBUTING.md](CONTRIBUTING.md). Un CFDI que no se puede leer es el reporte de bug más útil: pásalo por `cfdi-kit anonymize` y abre un issue con la copia.

## Licencia

[MIT](LICENSE) © Diego Tepichin
