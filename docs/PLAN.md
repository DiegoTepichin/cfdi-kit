# cfdi-kit: plan to v1.0

## Goal

Turn a folder (or ZIP) of SAT CFDI invoices into data an accountant or developer can use in one command: a typed Python model, a pandas DataFrame, CSV / Excel workbooks, an income / expense / VAT summary per month and a self-contained HTML report. Everything runs locally; the library makes no network calls.

## Architecture

```
xml / zip ──► loader ──► parser ──► Cfdi (frozen dataclasses, Decimal money)
                                      │
             ┌────────────────────────┼─────────────────────────┐
             ▼                        ▼                         ▼
         validate               export (pandas)            summary (by month)
     (totals, RFC, dupes)    DataFrame / CSV / Excel     accrual or cash basis
                                                                │
                                                                ▼
                                                     report (static HTML, inline SVG)
```

| Module | Responsibility |
|---|---|
| `models` | Frozen dataclasses: `Cfdi`, `Party`, `Concept`, `Tax`, `Payment`, `PaymentDocument`, `Stamp`, `Payroll`. |
| `parser` | Namespace-aware parsing of CFDI 3.3 and 4.0 with the TimbreFiscalDigital 1.1, Pagos 1.0 / 2.0 and Nómina 1.2 complements. |
| `loader` | Reads files, directories (recursive) and ZIP archives; collects per-file errors instead of aborting. |
| `catalogs` | Human-readable labels for the SAT catalogs used in reports (`c_TipoDeComprobante`, `c_FormaPago`, `c_MetodoPago`, `c_UsoCFDI`, `c_RegimenFiscal`, `c_Impuesto`). |
| `validate` | Arithmetic checks (subtotal, discount, taxes, total), RFC format, duplicate UUIDs, missing stamp. |
| `export` | Flat tables: one row per invoice, per line item and per payment; CSV and multi-sheet Excel. |
| `summary` | Monthly income, expenses, VAT charged, VAT creditable, withholdings and net VAT for one RFC, on accrual or cash basis. |
| `report` | One HTML file with no external assets. |
| `anonymize` | Pseudonymized copies of a set of CFDIs, rebuilt from an allow-list, for bug reports. |
| `cli` | `cfdi-kit parse`, `summary`, `validate`, `report`, `risk`, `anonymize`. |

## Decisions

- **Money is `Decimal`** end to end in the model; DataFrames carry floats only at the export boundary.
- **Stdlib XML parser** (`xml.etree.ElementTree`). It does not fetch external entities, and Python's bundled expat guards against entity-expansion attacks.
- **Dependencies:** `pandas` and `openpyxl` only. The CLI uses `argparse`.
- **Direction** (income vs expense) is relative to an RFC the user passes; without it, the summary is not computed.
- **Cash basis** follows the SAT flow-of-cash rule: a `PUE` invoice counts on its issue date, a `PPD` invoice counts through the Pagos complements that settle it, on the payment date.
- **Credit notes** (`E`) subtract from the side they belong to.

## Scope v1.0

1. Parser for CFDI 3.3 / 4.0 with the complements above.
2. Loader for files, folders and ZIP archives, with per-file error reporting.
3. Export to DataFrame, CSV and Excel (invoices, line items, payments).
4. Monthly summary on accrual and cash basis.
5. Validation report.
6. Static HTML report.
7. CLI for all of the above; tests with synthetic invoices; CI on Linux, macOS and Windows.

## Out of scope

Stamping, issuing or cancelling invoices; downloading from the SAT portal; checking cancellation status with the SAT web service; tax return calculations; any cloud service.

## After 1.0: supplier risk

`cfdi-kit risk` cross-checks invoice issuers against a copy of the SAT article 69-B list that the user downloads. It widens the v1.0 scope without breaking its rule that nothing leaves the machine: the library never fetches the list. It reports coincidences with a public list, never accusations. Showing the list's history per RFC, or refreshing it automatically, stay as GitHub issues.

## After 1.1: six features

