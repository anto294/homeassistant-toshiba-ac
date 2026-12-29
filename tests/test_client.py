"""Tests for the realtime channel and for commands, against a local stand-in for Toshiba."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from unittest.mock import patch

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.toshiba_ac_link.const import DOMAIN
from custom_components.toshiba_ac_link.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.toshiba_ac_link.toshiba import manager as manager_module
from custom_components.toshiba_ac_link.toshiba.api import token_expiry
from custom_components.toshiba_ac_link.toshiba.device import ToshibaAcDevice
from custom_components.toshiba_ac_link.toshiba.errors import ToshibaConnectionError
from custom_components.toshiba_ac_link.toshiba.properties import (
    ToshibaAcMode,
    ToshibaAcStatus,
    ToshibaAcSwingMode,
)

from .conftest import ACCOUNT
from .fake_toshiba import (
    RUNNING_STATE,
    UNIT_ID,
    UNIT_STATE,
    add_real_entry as add_entry,
    make_jwt,
    run_fake_toshiba,
    wait_until,
)

REALTIME = "custom_components.toshiba_ac_link.toshiba.realtime"


async def the_unit(entry: ConfigEntry) -> ToshibaAcDevice:
    """Return the only unit."""
    return (await entry.runtime_data.get_devices())[0]


def test_frames_captured_from_a_real_account_update_the_entity(run_in_hass) -> None:
    """An accepted change in the app arrives as partial frames with ff fields."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            entry = await add_entry(hass)
            unit = await the_unit(entry)
            assert unit.ac_status is ToshibaAcStatus.OFF
            assert unit.ac_mode is ToshibaAcMode.DRY

            await fake.publish(
                "CMD_FCU_FROM_AC",
                {"data": "30421141ffff00ffffffffffffffffffffffffffffff"},
            )
            await wait_until(lambda: unit.ac_status is ToshibaAcStatus.ON)
            assert unit.ac_mode is ToshibaAcMode.COOL
            assert unit.ac_temperature == 17

            await fake.publish(
                "CMD_FCU_FROM_AC",
                {"data": "ff421241ffff00ffffffffffffffffffffffffffffff"},
            )
            await wait_until(lambda: unit.ac_temperature == 18)
            assert unit.ac_status is ToshibaAcStatus.ON

            await fake.publish(
                "CMD_FCU_FROM_AC",
                {"data": "ffffffff41ffffffffffffffffffffffffffffffffff"},
            )
            await wait_until(
                lambda: unit.ac_swing_mode is ToshibaAcSwingMode.SWING_VERTICAL
            )

            state = hass.states.get("climate.living_room")
            assert state is not None
            assert state.state == "cool"
            assert state.attributes["temperature"] == 18
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_a_heartbeat_updates_the_temperatures(run_in_hass) -> None:
    """Fields that the unit does not have are ff, and empty ones must not hurt."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            entry = await add_entry(hass)
            unit = await the_unit(entry)

            await fake.publish(
                "CMD_HEARTBEAT",
                {"iTemp": "15", "oTemp": "1d", "fcuTcTemp": "ff", "Power": ""},
            )
            await wait_until(lambda: unit.ac_indoor_temperature == 21)
            assert unit.ac_outdoor_temperature == 29
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_a_heartbeat_reaches_the_diagnostics(run_in_hass) -> None:
    """Its raw values help to read what a unit sends, and hold nothing private."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            entry = await add_entry(hass)
            unit = await the_unit(entry)
            result = await async_get_config_entry_diagnostics(hass, entry)
            assert result["devices"][0]["ac_heartbeat"] is None

            await fake.publish(
                "CMD_HEARTBEAT",
                {"iTemp": "15", "fcuFanRpm": "50", "cduCompHz": "fe"},
            )
            await wait_until(lambda: unit.ac_heartbeat is not None)

            assert unit.ac_heartbeat.indoor_fan_speed == 800
            assert unit.ac_heartbeat.compressor_frequency is None
            result = await async_get_config_entry_diagnostics(hass, entry)
            heartbeat = result["devices"][0]["ac_heartbeat"]
            assert heartbeat["raw"] == {"iTemp": 21, "fcuFanRpm": 80, "cduCompHz": 254}
            assert heartbeat["received_at"].endswith("+00:00")
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_the_diagnostics_name_the_fields_that_toshiba_sends(run_in_hass) -> None:
    """Only then is it known what the units of other accounts could offer."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0] |= {"OpeMode": "2f", "Description": "", "FlapSetting": None}
            entry = await add_entry(hass)

            result = await async_get_config_entry_diagnostics(hass, entry)

            details = result["devices"][0]["details"]
            assert "OpeMode" in details["field_names"]
            assert not {"Description", "FlapSetting"} & set(details["field_names"])
            assert details["operation_modes"] == 0x2F
            assert "Living room" not in str(result)
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_a_new_list_updates_the_details(run_in_hass) -> None:
    """They come with the state, in the same request."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.units[0] |= {"ACModelId": "5", "MeritFeature": "0000"}
            entry = await add_entry(hass)
            unit = await the_unit(entry)
            told = []
            unit.on_state_changed_callback.add(told.append)

            await entry.runtime_data._async_refresh()
            assert not told

            fake.units[0] |= {
                "FilterCleaning": {
                    "CountingHour": 1,
                    "SettingHour": 250,
                    "IsRunning": True,
                },
                "OpeMode": "0a",
                "Heat_temp_min": "10",
                "Heat_temp_max": "1e",
            }
            await entry.runtime_data._async_refresh()
            assert unit.details.filter_hours_left == 249
            assert told == [unit]

            def shown(name: str) -> Any:
                return hass.states.get("climate.living_room").attributes[name]

            assert (shown("min_temp"), shown("max_temp")) == (16, 30)
            # The entity was made for these modes, so theirs wait for the next start
            assert len(shown("hvac_modes")) == 6
            await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            assert set(shown("hvac_modes")) == {"off", "cool", "heat"}
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_a_fault_turns_the_problem_sensor_on(run_in_hass) -> None:
    """The code is in the state, so it costs no request."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            entry = await add_entry(hass)
            problem = "binary_sensor.living_room_problem"
            state = hass.states.get(problem)
            assert (state.state, state.attributes["error_code"]) == ("off", None)
            sent = fake.total

            await fake.publish("CMD_FCU_FROM_AC", {"data": "ff" * 10 + "0f" + "ff" * 8})
            await wait_until(lambda: hass.states.get(problem).state == "on")
            assert hass.states.get(problem).attributes["error_code"] == "0F"

            await fake.publish("CMD_FCU_FROM_AC", {"data": "ff" * 10 + "00" + "ff" * 8})
            await wait_until(lambda: hass.states.get(problem).state == "off")
            assert fake.total == sent

            # A push without the code changes nothing, but a list without it ends it
            await fake.publish("CMD_FCU_FROM_AC", {"data": "ff" * 10 + "0f" + "ff" * 8})
            await fake.publish("CMD_FCU_FROM_AC", {"data": "3043" + "ff" * 17})
            await wait_until(
                lambda: hass.states.get("climate.living_room").state == "heat"
            )
            assert hass.states.get(problem).state == "on"
            fake.units[0]["ACStateData"] = UNIT_STATE[:20] + "ff" + UNIT_STATE[22:]
            await entry.runtime_data._async_refresh()
            assert hass.states.get(problem).state == "off"
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_the_connection_sensor_follows_the_unit(run_in_hass) -> None:
    """A unit without Wi-Fi keeps its last state in the list, so only this shows it."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            online = "binary_sensor.living_room_connectivity"
            fake.offline = {UNIT_ID}
            entry = await add_entry(hass)
            assert hass.states.get(online).state == "off"
            assert hass.states.get("climate.living_room").state != "unavailable"

            # A restart that reuses the list keeps it, with no request
            await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            assert hass.states.get(online).state == "off"
            assert fake.requests["online"] == 1

            # A message can be older than the answer, so for a while it proves nothing
            await wait_until(lambda: entry.runtime_data.connected)
            await fake.publish("CMD_HEARTBEAT", {"iTemp": "15"})
            await wait_until(
                lambda: (
                    hass.states.get("climate.living_room").attributes[
                        "current_temperature"
                    ]
                    == 21
                )
            )
            assert hass.states.get(online).state == "off"

            # Later, what the unit publishes proves that it is back
            entry.runtime_data._online_told_at -= manager_module.MESSAGE_DELAY_S
            await fake.publish("CMD_HEARTBEAT", {"iTemp": "15"})
            await wait_until(lambda: hass.states.get(online).state == "on")
            assert fake.requests["online"] == 1

            # A restart knows that, and still does after a list without an answer
            for status in (0, 503):
                fake.statuses["online"] = status
                if status:
                    await wait_until(lambda: entry.runtime_data.connected)
                    with pytest.raises(ToshibaConnectionError):
                        await entry.runtime_data._async_refresh()
                await hass.config_entries.async_reload(entry.entry_id)
                await hass.async_block_till_done()
                assert hass.states.get(online).state == "on"

            del fake.statuses["online"]
            await wait_until(lambda: entry.runtime_data.connected)
            await entry.runtime_data._async_refresh()
            await hass.async_block_till_done()
            assert hass.states.get(online).state == "off"
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


