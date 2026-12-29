"""Tests of the state encoding and the features, which need no Home Assistant."""

from __future__ import annotations

from unittest.mock import patch

import pytest

from custom_components.toshiba_ac_link.toshiba import fcu_state
from custom_components.toshiba_ac_link.toshiba.features import ToshibaAcFeatures
from custom_components.toshiba_ac_link.toshiba.fcu_state import ToshibaAcFcuState
from custom_components.toshiba_ac_link.toshiba.properties import (
    ToshibaAcAirPureIon,
    ToshibaAcFanMode,
    ToshibaAcHorizontalSwingMode,
    ToshibaAcMeritA,
    ToshibaAcMeritB,
    ToshibaAcMode,
    ToshibaAcPowerSelection,
    ToshibaAcSelfCleaning,
    ToshibaAcStatus,
    ToshibaAcSwingMode,
    ToshibaAcVerticalSwingMode,
    ToshibaAcWirelessLed,
)

from .fake_toshiba import RUNNING_STATE

SETTINGS = [
    ("ac_status", ToshibaAcStatus),
    ("ac_mode", ToshibaAcMode),
    ("ac_fan_mode", ToshibaAcFanMode),
    ("ac_swing_mode", ToshibaAcSwingMode),
    ("ac_power_selection", ToshibaAcPowerSelection),
    ("ac_merit_b", ToshibaAcMeritB),
    ("ac_merit_a", ToshibaAcMeritA),
    ("ac_air_pure_ion", ToshibaAcAirPureIon),
    ("ac_self_cleaning", ToshibaAcSelfCleaning),
    ("ac_wireless_led", ToshibaAcWirelessLed),
]


@pytest.mark.parametrize(
    ("name", "value"),
    [(name, value) for name, enum in SETTINGS for value in enum],
    ids=lambda item: getattr(item, "name", item),
)
def test_every_value_survives_the_wire_format(name, value) -> None:
    """A value that does not come back would be a wrong command or a wrong state."""
    state = ToshibaAcFcuState()
    setattr(state, name, value)

    assert getattr(ToshibaAcFcuState.from_hex_state(state.encode()), name) is value


@pytest.mark.parametrize(
    ("name", "offset"),
    [
        ("ac_status", 0),
        ("ac_mode", 2),
        ("ac_fan_mode", 6),
        ("ac_power_selection", 10),
        ("ac_air_pure_ion", 14),
    ],
)
def test_a_byte_that_is_not_known_decodes_to_none(name, offset) -> None:
    """Toshiba keeps adding values for new hardware, and they must not raise."""
    hex_state = "ff" * 19
    hex_state = hex_state[:offset] + "7b" + hex_state[offset + 2 :]

    assert getattr(ToshibaAcFcuState.from_hex_state(hex_state), name).name == "NONE"


def test_an_empty_state_means_nothing_to_change() -> None:
    """The fields that a command does not set are all ff."""
    assert ToshibaAcFcuState().encode() == "ff" * 19


def test_a_partial_state_changes_only_its_own_fields() -> None:
    """A push has ff in the fields that did not change."""
    state = ToshibaAcFcuState.from_hex_state(RUNNING_STATE)

    assert state.update("ffff14" + "ff" * 19) is True
    assert state.ac_temperature == 20
    assert state.ac_status is ToshibaAcStatus.ON
    assert state.ac_mode is ToshibaAcMode.COOL

    assert state.update("ffff14" + "ff" * 19) is False


@pytest.mark.parametrize(
    ("given", "sent"),
    [
        (21, 21),
        (21.4, 21),
        (21.5, 22),
        (22.5, 23),
        (21.999999, 22),
        (-1, -1),
        (-2.5, -3),
    ],
)
def test_temperatures_round_half_up_to_whole_degrees(given, sent) -> None:
    """Home Assistant sends floats, and the wire only has whole degrees."""
    state = ToshibaAcFcuState()
    state.ac_temperature = given

    assert ToshibaAcFcuState.from_hex_state(state.encode()).ac_temperature == sent


def test_a_temperature_can_be_absent() -> None:
    """None is what a state without this field decodes to."""
    state = ToshibaAcFcuState()
    state.ac_temperature = None

    assert state.ac_temperature is None


def test_both_vanes_are_encoded_independently() -> None:
    """Newer units report each vane on its own, in the swing byte."""
    state = ToshibaAcFcuState()
    state.set_ac_independent_swing(
        ToshibaAcVerticalSwingMode.FIXED_2, ToshibaAcHorizontalSwingMode.SWING
    )

    decoded = ToshibaAcFcuState.from_hex_state(state.encode())
    assert decoded.uses_independent_swing
    assert decoded.ac_vertical_swing_mode is ToshibaAcVerticalSwingMode.FIXED_2
    assert decoded.ac_horizontal_swing_mode is ToshibaAcHorizontalSwingMode.SWING
    assert "Vertical" in str(decoded) or "vertical" in str(decoded)


