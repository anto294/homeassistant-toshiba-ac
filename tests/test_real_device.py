"""Tests of entities on the real ToshibaAcDevice, against a local stand-in for Toshiba.

The mock in conftest.py answers everything, so it cannot show what these look for.
"""

from __future__ import annotations

from datetime import UTC, datetime
import logging
import time
from unittest.mock import patch

from homeassistant.config_entries import ConfigEntry, ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
import pytest

from custom_components.toshiba_ac_link.const import DOMAIN
from custom_components.toshiba_ac_link.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.toshiba_ac_link.entity import ToshibaAcEntity
from custom_components.toshiba_ac_link.toshiba import guard as guard_module
from custom_components.toshiba_ac_link.toshiba.api import ToshibaApi

from custom_components.toshiba_ac_link.toshiba.device import ToshibaAcDevice
from custom_components.toshiba_ac_link.toshiba.properties import (
    ToshibaAcDeviceEnergyConsumption,
    ToshibaAcMeritA,
    ToshibaAcMode,
)
from custom_components.toshiba_ac_link.toshiba.unit_details import UnitIdentity

from .conftest import assert_translated, make_device
from .fake_toshiba import (
    OTHER_UNIT_ID,
    RUNNING_STATE,
    UNIT_ID,
    FakeToshiba,
    add_real_entry,
    extras_done,
    run_fake_toshiba,
    wait_until,
)

CLIMATE = "climate.living_room"
MANAGER = "custom_components.toshiba_ac_link.toshiba.manager"
REALTIME = "custom_components.toshiba_ac_link.toshiba.realtime"


async def the_unit(entry: ConfigEntry) -> ToshibaAcDevice:
    """Return the first unit."""
    return (await entry.runtime_data.get_devices())[0]


def second_unit() -> dict:
    """Return another unit of the account."""
    return {
        **FakeToshiba.unit(),
        "Id": "ac-2",
        "DeviceUniqueId": OTHER_UNIT_ID,
        "Name": "Bedroom",
    }


def test_unknown_mode_at_start_keeps_the_entities_of_all_units(run_in_hass) -> None:
    """A mode of 00 on one unit used to raise while the platforms were set up."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0]["ACStateData"] = "3000" + RUNNING_STATE[4:]
            fake.units.append(second_unit())
            entry = await add_real_entry(hass)

            assert entry.state is ConfigEntryState.LOADED
            assert hass.states.get("select.living_room_fireplace_mode") is not None
            assert hass.states.get("select.bedroom_fireplace_mode") is not None
            assert hass.states.get("switch.living_room_eco_mode") is not None
            assert hass.states.get(CLIMATE).state == "unknown"
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_pushed_unknown_mode_keeps_entities_and_commands_working(run_in_hass) -> None:
    """A new mode byte used to freeze the entities and fail every command."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0]["ACStateData"] = RUNNING_STATE
            entry = await add_real_entry(hass)
            unit = await the_unit(entry)
            assert hass.states.get(CLIMATE).state == "cool"

            await fake.publish(
                "CMD_FCU_FROM_AC",
                {"data": "3046ffffffff00ffffffffffffffffffffffffffffff"},
            )
            await wait_until(lambda: unit.ac_mode is ToshibaAcMode.NONE)
            await hass.async_block_till_done()
            assert hass.states.get(CLIMATE).state == "unknown"

            await hass.services.async_call(
                "climate",
                "set_temperature",
                {"entity_id": CLIMATE, "temperature": 24},
                blocking=True,
            )
            assert fake.requests["command"] == 1
            assert hass.states.get(CLIMATE).attributes["temperature"] == 24

            # A later known mode brings the entity back
            await fake.publish(
                "CMD_FCU_FROM_AC",
                {"data": "3042ffffffff00ffffffffffffffffffffffffffffff"},
            )
            await wait_until(lambda: unit.ac_mode is ToshibaAcMode.COOL)
            await hass.async_block_till_done()
            assert hass.states.get(CLIMATE).state == "cool"
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


