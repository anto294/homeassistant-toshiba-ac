"""The account: its units, the realtime channel, and the few periodic requests."""

from __future__ import annotations

from collections.abc import Callable
import asyncio
from dataclasses import asdict
from datetime import UTC, datetime
import logging
import struct
import time
from typing import Any

import aiohttp

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError

from .api import LoginResult, ToshibaApi, UnitInfo, parse_units
from .device import ToshibaAcDevice
from .errors import (
    ToshibaAuthError,
    ToshibaBlockedError,
    ToshibaConnectionError,
    ToshibaError,
    translation_of,
)
from .guard import ToshibaGuard, jitter
from .properties import ToshibaAcDeviceEnergyConsumption
from .realtime import ToshibaRealtime
from .unit_details import UnitIdentity

_LOGGER = logging.getLogger(__name__)

# A restart within this time reuses the list of units instead of asking again
UNITS_CACHE_S = 15 * 60

# What this version saves with the list. A list saved by an older one lacks something,
# such as the fault codes in the states until 0.3.0, so it is asked for again, once.
UNITS_FORMAT = 2

# The socket can miss a change while it reconnects, so ask for all the units now
# and then. One request covers every unit of the account.
REFRESH_S = 30 * 60
REFRESH_MIN_S = 5 * 60

# Energy is a yearly total that does not change faster than this
ENERGY_S = 60 * 60

# The model of a unit only changes if its Wi-Fi adapter moves to another one
IDENTITY_S = 30 * 24 * 3600
IDENTITY_RETRY_S = 24 * 3600
IDENTITIES_PER_LIST = 5

# After this many lists in a row without an answer about the connection of the units,
# what is known about it is too old to show
MAX_UNANSWERED = 3

FIRST_CONNECTION_WAIT_S = 10

# Toshiba can accept a command that the unit never applies. An echo normally arrives
# within a second, but changes from the app were seen to take 100 seconds
ECHO_WAIT_S = 2 * 60

# What decoding the data of a unit can raise, when the cloud sends something unexpected
_BAD_DATA_ERRORS = (ValueError, TypeError, IndexError, struct.error)


