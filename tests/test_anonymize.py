import dataclasses
import re
import shutil
import xml.etree.ElementTree as ET
import zipfile
from collections import Counter
from collections.abc import Callable
from pathlib import Path

import pytest

from cfdi_kit.anonymize import (
    CFDI,
    INVALID,
    KEY_VARIABLE,
    NAMESPACES,
    SCHEMA,
    AnonymizeKeyError,
    Anonymizer,
    AnonymizeResult,
    ElementRule,
    OutputError,
    Pseudonym,
    Replaced,
    anonymize_paths,
    load_key,
)
from cfdi_kit.cli import main
from cfdi_kit.loader import load
from cfdi_kit.models import Cfdi
from cfdi_kit.parser import CFDI_NAMESPACES, CfdiParseError, parse_bytes
from cfdi_kit.risk import Listing, Match, Snapshot, find_matches, load_snapshot
from cfdi_kit.summary import Basis, summarize
from cfdi_kit.validate import Issue, is_valid_rfc, validate
from tests.conftest import FIXTURES, MY_RFC

KEY = b"a synthetic key used only in tests"
OTHER_KEY = b"another synthetic key for the tests"
ANON = Anonymizer(KEY)
DEMO = Path(__file__).parents[1] / "examples" / "demo"
CANARY = "canary"
UNKNOWN_NS = "http://canary.example/ns"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text(encoding="utf-8")


def run(tmp_path: Path, *inputs: Path, anonymizer: Anonymizer = ANON) -> AnonymizeResult:
    return anonymize_paths(list(inputs), tmp_path / "out", anonymizer)


def output_files(tmp_path: Path) -> list[Path]:
    return sorted((tmp_path / "out").rglob("*"))


# --- canary sweep -------------------------------------------------------------------------


class Canaries:
    def __init__(self) -> None:
        self.count = 0

    def __call__(self) -> str:
        self.count += 1
        return f'Canary{self.count:04d} <&> "free text"'


def fill(node: ET.Element, rule: ElementRule, namespaces: dict[str, str], canary: Canaries) -> None:
    for name in rule.attributes:
        node.set(name, canary())
    node.set("Unexpected", canary())
    node.set(f"{{{UNKNOWN_NS}}}Rfc", canary())
    node.text = canary()
    node.append(ET.Comment(canary()))
    node.append(ET.ProcessingInstruction("canary", canary()))
    unknown = ET.SubElement(node, f"{{{UNKNOWN_NS}}}Extra", {"Rfc": canary()})
    unknown.text = canary()
    ET.SubElement(node, f"{{{namespaces[CFDI]}}}CanaryElement", {"Nombre": canary()})
    for (key, local), child_rule in rule.children.items():
        child = ET.SubElement(node, f"{{{namespaces[key]}}}{local}")
        child.tail = canary()
        fill(child, child_rule, namespaces, canary)


SAT_FIELDS_DROPPED = {
    "Comprobante": ("Certificado", "CondicionesDePago", "Confirmacion"),
    "Emisor": ("FacAtrAdquirente",),
    "TimbreFiscalDigital": ("Leyenda",),
    "Pago": ("CadPago", "CertPago", "SelloPago", "TipoCadPago"),
}
SAT_ELEMENTS_DROPPED = {
    "Concepto": {
        "ACuentaTerceros": ("RfcACuentaTerceros", "NombreACuentaTerceros"),
        "InformacionAduanera": ("NumeroPedimento",),
        "CuentaPredial": ("Numero",),
        "Parte": ("Descripcion", "NoIdentificacion"),
    },
    "Nomina": {
        "Emisor": ("Curp", "RegistroPatronal", "RfcPatronOrigen"),
        "Receptor": ("Curp", "NumSeguridadSocial", "CuentaBancaria", "NumEmpleado", "Puesto"),
        "Incapacidades": ("Descuento",),
    },
}


def add_sat_fields(root: ET.Element, canary: Canaries) -> None:
    for node in root.iter():
        if not isinstance(node.tag, str):
            continue
        namespace, _, local = node.tag[1:].partition("}")
        for name in SAT_FIELDS_DROPPED.get(local, ()):
            node.set(name, canary())
        for child, names in SAT_ELEMENTS_DROPPED.get(local, {}).items():
            ET.SubElement(node, f"{{{namespace}}}{child}", {n: canary() for n in names})
    addenda = ET.SubElement(root, f"{{{root.tag[1:].partition('}')[0]}}}Addenda")
    ET.SubElement(addenda, "{http://www.example.com/proveedor}Pedido", {"Comprador": canary()})


