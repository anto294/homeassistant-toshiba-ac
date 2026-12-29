"""Tests that the platforms load on a real core and control the unit correctly."""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import MagicMock, patch

from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers import entity_registry as er
import pytest
from custom_components.toshiba_ac_link.toshiba.properties import (
    ToshibaAcAirPureIon,
    ToshibaAcHorizontalSwingMode,
    ToshibaAcMeritA,
    ToshibaAcMeritB,
    ToshibaAcMode,
    ToshibaAcSelfCleaning,
    ToshibaAcStatus,
    ToshibaAcSwingMode,
    ToshibaAcVerticalSwingMode,
    ToshibaAcWirelessLed,
)

from custom_components.toshiba_ac_link.climate import ToshibaClimate
from custom_components.toshiba_ac_link.const import DOMAIN
from custom_components.toshiba_ac_link.select import (
    ToshibaAcEnumSelectDescription,
    ToshibaAcSelectDescription,
)
from custom_components.toshiba_ac_link.switch import (
    ToshibaAcEnumSwitchDescription,
    ToshibaAcSwitchDescription,
)
from custom_components.toshiba_ac_link.toshiba.features import ToshibaAcFeatures
from custom_components.toshiba_ac_link.toshiba.heartbeat import ToshibaAcHeartbeat

from .conftest import async_add_entry, make_device, make_manager


def test_all_platforms_create_entities(run_in_hass) -> None:
    """A typical unit gets its entities, with ids built from the device name."""

    async def scenario(hass: HomeAssistant) -> None:
        await async_add_entry(hass, make_manager())

        state = hass.states.get("climate.living_room")
        assert state is not None
        assert state.state == "heat"
        assert state.attributes["temperature"] == 21
        assert state.attributes["current_temperature"] == 20

        assert hass.states.get("sensor.living_room_outdoor_temperature").state == "7"
        assert hass.states.get("binary_sensor.living_room_self_cleaning").state == "off"
        assert hass.states.get("switch.living_room_wireless_led").state == "on"
        assert hass.states.get("switch.living_room_eco_mode").state == "off"
        assert hass.states.get("select.living_room_fireplace_mode") is not None
        assert (
            hass.states.get("sensor.living_room_energy_consumption").state == "unknown"
        )

        registry = er.async_get(hass)
        entry = registry.async_get("climate.living_room")
        assert entry.unique_id == "unit-1_climate"
        assert entry.platform == DOMAIN

    run_in_hass(scenario)


def test_unsupported_functions_create_no_entities(run_in_hass) -> None:
    """A unit without the LED or self cleaning does not get their entities."""

    async def scenario(hass: HomeAssistant) -> None:
        device = make_device(
            ac_wireless_led=ToshibaAcWirelessLed.NONE,
            ac_self_cleaning=ToshibaAcSelfCleaning.NONE,
        )
        device.supported.ac_energy_report = False
        await async_add_entry(hass, make_manager([device]))

        assert hass.states.get("switch.living_room_wireless_led") is None
        assert hass.states.get("binary_sensor.living_room_self_cleaning") is None
        assert hass.states.get("sensor.living_room_energy_consumption") is None

    run_in_hass(scenario)


def test_outdoor_temperature_unavailable_without_a_value(run_in_hass) -> None:
    """The outdoor unit reports nothing while it is off."""

    async def scenario(hass: HomeAssistant) -> None:
        device = make_device(ac_outdoor_temperature=None)
        await async_add_entry(hass, make_manager([device]))

        state = hass.states.get("sensor.living_room_outdoor_temperature")
        assert state.state == "unavailable"

    run_in_hass(scenario)


def test_wireless_led_works_while_the_ac_is_off(run_in_hass) -> None:
    """Unlike the other switches, the LED does not need a running unit."""

    async def scenario(hass: HomeAssistant) -> None:
        device = make_device(ac_status=ToshibaAcStatus.OFF)
        await async_add_entry(hass, make_manager([device]))

        assert hass.states.get("switch.living_room_eco_mode").state == "unavailable"
        assert hass.states.get("switch.living_room_wireless_led").state == "on"

        await hass.services.async_call(
            "switch",
            "turn_off",
            {"entity_id": "switch.living_room_wireless_led"},
            blocking=True,
        )
        device.set_ac_wireless_led.assert_awaited_once_with(ToshibaAcWirelessLed.OFF)

    run_in_hass(scenario)


