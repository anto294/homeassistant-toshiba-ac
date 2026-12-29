"""Tests of the optional fields in the list of units, which Toshiba documents nowhere."""

from __future__ import annotations

from typing import Any

import pytest

from custom_components.toshiba_ac_link.toshiba.unit_details import UnitDetails

from .fake_toshiba import FakeToshiba

LIMITS = {
    "Auto_temp_min": "12",
    "Auto_temp_max": "1d",
    "Cool_temp_min": "12",
    "Cool_temp_max": "1D",
    "Dry_temp_min": "ff",
    "Dry_temp_max": "1d",
    "Heat_temp_min": "1e",
    "Heat_temp_max": "10",
}


def test_a_unit_without_the_fields_has_no_details() -> None:
    """The units measured so far need none of them."""
    details = UnitDetails.from_unit(FakeToshiba.unit())

    assert details == UnitDetails(field_names=tuple(sorted(FakeToshiba.unit())))


def test_the_limits_need_both_ends() -> None:
    """One end, or two in the wrong order, says nothing."""
    details = UnitDetails.from_unit(LIMITS)

    assert details.target_limits == {"AUTO": (18, 29), "COOL": (18, 29)}


@pytest.mark.parametrize(
    "bad", [None, "", "zz", "ff", "FE", "123", "-1", 5, [], {"a": 1}, True]
)
def test_an_unexpected_value_counts_as_missing(bad: Any) -> None:
    """These fields must never cost the unit itself."""
    unit = dict.fromkeys(
        (
            *LIMITS,
            "OpeMode",
            "FlapSetting",
            "Frost_protect_temp",
            "FunctionSettingsSupport",
        ),
        bad,
    )

    details = UnitDetails.from_unit(unit)

    assert details == UnitDetails(field_names=details.field_names)


def test_the_fields_of_a_commercial_unit() -> None:
    """The values are hex bytes."""
    details = UnitDetails.from_unit(
        {
            "OpeMode": "2f",
            "FlapSetting": "00",
            "Frost_protect_temp": "08",
            "FunctionSettingsSupport": {"FixGrillSupport": True},
        }
    )

    assert details.operation_modes == 0x2F
    assert not details.has_vanes
    assert details.frost_target == 8
    assert details.fix_grill_support