@pytest.mark.parametrize(
    ("vertical", "horizontal", "legacy"),
    [
        (
            ToshibaAcVerticalSwingMode.SWING,
            ToshibaAcHorizontalSwingMode.SWING,
            ToshibaAcSwingMode.SWING_VERTICAL_AND_HORIZONTAL,
        ),
        (
            ToshibaAcVerticalSwingMode.SWING,
            ToshibaAcHorizontalSwingMode.NONE,
            ToshibaAcSwingMode.SWING_VERTICAL,
        ),
        (
            ToshibaAcVerticalSwingMode.NONE,
            ToshibaAcHorizontalSwingMode.SWING,
            ToshibaAcSwingMode.SWING_HORIZONTAL,
        ),
        (
            ToshibaAcVerticalSwingMode.FIXED_3,
            ToshibaAcHorizontalSwingMode.NONE,
            ToshibaAcSwingMode.FIXED_3,
        ),
        (
            ToshibaAcVerticalSwingMode.NONE,
            ToshibaAcHorizontalSwingMode.NONE,
            ToshibaAcSwingMode.OFF,
        ),
    ],
)
def test_independent_vanes_also_read_as_a_preset(vertical, horizontal, legacy) -> None:
    """The swing list of the climate entity still shows one of its presets."""
    state = ToshibaAcFcuState()
    state.set_ac_independent_swing(vertical, horizontal)

    assert state.ac_swing_mode is legacy


@pytest.mark.parametrize(
    ("legacy", "vertical", "horizontal"),
    [
        (
            ToshibaAcSwingMode.SWING_VERTICAL,
            ToshibaAcVerticalSwingMode.SWING,
            ToshibaAcHorizontalSwingMode.NONE,
        ),
        (
            ToshibaAcSwingMode.SWING_HORIZONTAL,
            ToshibaAcVerticalSwingMode.NONE,
            ToshibaAcHorizontalSwingMode.SWING,
        ),
    ],
)
def test_a_preset_also_reads_as_vanes(legacy, vertical, horizontal) -> None:
    """A unit that got a preset command reports the legacy byte again."""
    state = ToshibaAcFcuState()
    state.ac_swing_mode = legacy

    assert not state.uses_independent_swing
    assert state.ac_vertical_swing_mode is vertical
    assert state.ac_horizontal_swing_mode is horizontal


@pytest.mark.parametrize("position", [1, 2, 3, 4, 5])
def test_the_older_bytes_of_a_fixed_horizontal_vane(position, caplog) -> None:
    """The app knows 61 to 65 besides the encoding with both vanes in one byte."""
    state = ToshibaAcFcuState.from_hex_state("ff" * 4 + f"6{position}" + "ff" * 14)

    fixed = ToshibaAcHorizontalSwingMode[f"FIXED_{position}"]
    assert state.ac_horizontal_swing_mode is fixed
    assert state.ac_vertical_swing_mode is ToshibaAcVerticalSwingMode.NONE
    assert state.ac_swing_mode is ToshibaAcSwingMode.OFF
    assert not state.uses_independent_swing
    assert not caplog.records


def self_cleaning_byte(value: int) -> str:
    """Return a state in which only the byte of the self cleaning is set."""
    return "ff" * 14 + f"{value:02x}" + "ff" * 4


@pytest.mark.parametrize(
    ("byte", "cleaning"),
    [
        (0x10, ToshibaAcSelfCleaning.OFF),
        (0x11, ToshibaAcSelfCleaning.OFF),
        (0x12, ToshibaAcSelfCleaning.OFF),
        (0x18, ToshibaAcSelfCleaning.ON),
        (0x19, ToshibaAcSelfCleaning.ON),
        (0x1B, ToshibaAcSelfCleaning.ON),
        # The defrost bits alone, no data, and bits that no app version uses
        (0x01, ToshibaAcSelfCleaning.NONE),
        (0xFF, ToshibaAcSelfCleaning.NONE),
        (0xFE, ToshibaAcSelfCleaning.NONE),
    ],
)
def test_defrost_bits_do_not_hide_the_self_cleaning(byte, cleaning) -> None:
    """A unit with strong defrost on reports 11 or 19, not 10 or 18."""
    state = ToshibaAcFcuState.from_hex_state(self_cleaning_byte(byte))

    assert state.ac_self_cleaning is cleaning