def test_energy_read_when_added(run_in_hass) -> None:
    """A value fetched before the entity subscribed is not lost for an hour."""

    async def scenario(hass: HomeAssistant) -> None:
        device = make_device()
        device.ac_energy_consumption = MagicMock(energy_wh=1234.0, since=None)
        await async_add_entry(hass, make_manager([device]))

        state = hass.states.get("sensor.living_room_energy_consumption")
        assert state.state == "1234.0"

    run_in_hass(scenario)


def test_a_new_entity_id_keeps_the_subscriptions(run_in_hass) -> None:
    """Home Assistant changes an entity ID in place, without adding the entity again.

    A class that unsubscribes in async_will_remove_from_hass must opt in, or each
    rename would remove and add the entity. Here nothing unsubscribes, and the
    next update reaches the entity under its new ID.
    """

    async def scenario(hass: HomeAssistant) -> None:
        device = make_device()
        await async_add_entry(hass, make_manager([device]))
        registry = er.async_get(hass)
        renamed = {
            "climate.living_room": "climate.lounge",
            "switch.living_room_eco_mode": "switch.lounge_eco",
            "select.living_room_fireplace_mode": "select.lounge_fireplace",
            "sensor.living_room_outdoor_temperature": "sensor.lounge_outdoor",
            "sensor.living_room_energy_consumption": "sensor.lounge_energy",
            "binary_sensor.living_room_self_cleaning": "binary_sensor.lounge_cleaning",
        }

        for old, new in renamed.items():
            registry.async_update_entity(old, new_entity_id=new)
        await hass.async_block_till_done()

        for old, new in renamed.items():
            assert hass.states.get(old) is None
            assert hass.states.get(new) is not None
        device.on_state_changed_callback.remove.assert_not_called()
        device.on_energy_consumption_changed_callback.remove.assert_not_called()

        device.ac_temperature = 24
        for call in device.on_state_changed_callback.add.call_args_list:
            call.args[0](device)
        device.ac_energy_consumption = MagicMock(energy_wh=500.0, since=None)
        for call in device.on_energy_consumption_changed_callback.add.call_args_list:
            await call.args[0](device)

        assert hass.states.get("climate.lounge").attributes["temperature"] == 24
        assert hass.states.get("sensor.lounge_energy").state == "500.0"

    run_in_hass(scenario)


HEARTBEAT_SENSORS = {
    "sensor.living_room_indoor_fan_speed": ("indoor_fan_speed", "800", "rpm"),
    "sensor.living_room_indoor_coil_temperature": (
        "indoor_coil_temperature",
        "41",
        "°C",
    ),
    "sensor.living_room_compressor_frequency": ("compressor_frequency", "0", "Hz"),
    "sensor.living_room_compressor_current": ("compressor_current", "unknown", None),
    "sensor.living_room_discharge_temperature": ("discharge_temperature", "68", "°C"),
    "sensor.living_room_suction_temperature": ("suction_temperature", "-3", "°C"),
    "sensor.living_room_outdoor_coil_temperature": (
        "outdoor_coil_temperature",
        "1",
        "°C",
    ),
}