@pytest.mark.parametrize(
    "change",
    [
        {"ACStateData": ""},
        {"ACStateData": None},
        {"ACStateData": "3142"},
        {"ACStateData": "not hex at all, and long enough to reach the end of a state"},
        {"MeritFeature": None},
        {"MeritFeature": "zzzz"},
        {"DeviceUniqueId": None},
        {"Name": None, "Id": None, "FirmwareVersion": None, "ACStateData": 5},
    ],
)
def test_a_malformed_unit_does_not_cost_the_others(run_in_hass, change) -> None:
    """One unit with bad data used to stop the whole account, with no retry."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0].update(change)
            fake.units.append(second_unit())
            entry = await add_real_entry(hass)

            assert entry.state is ConfigEntryState.LOADED
            assert [u.name for u in await entry.runtime_data.get_devices()] == [
                "Bedroom"
            ]
            assert hass.states.get("climate.bedroom") is not None
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_a_unit_without_its_fields_does_not_cost_the_others(run_in_hass) -> None:
    """A missing field or a value that is no object is also one bad unit."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units = [{"Id": "x"}, "text", second_unit()]
            entry = await add_real_entry(hass)
            assert entry.state is ConfigEntryState.LOADED
            assert hass.states.get("climate.bedroom") is not None
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_no_readable_unit_is_a_retry(run_in_hass) -> None:
    """Loading with nothing would look fine, and stay empty until the next restart."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0]["ACStateData"] = ""
            entry = await add_real_entry(hass)
            assert entry.state is ConfigEntryState.SETUP_RETRY
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_an_account_without_units_still_loads(run_in_hass) -> None:
    """No units is a valid answer, unlike units that cannot be read."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units = []
            entry = await add_real_entry(hass)
            assert entry.state is ConfigEntryState.LOADED
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_a_short_state_in_a_refresh_does_not_end_the_refreshes(run_in_hass) -> None:
    """It used to leave the periodic task with an IndexError or a struct.error."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            entry = await add_real_entry(hass)
            with (
                patch(f"{MANAGER}.REFRESH_S", 0.05),
                patch(f"{MANAGER}.REFRESH_MIN_S", 0.01),
            ):
                await hass.config_entries.async_reload(entry.entry_id)
                await hass.async_block_till_done()
                for state in ("", "3142", "31" * 8):
                    fake.units[0]["ACStateData"] = state
                    seen = fake.requests["mapping"]
                    await wait_until(lambda: fake.requests["mapping"] > seen)

                fake.units[0]["ACStateData"] = RUNNING_STATE
                await wait_until(lambda: hass.states.get(CLIMATE).state == "cool")
                await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_a_short_pushed_state_does_not_end_the_channel(run_in_hass) -> None:
    """A short state is ignored, and the next good one still arrives."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            entry = await add_real_entry(hass)
            unit = await the_unit(entry)
            for state in ("", "30", "30424"):
                await fake.publish("CMD_FCU_FROM_AC", {"data": state})
            await fake.publish(
                "CMD_FCU_FROM_AC",
                {"data": "30ffffffffffffffffffffffffffffffffffffffffff"},
            )
            await wait_until(lambda: unit.ac_status.name == "ON")
            assert len(fake.sockets) == 1
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_an_unexpected_error_in_a_periodic_request_is_logged_and_survived(
    run_in_hass, caplog
) -> None:
    """Whatever goes wrong, the next turn still happens, with no immediate retry."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            real = ToshibaApi.async_get_groups
            calls = []

            async def fail_once(api: ToshibaApi) -> list:
                calls.append(1)
                if len(calls) == 2:
                    raise RuntimeError("surprise")
                return await real(api)

            with (
                patch.object(ToshibaApi, "async_get_groups", fail_once),
                patch(f"{MANAGER}.REFRESH_S", 0.05),
                patch(f"{MANAGER}.REFRESH_MIN_S", 0.01),
            ):
                entry = await add_real_entry(hass)
                await hass.config_entries.async_reload(entry.entry_id)
                await hass.async_block_till_done()
                fake.units[0]["ACStateData"] = RUNNING_STATE
                await wait_until(lambda: len(calls) >= 3)
                await wait_until(lambda: hass.states.get(CLIMATE).state == "cool")
                await hass.config_entries.async_unload(entry.entry_id)

        assert "Periodic request failed unexpectedly" in caplog.text

    run_in_hass(scenario)


@pytest.mark.parametrize(
    "answer", [{"Url": None}, {"Url": 5}, {"Url": ["x"]}, {}, None, "text"]
)
def test_a_bad_channel_address_is_a_failed_attempt(run_in_hass, caplog, answer) -> None:
    """A null address used to end the realtime task with a TypeError, for good."""

    async def scenario(hass: HomeAssistant) -> None:
        caplog.set_level(logging.DEBUG)
        async with run_fake_toshiba() as fake:
            fake.bad_channel_answers.append(answer)
            with (
                patch(f"{REALTIME}.RETRY_MIN_S", 0.05),
                patch(f"{MANAGER}.FIRST_CONNECTION_WAIT_S", 0.01),
            ):
                entry = await add_real_entry(hass)
                unit = await the_unit(entry)
                await wait_until(lambda: unit.connected)
                await hass.config_entries.async_unload(entry.entry_id)

        # The fake server's own access log shows the address, so look only at ours
        ours = [r for r in caplog.records if r.name.startswith("custom_components")]
        assert ours
        assert not [r for r in ours if "secret-url" in r.getMessage()]

    run_in_hass(scenario)


def test_the_energy_sensor_follows_the_connection(run_in_hass) -> None:
    """It only listened for new readings, so availability stayed as it was at start."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units = [FakeToshiba.unit(model="3", merit="2c03")]
            fake.refuse_sockets = True
            energy = "sensor.living_room_energy_consumption"
            with (
                patch(f"{REALTIME}.RETRY_MIN_S", 0.05),
                patch(f"{MANAGER}.FIRST_CONNECTION_WAIT_S", 0.01),
            ):
                entry = await add_real_entry(hass)
                await hass.async_block_till_done()
                assert hass.states.get(energy).state == "unavailable"

                fake.refuse_sockets = False
                await wait_until(lambda: hass.states.get(energy).state == "2000")

                await fake.sockets[-1].close()
                await wait_until(lambda: hass.states.get(energy).state == "unavailable")
                await wait_until(lambda: hass.states.get(energy).state == "2000")

                registry = er.async_get(hass)
                assert registry.async_get(energy).unique_id == f"{UNIT_ID}_sensor"
                await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_a_lost_channel_forgets_the_heartbeat(run_in_hass) -> None:
    """What a unit did before the loss says nothing about what it does after it."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            frequency = "sensor.living_room_compressor_frequency"
            with patch(f"{REALTIME}.RETRY_MIN_S", 0.05):
                entry = await add_real_entry(hass)
                er.async_get(hass).async_update_entity(frequency, disabled_by=None)
                await hass.config_entries.async_reload(entry.entry_id)
                await hass.async_block_till_done()
                unit = await the_unit(entry)
                await wait_until(lambda: unit.connected)
                assert hass.states.get(frequency).state == "unknown"

                await fake.publish("CMD_HEARTBEAT", {"cduCompHz": "6b"})
                await wait_until(lambda: hass.states.get(frequency).state == "107")

                await fake.sockets[-1].close()
                await wait_until(
                    lambda: hass.states.get(frequency).state == "unavailable"
                )
                await wait_until(lambda: hass.states.get(frequency).state == "unknown")
                assert unit.connected
                assert unit.ac_heartbeat is None

                await fake.publish("CMD_HEARTBEAT", {"cduCompHz": "00"})
                await wait_until(lambda: hass.states.get(frequency).state == "0")
                await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


MODELS = {
    "Fcu": {"model_name": "RAS-B10N4KVSG-E", "serial_number": "12345678"},
    "Cdu": {"model_name": " RAS-10J2AVSG-E1 ", "serial_number": "87654321"},
}


def the_device(hass: HomeAssistant) -> dr.DeviceEntry:
    """Return the device of the only unit."""
    (entry,) = hass.config_entries.async_entries(DOMAIN)
    (device,) = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    return device


def test_the_device_shows_the_model_and_the_serial_number(run_in_hass) -> None:
    """Toshiba tells them for each unit, next to where the unit is."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.identities["ac-id"] = MODELS
            entry = await add_real_entry(hass)

            device = the_device(hass)
            assert (device.model, device.model_id) == ("RAS-B10N4KVSG-E", "Model 2")
            assert device.serial_number == "12345678"

            result = await async_get_config_entry_diagnostics(hass, entry)
            identity = result["devices"][0]["identity"]
            assert identity["outdoor_model"] == "RAS-10J2AVSG-E1"
            guard = await guard_module.async_get_guard(hass)
            for secret in ("12345678", "87654321"):
                assert secret not in str(result)
                assert secret in str(guard._data)
            assert "45.4642" not in str(guard._data) + str(result)
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_a_model_that_is_learned_later_updates_the_device(run_in_hass, caplog) -> None:
    """The first start registers the device before Toshiba tells it."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.online_delay_s = 0.2
            fake.identities["ac-id"] = MODELS
            entry = await add_real_entry(hass, wait_for_extras=False)
            assert (the_device(hass).model, the_device(hass).model_id) == (
                "Model 2",
                None,
            )

            await extras_done(entry)
            assert the_device(hass).model == "RAS-B10N4KVSG-E"
            assert the_device(hass).serial_number == "12345678"

            await hass.config_entries.async_reload(entry.entry_id)
            assert the_device(hass).model == "RAS-B10N4KVSG-E"
            assert fake.requests["unit"] == 1

            # An answer that names nothing does not undo it
            del fake.identities["ac-id"]
            guard = await guard_module.async_get_guard(hass)
            guard.cached("identities", fake.consumer_id)[UNIT_ID]["again"] = 1
            await entry.runtime_data._async_refresh()
            assert fake.requests["unit"] == 2
            assert the_device(hass).model == "RAS-B10N4KVSG-E"

            # A list that tells a part of it completes it, and goes first
            fake.units[0]["Fcu"] = {"serial_number": "999"}
            await entry.runtime_data._async_refresh()
            assert the_device(hass).model == "RAS-B10N4KVSG-E"
            assert the_device(hass).serial_number == "999"
            fake.units[0]["Fcu"] = {"model_name": "RAS-B13N4KVSG-E"}
            await entry.runtime_data._async_refresh()
            assert the_device(hass).model == "RAS-B13N4KVSG-E"
            assert fake.requests["unit"] == 2
            assert "deprecated" not in caplog.text
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_an_entity_describes_the_device_as_it_is_known_when_added() -> None:
    """The model can arrive after the entity was made, and must not be undone."""
    device = make_device()
    entity = ToshibaAcEntity(device)
    assert entity.device_info.model == "Model 2"

    device.identity = UnitIdentity(indoor_model="RAS-B10N4KVSG-E")
    assert entity.device_info.model == "RAS-B10N4KVSG-E"


def test_a_model_in_the_list_costs_no_request(run_in_hass) -> None:
    """The app reads it from the list too."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0] |= MODELS
            entry = await add_real_entry(hass)

            assert the_device(hass).model == "RAS-B10N4KVSG-E"
            assert fake.requests["unit"] == 0
            result = await async_get_config_entry_diagnostics(hass, entry)
            assert "12345678" not in str(result)
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


