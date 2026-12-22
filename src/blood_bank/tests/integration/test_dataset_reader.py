"""#34: reading and translating the original files; errors name the file, line and field."""

from collections import Counter
from datetime import date
from pathlib import Path

import pytest

from blood_bank.domain.blood import BloodGroup, Component
from blood_bank.domain.lifecycle import UnitStatus
from blood_bank.integrations.dataset import (
    Dataset,
    DatasetError,
    DonorRecord,
    FacilityRecord,
    UnitRecord,
    read_code_list,
    read_dataset,
)
from config.paths import ORIGINAL_DATASET_DIR

UNITS_HEADER = "unidad_id,grupo,componente,fecha_extraccion,estado\n"
DONORS_HEADER = "donante_id,grupo,fecha_ultima_donacion,diferido\n"
FACILITIES_HEADER = "codigo_deis,nombre,region_codigo,comuna_codigo,servicio_salud_codigo\n"
VALID_UNIT = "B-0001,AB-,globulos_rojos,2027-01-05,disponible\n"
VALID_DONOR = "007,AB-,2026-09-30,si\n"
VALID_FACILITY = "000123,Clínica Ñuñoa (ficticia),05,05101,07\n"

# Valid data other than the original: every component, status and deferral value, codes with
# leading zeros and a non-ASCII name.
SYNTHETIC = {
    "unidades.csv": UNITS_HEADER
    + VALID_UNIT
    + "B-0002,B+,plaquetas,2027-01-06,reservada\n"
    + "B-0003,O-,plasma,2026-03-01,transfundida\n"
    + "B-0004,A-,globulos_rojos,2026-11-30,descartada\n",
    "donantes.csv": DONORS_HEADER + VALID_DONOR + "D-2,O+,2026-01-15,no\n",
    "establecimientos.csv": FACILITIES_HEADER + VALID_FACILITY,
}
SYNTHETIC_RECORDS = Dataset(
    donors=(
        DonorRecord("007", BloodGroup.AB_NEG, date(2026, 9, 30), True),
        DonorRecord("D-2", BloodGroup.O_POS, date(2026, 1, 15), False),
    ),
    facilities=(FacilityRecord("000123", "Clínica Ñuñoa (ficticia)", "05", "05101", "07"),),
    units=(
        UnitRecord(
            "B-0001", BloodGroup.AB_NEG, Component.RED_CELLS, date(2027, 1, 5), UnitStatus.AVAILABLE
        ),
        UnitRecord(
            "B-0002", BloodGroup.B_POS, Component.PLATELETS, date(2027, 1, 6), UnitStatus.RESERVED
        ),
        UnitRecord(
            "B-0003", BloodGroup.O_NEG, Component.PLASMA, date(2026, 3, 1), UnitStatus.TRANSFUSED
        ),
        UnitRecord(
            "B-0004",
            BloodGroup.A_NEG,
            Component.RED_CELLS,
            date(2026, 11, 30),
            UnitStatus.DISCARDED,
        ),
    ),
)


def write_dataset(directory: Path, **files: str | bytes) -> Path:
    """The synthetic files, with the given ones replaced; keys use _ for the dot (unidades_csv)."""
    contents = SYNTHETIC | {name.replace("_csv", ".csv"): text for name, text in files.items()}
    for name, content in contents.items():
        data = content.encode("utf-8") if isinstance(content, str) else content
        (directory / name).write_bytes(data)
    return directory


def test_34_reads_the_original_dataset():
    dataset = read_dataset(ORIGINAL_DATASET_DIR)

    assert len(dataset.units) == 200
    assert Counter(unit.status for unit in dataset.units) == {
        UnitStatus.AVAILABLE: 126,
        UnitStatus.TRANSFUSED: 42,
        UnitStatus.DISCARDED: 18,
        UnitStatus.RESERVED: 14,
    }
    assert Counter(unit.component for unit in dataset.units) == {
        Component.RED_CELLS: 150,
        Component.PLATELETS: 30,
        Component.PLASMA: 20,
    }
    assert dataset.units[0] == UnitRecord(
        "U-1001", BloodGroup.A_POS, Component.PLASMA, date(2026, 10, 12), UnitStatus.AVAILABLE
    )
    assert len(dataset.donors) == 80
    assert sum(donor.deferred for donor in dataset.donors) == 8
    assert dataset.donors[0] == DonorRecord("D-1", BloodGroup.O_POS, date(2026, 8, 22), False)
    assert dataset.facilities == (
        FacilityRecord("999003", "Hospital Aurora (ficticio)", "13", "13101", "11"),
    )


