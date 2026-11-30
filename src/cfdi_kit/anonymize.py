"""Rewrite CFDIs so a set of failing invoices can be shared without revealing who is behind them.

The copy is rebuilt from an allow-list (:data:`SCHEMA`), never edited in place: any element,
attribute, namespace, comment, text or complement that is not listed is left out, Addenda included.
Each listed attribute is either kept after its format is checked (amounts, dates, catalog codes),
replaced by a keyed pseudonym (RFCs, names, UUIDs, series, folios, free text, postal codes,
accounts) or replaced by a fixed value (seals and certificate numbers).

Pseudonyms are HMAC-SHA256 of the original value, so the same value maps to the same pseudonym in
the whole set and links between invoices survive. Amounts, dates and catalog codes are kept, and
they can still identify a business: this is pseudonymization, not guaranteed anonymity.
"""

from __future__ import annotations

import hashlib
import hmac
import re
import uuid
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from enum import Enum
from pathlib import Path
from typing import TYPE_CHECKING, TypeAlias
from xml.sax.saxutils import quoteattr

from cfdi_kit.loader import LoadError, read_documents
from cfdi_kit.parser import (
    CFDI_NAMESPACES,
    MAX_AMOUNT_EXPONENT,
    NOMINA12,
    PAGOS10,
    PAGOS20,
    TFD,
    YEARS,
    CfdiParseError,
    parse_bytes,
)
from cfdi_kit.validate import GENERIC_RFCS, is_valid_rfc

if TYPE_CHECKING:
    from collections.abc import Iterable, Iterator, Mapping

KEY_VARIABLE = "CFDI_KIT_ANONYMIZE_KEY"
MIN_KEY_BYTES = 32
INVALID = "ANONYMIZED-INVALID"
"""Stands in for a value whose format is wrong, so a parse failure still reproduces."""
NOTICE = (
    "<!-- Anonymized by cfdi-kit. Seals and certificates were replaced: this CFDI is not valid. "
    "Amounts, dates and catalog codes are kept: pseudonymized, not anonymous. -->"
)
CFDI = "cfdi"
"""Namespace key for the invoice's own CFDI 3.3 or 4.0 namespace."""
NAMESPACES = {"tfd": TFD, "pago10": PAGOS10, "pago20": PAGOS20, "nomina12": NOMINA12}
UPPER = "ABCDEFGHIJKLMNOPQRSTUVWXYZ"
DIGITS = "0123456789"
HEX = "0123456789ABCDEF"


class AnonymizeKeyError(ValueError):
    """The key is too short to make pseudonyms that cannot be guessed."""


class OutputError(ValueError):
    """The output folder could overwrite or mix with existing files."""


class Pseudonym(Enum):
    """Values replaced by a keyed pseudonym that keeps their shape."""

    RFC = "rfc"
    UUID = "uuid"
    NAME = "name"
    TEXT = "text"
    IDENTIFIER = "identifier"
    SERIES = "series"
    FOLIO = "folio"
    POSTAL_CODE = "postal-code"
    ACCOUNT = "account"


class Kept(Enum):
    """Values copied as they are when they have the format the parser expects."""

    DECIMAL = "decimal"
    INTEGER = "integer"
    DATETIME = "datetime"
    DATE = "date"


class Replaced(Enum):
    """Values replaced by a constant."""

    SEAL = "ANONYMIZED-SEAL-NOT-VALID"
    CERTIFICATE_NUMBER = "00000000000000000000"


@dataclass(frozen=True, slots=True)
class Code:
    """A catalog code, copied only when it matches `pattern` exactly."""

    pattern: re.Pattern[str]


def _code(pattern: str) -> Code:
    return Code(re.compile(pattern, re.ASCII))


Rule: TypeAlias = Pseudonym | Kept | Replaced | Code


@dataclass(frozen=True, slots=True)
class ElementRule:
    attributes: Mapping[str, Rule]
    children: Mapping[tuple[str, str], ElementRule] = field(default_factory=dict)
    """Allowed child elements by (namespace key, local name)."""


D = Kept.DECIMAL
TWO_DIGITS = _code(r"\d{2}")
THREE_DIGITS = _code(r"\d{3}")
THREE_LETTERS = _code(r"[A-Z]{3}")
PAYMENT_METHOD = _code(r"PUE|PPD")
FACTOR_TYPE = _code(r"Tasa|Cuota|Exento")