def canary_document(namespace: str, canary: Canaries) -> bytes:
    root = ET.Element(f"{{{namespace}}}Comprobante")
    fill(root, SCHEMA, {CFDI: namespace, **NAMESPACES}, canary)
    add_sat_fields(root, canary)
    root.find(f"{{{namespace}}}Emisor").set("Nombre", "ENTITY_HERE")  # type: ignore[union-attr]
    body = ET.tostring(root, encoding="unicode")
    body = body.replace("ENTITY_HERE", "&canaryentity;")
    body = body.replace(">", ' xmlns:canary="http://canary.example/declared">', 1)
    doctype = '<!DOCTYPE Comprobante [<!ENTITY canaryentity "Canary entity value">]>'
    return f'<?xml version="1.0" encoding="UTF-8"?>\n<!-- Canary -->\n{doctype}\n{body}'.encode()


def test_no_canary_survives_in_any_output_byte_name_or_message(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY_VARIABLE, KEY.decode())
    canary = Canaries()
    cfdi4, cfdi3 = (canary_document(ns, canary) for ns in sorted(CFDI_NAMESPACES, reverse=True))
    folder = tmp_path / "Canary folder"
    folder.mkdir()
    (folder / "Canary invoice.xml").write_bytes(cfdi4)
    with zipfile.ZipFile(folder / "Canary archive.zip", "w") as archive:
        archive.writestr("Canary dir/Canary member.xml", cfdi3)
    (folder / "Canary not xml.xml").write_text("Canary", encoding="utf-8")
    output = tmp_path / "out"
    assert canary.count > 300

    assert main(["anonymize", str(folder), "-o", str(output)]) == 0

    files = sorted(output.rglob("*"))
    assert [f.name for f in files] == ["cfdi-00001.xml", "cfdi-00002.xml"]
    for file in files:
        assert CANARY not in file.read_bytes().decode("utf-8").lower()
    captured = capsys.readouterr()
    assert CANARY not in (captured.out + captured.err).lower()
    assert str(folder) not in captured.err


def schema_tags(rule: ElementRule, namespaces: dict[str, str]) -> set[str]:
    tags: set[str] = set()
    for (key, local), child in rule.children.items():
        tags.add(f"{{{namespaces[key]}}}{local}")
        tags |= schema_tags(child, namespaces)
    return tags


def test_the_sweep_keeps_every_element_and_attribute_of_the_schema() -> None:
    namespace = "http://www.sat.gob.mx/cfd/4"
    copy = ANON.document(canary_document(namespace, Canaries()))
    assert copy is not None

    root = ET.fromstring(copy)

    expected = schema_tags(SCHEMA, {CFDI: namespace, **NAMESPACES})
    assert {node.tag for node in root.iter()} == expected | {f"{{{namespace}}}Comprobante"}
    assert set(root.keys()) == set(SCHEMA.attributes)


def test_catalog_codes_must_match_their_format() -> None:
    source = (
        fixture_text("income_pue_40.xml")
        .replace('FormaPago="03"', 'FormaPago="03 Juan Perez"')
        .replace('RegimenFiscal="612"', 'RegimenFiscal="\uff16\uff11\uff12"')
        .replace('MetodoPago="PUE"', 'MetodoPago="PUE "')
    )

    copy = ANON.document(source.encode())

    assert copy is not None
    text = copy.decode()
    assert f'FormaPago="{INVALID}"' in text
    assert f'RegimenFiscal="{INVALID}"' in text
    assert f'MetodoPago="{INVALID}"' in text
    assert 'ClaveProdServ="81111500"' in text
    assert "Juan" not in text


def test_seals_and_certificates_are_replaced_and_the_copy_says_so() -> None:
    source = fixture_text("income_pue_40.xml").replace(
        'NoCertificado="30001000000500003416"',
        'NoCertificado="30001000000500003416" Sello="c2VsbG8=" Certificado="TUlJRm..."',
    )

    copy = ANON.document(source.encode())

    assert copy is not None
    text = copy.decode()
    assert "not valid" in text.split("\n")[1]
    assert f'Sello="{Replaced.SEAL.value}"' in text
    assert f'SelloCFD="{Replaced.SEAL.value}"' in text
    assert f'NoCertificado="{Replaced.CERTIFICATE_NUMBER.value}"' in text
    assert "Certificado=" not in text.replace("NoCertificado=", "")
    assert "30001000000500003416" not in text