COMMERCIAL_UNIT = {
    "MeritFeature": "0100",
    "ACModelId": "5",
    "OpeMode": "2a",
    "FlapSetting": "00",
    "Heat_temp_min": "10",
    "Heat_temp_max": "1e",
    "Frost_protect_temp": "08",
    # On, heating to 22 °C, with no function
    "ACStateData": "3043164131640010171bfe0b00001002000000",
}


def test_a_commercial_unit_has_its_own_modes_limits_and_frost_target(
    run_in_hass,
) -> None:
    """Models 5 to 7 describe themselves in other fields than the home units."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0] |= COMMERCIAL_UNIT
            entry = await add_real_entry(hass)
            unit = await the_unit(entry)
            attributes = hass.states.get(CLIMATE).attributes

            assert set(attributes["hvac_modes"]) == {"off", "auto", "cool", "heat"}
            assert (attributes["min_temp"], attributes["max_temp"]) == (16, 30)
            assert attributes["temperature"] == 22
            assert "swing_modes" not in attributes
            assert "preset_modes" not in attributes

            # Entering the frost protection sends its target as it is, and leaving it
            # goes back to the earlier one
            await unit.set_ac_merit_a(ToshibaAcMeritA.HEATING_8C)
            await hass.async_block_till_done()
            assert fake.commands[-1]["payload"]["data"][4:6] == "08"
            attributes = hass.states.get(CLIMATE).attributes
            assert attributes["temperature"] == 8
            assert (attributes["min_temp"], attributes["max_temp"]) == (8, 8)

            await unit.set_ac_merit_a(ToshibaAcMeritA.OFF)
            assert fake.commands[-1]["payload"]["data"][4:6] == "16"

            # A mode without limits in the list has those of the app. The entity shows
            # the widest ones, so that one action can set a mode and a target of it
            for mode, target, sent in (("cool", 30, "1d"), ("heat", 30, "1e")):
                await hass.services.async_call(
                    "climate",
                    "set_temperature",
                    {"entity_id": CLIMATE, "hvac_mode": mode, "temperature": target},
                    blocking=True,
                )
                assert fake.commands[-1]["payload"]["data"][4:6] == sent
                attributes = hass.states.get(CLIMATE).attributes
                assert (attributes["min_temp"], attributes["max_temp"]) == (16, 30)

            # A mode on its own takes a target along only if it needs another one
            for mode, frame in (
                (ToshibaAcMode.COOL, "421d"),
                (ToshibaAcMode.AUTO, "41ff"),
            ):
                await unit.set_ac_mode(mode)
                assert fake.commands[-1]["payload"]["data"][2:6] == frame
            await unit.set_ac_mode(ToshibaAcMode.HEAT)

            # A unit can still report the frost protection in a mode without it
            unit.fcu_state.ac_mode = ToshibaAcMode.COOL
            unit.fcu_state.ac_merit_a = ToshibaAcMeritA.HEATING_8C
            assert unit.commercial_limits == (18, 29)
            assert unit.commercial_range == (16, 30)
            unit.fcu_state.ac_merit_a = ToshibaAcMeritA.OFF

            # The fan has no limits of its own, so any target that shows can be kept
            await unit.set_ac_mode(ToshibaAcMode.HEAT)
            assert unit.commercial_limits == (16, 30)
            unit.fcu_state.ac_mode = ToshibaAcMode.FAN
            assert unit.commercial_limits == (16, 30)
            unit.fcu_state.ac_mode = ToshibaAcMode.HEAT

            # Another mode ends the frost protection too, with a target that it allows
            for mode, frame in (
                (ToshibaAcMode.COOL, "4212"),
                (ToshibaAcMode.AUTO, "4112"),
            ):
                await unit.set_ac_mode(ToshibaAcMode.HEAT)
                await unit.set_ac_temperature(16)
                await unit.set_ac_merit_a(ToshibaAcMeritA.HEATING_8C)
                await unit.set_ac_mode(mode)
                assert fake.commands[-1]["payload"]["data"][2:6] == frame
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_the_fan_keeps_the_target_from_before_the_frost_protection(run_in_hass) -> None:
    """It has no target of its own, so the one of any other mode can stay."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0] |= COMMERCIAL_UNIT | {"OpeMode": "0b"}
            entry = await add_real_entry(hass)
            unit = await the_unit(entry)
            await unit.set_ac_temperature(16)
            await unit.set_ac_merit_a(ToshibaAcMeritA.HEATING_8C)

            await unit.set_ac_mode(ToshibaAcMode.FAN)

            assert fake.commands[-1]["payload"]["data"][2:6] == "4510"
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_a_frost_protection_without_a_known_target_is_not_offered(run_in_hass) -> None:
    """Without it the unit would go on with the target of the room."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0] |= COMMERCIAL_UNIT
            switch = "switch.living_room_8_degc_mode"
            entry = await add_real_entry(hass)
            assert hass.states.get(switch) is not None

            fake.units[0]["Frost_protect_temp"] = "ff"
            await entry.runtime_data._async_refresh()
            # Known for as long as this runs, since a list can lack it for once
            assert (await the_unit(entry)).details.frost_target == 8
            await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            assert hass.states.get(switch).state == "unavailable"
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_a_list_without_the_known_models_costs_no_request(run_in_hass) -> None:
    """A list can lack them for once, and one request for each unit would follow."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0] |= MODELS
            entry = await add_real_entry(hass)
            for name in MODELS:
                del fake.units[0][name]

            await entry.runtime_data._async_refresh()

            assert fake.requests["online"] == 2
            assert fake.requests["unit"] == 0
            assert the_device(hass).model == "RAS-B10N4KVSG-E"
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_leaving_the_frost_protection_of_a_commercial_unit_found_in_it(
    run_in_hass,
) -> None:
    """Nobody knows the earlier target, so this sends the one of the app."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0] |= COMMERCIAL_UNIT | {
                "ACStateData": "3043084131640410171bfe0b00001002000000"
            }
            entry = await add_real_entry(hass)
            unit = await the_unit(entry)
            assert hass.states.get(CLIMATE).attributes["temperature"] == 8

            await unit.set_ac_merit_a(ToshibaAcMeritA.OFF)

            assert fake.commands[-1]["payload"]["data"][4:6] == "12"
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_set_temperature_applies_the_hvac_mode_too(run_in_hass) -> None:
    """The action accepts a mode, which used to be dropped without a word."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0]["ACStateData"] = RUNNING_STATE
            entry = await add_real_entry(hass)

            await hass.services.async_call(
                "climate",
                "set_temperature",
                {"entity_id": CLIMATE, "temperature": 24, "hvac_mode": "heat"},
                blocking=True,
            )

            frames = [c["payload"]["data"] for c in fake.commands]
            assert [frame[:6] for frame in frames] == ["ff43ff", "ffff18"]
            state = hass.states.get(CLIMATE)
            assert (state.state, state.attributes["temperature"]) == ("heat", 24)
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_availability_is_logged_once_per_transition(run_in_hass, caplog) -> None:
    """Many failed attempts make one line, and the way back makes another."""
    lost = "Toshiba realtime channel is not available"
    back = "Toshiba realtime channel is available again"

    async def scenario(hass: HomeAssistant) -> None:
        caplog.set_level(logging.INFO)
        async with run_fake_toshiba() as fake:
            with patch(f"{REALTIME}.RETRY_MIN_S", 0.02):
                entry = await add_real_entry(hass)
                unit = await the_unit(entry)
                assert lost not in caplog.text and back not in caplog.text

                fake.refuse_sockets = True
                attempts = fake.requests["channel"]
                await fake.sockets[-1].close()
                await wait_until(lambda: not unit.connected)
                await wait_until(lambda: fake.requests["channel"] >= attempts + 3)
                assert caplog.text.count(lost) == 1
                assert back not in caplog.text

                fake.refuse_sockets = False
                await wait_until(lambda: unit.connected)
                assert caplog.text.count(back) == 1

                # Stopping on purpose is no loss
                await hass.config_entries.async_unload(entry.entry_id)
                assert caplog.text.count(lost) == 1

    run_in_hass(scenario)