def test_heartbeat_sensors_start_disabled_and_show_each_heartbeat(
    run_in_hass,
) -> None:
    """Diagnostic values that few need, unknown until the unit sends them."""

    async def scenario(hass: HomeAssistant) -> None:
        device = make_device()
        manager = make_manager([device])
        with patch(
            "custom_components.toshiba_ac_link.ToshibaAcDeviceManager",
            return_value=manager,
        ):
            entry = await async_add_entry(hass, manager)
            registry = er.async_get(hass)
            for entity_id, (key, _, _) in HEARTBEAT_SENSORS.items():
                entity = registry.async_get(entity_id)
                assert entity.disabled_by is er.RegistryEntryDisabler.INTEGRATION
                assert entity.entity_category is EntityCategory.DIAGNOSTIC
                assert entity.unique_id == f"unit-1_{key}"
                assert hass.states.get(entity_id) is None
                registry.async_update_entity(entity_id, disabled_by=None)
            await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()

            for entity_id in HEARTBEAT_SENSORS:
                assert hass.states.get(entity_id).state == "unknown"

            device.ac_heartbeat = ToshibaAcHeartbeat(
                received_at=datetime.now(UTC),
                indoor_fan_speed=800,
                indoor_coil_temperature=41,
                compressor_frequency=0,
                discharge_temperature=68,
                suction_temperature=-3,
                outdoor_coil_temperature=1,
            )
            for call in device.on_heartbeat_callback.add.call_args_list:
                call.args[0](device)

            for entity_id, (_, value, unit) in HEARTBEAT_SENSORS.items():
                state = hass.states.get(entity_id)
                assert state.state == value
                assert state.attributes.get("unit_of_measurement") == unit

            # A new entity ID keeps the subscription, as for the other entities
            registry.async_update_entity(
                "sensor.living_room_indoor_fan_speed",
                new_entity_id="sensor.lounge_fan",
            )
            await hass.async_block_till_done()
            device.on_heartbeat_callback.remove.assert_not_called()
            assert hass.states.get("sensor.lounge_fan").state == "800"

            await hass.config_entries.async_unload(entry.entry_id)
            await hass.async_block_till_done()
            assert device.on_heartbeat_callback.remove.call_count == len(
                HEARTBEAT_SENSORS
            )

    run_in_hass(scenario)


def test_self_cleaning_ac_shows_as_off(run_in_hass) -> None:
    """A cleaning unit reports ON, but the user turned it off."""

    async def scenario(hass: HomeAssistant) -> None:
        device = make_device(ac_self_cleaning=ToshibaAcSelfCleaning.ON)
        await async_add_entry(hass, make_manager([device]))

        assert hass.states.get("climate.living_room").state == "off"
        assert hass.states.get("binary_sensor.living_room_self_cleaning").state == "on"

    run_in_hass(scenario)


@pytest.mark.parametrize(
    ("model_id", "merit", "minimum", "maximum"),
    [
        ("2", ToshibaAcMeritA.OFF, 17, 30),
        ("3", ToshibaAcMeritA.OFF, 17, 30),
        ("2", ToshibaAcMeritA.HEATING_8C, 5, 13),
        ("3", ToshibaAcMeritA.HEATING_8C, 5, 16),
    ],
)
async def test_temperature_range(model_id, merit, minimum, maximum) -> None:
    """The limits depend on frost protection and on the model."""
    device = make_device(ac_model_id=model_id, ac_merit_a=merit)
    climate = ToshibaClimate(device)

    assert (climate.min_temp, climate.max_temp) == (minimum, maximum)

    await climate.async_set_temperature(temperature=99)
    device.set_ac_temperature.assert_awaited_once_with(maximum)

    device.set_ac_temperature.reset_mock()
    await climate.async_set_temperature(temperature=1)
    device.set_ac_temperature.assert_awaited_once_with(minimum)


@pytest.mark.parametrize(
    ("name", "vertical"),
    [
        ("Off", ToshibaAcVerticalSwingMode.NONE),
        ("Fixed 2", ToshibaAcVerticalSwingMode.FIXED_2),
        ("Swing Vertical", ToshibaAcVerticalSwingMode.SWING),
    ],
)
async def test_vertical_swing_keeps_horizontal_on_independent_units(
    name, vertical
) -> None:
    """The legacy preset would reset the horizontal vane."""
    device = make_device(supports_independent_swing=True)

    await ToshibaClimate(device).async_set_swing_mode(name)

    device.set_ac_vertical_swing_mode.assert_awaited_once_with(vertical)
    device.set_ac_swing_mode.assert_not_awaited()