# --- pseudonyms ---------------------------------------------------------------------------


@pytest.mark.parametrize("rfc", ["CACX7605101P8", "EKU9003173C9", "SAT970701NN3"])
def test_rfc_pseudonyms_keep_length_and_format(rfc: str) -> None:
    pseudonym = ANON.pseudonym(Pseudonym.RFC, rfc)

    assert pseudonym != rfc
    assert len(pseudonym) == len(rfc)
    assert is_valid_rfc(pseudonym)
    assert ANON.pseudonym(Pseudonym.RFC, f"  {rfc.lower()} ") == pseudonym


@pytest.mark.parametrize("rfc", ["XAXX010101000", "XEXX010101000"])
def test_generic_rfcs_are_kept(rfc: str) -> None:
    assert ANON.pseudonym(Pseudonym.RFC, rfc) == rfc


def test_a_malformed_rfc_stays_malformed_without_being_copied() -> None:
    pseudonym = ANON.pseudonym(Pseudonym.RFC, "JUAN PEREZ")

    assert not is_valid_rfc(pseudonym)
    assert "JUAN" not in pseudonym
    assert pseudonym == ANON.pseudonym(Pseudonym.RFC, "juan perez")
    assert pseudonym != ANON.pseudonym(Pseudonym.RFC, "MARIA LOPEZ")


def test_uuids_are_well_formed_and_case_insensitive() -> None:
    uuid = "6f1c2a7e-1b2c-4d3e-9f40-0a1b2c3d4e01"

    pseudonym = ANON.pseudonym(Pseudonym.UUID, uuid)

    assert re.fullmatch(
        r"[0-9A-F]{8}-[0-9A-F]{4}-4[0-9A-F]{3}-[89AB][0-9A-F]{3}-[0-9A-F]{12}", pseudonym
    )
    assert pseudonym == ANON.pseudonym(Pseudonym.UUID, uuid.upper())


@pytest.mark.parametrize(
    ("kind", "pattern"),
    [
        (Pseudonym.NAME, r"NAME-[0-9A-F]{10}"),
        (Pseudonym.TEXT, r"TEXT-[0-9A-F]{10}"),
        (Pseudonym.IDENTIFIER, r"ID-[0-9A-F]{10}"),
        (Pseudonym.SERIES, r"[A-Z]{6}"),
        (Pseudonym.FOLIO, r"\d{10}"),
        (Pseudonym.ACCOUNT, r"\d{18}"),
    ],
)
def test_free_text_pseudonyms(kind: Pseudonym, pattern: str) -> None:
    assert re.fullmatch(pattern, ANON.pseudonym(kind, "Juan Perez 123"))


def test_postal_codes_are_pseudonymized_or_marked_invalid() -> None:
    assert re.fullmatch(r"\d{5}", ANON.pseudonym(Pseudonym.POSTAL_CODE, "52140"))
    assert ANON.pseudonym(Pseudonym.POSTAL_CODE, "52140") != "52140"
    assert ANON.pseudonym(Pseudonym.POSTAL_CODE, "Calle 5") == INVALID


def test_blank_values_stay_blank() -> None:
    assert all(ANON.pseudonym(kind, "  ") == "" for kind in Pseudonym)


def test_the_same_key_gives_the_same_output_and_another_key_shares_nothing(
    tmp_path: Path,
) -> None:
    data = (FIXTURES / "payment_20.xml").read_bytes()
    other = Anonymizer(OTHER_KEY)

    first, second, third = ANON.document(data), ANON.document(data), other.document(data)

    assert first is not None
    assert third is not None
    assert first == second
    assert first != third
    ids = re.compile(r'(?:Rfc|UUID|IdDocumento|Nombre|Folio|Serie)="([^"]+)"')
    assert set(ids.findall(first.decode())).isdisjoint(ids.findall(third.decode()))


def test_short_keys_are_rejected_without_echoing_them() -> None:
    with pytest.raises(AnonymizeKeyError) as error:
        Anonymizer(b"secret-but-short")

    assert "secret" not in str(error.value)
    assert "32" in str(error.value)


def test_key_comes_only_from_the_environment() -> None:
    assert load_key({}) is None
    assert load_key({KEY_VARIABLE: ""}) is None
    assert load_key({KEY_VARIABLE: KEY.decode()}) == KEY


# --- same results before and after --------------------------------------------------------