def test_34_reads_valid_data_other_than_the_original(tmp_path):
    assert read_dataset(write_dataset(tmp_path)) == SYNTHETIC_RECORDS


def test_34_reads_files_with_a_bom_and_crlf_line_endings(tmp_path):
    files = {
        name.replace(".csv", "_csv"): "\ufeff" + text.replace("\n", "\r\n")
        for name, text in SYNTHETIC.items()
    }
    assert read_dataset(write_dataset(tmp_path, **files)) == SYNTHETIC_RECORDS


@pytest.mark.parametrize("group", ["O-", "O+", "A-", "A+", "B-", "B+", "AB-", "AB+"])
def test_34_reads_every_blood_group(tmp_path, group):
    units = UNITS_HEADER + f"B-0001,{group},globulos_rojos,2027-01-05,disponible\n"
    donors = DONORS_HEADER + f"007,{group},2026-09-30,si\n"
    dataset = read_dataset(write_dataset(tmp_path, unidades_csv=units, donantes_csv=donors))
    assert dataset.units[0].blood_group == group
    assert dataset.donors[0].blood_group == group


def test_34_a_file_with_only_its_header_has_no_records(tmp_path):
    assert read_dataset(write_dataset(tmp_path, unidades_csv=UNITS_HEADER)).units == ()


@pytest.mark.parametrize(
    ("list_file", "entries", "code", "value"),
    [
        ("tipo_identificador_v1.0.0.csv", 7, "7", "Número de Historia Clínica"),
        ("region_v1.0.0.csv", 16, "13", "Metropolitana de Santiago"),
        ("comuna_v1.0.0.csv", 346, "13101", "Santiago"),
        ("servicios_salud_v1.0.0.csv", 29, "11", "Servicio de Salud Metropolitano Central"),
    ],
)
def test_34_reads_the_official_n231_lists_in_utf8_with_bom(list_file, entries, code, value):
    codes = read_code_list(ORIGINAL_DATASET_DIR / "codigos_n231" / list_file)
    assert len(codes) == entries
    assert codes[code] == value


def test_34_n231_codes_keep_their_leading_zeros(tmp_path):
    path = tmp_path / "lista.csv"
    path.write_bytes("\ufeffCódigo;Valor\r\n01;Uno\r\n".encode())
    assert read_code_list(path) == {"01": "Uno"}


def unit_row(**values: str) -> str:
    fields = {
        "unidad_id": "B-0009",
        "grupo": "O+",
        "componente": "plasma",
        "fecha_extraccion": "2026-12-01",
        "estado": "disponible",
    } | values
    return ",".join(fields.values()) + "\n"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("estado", "perdida"),
        ("estado", "Disponible"),
        ("componente", "sangre_total"),
        ("grupo", "C+"),
        ("grupo", "o+"),
        ("fecha_extraccion", "16-12-2026"),
        ("fecha_extraccion", "2026-02-30"),
        ("fecha_extraccion", "20261201"),
        ("unidad_id", ""),
        ("unidad_id", "U" * 33),
        ("unidad_id", "   "),
        ("unidad_id", "U-\x001"),
    ],
)
def test_34_an_invalid_unit_value_names_its_file_line_and_field(tmp_path, field, value):
    units = UNITS_HEADER + VALID_UNIT + unit_row(**{field: value})
    with pytest.raises(DatasetError) as caught:
        read_dataset(write_dataset(tmp_path, unidades_csv=units))
    assert (caught.value.file, caught.value.line, caught.value.field) == (
        "unidades.csv",
        3,
        field,
    )
    assert repr(value) in str(caught.value)


@pytest.mark.parametrize(
    ("row", "field", "value"),
    [
        ("D-9,O+,2026-09-30,sí\n", "diferido", "sí"),
        ("D-9,O+,2026-09-30,yes\n", "diferido", "yes"),
        ("D-9,AB,2026-09-30,no\n", "grupo", "AB"),
        ("D-9,O+,,no\n", "fecha_ultima_donacion", ""),
    ],
)
def test_34_an_invalid_donor_value_names_its_file_line_and_field(tmp_path, row, field, value):
    donors = DONORS_HEADER + VALID_DONOR + row
    with pytest.raises(DatasetError) as caught:
        read_dataset(write_dataset(tmp_path, donantes_csv=donors))
    assert (caught.value.file, caught.value.line, caught.value.field) == (
        "donantes.csv",
        3,
        field,
    )
    assert repr(value) in str(caught.value)