async def test_combined_swing_preset_stays_legacy() -> None:
    """A preset that describes both vanes has no per-axis equivalent."""
    device = make_device(supports_independent_swing=True)

    await ToshibaClimate(device).async_set_swing_mode("Swing Vertical And Horizontal")

    device.set_ac_swing_mode.assert_awaited_once_with(
        ToshibaAcSwingMode.SWING_VERTICAL_AND_HORIZONTAL
    )
    device.set_ac_vertical_swing_mode.assert_not_awaited()


async def test_other_units_use_the_legacy_swing() -> None:
    """Units without independent axes only know the presets."""
    device = make_device()

    await ToshibaClimate(device).async_set_swing_mode("Fixed 2")

    device.set_ac_swing_mode.assert_awaited_once_with(ToshibaAcSwingMode.FIXED_2)
    device.set_ac_vertical_swing_mode.assert_not_awaited()


async def test_horizontal_swing_only_on_independent_units() -> None:
    """The horizontal controls depend on what the unit has reported."""
    other = ToshibaClimate(make_device())
    assert other.swing_horizontal_modes is None
    assert other.swing_horizontal_mode is None

    device = make_device(supports_independent_swing=True)
    climate = ToshibaClimate(device)
    assert climate.swing_horizontal_mode == "Off"
    assert "Off" in climate.swing_horizontal_modes

    await climate.async_set_swing_horizontal_mode("Swing")
    device.set_ac_horizontal_swing_mode.assert_awaited_once_with(
        ToshibaAcHorizontalSwingMode.SWING
    )


def test_commands_reach_the_unit(run_in_hass) -> None:
    """Switches, selects and the climate entity call the right setter."""

    async def scenario(hass: HomeAssistant) -> None:
        device = make_device()
        await async_add_entry(hass, make_manager([device]))

        await hass.services.async_call(
            "switch",
            "turn_on",
            {"entity_id": "switch.living_room_eco_mode"},
            blocking=True,
        )
        device.set_ac_merit_a.assert_awaited_once_with(ToshibaAcMeritA.ECO)

        await hass.services.async_call(
            "switch",
            "turn_on",
            {"entity_id": "switch.living_room_air_purifier"},
            blocking=True,
        )
        device.set_ac_air_pure_ion.assert_awaited_once_with(ToshibaAcAirPureIon.ON)

        await hass.services.async_call(
            "select",
            "select_option",
            {"entity_id": "select.living_room_fireplace_mode", "option": "fireplace_1"},
            blocking=True,
        )
        device.set_ac_merit_b.assert_awaited_once_with(ToshibaAcMeritB.FIREPLACE_1)

        await hass.services.async_call(
            "climate",
            "set_hvac_mode",
            {"entity_id": "climate.living_room", "hvac_mode": "cool"},
            blocking=True,
        )
        device.set_ac_mode.assert_awaited_once_with(ToshibaAcMode.COOL)

        await hass.services.async_call(
            "climate",
            "set_temperature",
            {"entity_id": "climate.living_room", "temperature": 23},
            blocking=True,
        )
        device.set_ac_temperature.assert_awaited_once_with(23)

    run_in_hass(scenario)


def test_pushed_state_reaches_the_entities(run_in_hass) -> None:
    """A state pushed by the unit updates the entities without polling."""

    async def scenario(hass: HomeAssistant) -> None:
        device = make_device()
        callbacks = []
        device.on_state_changed_callback.add = callbacks.append
        await async_add_entry(hass, make_manager([device]))

        device.ac_temperature = 25
        for callback in callbacks:
            callback(device)
        await hass.async_block_till_done()

        assert hass.states.get("climate.living_room").attributes["temperature"] == 25

    run_in_hass(scenario)