def _taxes(ns: str, suffix: str) -> ElementRule:
    """`Impuestos`, `ImpuestosDR` or `ImpuestosP` with their transferred and withheld taxes."""
    tax = ElementRule(
        {
            f"Base{suffix}": D,
            f"Impuesto{suffix}": THREE_DIGITS,
            f"TipoFactor{suffix}": FACTOR_TYPE,
            f"TasaOCuota{suffix}": D,
            f"Importe{suffix}": D,
        }
    )
    return ElementRule(
        {"TotalImpuestosRetenidos": D, "TotalImpuestosTrasladados": D} if not suffix else {},
        {
            (ns, f"Traslados{suffix}"): ElementRule({}, {(ns, f"Traslado{suffix}"): tax}),
            (ns, f"Retenciones{suffix}"): ElementRule({}, {(ns, f"Retencion{suffix}"): tax}),
        },
    )


def _payments(ns: str) -> ElementRule:
    document = ElementRule(
        {
            "IdDocumento": Pseudonym.UUID,
            "Serie": Pseudonym.SERIES,
            "Folio": Pseudonym.FOLIO,
            "MonedaDR": THREE_LETTERS,
            "EquivalenciaDR": D,
            "TipoCambioDR": D,
            "MetodoDePagoDR": PAYMENT_METHOD,
            "NumParcialidad": Kept.INTEGER,
            "ImpSaldoAnt": D,
            "ImpPagado": D,
            "ImpSaldoInsoluto": D,
            "ObjetoImpDR": TWO_DIGITS,
        },
        {(ns, "ImpuestosDR"): _taxes(ns, "DR")},
    )
    payment = ElementRule(
        {
            "FechaPago": Kept.DATETIME,
            "FormaDePagoP": TWO_DIGITS,
            "MonedaP": THREE_LETTERS,
            "TipoCambioP": D,
            "Monto": D,
            "NumOperacion": Pseudonym.IDENTIFIER,
            "RfcEmisorCtaOrd": Pseudonym.RFC,
            "NomBancoOrdExt": Pseudonym.NAME,
            "CtaOrdenante": Pseudonym.ACCOUNT,
            "RfcEmisorCtaBen": Pseudonym.RFC,
            "CtaBeneficiario": Pseudonym.ACCOUNT,
        },
        {(ns, "DoctoRelacionado"): document, (ns, "ImpuestosP"): _taxes(ns, "P")},
    )
    totals = (
        "TotalRetencionesIVA",
        "TotalRetencionesISR",
        "TotalRetencionesIEPS",
        "TotalTrasladosBaseIVA16",
        "TotalTrasladosImpuestoIVA16",
        "TotalTrasladosBaseIVA8",
        "TotalTrasladosImpuestoIVA8",
        "TotalTrasladosBaseIVA0",
        "TotalTrasladosImpuestoIVA0",
        "TotalTrasladosBaseIVAExento",
        "MontoTotalPagos",
    )
    return ElementRule(
        {"Version": _code(r"[12]\.0")},
        {(ns, "Totales"): ElementRule(dict.fromkeys(totals, D)), (ns, "Pago"): payment},
    )


def _payroll_line(kind: str, amounts: Iterable[str], **children: ElementRule) -> ElementRule:
    return ElementRule(
        {
            kind: THREE_DIGITS,
            "Clave": Pseudonym.IDENTIFIER,
            "Concepto": Pseudonym.TEXT,
            **dict.fromkeys(amounts, D),
        },
        {("nomina12", local): rule for local, rule in children.items()},
    )


def _payroll() -> ElementRule:
    """Nómina 1.2 amounts and codes; the employer and employee nodes are left out entirely."""
    n = "nomina12"
    return ElementRule(
        {
            "Version": _code(r"1\.2"),
            "TipoNomina": _code(r"O|E"),
            "FechaPago": Kept.DATE,
            "FechaInicialPago": Kept.DATE,
            "FechaFinalPago": Kept.DATE,
            "NumDiasPagados": D,
            "TotalPercepciones": D,
            "TotalDeducciones": D,
            "TotalOtrosPagos": D,
        },
        {
            (n, "Percepciones"): ElementRule(
                dict.fromkeys(
                    (
                        "TotalSueldos",
                        "TotalSeparacionIndemnizacion",
                        "TotalJubilacionPensionRetiro",
                        "TotalGravado",
                        "TotalExento",
                    ),
                    D,
                ),
                {
                    (n, "Percepcion"): _payroll_line(
                        "TipoPercepcion", ("ImporteGravado", "ImporteExento")
                    )
                },
            ),
            (n, "Deducciones"): ElementRule(
                {"TotalOtrasDeducciones": D, "TotalImpuestosRetenidos": D},
                {(n, "Deduccion"): _payroll_line("TipoDeduccion", ("Importe",))},
            ),
            (n, "OtrosPagos"): ElementRule(
                {},
                {
                    (n, "OtroPago"): _payroll_line(
                        "TipoOtroPago",
                        ("Importe",),
                        SubsidioAlEmpleo=ElementRule({"SubsidioCausado": D}),
                    )
                },
            ),
        },
    )


