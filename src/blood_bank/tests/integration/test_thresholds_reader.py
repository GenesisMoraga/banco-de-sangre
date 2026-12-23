"""R7: reading umbrales.json; an invalid value names the file and its field."""

import json

import pytest

from blood_bank.domain.blood import BloodGroup, Component
from blood_bank.integrations.dataset import DatasetError, Thresholds, read_thresholds
from config.paths import ORIGINAL_DATASET_DIR

STOCK = "umbral_stock_disponible_por_grupo"
ALERT = "alerta_vencimiento_dias"
VALID = {
    "componente": "globulos_rojos",
    STOCK: {"O-": 1, "O+": 2, "A+": 3, "A-": 4, "B+": 5, "B-": 6, "AB+": 7, "AB-": 0},
    ALERT: {"globulos_rojos": 2, "plasma": 9, "plaquetas": 0},
}


def write(tmp_path, content: str, encoding: str = "utf-8"):
    path = tmp_path / "umbrales.json"
    path.write_text(content, encoding=encoding)
    return path


def test_r7_reads_the_original_thresholds():
    # Values written in 02_banco_sangre/umbrales.json.
    assert read_thresholds(ORIGINAL_DATASET_DIR / "umbrales.json") == Thresholds(
        stock_by_group={
            BloodGroup.O_NEG: 10,
            BloodGroup.O_POS: 25,
            BloodGroup.A_POS: 20,
            BloodGroup.A_NEG: 8,
            BloodGroup.B_POS: 10,
            BloodGroup.B_NEG: 4,
            BloodGroup.AB_POS: 4,
            BloodGroup.AB_NEG: 2,
        },
        expiry_alert_days={Component.RED_CELLS: 3, Component.PLASMA: 3, Component.PLATELETS: 1},
    )


def test_r7_the_thresholds_are_configurable(tmp_path):
    thresholds = read_thresholds(write(tmp_path, json.dumps(VALID), encoding="utf-8-sig"))
    assert thresholds.stock_by_group[BloodGroup.AB_NEG] == 0
    assert thresholds.stock_by_group[BloodGroup.AB_POS] == 7
    assert thresholds.expiry_alert_days == {
        Component.RED_CELLS: 2,
        Component.PLASMA: 9,
        Component.PLATELETS: 0,
    }


REMOVE = object()


def changed(path: tuple[str, ...], value) -> dict:
    """VALID with the value at path replaced, or removed when value is REMOVE."""
    data = json.loads(json.dumps(VALID))
    target = data
    for key in path[:-1]:
        target = target[key]
    if value is REMOVE:
        del target[path[-1]]
    else:
        target[path[-1]] = value
    return data


@pytest.mark.parametrize(
    ("path", "value", "field"),
    [
        (("componente",), "plaquetas", "componente"),
        (("componente",), "Globulos_rojos", "componente"),
        (("componente",), REMOVE, "componente"),
        (("extra",), 1, "extra"),
        ((STOCK,), [], STOCK),
        ((STOCK, "O-"), REMOVE, f"{STOCK}.O-"),
        ((STOCK, "O"), 3, f"{STOCK}.O"),
        ((STOCK, "O-"), -1, f"{STOCK}.O-"),
        ((STOCK, "O-"), "10", f"{STOCK}.O-"),
        ((STOCK, "O-"), 10.5, f"{STOCK}.O-"),
        ((STOCK, "O-"), True, f"{STOCK}.O-"),
        ((ALERT, "plasma"), REMOVE, f"{ALERT}.plasma"),
        ((ALERT, "sangre_total"), 3, f"{ALERT}.sangre_total"),
        ((ALERT, "plaquetas"), None, f"{ALERT}.plaquetas"),
    ],
)
def test_r7_an_invalid_threshold_names_its_field(tmp_path, path, value, field):
    with pytest.raises(DatasetError) as failure:
        read_thresholds(write(tmp_path, json.dumps(changed(path, value))))
    assert (failure.value.file, failure.value.field) == ("umbrales.json", field)


@pytest.mark.parametrize("content", ["[]", '"umbrales"'])
def test_r7_the_thresholds_are_an_object(tmp_path, content):
    with pytest.raises(DatasetError, match="umbrales.json"):
        read_thresholds(write(tmp_path, content))


def test_r7_invalid_json_names_its_line(tmp_path):
    # The trailing comma, on line 2.
    with pytest.raises(DatasetError) as failure:
        read_thresholds(write(tmp_path, '{\n  "componente": "globulos_rojos",\n}'))
    assert (failure.value.file, failure.value.line) == ("umbrales.json", 2)


def test_r7_a_missing_thresholds_file_is_named(tmp_path):
    with pytest.raises(DatasetError, match="umbrales.json"):
        read_thresholds(tmp_path / "umbrales.json")