def test_a_unit_without_those_functions_gets_no_selects_or_switches(
    run_in_hass,
) -> None:
    """Merit bits decide what exists, on the real features."""

    async def scenario(hass: HomeAssistant) -> None:
        device = make_device()
        device.supported = ToshibaAcFeatures.from_merit_string_and_model("0000", "1")
        await async_add_entry(hass, make_manager([device]))

        assert hass.states.get("select.living_room_fireplace_mode") is None
        assert hass.states.get("select.living_room_outdoor_unit_silent_mode") is None
        assert hass.states.get("switch.living_room_eco_mode") is None
        assert hass.states.get("switch.living_room_8_degc_mode") is None

    run_in_hass(scenario)


def test_a_base_description_offers_nothing() -> None:
    """What decides that an entity exists says no until a subclass says otherwise."""
    device = make_device()
    features = device.supported

    switch = ToshibaAcSwitchDescription(key="base")
    assert switch.is_on(device) is False
    assert switch.is_supported(features) is False

    select = ToshibaAcSelectDescription(key="base")
    assert select.current_option_name(device) is None
    assert select.get_option_names(features) == []
    assert select.is_supported(features) is False


async def test_base_descriptions_send_nothing() -> None:
    """A description without a setter has nothing to call."""
    device = make_device()

    await ToshibaAcSwitchDescription(key="base").async_turn_on(device)
    await ToshibaAcSwitchDescription(key="base").async_turn_off(device)
    await ToshibaAcSelectDescription(key="base").async_select_option_name(device, "x")

    device.set_ac_merit_a.assert_not_awaited()


async def test_an_enum_description_needs_its_attribute() -> None:
    """Without an attribute there is nothing to read or to set."""
    device = make_device()
    description = ToshibaAcEnumSelectDescription(
        key="base", values=[ToshibaAcMeritA.ECO]
    )

    assert description.get_device_attr(device) is None
    assert description.get_features_attr(device.supported) == []
    assert description.current_option_name(device) is None

    await description.async_set_attr(device, ToshibaAcMeritA.ECO)
    device.set_ac_merit_a.assert_not_awaited()


async def test_an_enum_description_ignores_an_empty_value() -> None:
    """A switch without an off value has nothing to send."""
    device = make_device(ac_merit_a=ToshibaAcMeritA.ECO)
    description = ToshibaAcEnumSwitchDescription(
        key="eco", ac_attr_name="ac_merit_a", ac_on_value=ToshibaAcMeritA.ECO
    )

    await description.async_turn_off(device)

    device.set_ac_merit_a.assert_not_awaited()


INDOOR = "sensor.living_room_indoor_temperature"


def test_a_new_indoor_temperature_sensor_starts_disabled_and_can_be_enabled(
    run_in_hass,
) -> None:
    """The climate entity shows the same value, so most users do not need a copy."""

    async def scenario(hass: HomeAssistant) -> None:
        manager = make_manager()
        with patch(
            "custom_components.toshiba_ac_link.ToshibaAcDeviceManager",
            return_value=manager,
        ):
            entry = await async_add_entry(hass, manager)
            registry = er.async_get(hass)

            assert hass.states.get(INDOOR) is None
            assert (
                registry.async_get(INDOOR).disabled_by
                is er.RegistryEntryDisabler.INTEGRATION
            )
            assert registry.async_get(INDOOR).unique_id == "unit-1_indoor_temperature"
            assert (
                hass.states.get("climate.living_room").attributes["current_temperature"]
                == 20
            )

            registry.async_update_entity(INDOOR, disabled_by=None)
            await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()

            assert hass.states.get(INDOOR).state == "20"

    run_in_hass(scenario)


def test_an_existing_indoor_temperature_sensor_stays_enabled(run_in_hass) -> None:
    """An update must not take away a sensor that dashboards may use."""

    async def scenario(hass: HomeAssistant) -> None:
        registry = er.async_get(hass)
        existing = registry.async_get_or_create(
            "sensor",
            DOMAIN,
            "unit-1_indoor_temperature",
            suggested_object_id="living_room_indoor_temperature",
        )
        assert existing.entity_id == INDOOR
        assert existing.disabled_by is None

        await async_add_entry(hass, make_manager())

        assert registry.async_get(INDOOR).disabled_by is None
        assert hass.states.get(INDOOR).state == "20"

    run_in_hass(scenario)