def test_a_first_connection_that_fails_is_logged_once(run_in_hass, caplog) -> None:
    """The entities are unavailable from the start, so say so."""

    async def scenario(hass: HomeAssistant) -> None:
        caplog.set_level(logging.INFO)
        async with run_fake_toshiba() as fake:
            fake.refuse_sockets = True
            with (
                patch(f"{REALTIME}.RETRY_MIN_S", 0.02),
                patch(f"{MANAGER}.FIRST_CONNECTION_WAIT_S", 0.01),
            ):
                entry = await add_real_entry(hass)
                await wait_until(lambda: fake.requests["channel"] >= 3)
                assert (
                    caplog.text.count("Toshiba realtime channel is not available") == 1
                )
                await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_setting_the_fan_does_not_start_a_unit_that_is_off(run_in_hass) -> None:
    """The setting is for the next run, like temperature."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            entry = await add_real_entry(hass)
            assert hass.states.get(CLIMATE).state == "off"

            await hass.services.async_call(
                "climate",
                "set_fan_mode",
                {"entity_id": CLIMATE, "fan_mode": "Low"},
                blocking=True,
            )

            assert len(fake.commands) == 1
            assert fake.commands[0]["payload"]["data"].startswith("ffffff")
            assert hass.states.get(CLIMATE).state == "off"
            assert hass.states.get(CLIMATE).attributes["fan_mode"] == "Low"
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


@pytest.mark.parametrize(
    ("mode", "frame"), [("heat", "3043ff"), ("cool", "3042ff"), ("fan_only", "3045ff")]
)
def test_choosing_a_mode_on_a_unit_that_is_off_is_one_command(
    run_in_hass, mode, frame
) -> None:
    """Two commands cost two requests, and could start in the old mode for a moment."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            entry = await add_real_entry(hass)
            assert hass.states.get(CLIMATE).state == "off"

            await hass.services.async_call(
                "climate",
                "set_hvac_mode",
                {"entity_id": CLIMATE, "hvac_mode": mode},
                blocking=True,
            )

            assert [c["payload"]["data"][:6] for c in fake.commands] == [frame]
            assert fake.requests["command"] == 1
            assert hass.states.get(CLIMATE).state == mode
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_choosing_a_mode_on_a_running_unit_changes_only_the_mode(run_in_hass) -> None:
    """A running unit needs no status in the command."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0]["ACStateData"] = RUNNING_STATE
            entry = await add_real_entry(hass)

            await hass.services.async_call(
                "climate",
                "set_hvac_mode",
                {"entity_id": CLIMATE, "hvac_mode": "heat"},
                blocking=True,
            )

            assert [c["payload"]["data"][:6] for c in fake.commands] == ["ff43ff"]
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_toggle_follows_what_the_entity_shows_during_self_cleaning(run_in_hass) -> None:
    """A cleaning unit reports on and shows off, so toggling it has to turn it on."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0]["ACStateData"] = "3042124131640010171bfe0b00001802000000"
            entry = await add_real_entry(hass)
            assert hass.states.get(CLIMATE).state == "off"

            await hass.services.async_call(
                "climate", "toggle", {"entity_id": CLIMATE}, blocking=True
            )

            frame = fake.commands[0]["payload"]["data"]
            assert frame.startswith("30")
            assert hass.states.get(CLIMATE).state == "cool"

            await hass.services.async_call(
                "climate", "toggle", {"entity_id": CLIMATE}, blocking=True
            )
            assert fake.commands[1]["payload"]["data"].startswith("31")
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_turning_off_a_switch_that_is_off_keeps_the_shared_setting(run_in_hass) -> None:
    """ECO, high power, 8 °C and silent share one field, so an off would clear them."""
    eco = "switch.living_room_eco_mode"

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0]["ACStateData"] = RUNNING_STATE
            entry = await add_real_entry(hass)
            unit = await the_unit(entry)

            await unit.set_ac_merit_a(ToshibaAcMeritA.CDU_SILENT_1)
            assert fake.requests["command"] == 1

            await hass.services.async_call(
                "switch", "turn_off", {"entity_id": eco}, blocking=True
            )
            assert fake.requests["command"] == 1
            assert unit.ac_merit_a is ToshibaAcMeritA.CDU_SILENT_1

            await hass.services.async_call(
                "switch", "turn_on", {"entity_id": eco}, blocking=True
            )
            assert unit.ac_merit_a is ToshibaAcMeritA.ECO
            await hass.services.async_call(
                "switch", "turn_off", {"entity_id": eco}, blocking=True
            )
            assert fake.requests["command"] == 3
            assert unit.ac_merit_a is ToshibaAcMeritA.OFF
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_only_a_device_that_left_the_account_can_be_deleted(run_in_hass) -> None:
    """The core refuses to delete a device unless the integration agrees."""

    async def scenario(hass: HomeAssistant) -> None:
        from custom_components.toshiba_ac_link import (
            async_remove_config_entry_device as can_remove,
        )

        async with run_fake_toshiba():
            entry = await add_real_entry(hass)
            registry = dr.async_get(hass)
            current = next(
                device
                for device in dr.async_entries_for_config_entry(
                    registry, entry.entry_id
                )
                if (DOMAIN, UNIT_ID) in device.identifiers
            )
            gone = registry.async_get_or_create(
                config_entry_id=entry.entry_id, identifiers={(DOMAIN, "gone")}
            )

            assert await can_remove(hass, entry, current) is False
            assert await can_remove(hass, entry, gone) is True

            # Without the list of units nothing can be said about a device
            await hass.config_entries.async_unload(entry.entry_id)
            assert await can_remove(hass, entry, gone) is False

    run_in_hass(scenario)