# ---------------------------
#   ToshibaAcDeviceManager
# ---------------------------
class ToshibaAcDeviceManager:  # pylint: disable=too-many-instance-attributes
    """Everything that belongs to one logged in account."""

    def __init__(  # pylint: disable=too-many-arguments
        self,
        hass: HomeAssistant,
        session: aiohttp.ClientSession,
        guard: ToshibaGuard,
        device_id: str,
        login: LoginResult,
        on_auth_failed: Callable[[], None],
        on_units_changed: Callable[[set[str]], None],
        known_unit_ids: set[str],
        on_unit_identified: Callable[[ToshibaAcDevice], None],
    ) -> None:
        """Store the account. Nothing is requested before connect."""
        self._hass = hass
        self._guard = guard
        self._device_id = device_id
        self._consumer_id = login.consumer_id
        self._on_auth_failed = on_auth_failed
        self._on_units_changed = on_units_changed
        self._known_unit_ids = known_unit_ids
        self._on_unit_identified = on_unit_identified
        self._missing_units: set[str] = set()
        self._api = ToshibaApi(session, guard, device_id, login)
        self._realtime = ToshibaRealtime(
            session,
            self._api.async_get_channel_url,
            self._handle_message,
            self._handle_connection,
        )
        self._devices: dict[str, ToshibaAcDevice] = {}
        self._tasks: list[asyncio.Task[None]] = []
        self._first_connection = asyncio.Event()
        self._refresh_now = asyncio.Event()
        self._message_count = 0
        self._message_counter = 0
        self._awaited_echoes: set[str] = set()
        self._echo_timer: asyncio.TimerHandle | None = None
        self._refresh_at_once = False
        # Whether Toshiba told about the connection of the units, and not too long ago
        self._online_is_known = False
        self._unanswered = 0

    # Start and stop

    async def connect(self) -> None:
        """Load the units, and open the channel. Raises what setup has to react to."""
        self._api.check_token()
        is_new_list = await self._async_load_units()
        self._start_task(self._async_run_realtime(), "realtime")
        self._start_task(self._async_refresh_loop(), "refresh")
        # A saved list is corrected later, and the extras come with that
        if is_new_list:
            self._start_task(self._async_first_extras(), "extras")
        if any(device.supported.ac_energy_report for device in self.devices):
            self._start_task(self._async_energy_loop(), "energy")
        # The channel keeps trying by itself, so a slow start is not a failed one
        try:
            async with asyncio.timeout(FIRST_CONNECTION_WAIT_S):
                await self._first_connection.wait()
        except TimeoutError:
            _LOGGER.debug("The realtime channel is not connected yet")

    def _start_task(self, coroutine: Any, name: str) -> None:
        """Run a loop for as long as the account is loaded."""
        self._tasks.append(
            self._hass.async_create_background_task(
                coroutine, f"toshiba_ac_link {name}"
            )
        )

    async def shutdown(self) -> None:
        """Stop everything, which also closes the socket."""
        self._awaited_echoes.clear()
        self._stop_echo_timer()
        tasks, self._tasks = self._tasks, []
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await self._guard.async_save_now()

    # Units

    @property
    def devices(self) -> list[ToshibaAcDevice]:
        """Return the units."""
        return list(self._devices.values())

    async def get_devices(self) -> list[ToshibaAcDevice]:
        """Return the units, which connect has already loaded."""
        return self.devices

    @property
    def connected(self) -> bool:
        """Return whether the realtime channel is open."""
        return self._realtime.connected

    async def _async_load_units(self) -> bool:
        """Build the units, from a recent answer if a restart left one.

        Return whether the list is new, which the extras need.
        """
        cached = self._guard.cached("units", self._consumer_id)
        if cached and (
            cached.get("format") != UNITS_FORMAT
            or not 0 <= time.time() - cached["at"] < UNITS_CACHE_S
        ):
            cached = None
        if cached:
            groups = cached["groups"]
            # The socket misses what changes while it is closed, so ask again later.
            # This waits REFRESH_MIN_S, so a restart loop cancels it.
            self._refresh_now.set()
        else:
            groups = await self._async_get_groups()
        units, skipped = parse_units(groups)
        for unit in units:
            try:
                device = self._build_device(unit)
            except _BAD_DATA_ERRORS as ex:
                skipped += 1
                _LOGGER.debug("Cannot read a unit: %s", type(ex).__name__)
                continue
            device.on_state_changed_callback.add(self._remember_state)
            self._devices[unit.ac_unique_id] = device
            self._known_unit_ids.add(unit.ac_unique_id)
        if skipped:
            _LOGGER.warning(
                "Skipping %d unit(s) with data that cannot be read, until they can be",
                skipped,
            )
            # Loading with nothing would stay empty until the next restart
            if not self._devices:
                raise ToshibaConnectionError("No unit can be read")
        self._apply_identities()
        if cached:
            # The next list corrects this too
            await self._async_set_online(cached.get("online", {}))
        return not cached

    async def _async_get_groups(self) -> list[dict[str, Any]]:
        """Ask for the list of units, and save it for a restart."""
        groups = await self._api.async_get_groups()
        await self._guard.async_cache(
            "units",
            self._consumer_id,
            {
                "at": time.time(),
                "format": UNITS_FORMAT,
                "groups": groups,
                # A reload can come before the next answer about it
                "online": self._known_online(),
            },
        )
        return groups

    # Extras, which nothing depends on

    async def _async_first_extras(self) -> None:
        """Ask for the extras after a start, which does not wait for them.

        A refusal can stop all requests, so the channel comes first: with it open, the
        entities go on working.
        """
        await self._first_connection.wait()
        await self._async_periodic(lambda: self._async_update_extras(self.devices))

    async def _async_update_extras(self, devices: list[ToshibaAcDevice]) -> None:
        """Ask for the extras of the units in a list that Toshiba just gave."""
        await self._async_update_online(devices)
        await self._async_identify_units(devices)

    async def _async_update_online(self, devices: list[ToshibaAcDevice]) -> None:
        """Ask which units are connected to Toshiba."""
        try:
            online = await self._api.async_get_online([d.ac_unique_id for d in devices])
        except ToshibaBlockedError:
            # After a refusal, nothing would correct what was known
            if not self._api.tells_online:
                await self._async_set_online({})
            raise
        if online is not None:
            self._unanswered = 0
            await self._async_set_online(online)
            return
        self._unanswered += 1
        if self._unanswered >= MAX_UNANSWERED:
            await self._async_set_online({})

    def _apply_identities(self) -> None:
        """Hand the units the models that the list or an earlier answer told."""
        saved = self._guard.cached("identities", self._consumer_id) or {}
        for device in self.devices:
            identity = device.details.identity
            if identity == UnitIdentity():
                found = saved.get(device.ac_unique_id, {}).get("identity")
                identity = UnitIdentity(**found) if found else device.identity
            self._set_identity(device, identity)

    def _set_identity(self, device: ToshibaAcDevice, identity: UnitIdentity) -> None:
        """Take the model of a unit, and tell Home Assistant if it is another one."""
        if identity != device.identity:
            device.identity = identity
            self._on_unit_identified(device)

    async def _async_identify_units(self, devices: list[ToshibaAcDevice]) -> None:
        """Ask for the model of the units whose list does not tell it.

        It takes a request for each unit, so this asks for a few at a time, and then
        not again for a month, or for a day if there was no answer.
        """
        saved = dict(self._guard.cached("identities", self._consumer_id) or {})
        now = time.time()
        due = [
            device
            for device in devices
            if device.details.identity == UnitIdentity()
            and isinstance(device.ac_id, str)
            and not 0
            < saved.get(device.ac_unique_id, {}).get("again", 0) - now
            <= IDENTITY_S
        ]
        # Those never asked for come first, since one refusal ends this for a week
        due.sort(key=lambda d: saved.get(d.ac_unique_id, {}).get("again", 0))
        for device in due[:IDENTITIES_PER_LIST]:
            if not self._api.tells_identity:
                return
            known = saved.get(device.ac_unique_id, {}).get("identity")
            # Before the request, so that whatever happens to it, others get their turn
            saved[device.ac_unique_id] = {
                "again": now + IDENTITY_RETRY_S,
                "identity": known,
            }
            await self._guard.async_cache("identities", self._consumer_id, saved)
            identity = await self._api.async_get_identity(device.ac_id)
            if identity is None:
                continue
            # An answer that names nothing does not undo an earlier one
            if identity == UnitIdentity() and known:
                identity = UnitIdentity(**known)
            saved[device.ac_unique_id] = {
                "again": now + IDENTITY_S,
                "identity": asdict(identity),
            }
            await self._guard.async_cache("identities", self._consumer_id, saved)
            self._set_identity(device, identity)

    async def _async_set_online(self, online: dict[str, bool]) -> None:
        """Hand this to the units, None to those that it does not name."""
        self._online_is_known = bool(online)
        for device in self.devices:
            await device.async_set_online(online.get(device.ac_unique_id))
        self._guard.remember_online(self._consumer_id, self._known_online())

    async def _async_heard_from(self, device: ToshibaAcDevice) -> None:
        """Take what a unit publishes as proof that it is connected.

        Not while Toshiba does not tell about it, since then nothing would show that
        the unit is gone again.
        """
        if self._online_is_known and not device.online:
            await device.async_set_online(True)
            self._guard.remember_online(self._consumer_id, self._known_online())

    def _known_online(self) -> dict[str, bool]:
        """Return which units are connected, for a restart that reuses the list."""
        return {
            device.ac_unique_id: device.online
            for device in self.devices
            if device.online is not None
        }

    def _build_device(self, unit: UnitInfo) -> ToshibaAcDevice:
        """Return a unit, or raise one of _BAD_DATA_ERRORS."""
        return ToshibaAcDevice(
            unit.name,
            unit.ac_id,
            unit.ac_unique_id,
            unit.state,
            unit.firmware_version,
            unit.merit_feature,
            unit.ac_model_id,
            self._async_send_command,
            lambda: self._realtime.connected,
            unit.details,
        )

    def _remember_state(self, device: ToshibaAcDevice) -> None:
        """Keep the saved list correct, for a restart that reuses it."""
        self._guard.remember_unit(
            self._consumer_id,
            device.ac_unique_id,
            ACStateData=device.fcu_state.encode(),
        )

    # Realtime channel

    async def _async_run_realtime(self) -> None:
        """Run the channel, which ends only when the token is rejected."""
        try:
            await self._realtime.async_run()
        except ToshibaAuthError:
            self._on_auth_failed()

    def _handle_connection(self, connected: bool) -> None:
        """Update the entities, and catch up on what the channel may have missed."""
        if connected:
            if self._first_connection.is_set():
                self._refresh_now.set()
            self._first_connection.set()
        for device in self.devices:
            if not connected:
                device.forget_heartbeat()
            self._start_short_task(device.state_changed())

    def _handle_message(self, source_id: str, data: dict[str, Any]) -> None:
        """Hand a published message to its unit."""
        device = self._devices.get(source_id)
        payload = data.get("payload")
        if device is None or not isinstance(payload, dict):
            return
        self._message_count += 1
        self._echo_arrived(str(data.get("messageId")))
        # Sooner than the next request would
        self._start_short_task(self._async_heard_from(device))
        if data.get("cmd") == "CMD_FCU_FROM_AC":
            if isinstance(night := payload.get("silentNightStatus"), str):
                self._start_short_task(self._async_silent_night(device, night))
            if isinstance(hex_state := payload.get("data"), str):
                self._start_short_task(self._async_update_device(device, hex_state))
        elif data.get("cmd") == "CMD_HEARTBEAT":
            self._start_short_task(device.handle_cmd_heartbeat(payload))

    async def _async_update_device(
        self, device: ToshibaAcDevice, hex_state: str
    ) -> None:
        """Merge a state. A value that cannot be decoded must not end the channel."""
        try:
            await device.async_update_state(hex_state)
        except _BAD_DATA_ERRORS as ex:
            _LOGGER.debug("Ignoring a state of %s: %s", device.name, ex)

    async def _async_silent_night(self, device: ToshibaAcDevice, status: str) -> None:
        """Take a silent night that a unit published, also for the next start."""
        if not await device.handle_silent_night(status):
            return
        is_on = device.details.silent_night
        self._guard.remember_unit(
            self._consumer_id,
            device.ac_unique_id,
            SilentNight={"IsEnable": is_on, "IsOperate": is_on},
        )

    def _start_short_task(self, coroutine: Any) -> None:
        """Run work that ends by itself, and that shutdown does not have to wait for."""
        self._hass.async_create_background_task(coroutine, "toshiba_ac_link update")

    # Commands

    async def _async_send_command(self, unit_id: str, hex_state: str) -> None:
        """Hand a command to Toshiba."""
        self._message_counter += 1
        message_id = (
            f"MB_{self._device_id[:15].upper()}-"
            f"{self._message_counter % 100000000:08d}"
        )
        message = {
            "sourceId": self._device_id,
            "messageId": message_id,
            "targetId": [unit_id],
            "cmd": "CMD_FCU_TO_AC",
            "payload": {"data": hex_state},
            "timeStamp": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%f")[:-3] + "Z",
        }
        # Before the request, because an echo can arrive before its answer
        self._awaited_echoes.add(message_id)
        self._stop_echo_timer()
        self._echo_timer = self._hass.loop.call_later(
            ECHO_WAIT_S, self._handle_missing_echo
        )
        try:
            await self._api.async_send_command(message)
        except ToshibaAuthError as ex:
            self._echo_arrived(message_id)
            self._on_auth_failed()
            raise HomeAssistantError(**translation_of(ex)) from ex
        except ToshibaError as ex:
            self._echo_arrived(message_id)
            raise HomeAssistantError(**translation_of(ex)) from ex

    def _stop_echo_timer(self) -> None:
        """Stop waiting for now."""
        if self._echo_timer is not None:
            self._echo_timer.cancel()
            self._echo_timer = None

    def _echo_arrived(self, message_id: str) -> None:
        """Stop waiting for this command, and for all if it was the last."""
        self._awaited_echoes.discard(message_id)
        if not self._awaited_echoes:
            self._stop_echo_timer()

    def _handle_missing_echo(self) -> None:
        """Correct the state after commands with no echo. Never repeat a command.

        It could undo a later one, and costs a request. Each command starts this wait
        over, so a burst of commands costs one list.
        """
        self._echo_timer = None
        self._awaited_echoes.clear()
        # Nothing could have arrived, and the reconnection asks for the list anyway
        if not self.connected:
            return
        _LOGGER.warning(
            "A unit did not confirm a command, which may not have been applied"
        )
        self._refresh_at_once = True
        self._refresh_now.set()

    # Periodic requests

    async def _async_refresh_loop(self) -> None:
        """Ask for the state of all units now and then, and after a reconnection."""
        while True:
            try:
                async with asyncio.timeout(REFRESH_S * jitter(0.9, 1.1)):
                    await self._refresh_now.wait()
                if not self._refresh_at_once:
                    await asyncio.sleep(REFRESH_MIN_S)
            except TimeoutError:
                # The usual way here: the regular wait ended, and nobody asked earlier
                pass
            self._refresh_now.clear()
            self._refresh_at_once = False
            if not await self._async_periodic(self._async_refresh):
                return

    async def _async_refresh(self) -> None:
        """Merge the current state of all units."""
        groups = await self._async_get_groups()
        units, skipped = parse_units(groups)
        listed = []
        for unit in units:
            if device := self._devices.get(unit.ac_unique_id):
                listed.append(device)
                await self._async_update_device(device, unit.state)
                await device.async_update_details(unit.details)
        self._apply_identities()
        removed = self._units_gone_twice(units, skipped)
        if removed or any(self._is_new_and_readable(unit) for unit in units):
            self._on_units_changed(removed)
            return
        # Only about the units of this list, since one that left could be refused for
        # all, and only with the channel open, which a refusal would keep closed
        if self.connected:
            await self._async_update_extras(listed)

    def _units_gone_twice(self, units: list[UnitInfo], skipped: int) -> set[str]:
        """Return the known units that two answers in a row did not list.

        Removing one loses what the user set on it, and a list can be wrong for a
        moment. So an empty list, or one with a unit that cannot be read, says nothing.
        """
        if skipped or not units:
            self._missing_units = set()
            return set()
        missing = self._known_unit_ids - {unit.ac_unique_id for unit in units}
        removed = missing & self._missing_units
        self._missing_units = missing
        return removed

    def _is_new_and_readable(self, unit: UnitInfo) -> bool:
        """Return whether a reload would add this unit, which is the only reason for one."""
        if unit.ac_unique_id in self._devices:
            return False
        try:
            self._build_device(unit)
        except _BAD_DATA_ERRORS:
            return False
        return True

    async def _async_energy_loop(self) -> None:
        """Read the energy once per hour, which a restart does not bring forward."""
        while True:
            cached = self._guard.cached("energy", self._consumer_id)
            age = time.time() - cached["at"] if cached else ENERGY_S
            if cached and 0 <= age < ENERGY_S:
                await self._async_apply_energy(cached["units"])
                await asyncio.sleep((ENERGY_S - age) * jitter(1, 1.1))
            if not await self._async_periodic(self._async_fetch_energy):
                return
            await asyncio.sleep(ENERGY_S * jitter(1, 1.1))

    async def _async_fetch_energy(self) -> None:
        """Read the energy of the units that report it."""
        units = await self._api.async_get_energy(
            [d.ac_unique_id for d in self.devices if d.supported.ac_energy_report]
        )
        await self._guard.async_cache(
            "energy", self._consumer_id, {"at": time.time(), "units": units}
        )
        await self._async_apply_energy(units)

    async def _async_apply_energy(self, units: dict[str, int]) -> None:
        """Hand the readings to their units."""
        since = datetime(datetime.now().year, 1, 1).astimezone(UTC)
        for unit_id, energy_wh in units.items():
            if device := self._devices.get(unit_id):
                await device.handle_update_ac_energy_consumption(
                    ToshibaAcDeviceEnergyConsumption(energy_wh, since)
                )

    async def _async_periodic(self, request: Any) -> bool:
        """Run a periodic request. A failure waits for the next turn, with no retry."""
        try:
            await request()
        except ToshibaAuthError:
            self._on_auth_failed()
            return False
        except ToshibaBlockedError as ex:
            _LOGGER.warning("Toshiba asked to slow down: %s", ex)
            await asyncio.sleep(ex.retry_after)
        except ToshibaError as ex:
            _LOGGER.debug("Periodic request failed: %s", ex)
        except Exception:  # pylint: disable=broad-except
            # The loop must go on, and it waits for its next turn before any retry
            _LOGGER.exception("Periodic request failed unexpectedly")
        return True

    def diagnostics(self) -> dict[str, Any]:
        """Return counters without secrets."""
        return {
            "connected": self.connected,
            "messages_received": self._message_count,
            "token_days_left": self._api.token_days_left,
            **self._guard.diagnostics(self._consumer_id),
        }