def broken_but_parseable(folder: Path) -> Path:
    folder.mkdir()
    source = (
        fixture_text("income_pue_40.xml")
        .replace('Total="9533.33"', 'Total="9999.99"')
        .replace('Rfc="EKU9003173C9"', 'Rfc="EKU90031"')
        .replace("4d3e-9f40-0a1b2c3d4e01", "4d3e-9f40-0a1b2c3d4eff")
    )
    (folder / "suspicious.xml").write_text(source, encoding="utf-8")
    return folder


@pytest.fixture(scope="module")
def before_after(tmp_path_factory: pytest.TempPathFactory) -> tuple[list[Cfdi], list[Cfdi]]:
    tmp = tmp_path_factory.mktemp("anonymize")
    inputs = [FIXTURES, DEMO, broken_but_parseable(tmp / "extra")]
    result = anonymize_paths(inputs, tmp / "out", ANON)
    assert result.diverged == 0
    return list(load(inputs).cfdis), list(load([tmp / "out"]).cfdis)


def expected_copy(cfdi: Cfdi) -> Cfdi:
    def p(kind: Pseudonym, value: str) -> str:
        return ANON.pseudonym(kind, value)

    def optional(kind: Pseudonym, value: str | None) -> str | None:
        return None if value is None else p(kind, value)

    replace = dataclasses.replace
    stamp = cfdi.stamp
    return replace(
        cfdi,
        series=optional(Pseudonym.SERIES, cfdi.series),
        folio=optional(Pseudonym.FOLIO, cfdi.folio),
        place_of_issue=optional(Pseudonym.POSTAL_CODE, cfdi.place_of_issue),
        issuer=replace(
            cfdi.issuer,
            rfc=p(Pseudonym.RFC, cfdi.issuer.rfc),
            name=optional(Pseudonym.NAME, cfdi.issuer.name),
        ),
        receiver=replace(
            cfdi.receiver,
            rfc=p(Pseudonym.RFC, cfdi.receiver.rfc),
            name=optional(Pseudonym.NAME, cfdi.receiver.name),
            postal_code=optional(Pseudonym.POSTAL_CODE, cfdi.receiver.postal_code),
        ),
        concepts=tuple(
            replace(
                c,
                unit=optional(Pseudonym.TEXT, c.unit),
                description=p(Pseudonym.TEXT, c.description),
            )
            for c in cfdi.concepts
        ),
        stamp=None
        if stamp is None
        else replace(
            stamp,
            uuid=p(Pseudonym.UUID, stamp.uuid),
            sat_certificate=stamp.sat_certificate and Replaced.CERTIFICATE_NUMBER.value,
            provider_rfc=optional(Pseudonym.RFC, stamp.provider_rfc),
        ),
        relations=tuple(
            replace(r, uuids=tuple(p(Pseudonym.UUID, u) for u in r.uuids)) for r in cfdi.relations
        ),
        payments=tuple(
            replace(
                payment,
                documents=tuple(
                    replace(
                        d,
                        uuid=p(Pseudonym.UUID, d.uuid),
                        series=optional(Pseudonym.SERIES, d.series),
                        folio=optional(Pseudonym.FOLIO, d.folio),
                    )
                    for d in payment.documents
                ),
            )
            for payment in cfdi.payments
        ),
    )


def by_uuid(cfdis: list[Cfdi]) -> dict[str | None, Cfdi]:
    indexed = {c.uuid: c for c in cfdis}
    assert len(indexed) == len(cfdis)
    return indexed


def test_every_amount_date_code_and_link_is_kept(
    before_after: tuple[list[Cfdi], list[Cfdi]],
) -> None:
    before, after = before_after

    assert len(before) > 60
    assert by_uuid(after) == by_uuid([expected_copy(c) for c in before])


def test_payment_links_still_resolve(before_after: tuple[list[Cfdi], list[Cfdi]]) -> None:
    def linked(cfdis: list[Cfdi]) -> int:
        uuids = {c.uuid for c in cfdis}
        return sum(d.uuid in uuids for c in cfdis for p in c.payments for d in p.documents)

    before, after = before_after

    assert linked(after) == linked(before) > 0


@pytest.mark.parametrize("basis", list(Basis))
def test_summary_is_unchanged(before_after: tuple[list[Cfdi], list[Cfdi]], basis: Basis) -> None:
    before, after = before_after

    original = summarize(before, MY_RFC, basis)
    copy = summarize(after, ANON.pseudonym(Pseudonym.RFC, MY_RFC), basis)

    assert original.months
    assert copy.months == original.months
    assert Counter(copy.unmatched_payments) == Counter(
        ANON.pseudonym(Pseudonym.UUID, u) for u in original.unmatched_payments
    )