SILENT = "select.living_room_outdoor_unit_silent_mode"
FIREPLACE = "select.living_room_fireplace_mode"


def heating_with_merits(merits: str) -> str:
    """Return a unit heating, with this byte for merit B and merit A."""
    return f"304312413164{merits}10171bfe0b00001002000000"


@pytest.mark.parametrize(
    ("merits", "select"),
    [
        ("03", SILENT),  # ECO
        ("01", SILENT),  # High power
        ("04", SILENT),  # 8 °C
        ("00", SILENT),
        ("00", FIREPLACE),
        ("f0", FIREPLACE),  # The unit reports no fireplace value
        ("01", FIREPLACE),  # Merit B is off, and only merit A is set
    ],
)
def test_choosing_off_keeps_what_the_select_does_not_control(
    run_in_hass, merits, select
) -> None:
    """A select shows off for other values of its field, and off would clear them."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0]["ACStateData"] = heating_with_merits(merits)
            entry = await add_real_entry(hass)
            unit = await the_unit(entry)
            before = unit.fcu_state.encode()
            assert hass.states.get(select).state == "off"

            await hass.services.async_call(
                "select",
                "select_option",
                {"entity_id": select, "option": "off"},
                blocking=True,
            )

            assert fake.requests["command"] == 0
            assert unit.fcu_state.encode() == before
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


@pytest.mark.parametrize(
    ("merits", "select", "option", "frame"),
    [
        ("02", SILENT, "off", "fffffffffffff0ff"),
        ("0a", SILENT, "off", "fffffffffffff0ff"),
        ("20", FIREPLACE, "off", "ffffffffffff0fff"),
        ("30", FIREPLACE, "off", "ffffffffffff0fff"),
        ("03", SILENT, "cdu_silent_1", "fffffffffffff2ff"),
    ],
)
def test_a_select_still_changes_what_it_controls(
    run_in_hass, merits, select, option, frame
) -> None:
    """Off ends its own values, and another option is an explicit replacement."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0]["ACStateData"] = heating_with_merits(merits)
            entry = await add_real_entry(hass)

            await hass.services.async_call(
                "select",
                "select_option",
                {"entity_id": select, "option": option},
                blocking=True,
            )

            assert [c["payload"]["data"][:16] for c in fake.commands] == [frame]
            assert hass.states.get(select).state == option
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_a_unit_in_a_mode_outside_its_features_can_be_turned_on_and_off(
    run_in_hass,
) -> None:
    """A raw ValueError used to stop every command, even the one that turns it off."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units = [FakeToshiba.unit(merit="0100")]
            entry = await add_real_entry(hass)
            unit = await the_unit(entry)
            assert unit.ac_mode is ToshibaAcMode.DRY

            for action, frame, state in (
                ("turn_on", "30ff", "dry"),
                ("turn_off", "31ff", "off"),
            ):
                await hass.services.async_call(
                    "climate", action, {"entity_id": CLIMATE}, blocking=True
                )
                assert fake.commands[-1]["payload"]["data"].startswith(frame)
                assert hass.states.get(CLIMATE).state == state
            assert fake.requests["command"] == 2

            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_an_action_for_a_mode_the_unit_lacks_fails_clearly(run_in_hass) -> None:
    """set_temperature takes a mode that Home Assistant does not check first."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units = [FakeToshiba.unit(merit="0100")]
            entry = await add_real_entry(hass)

            with pytest.raises(HomeAssistantError) as raised:
                await hass.services.async_call(
                    "climate",
                    "set_temperature",
                    {"entity_id": CLIMATE, "temperature": 20, "hvac_mode": "cool"},
                    blocking=True,
                )

            assert_translated(
                raised.value, "unsupported_mode", unit="Living room", mode="COOL"
            )
            assert str(raised.value) == "Living room does not support the mode COOL"
            assert fake.requests["command"] == 0
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