def _comprobante() -> ElementRule:
    version = _code(r"\d\.\d")
    concept = ElementRule(
        {
            "ClaveProdServ": _code(r"\d{8}"),
            "NoIdentificacion": Pseudonym.IDENTIFIER,
            "Cantidad": D,
            "ClaveUnidad": _code(r"[A-Z0-9]{1,3}"),
            "Unidad": Pseudonym.TEXT,
            "Descripcion": Pseudonym.TEXT,
            "ValorUnitario": D,
            "Importe": D,
            "Descuento": D,
            "ObjetoImp": TWO_DIGITS,
        },
        {(CFDI, "Impuestos"): _taxes(CFDI, "")},
    )
    stamp = ElementRule(
        {
            "Version": _code(r"1\.[01]"),
            "UUID": Pseudonym.UUID,
            "FechaTimbrado": Kept.DATETIME,
            "RfcProvCertif": Pseudonym.RFC,
            "SelloCFD": Replaced.SEAL,
            "NoCertificadoSAT": Replaced.CERTIFICATE_NUMBER,
            "SelloSAT": Replaced.SEAL,
        }
    )
    return ElementRule(
        {
            "Version": version,
            "version": version,
            "Serie": Pseudonym.SERIES,
            "Folio": Pseudonym.FOLIO,
            "Fecha": Kept.DATETIME,
            "Sello": Replaced.SEAL,
            "FormaPago": TWO_DIGITS,
            "NoCertificado": Replaced.CERTIFICATE_NUMBER,
            "SubTotal": D,
            "Descuento": D,
            "Moneda": THREE_LETTERS,
            "TipoCambio": D,
            "Total": D,
            "TipoDeComprobante": _code(r"[IETNP]"),
            "Exportacion": TWO_DIGITS,
            "MetodoPago": PAYMENT_METHOD,
            "LugarExpedicion": Pseudonym.POSTAL_CODE,
        },
        {
            (CFDI, "InformacionGlobal"): ElementRule(
                {"Periodicidad": TWO_DIGITS, "Meses": TWO_DIGITS, "Año": _code(r"\d{4}")}
            ),
            (CFDI, "CfdiRelacionados"): ElementRule(
                {"TipoRelacion": TWO_DIGITS},
                {(CFDI, "CfdiRelacionado"): ElementRule({"UUID": Pseudonym.UUID})},
            ),
            (CFDI, "Emisor"): ElementRule(
                {"Rfc": Pseudonym.RFC, "Nombre": Pseudonym.NAME, "RegimenFiscal": THREE_DIGITS}
            ),
            (CFDI, "Receptor"): ElementRule(
                {
                    "Rfc": Pseudonym.RFC,
                    "Nombre": Pseudonym.NAME,
                    "DomicilioFiscalReceptor": Pseudonym.POSTAL_CODE,
                    "ResidenciaFiscal": THREE_LETTERS,
                    "NumRegIdTrib": Pseudonym.IDENTIFIER,
                    "RegimenFiscalReceptor": THREE_DIGITS,
                    "UsoCFDI": _code(r"[A-Z]{1,2}\d{2}"),
                }
            ),
            (CFDI, "Conceptos"): ElementRule({}, {(CFDI, "Concepto"): concept}),
            (CFDI, "Impuestos"): _taxes(CFDI, ""),
            (CFDI, "Complemento"): ElementRule(
                {},
                {
                    ("tfd", "TimbreFiscalDigital"): stamp,
                    ("pago10", "Pagos"): _payments("pago10"),
                    ("pago20", "Pagos"): _payments("pago20"),
                    ("nomina12", "Nomina"): _payroll(),
                },
            ),
        },
    )


SCHEMA = _comprobante()
"""Everything an anonymized `Comprobante` may contain."""