@pytest.mark.parametrize(
    ("row", "field", "value"),
    [
        (",Clínica,05,05101,07\n", "codigo_deis", ""),
        ("000124,,05,05101,07\n", "nombre", ""),
        ("000124,Clínica,12345678901,05101,07\n", "region_codigo", "12345678901"),
    ],
)
def test_34_an_invalid_facility_value_names_its_file_line_and_field(tmp_path, row, field, value):
    facilities = FACILITIES_HEADER + VALID_FACILITY + row
    with pytest.raises(DatasetError) as caught:
        read_dataset(write_dataset(tmp_path, establecimientos_csv=facilities))
    assert (caught.value.file, caught.value.line, caught.value.field) == (
        "establecimientos.csv",
        3,
        field,
    )
    assert repr(value) in str(caught.value)


def test_34_a_repeated_id_names_both_lines(tmp_path):
    units = UNITS_HEADER + VALID_UNIT + unit_row() + unit_row(unidad_id="B-0001")
    with pytest.raises(DatasetError, match=r"'B-0001'.*line 2") as caught:
        read_dataset(write_dataset(tmp_path, unidades_csv=units))
    assert (caught.value.file, caught.value.line, caught.value.field) == (
        "unidades.csv",
        4,
        "unidad_id",
    )


@pytest.mark.parametrize(
    "header",
    [
        "unidad_id,grupo,componente,fecha_extraccion\n",
        "unidad_id,grupo,componente,fecha_extraccion,estado,notas\n",
        "unidad_id,grupo,componente,fecha,estado\n",
        "unidad_id,grupo,grupo,fecha_extraccion,estado\n",
        "",
    ],
)
def test_34_a_file_without_the_expected_columns_is_rejected(tmp_path, header):
    with pytest.raises(DatasetError) as caught:
        read_dataset(write_dataset(tmp_path, unidades_csv=header))
    assert (caught.value.file, caught.value.line) == ("unidades.csv", 1)


@pytest.mark.parametrize(
    "row",
    ["B-0009,O+,plasma,2026-12-01\n", "B-0009,O+,plasma,2026-12-01,disponible,extra\n"],
)
def test_34_a_record_with_another_number_of_fields_is_rejected(tmp_path, row):
    with pytest.raises(DatasetError) as caught:
        read_dataset(write_dataset(tmp_path, unidades_csv=UNITS_HEADER + VALID_UNIT + row))
    assert (caught.value.file, caught.value.line) == ("unidades.csv", 3)


@pytest.mark.parametrize("bom", ["", "\ufeff"], ids=["without BOM", "with BOM"])
@pytest.mark.parametrize(("valid_rows", "line"), [(VALID_FACILITY, 3), ("", 2)])
def test_34_text_that_is_not_utf8_names_its_line(tmp_path, bom, valid_rows, line):
    # The invalid byte opens its line: an offset off by the BOM would land on the line before.
    invalid_row = "Ñ9,Peñalolén,13,13122,13\n".encode("latin-1")
    facilities = (bom + FACILITIES_HEADER + valid_rows).encode() + invalid_row
    with pytest.raises(DatasetError) as caught:
        read_dataset(write_dataset(tmp_path, establecimientos_csv=facilities))
    assert (caught.value.file, caught.value.line) == ("establecimientos.csv", line)


@pytest.mark.parametrize(
    ("units", "line"),
    [
        (UNITS_HEADER + VALID_UNIT + '"U3"X,O+,plasma,2026-12-01,disponible\n', 3),
        (UNITS_HEADER + VALID_UNIT + 'U2,O+,plasma,2026-12-01,"disponible', 3),
        (UNITS_HEADER + 'U2,O+,plasma,2026-12-01,"disponible\n' + VALID_UNIT, 3),
        ('"unidad_id"x,grupo,componente,fecha_extraccion,estado\n' + VALID_UNIT, 1),
        (UNITS_HEADER + VALID_UNIT + "U" * 140_000 + ",O+,plasma,2026-12-01,disponible\n", 3),
    ],
    ids=[
        "text after a closing quote",
        "unclosed quote at the end",
        "unclosed quote that swallows the next line",
        "bad header",
        "huge field",
    ],
)
def test_34_malformed_csv_is_rejected_with_its_line(tmp_path, units, line):
    """H4: the permissive parser used to read "U3"X as U3X and accept an unclosed quote."""
    with pytest.raises(DatasetError) as caught:
        read_dataset(write_dataset(tmp_path, unidades_csv=units))
    assert (caught.value.file, caught.value.line) == ("unidades.csv", line)


def test_34_a_missing_file_is_named(tmp_path):
    write_dataset(tmp_path)
    (tmp_path / "donantes.csv").unlink()
    with pytest.raises(DatasetError) as caught:
        read_dataset(tmp_path)
    assert caught.value.file == "donantes.csv"