@pytest.mark.parametrize("before", [0x10, 0x18])
def test_a_defrost_command_does_not_hide_the_function(before) -> None:
    """The app sends the defrost bits alone, and its command comes back as it is.

    It takes them for a unit that does not clean itself.
    """
    state = ToshibaAcFcuState.from_hex_state(self_cleaning_byte(before))

    assert state.update(self_cleaning_byte(0x01))
    assert state.ac_self_cleaning is ToshibaAcSelfCleaning.OFF
    assert not state.update(self_cleaning_byte(0x01))
    assert not state.update(self_cleaning_byte(0x11))

    assert state.update(self_cleaning_byte(0x19))
    assert state.ac_self_cleaning is ToshibaAcSelfCleaning.ON


@pytest.mark.parametrize("byte", [0x0F, 0xFE, 0x7B])
def test_a_byte_without_a_meaning_keeps_the_self_cleaning(byte) -> None:
    """It must not take the function away until the next full state."""
    state = ToshibaAcFcuState.from_hex_state(self_cleaning_byte(0x18))

    assert not state.update(self_cleaning_byte(byte))
    assert state.ac_self_cleaning is ToshibaAcSelfCleaning.ON


def test_a_defrost_command_does_not_make_up_the_function() -> None:
    """A unit that never told about a self cleaning may not have it."""
    state = ToshibaAcFcuState()

    state.update(self_cleaning_byte(0x01))
    state.update(self_cleaning_byte(0x00))

    assert state.ac_self_cleaning is ToshibaAcSelfCleaning.NONE


def fault_byte(value: int) -> str:
    """Return a state in which only the fault code is set."""
    return "ff" * 10 + f"{value:02x}" + "ff" * 8


@pytest.mark.parametrize(
    ("byte", "fault"),
    [(0xFF, None), (0xFE, 0), (0x00, 0), (0x0F, 0x0F), (0x1C, 0x1C)],
)
def test_the_fault_code(byte, fault) -> None:
    """A unit without a fault reports 00 or fe, and a partial state ff."""
    state = ToshibaAcFcuState.from_hex_state(fault_byte(0x00))

    assert ToshibaAcFcuState.from_hex_state(fault_byte(byte)).ac_fault == fault
    assert state.update(fault_byte(byte)) is (byte not in (0x00, 0xFF))
    assert state.ac_fault == (fault or 0)
    # A restart reads the state that this wrote
    assert ToshibaAcFcuState.from_hex_state(state.encode()).ac_fault == state.ac_fault


@pytest.mark.parametrize(("before", "after"), [(0x0F, 0), (0xFE, 0), (0xFF, None)])
def test_a_whole_state_without_a_code_ends_a_fault(before, after) -> None:
    """The app reads it as no fault, and it does not make up that a unit tells one."""
    state = ToshibaAcFcuState.from_hex_state(fault_byte(before))

    assert state.update(fault_byte(0xFF), is_whole=True) is (before == 0x0F)
    assert state.ac_fault == after


def test_a_state_can_be_described_for_the_log() -> None:
    """The text names the values."""
    text = str(ToshibaAcFcuState.from_hex_state(RUNNING_STATE))

    assert "ON" in text and "COOL" in text and "18" in text


def test_the_merit_string_of_the_tested_model_2_units() -> None:
    """2c00: 8 °C, fireplace and silent, without purifier or energy."""
    features = ToshibaAcFeatures.from_merit_string_and_model("2c00", "2")

    assert ToshibaAcMeritA.HEATING_8C in features.ac_merit_a
    assert ToshibaAcMeritA.CDU_SILENT_1 in features.ac_merit_a
    assert ToshibaAcMeritB.FIREPLACE_1 in features.ac_merit_b
    assert ToshibaAcAirPureIon.ON not in features.ac_air_pure_ion
    assert features.ac_energy_report is False
    assert "Supported AC modes" in str(features)


def test_the_merit_string_of_the_tested_model_3_units() -> None:
    """2c03 adds the energy report and fixed vane positions."""
    features = ToshibaAcFeatures.from_merit_string_and_model("2c03", "3")

    assert features.ac_energy_report is True
    assert ToshibaAcSwingMode.FIXED_1 in features.ac_swing_mode
    assert ToshibaAcSwingMode.HADA not in features.ac_swing_mode


def test_a_merit_string_can_add_the_other_functions() -> None:
    """Bits that the tested units do not have."""
    features = ToshibaAcFeatures.from_merit_string_and_model("d300", "2")

    assert ToshibaAcMeritA.FLOOR in features.ac_merit_a
    assert ToshibaAcAirPureIon.ON in features.ac_air_pure_ion
    assert ToshibaAcSwingMode.SWING_HORIZONTAL in features.ac_swing_mode