@pytest.mark.parametrize(
    "answer",
    [None, "text", [None, 5, {}], [{"DeviceId": UNIT_ID}], [{"ConnectionState": "x"}]],
)
def test_an_unexpected_answer_leaves_the_connection_unknown(
    run_in_hass, answer
) -> None:
    """It must not end the setup, and nothing shows that a unit is offline."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.raw_answers["online"] = json.dumps(
                {"IsSuccess": True, "StatusCode": "Success", "ResObj": answer}
            )
            entry = await add_entry(hass)

            state = hass.states.get("binary_sensor.living_room_connectivity")
            assert state.state == "unknown"
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_the_filter_and_the_silent_night_come_with_the_list(run_in_hass) -> None:
    """The silent night can also be pushed, with or without a state."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            left = "sensor.living_room_filter_time_left"
            night = "binary_sensor.living_room_silent_night_mode"
            timer = {"CountingHour": 100, "SettingHour": 250, "IsRunning": True}
            fake.units[0] |= {
                "FunctionSettingsSupport": {"FilterCleaningSupport": True},
                "FilterCleaning": timer,
                "SilentNight": {"IsEnable": True, "IsOperate": False},
            }
            entry = await add_entry(hass)
            registry = er.async_get(hass)
            assert registry.async_get(night).disabled_by is not None
            registry.async_update_entity(night, disabled_by=None)
            await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            assert hass.states.get(left).state == "150"
            assert hass.states.get(night).state == "off"

            timer["CountingHour"] = 251
            await entry.runtime_data._async_refresh()
            await hass.async_block_till_done()
            assert hass.states.get(left).state == "0"

            await wait_until(lambda: entry.runtime_data.connected)
            await fake.publish("CMD_FCU_FROM_AC", {"silentNightStatus": "031606"})
            await wait_until(lambda: hass.states.get(night).state == "on")
            # Neither of these says anything. The last two mean no data, as in a state
            for bad in ("", "zz", "ffffff", "fe1606"):
                await fake.publish("CMD_FCU_FROM_AC", {"silentNightStatus": bad})
            await fake.publish("CMD_FCU_FROM_AC", {"silentNightStatus": "011606"})
            await wait_until(lambda: hass.states.get(night).state == "off")
            told: list[ToshibaAcDevice] = []
            (await the_unit(entry)).on_state_changed_callback.add(told.append)
            for bad in ("ffffff", "fe1606"):
                await fake.publish("CMD_FCU_FROM_AC", {"silentNightStatus": bad})
            await fake.publish("CMD_FCU_FROM_AC", {"silentNightStatus": "031606"})
            await wait_until(lambda: hass.states.get(night).state == "on")
            assert len(told) == 1

            # A list without it, for once, changes nothing, and a push still counts
            del fake.units[0]["SilentNight"]
            await wait_until(lambda: entry.runtime_data.connected)
            await entry.runtime_data._async_refresh()
            assert hass.states.get(night).state == "on"
            for flags, state in (("01", "off"), ("03", "on")):
                await fake.publish("CMD_FCU_FROM_AC", {"silentNightStatus": flags})
                await wait_until(
                    lambda state=state: hass.states.get(night).state == state
                )

            # A restart that reuses the list still knows it
            await hass.config_entries.async_reload(entry.entry_id)
            await hass.async_block_till_done()
            assert hass.states.get(night).state == "on"
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


