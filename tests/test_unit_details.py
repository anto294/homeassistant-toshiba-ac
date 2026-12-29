"""Tests of the optional fields in the list of units, which Toshiba documents nowhere."""

from __future__ import annotations

from dataclasses import replace
from typing import Any

import pytest

from custom_components.toshiba_ac_link.toshiba.unit_details import (
    UnitDetails,
    UnitIdentity,
)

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


@pytest.mark.parametrize(
    ("value", "text"),
    [
        (" RAS-B10N4KVSG-E ", "RAS-B10N4KVSG-E"),
        ("", None),
        ("  ", None),
        ("00000000", None),
        ("ffffffff", None),
        (None, None),
        (5, None),
    ],
)
def test_a_model_that_is_only_filled_up_is_none(value, text) -> None:
    """A unit that never got its name stored reports such text."""
    identity = UnitIdentity.from_unit({"Fcu": {"model_name": value}, "Cdu": value})

    assert identity == UnitIdentity(indoor_model=text)


@pytest.mark.parametrize(
    ("timer", "left"),
    [
        ({"CountingHour": 100, "SettingHour": 250, "IsRunning": True}, 150),
        ({"CountingHour": 260, "SettingHour": 250, "IsRunning": True}, 0),
        ({"CountingHour": 100, "SettingHour": 250, "IsRunning": False}, None),
        ({"CountingHour": None, "SettingHour": 250, "IsRunning": True}, None),
        ({"CountingHour": True, "SettingHour": 250, "IsRunning": True}, None),
        ({}, None),
        (None, None),
    ],
)
def test_the_hours_of_the_filter(timer, left) -> None:
    """They only mean something while the unit counts them."""
    assert UnitDetails.from_unit({"FilterCleaning": timer}).filter_hours_left == left


@pytest.mark.parametrize(
    ("schedule", "on"),
    [
        ({"IsEnable": True, "IsOperate": True}, True),
        ({"IsEnable": True, "IsOperate": False}, False),
        ({"IsEnable": False, "IsOperate": True}, False),
        ({"IsEnable": True}, None),
        ({"IsEnable": 1, "IsOperate": 1}, None),
        (None, None),
    ],
)
def test_the_silent_night(schedule, on) -> None:
    """It is on when its schedule is set and running."""
    assert UnitDetails.from_unit({"SilentNight": schedule}).silent_night is on


def test_the_limits_need_both_ends() -> None:
    """One end, or two in the wrong order, says nothing."""
    details = UnitDetails.from_unit(LIMITS)

    assert details.target_limits == {"AUTO": (18, 29), "COOL": (18, 29)}


@pytest.mark.parametrize(
    "bad", [None, "", "zz", "ff", "FE", "123", "-1", 5, [], {"a": 1}, True, " "]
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


@pytest.mark.parametrize("filled", ["00", "01", "04", "29", "80"])
def test_a_field_that_is_filled_up_is_no_target(filled) -> None:
    """A unit must never be sent such a target."""
    details = UnitDetails.from_unit(
        dict.fromkeys((*LIMITS, "Frost_protect_temp"), filled)
    )

    assert not details.target_limits
    assert details.frost_target is None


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


def test_a_list_that_lacks_something_for_once_takes_nothing_away() -> None:
    """Only the count of the filter ends when it is not there."""
    known = UnitDetails(
        field_names=("Old",),
        identity=UnitIdentity("RAV", "1"),
        fix_grill_support=True,
        filter_hours_left=5,
        silent_night=False,
        operation_modes=0x02,
        has_vanes=False,
        target_limits={"COOL": (20, 26)},
        frost_target=8,
    )

    kept = UnitDetails(field_names=("New",)).or_else(known)
    assert kept == replace(known, field_names=("New",), filter_hours_left=None)

    # What a list does tell goes first, also if it was not known before
    told = UnitDetails(
        identity=UnitIdentity(indoor_serial="2"),
        silent_night=True,
        operation_modes=0x01,
        target_limits={"COOL": (18, 26), "HEAT": (16, 30)},
        frost_target=9,
    )
    assert told.or_else(UnitDetails()) == told
    assert told.or_else(known) == replace(
        told,
        identity=UnitIdentity(indoor_model="RAV", indoor_serial="2"),
        fix_grill_support=True,
        has_vanes=False,
    )

    # Each mode and each part of the model can be the one that it lacks
    known = told.or_else(known)
    partial = UnitDetails(target_limits={"HEAT": (17, 30)})
    assert partial.or_else(known) == replace(
        known, target_limits={"COOL": (18, 26), "HEAT": (17, 30)}
    )