def test_validation_findings_are_unchanged(before_after: tuple[list[Cfdi], list[Cfdi]]) -> None:
    def findings(issues: list[Issue], uuid: Callable[[str], str]) -> Counter[tuple[str, str, str]]:
        return Counter((i.severity.value, i.code, uuid(i.uuid or "")) for i in issues)

    before, after = before_after
    original = validate(before)

    assert {i.code for i in original} >= {"total-mismatch", "invalid-rfc"}
    assert findings(validate(after), str) == findings(
        original, lambda u: ANON.pseudonym(Pseudonym.UUID, u)
    )


def test_risk_matches_are_unchanged_against_a_list_pseudonymized_with_the_same_key(
    before_after: tuple[list[Cfdi], list[Cfdi]],
) -> None:
    def view(matches: list[Match]) -> Counter[tuple[object, ...]]:
        return Counter(
            (m.status, m.issuer_rfc, m.issuer_name, m.uuid, m.issued_at, m.total, m.currency)
            for m in matches
        )

    before, after = before_after
    snapshot = load_snapshot(FIXTURES / "risk" / "listado_69b.csv")
    rfc = ANON.pseudonym
    mapped = Snapshot(
        snapshot.as_of,
        {
            rfc(Pseudonym.RFC, key): tuple(
                Listing(rfc(Pseudonym.RFC, x.rfc), rfc(Pseudonym.NAME, x.name), x.status)
                for x in listings
            )
            for key, listings in snapshot.listings.items()
        },
    )
    original = find_matches(before, snapshot, MY_RFC)

    assert original
    assert view(find_matches(after, mapped, rfc(Pseudonym.RFC, MY_RFC))) == view(
        [
            dataclasses.replace(
                m,
                issuer_rfc=rfc(Pseudonym.RFC, m.issuer_rfc),
                issuer_name=m.issuer_name and rfc(Pseudonym.NAME, m.issuer_name),
                uuid=m.uuid and rfc(Pseudonym.UUID, m.uuid),
            )
            for m in original
        ]
    )


# --- broken invoices ----------------------------------------------------------------------


def neutral(message: str) -> str:
    return re.sub(r"'[^']*'", "'…'", message)


@pytest.mark.parametrize(
    ("name", "old", "new"),
    [
        ("income_pue_40.xml", 'Total="9533.33"', 'Total="Canary 9533.33"'),
        ("income_pue_40.xml", 'Fecha="2026-01-15T10:30:00"', 'Fecha="Canary"'),
        ("income_pue_40.xml", 'TipoDeComprobante="I"', 'TipoDeComprobante="Canary"'),
        ("income_pue_40.xml", 'Fecha="2026-01-15T10:30:00"', 'Fecha="1987-06-05T04:03:02"'),
        ("payment_20.xml", 'NumParcialidad="1"', 'NumParcialidad="Canary"'),
        ("payment_20.xml", 'Monto="23200.00"', 'Monto="1234567890123456789012"'),
        (
            "payment_20.xml",
            'FechaTimbrado="2026-02-12T09:01:00"',
            'FechaTimbrado="2026-02-12T09:01:00-06:00"',
        ),
        ("payroll_40.xml", 'FechaPago="2026-01-31"', 'FechaPago="Canary"'),
    ],
)
def test_a_broken_invoice_fails_the_same_way_without_its_value(
    name: str, old: str, new: str
) -> None:
    source = fixture_text(name)
    assert old in source
    data = source.replace(old, new, 1).encode()
    with pytest.raises(CfdiParseError) as original:
        parse_bytes(data)

    copy = ANON.document(data)

    assert copy is not None
    with pytest.raises(CfdiParseError) as anonymized:
        parse_bytes(copy)
    assert neutral(str(anonymized.value)) == neutral(str(original.value))
    assert new.split('"')[1] not in copy.decode()
    assert INVALID in str(anonymized.value)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ('Version="4.0" Serie', 'Version="3.2" Serie'),
        ('Rfc="CACX7605101P8"', 'RFC="CACX7605101P8"'),
        ("<cfdi:Conceptos>", "<cfdi:Conceptos><cfdi:Concepto/>"),
    ],
)
def test_a_structural_failure_reproduces_with_the_same_message(old: str, new: str) -> None:
    data = fixture_text("income_pue_40.xml").replace(old, new, 1).encode()
    with pytest.raises(CfdiParseError) as original:
        parse_bytes(data)

    copy = ANON.document(data)

    assert copy is not None
    with pytest.raises(CfdiParseError) as anonymized:
        parse_bytes(copy)
    assert str(anonymized.value) == str(original.value)