@pytest.mark.parametrize("group", [{"ACList": None}, {}, None, "group"])
def test_a_group_without_units_costs_nothing(run_in_hass, group) -> None:
    """What a unit tells is also written to the saved list, group by group."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.other_groups = [group]
            entry = await add_entry(hass)
            online = "binary_sensor.living_room_connectivity"
            assert hass.states.get(online).state == "on"
            assert fake.requests["unit"] == 1

            state = RUNNING_STATE
            await fake.publish("CMD_FCU_FROM_AC", {"data": state})
            await wait_until(
                lambda: hass.states.get("climate.living_room").state == "cool"
            )
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_a_unit_without_a_filter_timer_or_a_silent_night_has_no_sensors(
    run_in_hass,
) -> None:
    """The units measured so far showed neither."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            entry = await add_entry(hass)
            registry = er.async_get(hass)
            # Not even if the unit publishes it, which a restart would remember
            await fake.publish("CMD_FCU_FROM_AC", {"silentNightStatus": "031606"})
            await fake.publish("CMD_HEARTBEAT", {"iTemp": "14"})
            unit = await the_unit(entry)
            await wait_until(lambda: unit.ac_indoor_temperature == 20)
            await hass.config_entries.async_reload(entry.entry_id)
            for entity_id in (
                "sensor.living_room_filter_time_left",
                "binary_sensor.living_room_silent_night_mode",
            ):
                assert registry.async_get(entity_id) is None
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_the_problem_sensor_is_unknown_until_the_unit_tells(run_in_hass) -> None:
    """It must not look reassuring until then, and must not miss a later fault."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            state = fake.units[0]["ACStateData"]
            fake.units[0]["ACStateData"] = state[:20] + "ff" + state[22:]
            entry = await add_entry(hass)

            problem = "binary_sensor.living_room_problem"
            assert hass.states.get(problem).state == "unknown"

            await fake.publish("CMD_FCU_FROM_AC", {"data": "ff" * 10 + "04" + "ff" * 8})
            await wait_until(lambda: hass.states.get(problem).state == "on")
            assert hass.states.get(problem).attributes["error_code"] == "04"
            await entry.runtime_data._async_refresh()
            assert hass.states.get(problem).state == "off"
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_bad_frames_do_not_end_the_channel(run_in_hass) -> None:
    """What the cloud sends must never take the connection down."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            entry = await add_entry(hass)
            unit = await the_unit(entry)
            socket = fake.sockets[-1]

            await socket.send_str("not json")
            await socket.send_str("[1, 2]")
            await socket.send_json({"type": "message", "data": "text"})
            await socket.send_json(
                {"type": "message", "data": {"sourceId": "unknown", "payload": {}}}
            )
            await fake.publish("CMD_FCU_FROM_AC", {"data": "zz"})
            await fake.publish("CMD_FCU_FROM_AC", {"data": 5})
            await fake.publish(
                "CMD_FCU_FROM_AC",
                {"data": "30ffffffffffffffffffffffffffffffffffffffffff"},
            )

            await wait_until(lambda: unit.ac_status is ToshibaAcStatus.ON)
            assert len(fake.sockets) == 1
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_a_lost_socket_makes_entities_unavailable_and_reconnects(run_in_hass) -> None:
    """An address works once, so each reconnection asks for a new one."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            with patch(f"{REALTIME}.RETRY_MIN_S", 0.05):
                entry = await add_entry(hass)
                unit = await the_unit(entry)
                assert unit.connected
                state = hass.states.get("climate.living_room")
                assert state is not None and state.state != "unavailable"

                await fake.sockets[-1].close()
                await wait_until(lambda: not unit.connected)
                await hass.async_block_till_done()
                state = hass.states.get("climate.living_room")
                assert state is not None and state.state == "unavailable"

                await wait_until(lambda: unit.connected)
                await hass.async_block_till_done()
                state = hass.states.get("climate.living_room")
                assert state is not None and state.state != "unavailable"
                assert fake.requests["channel"] == 2
                await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_a_refused_socket_waits_longer_each_time(run_in_hass) -> None:
    """Each attempt costs one request, so the waits have to grow."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.refuse_sockets = True
            sleeps: list[float] = []
            real_sleep = asyncio.sleep

            async def record_sleep(delay: float) -> None:
                # This replaces asyncio.sleep for all, so keep only the long waits
                if delay >= 1:
                    sleeps.append(delay)
                await real_sleep(0)

            with (
                patch(f"{REALTIME}.asyncio.sleep", record_sleep),
                patch(
                    "custom_components.toshiba_ac_link.toshiba.manager"
                    ".FIRST_CONNECTION_WAIT_S",
                    0.2,
                ),
            ):
                entry = await add_entry(hass)
                await wait_until(lambda: len(sleeps) >= 8)
                await hass.config_entries.async_unload(entry.entry_id)

            # Full waits double from 10 seconds, half of each is the jitter floor
            assert sleeps[0] >= 5
            assert sleeps[6] >= 320
            assert max(sleeps[:8]) <= 900
            assert fake.requests["channel"] >= 2

    run_in_hass(scenario)