@pytest.mark.parametrize(
    "answer",
    [
        True,
        "Success",
        ["a"],
        7,
        None,
        {"FailedTargetIds": True},
        {"UnauthorizedTargetIds": "a"},
    ],
)
def test_an_unexpected_answer_to_a_command_counts_as_delivered(
    run_in_hass, answer
) -> None:
    """Toshiba said it succeeded, so the action must not fail, and nothing is repeated."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0]["ACStateData"] = RUNNING_STATE
            fake.command_answer = answer
            entry = await add_real_entry(hass)

            await hass.services.async_call(
                "climate",
                "set_temperature",
                {"entity_id": CLIMATE, "temperature": 24},
                blocking=True,
            )

            assert fake.requests["command"] == 1
            assert hass.states.get(CLIMATE).attributes["temperature"] == 24
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_an_answer_with_undelivered_units_still_fails(run_in_hass) -> None:
    """Only a real list of units counts as a failure to deliver."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0]["ACStateData"] = RUNNING_STATE
            fake.command_answer = {"FailedTargetIds": [UNIT_ID]}
            entry = await add_real_entry(hass)

            with pytest.raises(HomeAssistantError) as raised:
                await hass.services.async_call(
                    "climate",
                    "set_temperature",
                    {"entity_id": CLIMATE, "temperature": 24},
                    blocking=True,
                )

            assert_translated(raised.value, "command_not_delivered")
            assert fake.requests["command"] == 1
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_an_energy_reading_after_the_start_updates_the_sensor(run_in_hass) -> None:
    """The first reading comes before the entity exists, and later ones through this."""
    energy = "sensor.living_room_energy_consumption"
    since = datetime(2026, 1, 1, tzinfo=UTC)

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units = [FakeToshiba.unit(model="3", merit="2c03")]
            entry = await add_real_entry(hass)
            await wait_until(lambda: hass.states.get(energy).state == "2000")
            unit = await the_unit(entry)

            await unit.handle_update_ac_energy_consumption(
                ToshibaAcDeviceEnergyConsumption(3500, since)
            )

            state = hass.states.get(energy)
            assert state.state == "3500"
            assert state.attributes["last_reset"] == since.isoformat()
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_choosing_off_as_the_hvac_mode_turns_a_running_unit_off(run_in_hass) -> None:
    """Off is not a mode of the unit: it must send the status, in one command."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0]["ACStateData"] = RUNNING_STATE
            entry = await add_real_entry(hass)
            assert hass.states.get(CLIMATE).state == "cool"

            await hass.services.async_call(
                "climate",
                "set_hvac_mode",
                {"entity_id": CLIMATE, "hvac_mode": "off"},
                blocking=True,
            )

            assert fake.requests["command"] == 1
            assert fake.commands[0]["payload"]["data"].startswith("31ff")
            assert hass.states.get(CLIMATE).state == "off"
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


@pytest.mark.parametrize(
    ("status", "key", "placeholders"),
    [
        (401, "token_rejected", {}),
        (500, "cannot_connect", {}),
        (429, "blocked", {"minutes": "15"}),
    ],
)
def test_a_failed_command_has_the_text_of_its_kind(
    run_in_hass, status, key, placeholders
) -> None:
    """The text does not come from the client, so it can be translated, without details."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0]["ACStateData"] = RUNNING_STATE
            entry = await add_real_entry(hass)
            fake.statuses["command"] = status

            with (
                patch(
                    "custom_components.toshiba_ac_link.toshiba.guard.jitter",
                    return_value=0,
                ),
                pytest.raises(HomeAssistantError) as raised,
            ):
                await hass.services.async_call(
                    "climate",
                    "set_temperature",
                    {"entity_id": CLIMATE, "temperature": 24},
                    blocking=True,
                )

            assert_translated(raised.value, key, **placeholders)
            assert fake.requests["command"] == 1
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_a_command_during_a_block_says_how_long_it_lasts(run_in_hass) -> None:
    """Nothing is sent, and the wait is in whole minutes, rounded up."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0]["ACStateData"] = RUNNING_STATE
            entry = await add_real_entry(hass)
            guard = hass.data[guard_module._DATA_GUARD]
            guard._data["blocked_until"] = time.time() + 61

            with pytest.raises(HomeAssistantError) as raised:
                await hass.services.async_call(
                    "climate",
                    "set_temperature",
                    {"entity_id": CLIMATE, "temperature": 24},
                    blocking=True,
                )

            assert_translated(raised.value, "blocked", minutes="2")
            assert fake.requests["command"] == 0
            guard._data["blocked_until"] = 0
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


@pytest.mark.parametrize(
    ("status", "state", "key"),
    [
        (401, ConfigEntryState.SETUP_ERROR, "token_rejected"),
        (500, ConfigEntryState.SETUP_RETRY, "cannot_connect"),
        (429, ConfigEntryState.SETUP_RETRY, "blocked"),
    ],
)
def test_a_failed_setup_has_the_text_of_its_kind(
    run_in_hass, status, state, key
) -> None:
    """The integration page shows this, in the language of the user."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            entry = await add_real_entry(hass)
            await hass.config_entries.async_unload(entry.entry_id)
            hass.data[guard_module._DATA_GUARD]._data.pop("cache")
            fake.statuses["mapping"] = status
            await hass.config_entries.async_setup(entry.entry_id)
            await hass.async_block_till_done()

            assert entry.state is state
            assert entry.error_reason_translation_domain == DOMAIN
            assert entry.error_reason_translation_key == key
            hass.data[guard_module._DATA_GUARD]._data["blocked_until"] = 0

    run_in_hass(scenario)