Each feature is one branch and one PR with its tests and docs. They widen the v1.0 scope under the same rule: nothing leaves the machine. Anything heavier than the core (`pandas`, `openpyxl`) goes into an optional extra.

| # | Feature | Main commit | What it does | Hard part | Done when |
|---|---|---|---|---|---|
| 1 | Anonymize | `feat(anonymize): share a broken invoice set without sharing who you are` | `cfdi-kit anonymize` writes keyed, consistent pseudonyms for RFCs, names, UUIDs, addresses and free text, keeping amounts and payment links. The output is rebuilt from an allow-list: anything unknown is dropped. | Leaks hide in complements, addenda and relations. Seals stop being valid and the output must say so. Amounts can still identify, so anonymity is not promised. | No original identifier appears in the output; parsing and reconciliation match on synthetic data. |
| 2 | Reconcile | `feat(reconcile): audit the PPD payment chain` | A graph of PPD invoices and payment complements: missing complements, installment gaps, balances that do not add up, overpayments and cancellations by relation visible in the XML. | Pagos 1.0 and 2.0, rounding across currencies, and incomplete data that must not turn into accusations. | One synthetic case per finding; incomplete input is labeled as such. |
| 3 | Parallel loader | `perf(loader): parse 100k invoices with parallel workers and bounded memory` | A reproducible data generator and benchmark first; then multi-process, chunked reading with a stable order. Streaming only where the API allows it. | Serialization cost can cancel the gain; de-duplication and error order must stay deterministic. | Same output as the serial loader; time and peak memory published with hardware and script. |
| 4 | Seal | `feat(seal): verify the issuer's digital seal offline` | Optional extra: build the original string with the SAT XSLT for CFDI 4.0 and verify `Sello` against the embedded certificate. No new core dependencies. | Exact canonicalization and using the XSLT offline. It proves integrity against that certificate only, not validity before the SAT, the chain of trust or cancellation status. | With test keys, a valid invoice passes and changing one byte fails. |
| 5 | Parquet / SQL | `feat(export): query your invoices with SQL through Parquet` | Optional extra: typed Parquet export with exact decimal money, documented tables and tested DuckDB queries. | Keeping `Decimal` precision and nulls; today DataFrames carry floats at export. | Totals queried from Parquet match the `Decimal` model to the cent. |
| 6 | MCP | `feat(mcp): let an agent audit invoices through aggregate-only local tools` | A local stdio MCP server with summary, validation and reconciliation tools that hide identifiers by default. | Whatever a tool returns reaches the model the client uses, so a cloud model receives it. Invoice text is untrusted input. | Redaction and injection tests over the real stdio transport; the privacy boundary is documented. |

## Milestones (one branch and PR each)

| # | Branch | Content |
|---|---|---|
| M0 | `chore/tooling` | pyproject, CI, plan. |
| M1 | `feat/parser` | Models, parser, catalogs, synthetic fixtures. |
| M2 | `feat/export` | Loader, DataFrame / CSV / Excel export. |
| M3 | `feat/summary` | Accrual and cash-basis monthly summary. |
| M4 | `feat/validate` | Validation checks. |
| M5 | `feat/cli` | CLI. |
| M6 | `feat/report` | HTML report. |
| M7 | `docs/v1` | README (EN / ES), CONTRIBUTING, changelog, version 1.0.0. |

## Test strategy

- Synthetic invoices under `tests/fixtures/` (fake RFCs from the SAT generic list, no real data).
- Unit tests per module; CLI tests through `main(argv)`; Excel and HTML outputs are re-read and asserted.
- `mypy --strict`, `ruff check`, `ruff format --check` in CI.

## Launch checklist

- [x] Checks green on main (run locally; Actions paused by budget on private repos).
- [x] README with a real screenshot of the HTML report.
- [ ] `uv build` produces a wheel that installs and runs `cfdi-kit --version`.
- [ ] Tag `v1.0.0` (PyPI publish only with the maintainer's OK).
- [ ] Repository made public (maintainer's OK).
