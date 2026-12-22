"""Test adapter for 02_banco_sangre/ejemplos_aceptacion.json (acceptance criteria CA1-CA7).

The original Spanish keys and values are read only in this module; the only Spanish that leaves it
is the natural-language expectations, kept verbatim and never parsed: tests assert explicit values
and pin this text. Fields named expected_* hold the expected results and every other field is an
input; the results obtained from the application never live here. The adapter applies no business
rule.

Every case is evaluated on the file's reference date. The tests that build each scenario add
what the file does not give: every request asks for one red cell unit (a single reservation is
expected), and any valid value works for the blood group of the CA4 donations and for the CA5
request and its stock, because the expected outcome does not depend on them.
"""

import json
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from config.paths import ORIGINAL_DATASET_DIR

# Always the original examples, whatever DATASET_DIR says: they are the expected results.
EXAMPLES_PATH = ORIGINAL_DATASET_DIR / "ejemplos_aceptacion.json"

_RED_CELLS = "globulos_rojos"
_AVAILABLE = "disponible"


@dataclass(frozen=True)
class StockUnit:
    """An available red cell unit in stock (CA1-CA3)."""

    unit_id: str
    blood_group: str
    expires_on: date


@dataclass(frozen=True)
class ReservationExample:
    """CA1 and CA2: a recipient asks for red cells and one unit is reserved."""

    recipient_blood_group: str
    units: tuple[StockUnit, ...]
    expected_reserved_unit_id: str
    expected_last_resort_unit_id: str | None = None


@dataclass(frozen=True)
class RejectionExample:
    """CA3: no unit in stock is compatible with the recipient."""

    recipient_blood_group: str
    units: tuple[StockUnit, ...]
    expected_text: str


@dataclass(frozen=True)
class ShelfLifeExample:
    """CA4: registered donations and their expected expiry and alert."""

    red_cells_collected_on: date
    expected_red_cells_expires_on: date
    platelets_collected_on: date
    expected_platelets_expires_on: date
    expected_platelets_alert_text: str


@dataclass(frozen=True)
class RetryExample:
    """CA5: the same request submitted several times."""

    request_id: str
    submissions: int
    expected_reservations: int


@dataclass(frozen=True)
class ExpiredUnitExample:
    """CA6: a request that could only be served by an expired unit."""

    unit_id: str
    blood_group: str
    collected_on: date
    recipient_blood_group: str
    expected_text: str


@dataclass(frozen=True)
class DonorExample:
    """A donor of CA7."""

    donor_id: str
    last_donation_on: date
    deferred: bool


@dataclass(frozen=True)
class DonorCallExample:
    """CA7: donors of a blood group in alert and the ones expected to be eligible."""

    blood_group: str
    donors: tuple[DonorExample, ...]
    expected_eligible_donor_ids: tuple[str, ...]


@dataclass(frozen=True)
class AcceptanceExamples:
    """All the examples, evaluated on the reference date."""

    reference_date: date
    ca1: ReservationExample
    ca2: ReservationExample
    ca3: RejectionExample
    ca4: ShelfLifeExample
    ca5: RetryExample
    ca6: ExpiredUnitExample
    ca7: DonorCallExample


def load_acceptance_examples(path: Path = EXAMPLES_PATH) -> AcceptanceExamples:
    """Read the acceptance examples file into English, typed examples."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    ca1, ca2, ca3, ca4, ca5, ca6, ca7 = (raw[f"CA{number}"] for number in range(1, 8))
    expired_unit = _available_red_cell_unit(ca6["unidad"])
    return AcceptanceExamples(
        reference_date=date.fromisoformat(raw["fecha_referencia"]),
        ca1=ReservationExample(
            recipient_blood_group=ca1["receptor"],
            units=_stock_units(ca1["unidades"]),
            expected_reserved_unit_id=ca1["esperado_reserva"],
        ),
        ca2=ReservationExample(
            recipient_blood_group=ca2["receptor"],
            units=_stock_units(ca2["unidades"]),
            expected_reserved_unit_id=ca2["esperado_reserva"],
            expected_last_resort_unit_id=ca2["queda_para_el_final"],
        ),
        ca3=RejectionExample(
            recipient_blood_group=ca3["receptor"],
            units=_stock_units(ca3["unidades"]),
            expected_text=ca3["esperado"],
        ),
        ca4=ShelfLifeExample(
            red_cells_collected_on=date.fromisoformat(ca4["glóbulos_rojos_extraidos"]),
            expected_red_cells_expires_on=date.fromisoformat(ca4["esperado_vence"]),
            platelets_collected_on=date.fromisoformat(ca4["plaquetas_extraidas"]),
            expected_platelets_expires_on=date.fromisoformat(ca4["plaquetas_esperado_vence"]),
            expected_platelets_alert_text=ca4["esperado_alerta_plaquetas_en_fecha_referencia"],
        ),
        ca5=RetryExample(
            request_id=ca5["request_id"],
            submissions=ca5["enviada_veces"],
            expected_reservations=ca5["esperado_reservas"],
        ),
        ca6=ExpiredUnitExample(
            unit_id=expired_unit["unidad_id"],
            blood_group=expired_unit["grupo"],
            collected_on=date.fromisoformat(expired_unit["fecha_extraccion"]),
            # Assumption: the recipient has the unit's own group, so only expiry can block it.
            recipient_blood_group=expired_unit["grupo"],
            expected_text=ca6["esperado"],
        ),
        ca7=DonorCallExample(
            # Assumption: the CA7 note and donantes.csv put both donors in O-, the group in alert.
            blood_group="O-",
            donors=tuple(
                DonorExample(
                    donor_id=donor["donante_id"],
                    last_donation_on=date.fromisoformat(donor["ultima_donacion"]),
                    # Assumption: not deferred, as in donantes.csv; the JSON does not say.
                    deferred=False,
                )
                for donor in ca7["donantes"]
            ),
            expected_eligible_donor_ids=tuple(ca7["esperado_elegibles"]),
        ),
    )


def _stock_units(raw_units: list[dict[str, str]]) -> tuple[StockUnit, ...]:
    return tuple(
        StockUnit(
            unit_id=unit["unidad_id"],
            blood_group=unit["grupo"],
            expires_on=date.fromisoformat(unit["vence"]),
        )
        for unit in map(_available_red_cell_unit, raw_units)
    )


def _available_red_cell_unit(raw_unit: dict[str, str]) -> dict[str, str]:
    """Check a unit of CA1-CA3 or CA6 against the assumption that drops component and status.

    CA2 and CA3 omit both: assumed an available red cell unit, because the statement only defines
    compatibility and reservation for red cells and CA3 says the units are available. CA1 and CA6
    state them, so they must match.
    """
    stated = (raw_unit.get("componente", _RED_CELLS), raw_unit.get("estado", _AVAILABLE))
    if stated != (_RED_CELLS, _AVAILABLE):
        raise ValueError(f"Unit {raw_unit['unidad_id']} is not an available red cell unit.")
    return raw_unit