def test_blank_optional_values_stay_blank_and_still_parse() -> None:
    data = fixture_text("income_pue_40.xml").replace(' Folio="101"', ' Folio="" Descuento=" "')
    original = parse_bytes(data.encode())

    copy = ANON.document(data.encode())

    assert copy is not None
    assert 'Folio="" ' in copy.decode()
    assert parse_bytes(copy).discount == original.discount


def test_documents_that_are_not_cfdi_xml_are_skipped(tmp_path: Path) -> None:
    result = run(tmp_path, FIXTURES / "invalid")

    assert result == AnonymizeResult(written=1, broken=1, skipped=2, diverged=0)
    assert [f.name for f in output_files(tmp_path)] == ["cfdi-00001.xml"]


def test_reports_copies_that_parse_differently_from_their_original(tmp_path: Path) -> None:
    folder = tmp_path / "in"
    folder.mkdir()
    source = fixture_text("income_pue_40.xml").replace(
        'SubTotal="10000.00"', 'SubTotal="10_000.00"'
    )
    (folder / "a.xml").write_text(source, encoding="utf-8")

    result = run(tmp_path, folder)

    assert result == AnonymizeResult(written=1, broken=0, skipped=0, diverged=1)


# --- output folder and command line -------------------------------------------------------


def test_refuses_an_output_folder_that_is_not_empty(tmp_path: Path) -> None:
    output = tmp_path / "out"
    output.mkdir()
    keep = output / "mine.xml"
    keep.write_text("mine", encoding="utf-8")

    with pytest.raises(OutputError):
        anonymize_paths([FIXTURES], output, ANON)

    assert [p.name for p in output.iterdir()] == ["mine.xml"]


def test_refuses_an_output_folder_inside_an_input_folder(tmp_path: Path) -> None:
    folder = tmp_path / "in"
    shutil.copytree(FIXTURES, folder)

    with pytest.raises(OutputError):
        anonymize_paths([folder], folder / "out", ANON)

    assert not (folder / "out").exists()


def test_cli_explains_what_was_done(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(KEY_VARIABLE, raising=False)

    assert main(["anonymize", str(FIXTURES), "-o", str(tmp_path / "out")]) == 0

    err = capsys.readouterr().err
    assert "anonymized 9 CFDI(s)" in err
    assert "random key" in err
    assert "1 of them fail to parse" in err
    assert "skipped 2 input(s)" in err
    assert "seal" in err
    assert "not anonymity" in err
    assert "fixtures" not in err


def test_cli_without_a_key_cannot_be_linked_between_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(KEY_VARIABLE, raising=False)
    source = FIXTURES / "income_pue_40.xml"

    main(["anonymize", str(source), "-o", str(tmp_path / "a")])
    main(["anonymize", str(source), "-o", str(tmp_path / "b")])

    first, second = (tmp_path / d / "cfdi-00001.xml" for d in "ab")
    assert first.read_bytes() != second.read_bytes()


def test_cli_with_a_key_is_consistent_between_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY_VARIABLE, KEY.decode())
    source = FIXTURES / "income_pue_40.xml"

    main(["anonymize", str(source), "-o", str(tmp_path / "a")])
    main(["anonymize", str(source), "-o", str(tmp_path / "b")])

    first, second = (tmp_path / d / "cfdi-00001.xml" for d in "ab")
    assert first.read_bytes() == second.read_bytes()


def test_cli_rejects_a_short_key_without_printing_it(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv(KEY_VARIABLE, "short-secret")

    assert main(["anonymize", str(FIXTURES), "-o", str(tmp_path / "out")]) == 1

    err = capsys.readouterr().err
    assert KEY_VARIABLE in err
    assert "short-secret" not in err
    assert not (tmp_path / "out").exists()


def test_cli_has_no_key_argument(tmp_path: Path) -> None:
    with pytest.raises(SystemExit):
        main(["anonymize", str(FIXTURES), "-o", str(tmp_path / "out"), "--key", KEY.decode()])


def test_cli_fails_on_a_non_empty_output_folder(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    output = tmp_path / "out"
    output.mkdir()
    (output / "x").write_text("x", encoding="utf-8")

    assert main(["anonymize", str(FIXTURES), "-o", str(output)]) == 1
    assert "empty" in capsys.readouterr().err