DECIMAL_PATTERN = re.compile(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?", re.ASCII)
INTEGER_PATTERN = re.compile(r"[+-]?\d{1,18}", re.ASCII)
DATETIME_PATTERN = re.compile(
    r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?", re.ASCII
)
DATE_PATTERN = re.compile(r"\d{4}-\d{2}-\d{2}", re.ASCII)
POSTAL_CODE_PATTERN = re.compile(r"\d{5}", re.ASCII)


def load_key(environ: Mapping[str, str]) -> bytes | None:
    """The key in `CFDI_KIT_ANONYMIZE_KEY`, or None when it is unset or empty."""
    value = environ.get(KEY_VARIABLE, "")
    return value.encode() if value else None


@dataclass(frozen=True, slots=True)
class _Node:
    prefix: str
    local: str
    attributes: tuple[tuple[str, str], ...]
    children: tuple[_Node, ...]


class Anonymizer:
    """Rewrites CFDIs with pseudonyms derived from one secret key."""

    def __init__(self, key: bytes) -> None:
        if len(key) < MIN_KEY_BYTES:
            raise AnonymizeKeyError(f"the key must be at least {MIN_KEY_BYTES} bytes long")
        self._key = key

    def document(self, data: bytes) -> bytes | None:
        """The anonymized copy, or None when `data` is not XML with a CFDI `Comprobante` root."""
        try:
            root = ET.fromstring(data.lstrip())
        except (ET.ParseError, LookupError, ValueError):
            return None
        namespace = next((ns for ns in CFDI_NAMESPACES if root.tag == f"{{{ns}}}Comprobante"), None)
        if namespace is None:
            return None
        namespaces = {CFDI: namespace, **NAMESPACES}
        return _serialize(
            self._rebuild(root, (CFDI, "Comprobante"), SCHEMA, namespaces), namespaces
        )

    def pseudonym(self, kind: Pseudonym, value: str) -> str:
        """The pseudonym of `value`; the same key and value always give the same result."""
        if not value.strip():
            return ""
        match kind:
            case Pseudonym.RFC:
                return self._rfc(value.strip().upper())
            case Pseudonym.UUID:
                digest = self._digest(kind, value.strip().upper())
                return str(uuid.UUID(bytes=digest[:16], version=4)).upper()
            case Pseudonym.NAME:
                return "NAME-" + self._draw(kind, value, HEX, 10)
            case Pseudonym.TEXT:
                return "TEXT-" + self._draw(kind, value, HEX, 10)
            case Pseudonym.IDENTIFIER:
                return "ID-" + self._draw(kind, value, HEX, 10)
            case Pseudonym.SERIES:
                return self._draw(kind, value, UPPER, 6)
            case Pseudonym.FOLIO:
                return self._draw(kind, value, DIGITS, 10)
            case Pseudonym.POSTAL_CODE:
                if not POSTAL_CODE_PATTERN.fullmatch(value):
                    return INVALID
                return self._draw(kind, value, DIGITS, 5)
            case Pseudonym.ACCOUNT:
                return self._draw(kind, value, DIGITS, 18)

    def _rebuild(
        self,
        node: ET.Element,
        name: tuple[str, str],
        rule: ElementRule,
        namespaces: Mapping[str, str],
    ) -> _Node:
        """Copy only what `rule` allows; text, comments and unknown nodes are never read."""
        allowed = {f"{{{namespaces[key]}}}{local}": (key, local) for key, local in rule.children}
        children = tuple(
            self._rebuild(child, allowed[child.tag], rule.children[allowed[child.tag]], namespaces)
            for child in node
            if child.tag in allowed
        )
        attributes = tuple(
            (attribute, self._value(attribute_rule, value))
            for attribute, attribute_rule in rule.attributes.items()
            if (value := node.get(attribute)) is not None
        )
        return _Node(*name, attributes, children)

    def _value(self, rule: Rule, value: str) -> str:
        if not value.strip():
            return ""
        match rule:
            case Pseudonym():
                return self.pseudonym(rule, value)
            case Replaced():
                return rule.value
            case Code():
                return value if rule.pattern.fullmatch(value) else INVALID
            case Kept():
                kept = value.strip()
                return kept if _has_format(rule, kept) else INVALID

    def _rfc(self, rfc: str) -> str:
        if rfc in GENERIC_RFCS:
            return rfc
        if not is_valid_rfc(rfc):
            return "INVALID-" + self._draw(Pseudonym.RFC, rfc, HEX, 8)
        letters = len(rfc) - 9
        number = self._number(Pseudonym.RFC, rfc)
        prefix = _spell(number, UPPER, letters)
        number //= len(UPPER) ** letters
        number, year = divmod(number, 100)
        number, month = divmod(number, 12)
        number, day = divmod(number, 28)
        homoclave = _spell(number, UPPER + DIGITS, 2)
        check = DIGITS[number // 36**2 % 10]
        if prefix.startswith("X"):
            prefix = "Y" + prefix[1:]
        return f"{prefix}{year:02d}{month + 1:02d}{day + 1:02d}{homoclave}{check}"

    def _digest(self, kind: Pseudonym, value: str) -> bytes:
        message = f"{kind.value}\x00{value}".encode()
        return hmac.new(self._key, message, hashlib.sha256).digest()

    def _number(self, kind: Pseudonym, value: str) -> int:
        return int.from_bytes(self._digest(kind, value), "big")

    def _draw(self, kind: Pseudonym, value: str, alphabet: str, length: int) -> str:
        return _spell(self._number(kind, value), alphabet, length)


def _spell(number: int, alphabet: str, length: int) -> str:
    """`length` characters of `alphabet` from the low digits of `number` in that base."""
    characters = []
    for _ in range(length):
        number, index = divmod(number, len(alphabet))
        characters.append(alphabet[index])
    return "".join(characters)


def _has_format(rule: Kept, value: str) -> bool:
    match rule:
        case Kept.DECIMAL:
            return DECIMAL_PATTERN.fullmatch(value) is not None and _is_amount(value)
        case Kept.INTEGER:
            return INTEGER_PATTERN.fullmatch(value) is not None
        case Kept.DATETIME:
            return DATETIME_PATTERN.fullmatch(value) is not None and _is_datetime(value)
        case Kept.DATE:
            return DATE_PATTERN.fullmatch(value) is not None and _is_date(value)


def _is_amount(value: str) -> bool:
    try:
        number = Decimal(value)
    except InvalidOperation:
        return False
    return number.is_finite() and number.adjusted() <= MAX_AMOUNT_EXPONENT


def _is_datetime(value: str) -> bool:
    try:
        return datetime.fromisoformat(value).year in YEARS
    except ValueError:
        return False


def _is_date(value: str) -> bool:
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _serialize(root: _Node, namespaces: Mapping[str, str]) -> bytes:
    used = sorted({node.prefix for node in _walk(root)})
    declarations = tuple((f"xmlns:{prefix}", namespaces[prefix]) for prefix in used)
    lines = ['<?xml version="1.0" encoding="UTF-8"?>', NOTICE]
    _write(root, declarations, 0, lines)
    return ("\n".join(lines) + "\n").encode("utf-8")


def _walk(node: _Node) -> Iterator[_Node]:
    yield node
    for child in node.children:
        yield from _walk(child)


def _write(node: _Node, extra: tuple[tuple[str, str], ...], depth: int, lines: list[str]) -> None:
    indent = "  " * depth
    tag = f"{node.prefix}:{node.local}"
    attributes = "".join(f" {name}={_quote(value)}" for name, value in extra + node.attributes)
    if not node.children:
        lines.append(f"{indent}<{tag}{attributes}/>")
        return
    lines.append(f"{indent}<{tag}{attributes}>")
    for child in node.children:
        _write(child, (), depth + 1, lines)
    lines.append(f"{indent}</{tag}>")


def _quote(value: str) -> str:
    return quoteattr(value, {"\n": "&#10;", "\r": "&#13;", "\t": "&#9;"})


@dataclass(frozen=True, slots=True)
class AnonymizeResult:
    written: int
    broken: int
    """Copies of invoices the parser rejects; their failure still reproduces."""
    skipped: int
    """Inputs that are not XML, not a CFDI or could not be read."""
    diverged: int
    """Copies the parser treats differently from their original: a bug worth reporting."""


def anonymize_paths(
    paths: Iterable[str | Path], output: Path, anonymizer: Anonymizer
) -> AnonymizeResult:
    """Write an anonymized copy of every CFDI in `paths` to `output` as `cfdi-00001.xml`, ...

    `output` must be new or empty and outside every input folder, so no input is overwritten.
    """
    inputs = [Path(p) for p in paths]
    _check_output(inputs, output)
    output.mkdir(parents=True, exist_ok=True)
    errors: list[LoadError] = []
    written = broken = skipped = diverged = 0
    for _source, data in read_documents(inputs, errors):
        copy = anonymizer.document(data)
        if copy is None:
            skipped += 1
            continue
        written += 1
        with (output / f"cfdi-{written:05d}.xml").open("xb") as file:
            file.write(copy)
        original_parses, copy_parses = _parses(data), _parses(copy)
        broken += not original_parses
        diverged += original_parses != copy_parses
    return AnonymizeResult(written, broken, skipped + len(errors), diverged)


def _check_output(inputs: list[Path], output: Path) -> None:
    if output.exists() and (not output.is_dir() or any(output.iterdir())):
        raise OutputError("the output folder must be new or empty")
    target = output.resolve()
    if any(path.is_dir() and target.is_relative_to(path.resolve()) for path in inputs):
        raise OutputError("the output folder must not be inside an input folder")


def _parses(data: bytes) -> bool:
    try:
        parse_bytes(data)
    except CfdiParseError:
        return False
    return True