@pytest.mark.parametrize(
    ("merit", "model", "declared"),
    [
        ("7c07", "3", True),
        ("2c04", "2", True),
        ("7c03", "3", False),
        ("7c02", "3", False),
        ("2c00", "2", False),
        # A Mirai only has the basic functions, whatever its bits say
        ("0004", "1", False),
    ],
)
def test_hada_has_a_merit_bit(merit, model, declared) -> None:
    """Without it, the mode only appeared after someone used it from the remote."""
    features = ToshibaAcFeatures.from_merit_string_and_model(merit, model)

    assert (ToshibaAcSwingMode.HADA in features.ac_swing_mode) is declared


def names(values: list) -> set[str]:
    """Return the names of the values, without the one for no data."""
    return {value.name for value in values if value.name != "NONE"}


def test_a_commercial_unit_reads_its_merit_string_in_another_way() -> None:
    """By the home units' rules, this one could only heat."""
    features = ToshibaAcFeatures.from_merit_string_and_model("01a3", "5", 0x2B)

    assert names(features.ac_mode) == {"AUTO", "COOL", "HEAT", "FAN"}
    assert names(features.ac_fan_mode) == {
        "AUTO",
        "LOW",
        "MEDIUM_LOW",
        "MEDIUM",
        "MEDIUM_HIGH",
        "HIGH",
    }
    assert names(features.ac_swing_mode) == {"OFF", "SWING_VERTICAL"}
    assert names(features.ac_power_selection) == {"POWER_50", "POWER_75", "POWER_100"}
    assert names(features.ac_merit_a) == {"OFF", "HEATING_8C"}
    assert names(features.ac_air_pure_ion) == {"OFF", "ON"}
    assert features.ac_energy_report


@pytest.mark.parametrize("operation_modes", [None, 0, 0x40, 0x90])
def test_a_commercial_unit_can_lack_almost_everything(operation_modes) -> None:
    """Without the field for its modes, all of them can be chosen."""
    features = ToshibaAcFeatures.from_merit_string_and_model(
        "0000", "6", operation_modes, has_vanes=False
    )

    assert names(features.ac_mode) == {"AUTO", "COOL", "HEAT", "DRY", "FAN"}
    assert names(features.ac_fan_mode) == {"AUTO", "LOW", "MEDIUM", "HIGH"}
    assert not names(features.ac_swing_mode)
    assert not names(features.ac_power_selection)
    assert names(features.ac_merit_a) == {"OFF"}
    assert names(features.ac_air_pure_ion) == {"OFF"}
    assert not features.ac_energy_report


def test_a_short_merit_string_is_filled_up() -> None:
    """Older units can report fewer characters."""
    assert ToshibaAcFeatures.from_merit_string_and_model("2c", "2").ac_mode


@pytest.mark.parametrize(
    ("mode", "allowed"),
    [
        (ToshibaAcMode.HEAT, True),
        (ToshibaAcMode.COOL, False),
        (ToshibaAcMode.NONE, True),
    ],
)
def test_functions_depend_on_the_mode(mode, allowed) -> None:
    """8 °C only heats, and a mode that is not known disables nothing."""
    features = ToshibaAcFeatures.from_merit_string_and_model("2c00", "2")

    assert (ToshibaAcMeritA.HEATING_8C in features.for_ac_mode(mode).ac_merit_a) is (
        allowed
    )


def test_an_unknown_byte_is_logged_once_per_value(caplog) -> None:
    """A property is read many times per update, and each read used to log again."""

    def warnings() -> list[str]:
        return [r.getMessage() for r in caplog.records if "Unknown" in r.getMessage()]

    with patch.object(fcu_state, "_REPORTED_UNKNOWN", set()):
        state = ToshibaAcFcuState.from_hex_state("3046" + RUNNING_STATE[4:])
        for _ in range(5):
            assert state.ac_mode is ToshibaAcMode.NONE
        assert len(warnings()) == 1
        assert "AcMode value 0x46" in warnings()[0]

        # Another value is news, and so is the same value of another field
        state.update("3047" + "ff" * 17)
        for _ in range(5):
            assert state.ac_mode is ToshibaAcMode.NONE
        assert len(warnings()) == 2
        assert "AcMode value 0x47" in warnings()[1]

        state.update("46" + "ff" * 18)
        for _ in range(5):
            assert state.ac_status is ToshibaAcStatus.NONE
        assert len(warnings()) == 3
        assert "AcStatus value 0x46" in warnings()[2]