def test_a_command_uses_the_format_of_the_app(run_in_hass) -> None:
    """One request, with what the echo of a command shows. The state follows at once."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            entry = await add_entry(hass)
            unit = await the_unit(entry)

            await hass.services.async_call(
                "climate",
                "set_temperature",
                {"entity_id": "climate.living_room", "temperature": 24},
                blocking=True,
            )

            assert fake.requests["command"] == 1
            command = fake.commands[0]
            device_id = entry.data["device_id"]
            assert command["sourceId"] == device_id
            assert command["targetId"] == [UNIT_ID]
            assert command["cmd"] == "CMD_FCU_TO_AC"
            assert command["messageId"] == f"MB_{device_id[:15].upper()}-00000001"
            assert command["payload"]["data"] == "ffff18" + "ff" * 19
            assert unit.ac_temperature == 24
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


@pytest.mark.parametrize(
    "answer",
    [
        {"Status": "Partial", "FailedTargetIds": [UNIT_ID]},
        {"Status": "Partial", "UnauthorizedTargetIds": [UNIT_ID]},
    ],
)
def test_an_undelivered_command_is_an_error_and_is_not_repeated(
    run_in_hass, answer
) -> None:
    """Repeating a command costs a request, and could undo a later one."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            entry = await add_entry(hass)
            unit = await the_unit(entry)
            fake.command_answer = answer

            with pytest.raises(HomeAssistantError):
                await hass.services.async_call(
                    "climate",
                    "set_temperature",
                    {"entity_id": "climate.living_room", "temperature": 24},
                    blocking=True,
                )

            assert fake.requests["command"] == 1
            assert unit.ac_temperature == 17
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_a_rejected_token_during_a_command_asks_for_the_password(run_in_hass) -> None:
    """The form appears, and the token is never sent again."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            entry = await add_entry(hass)
            fake.statuses["command"] = 401

            for _ in range(3):
                with pytest.raises(HomeAssistantError):
                    await hass.services.async_call(
                        "climate",
                        "set_temperature",
                        {"entity_id": "climate.living_room", "temperature": 24},
                        blocking=True,
                    )
            await hass.async_block_till_done()

            assert fake.requests["command"] == 1
            assert hass.config_entries.flow.async_progress_by_handler(DOMAIN)
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_diagnostics_hold_no_token_or_address(run_in_hass) -> None:
    """A shared diagnostics file holds no account data."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            entry = await add_entry(hass)
            result = await async_get_config_entry_diagnostics(hass, entry)
            text = str(result)
            for secret in (
                fake.token,
                "secret-url",
                "consumer-1",
                ACCOUNT["username"],
                entry.data["device_id"],
                UNIT_ID,
            ):
                assert secret not in text
            assert result["client"]["connected"] is True
            assert result["client"]["requests_this_hour"] == 5
            assert result["client"]["refused_extras"] == []
            assert result["client"]["token_days_left"] == 730
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_the_diagnostics_of_a_token_that_does_not_say_when_it_expires(
    run_in_hass,
) -> None:
    """It still works, since Toshiba decides."""

    async def scenario(hass: HomeAssistant) -> None:
        async with run_fake_toshiba() as fake:
            fake.token = "opaque"
            entry = await add_entry(hass)

            result = await async_get_config_entry_diagnostics(hass, entry)

            assert result["client"]["token_days_left"] is None
            assert result["client"]["connected"] is True
            await hass.config_entries.async_unload(entry.entry_id)

    run_in_hass(scenario)


def test_token_expiry_reads_the_jwt() -> None:
    """A token that says nothing cannot be judged, and is left to Toshiba."""
    assert token_expiry(make_jwt(100)) is not None
    assert token_expiry("opaque") is None
    assert token_expiry("a.b.c") is None
