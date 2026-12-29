# Based on toshiba_ac_community/device/__init__.py, see NOTICE.
# Copyright 2021 Kamil Sroka

# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at

#     http://www.apache.org/licenses/LICENSE-2.0

# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""One air conditioner: its state, what it supports, and how to change it."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from dataclasses import replace
from datetime import UTC, datetime
import inspect
import logging
import struct
from typing import Any, Generic, TypeVar

from homeassistant.exceptions import HomeAssistantError

from ..const import DOMAIN
from .fcu_state import ToshibaAcFcuState
from .features import COMMERCIAL_MODELS, ToshibaAcFeatures
from .heartbeat import ToshibaAcHeartbeat
from .properties import (
    ToshibaAcAirPureIon,
    ToshibaAcDeviceEnergyConsumption,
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
from .unit_details import UnitDetails, UnitIdentity

_LOGGER = logging.getLogger(__name__)

T = TypeVar("T")

# The state is 19 bytes in the library's encoding, and 22 in the app's commands
COMMAND_HEX_LENGTH = 44

# In 8 °C mode the wire value is the target plus 16, so entering and leaving the mode
# with the same wire value turns 18 °C into 2 °C, and 13 °C into 29 °C
TARGET_ENTERING_8C = 8
TARGET_LEAVING_8C = 20

# A commercial unit has one frost protection target, sent as it is, and tells the
# limits of the others. These two are what the app uses without them.
COMMERCIAL_LIMITS = (18, 29)
TARGET_MODES = frozenset(
    {ToshibaAcMode.AUTO, ToshibaAcMode.COOL, ToshibaAcMode.DRY, ToshibaAcMode.HEAT}
)
COMMERCIAL_TARGET_LEAVING_8C = 18

# A commercial unit shows its fault as a letter and a number: 41 is E01, and 61 is F01
COMMERCIAL_FAULT_LETTERS = "EFHJLP"


# ---------------------------
#   ToshibaAcCallback
# ---------------------------
class ToshibaAcCallback(Generic[T]):
    """A list of functions to call, with or without await."""

    def __init__(self) -> None:
        """Start empty."""
        self.callbacks: list[Callable[[T], Awaitable[None] | None]] = []

    def add(self, callback: Callable[[T], Awaitable[None] | None]) -> None:
        """Add a function, once."""
        if callback not in self.callbacks:
            self.callbacks.append(callback)

    def remove(self, callback: Callable[[T], Awaitable[None] | None]) -> None:
        """Remove a function."""
        if callback in self.callbacks:
            self.callbacks.remove(callback)

    async def __call__(self, value: T) -> None:
        """Call the functions."""
        for callback in list(self.callbacks):
            result = callback(value)
            if inspect.isawaitable(result):
                await result


# ---------------------------
#   ToshibaAcDevice
# ---------------------------
class ToshibaAcDevice:  # pylint: disable=too-many-public-methods
    """One unit. Its state comes from the realtime channel and the list of units."""

    def __init__(  # pylint: disable=too-many-arguments
        self,
        name: str,
        ac_id: str,
        ac_unique_id: str,
        initial_ac_state: str,
        firmware_version: str,
        merit_feature: str,
        ac_model_id: str,
        send_command: Callable[[str, str], Awaitable[None]],
        is_connected: Callable[[], bool],
        details: UnitDetails | None = None,
    ) -> None:
        """Decode the first state, and what the unit supports."""
        self.name = name
        self.ac_id = ac_id
        self.ac_unique_id = ac_unique_id
        self.firmware_version = firmware_version
        # Kept for behaviour the feature bits cannot express, and for diagnostics
        self.merit_feature = merit_feature
        self.ac_model_id = ac_model_id
        self._send_command = send_command
        self._is_connected = is_connected
        self.details = details or UnitDetails()
        # Whether the unit is connected to Toshiba, or None if Toshiba does not tell
        self.online: bool | None = None
        self.identity = UnitIdentity()
        self.fcu_state = ToshibaAcFcuState.from_hex_state(initial_ac_state)
        self._supported = ToshibaAcFeatures.from_merit_string_and_model(
            merit_feature,
            ac_model_id,
            self.details.operation_modes,
            self.details.has_vanes,
            self.details.frost_target is not None,
        )
        self._declares_independent_vanes = ToshibaAcFeatures.declares_independent_vanes(
            merit_feature, ac_model_id
        )
        self._seen_independent_swing = False
        self._on_state_changed_callback: ToshibaAcCallback[ToshibaAcDevice] = (
            ToshibaAcCallback()
        )
        self._on_energy_consumption_changed_callback: ToshibaAcCallback[
            ToshibaAcDevice
        ] = ToshibaAcCallback()
        self._on_heartbeat_callback: ToshibaAcCallback[ToshibaAcDevice] = (
            ToshibaAcCallback()
        )
        self._ac_energy_consumption: ToshibaAcDeviceEnergyConsumption | None = None
        self._ac_heartbeat: ToshibaAcHeartbeat | None = None
        self._target_before_8c: int | None = None

    @property
    def connected(self) -> bool:
        """Return whether pushes can reach this unit's state."""
        return self._is_connected()

    async def async_update_state(
        self, hex_state: str, *, is_whole: bool = False
    ) -> None:
        """Merge a state, in which unchanged fields have the value ff.

        A whole one, as the list holds, also tells what is over by leaving it out.
        """
        changed = self.fcu_state.update(hex_state, is_whole)
        # The saved target belongs to one visit to 8 °C mode, however that visit ended.
        # A command that failed changes no state, so its next attempt still has it.
        if not self.in_8c_mode:
            self._target_before_8c = None
        if changed:
            await self.state_changed()

    async def async_update_details(self, details: UnitDetails) -> None:
        """Take what a new list of units says besides the state.

        It can lack something for once, and then what was known still counts. The modes
        and the vanes only count from the next start, since the entities are made then.
        """
        details = details.or_else(self.details)
        if details != self.details:
            self.details = details
            await self.state_changed()

    async def handle_silent_night(self, status: str) -> bool:
        """Read the silent night from a push, which starts with a byte of flags.

        Bit 0 says that the schedule is set, and bit 1 that it is on now. The hours of
        the schedule follow. Return whether it told anything. A unit whose list entry
        does not tell it has no sensor for it, so there it counts for nothing.
        """
        if self.details.silent_night is None:
            return False
        try:
            flags = bytes.fromhex(status)[0]
        except (IndexError, ValueError):
            return False
        # As in a state, these mean no data
        if flags >= 0xFE:
            return False
        await self.async_update_details(
            replace(self.details, silent_night=flags & 0x03 == 0x03)
        )
        return True

    async def async_set_online(self, online: bool | None) -> None:
        """Take whether the unit is connected to Toshiba."""
        if online is not self.online:
            self.online = online
            await self.state_changed()

    async def state_changed(self) -> None:
        """Tell the entities."""
        if self.fcu_state.uses_independent_swing:
            self._seen_independent_swing = True
        await self.on_state_changed_callback(self)

    async def handle_cmd_heartbeat(self, payload: dict[str, Any]) -> None:
        """Read the temperatures and the diagnostic values of a heartbeat.

        Each value is one hex byte, but the cloud can send an empty one, which must
        not lose the others. Temperatures are signed. The state only changes with
        the temperatures, while the heartbeat callbacks hear every heartbeat that
        has a value, since its arrival tells that the values are fresh.
        """
        data: dict[str, int] = {}
        for key, value in payload.items():
            try:
                raw = bytes.fromhex(value)
                if len(raw) == 1:
                    data[key] = struct.unpack("b" if "Temp" in key else "B", raw)[0]
            except (TypeError, ValueError):
                continue
        if not data:
            return
        self._ac_heartbeat = ToshibaAcHeartbeat.from_data(data, datetime.now(UTC))
        if self.fcu_state.update_from_hbt(data):
            await self.state_changed()
        await self.on_heartbeat_callback(self)

    def forget_heartbeat(self) -> None:
        """Drop the last heartbeat, which a lost channel makes too old to show.

        The state gets a fresh list after a reconnection, but nothing can ask for
        a heartbeat, and the next one can be many minutes away. Until then, what
        the compressor did before the loss must not look like what it does now.
        """
        self._ac_heartbeat = None

    async def handle_update_ac_energy_consumption(
        self, val: ToshibaAcDeviceEnergyConsumption
    ) -> None:
        """Store a new energy reading."""
        if self._ac_energy_consumption != val:
            self._ac_energy_consumption = val
            await self.on_energy_consumption_changed_callback(self)

    def _limit_to_supported(
        self, state: ToshibaAcFcuState, future: ToshibaAcFcuState
    ) -> None:
        """Remove from a command what the unit cannot do in the mode it will be in."""
        supported = self.supported.for_ac_mode(future.ac_mode)
        if future.ac_fan_mode not in supported.ac_fan_mode:
            state.ac_fan_mode = ToshibaAcFanMode.NONE
        # A per-axis command needs a unit that reported independent vanes, which proves
        # the hardware even when the merit string does not declare these positions
        if (
            not state.uses_independent_swing
            and future.ac_swing_mode not in supported.ac_swing_mode
        ):
            state.ac_swing_mode = ToshibaAcSwingMode.NONE
        if future.ac_power_selection not in supported.ac_power_selection:
            state.ac_power_selection = ToshibaAcPowerSelection.NONE
        if future.ac_merit_b not in supported.ac_merit_b:
            state.ac_merit_b = ToshibaAcMeritB.OFF
        # A unit can be in an 8 °C mode that is not offered here, and must stay in it. But
        # a commercial unit then only shows targets for the room, and one of those ends it.
        stays_in_8c = (
            self.in_8c_mode
            and future.ac_mode == ToshibaAcMode.HEAT
            and state.ac_merit_a == ToshibaAcMeritA.NONE
            and not (self._is_commercial and state.ac_temperature is not None)
        )
        if future.ac_merit_a not in supported.ac_merit_a and not stays_in_8c:
            state.ac_merit_a = ToshibaAcMeritA.OFF
        if future.ac_air_pure_ion not in supported.ac_air_pure_ion:
            state.ac_air_pure_ion = ToshibaAcAirPureIon.NONE
        if future.ac_self_cleaning not in supported.ac_self_cleaning:
            state.ac_self_cleaning = ToshibaAcSelfCleaning.NONE

    async def send_state_to_ac(self, state: ToshibaAcFcuState) -> None:
        """Send a command, and show its result right away.

        The unit's answer can take more than a minute to arrive, and shows the same
        values. Without this, the entity would jump back until then.
        """
        # Only what the command sets: a unit can already be in a mode outside its
        # features, and it must still be possible to turn it off
        if state.ac_status not in self.supported.ac_status:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="unsupported_status",
                translation_placeholders={
                    "unit": self.name,
                    "status": state.ac_status.name,
                },
            )
        if state.ac_mode not in self.supported.ac_mode:
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="unsupported_mode",
                translation_placeholders={
                    "unit": self.name,
                    "mode": state.ac_mode.name,
                },
            )
        # 8 °C mode that the unit still reports in another mode must not come back with
        # a change to heat
        if (
            state.ac_mode == ToshibaAcMode.HEAT
            and state.ac_merit_a == ToshibaAcMeritA.NONE
            and self.ac_mode != ToshibaAcMode.HEAT
            and self.ac_merit_a == ToshibaAcMeritA.HEATING_8C
        ):
            state.ac_merit_a = ToshibaAcMeritA.OFF
        future = ToshibaAcFcuState.from_hex_state(self.fcu_state.encode())
        future.update(state.encode())
        self._limit_to_supported(state, future)

        # Wireless LED support is not in the merit string: a unit that has it reports it
        if (
            state.ac_wireless_led != ToshibaAcWirelessLed.NONE
            and self.ac_wireless_led == ToshibaAcWirelessLed.NONE
        ):
            state.ac_wireless_led = ToshibaAcWirelessLed.NONE

        # Turning on has to clear self cleaning
        if (
            state.ac_status == ToshibaAcStatus.ON
            and self.ac_self_cleaning == ToshibaAcSelfCleaning.ON
        ):
            state.stop_self_cleaning(self.fcu_state)

        # What _limit_to_supported left decides, since a mode without 8 °C takes it out
        in_8c = self.in_8c_mode
        entering_8c = not in_8c and state.ac_merit_a == ToshibaAcMeritA.HEATING_8C
        leaving_8c = in_8c and state.ac_merit_a not in (
            ToshibaAcMeritA.NONE,
            ToshibaAcMeritA.HEATING_8C,
        )
        if state.ac_temperature is None:
            if entering_8c:
                state.ac_temperature = (
                    self.details.frost_target
                    if self._is_commercial
                    else TARGET_ENTERING_8C
                )
            elif leaving_8c:
                state.ac_temperature = self._target_after_8c(future.ac_mode)
            elif not in_8c and state.ac_mode in TARGET_MODES:
                state.ac_temperature = self._target_for_new_mode(state.ac_mode)
        target_before_8c = self.ac_temperature if entering_8c else None

        # In 8 °C mode the wire value is 16 degrees above the setpoint
        if (
            not self._is_commercial
            and state.ac_temperature is not None
            and future.ac_mode == ToshibaAcMode.HEAT
            and (entering_8c or (in_8c and not leaving_8c))
        ):
            state.ac_temperature = state.ac_temperature + 16

        hex_state = state.encode()
        await self._send_command(
            self.ac_unique_id, hex_state.ljust(COMMAND_HEX_LENGTH, "f")
        )
        if entering_8c:
            self._target_before_8c = target_before_8c
        await self.async_update_state(hex_state)

    @property
    def ac_status(self) -> ToshibaAcStatus:
        """Return whether the unit is on."""
        return self.fcu_state.ac_status

    async def set_ac_status(self, val: ToshibaAcStatus) -> None:
        """Turn the unit on or off."""
        state = ToshibaAcFcuState()
        state.ac_status = val
        await self.send_state_to_ac(state)

    @property
    def ac_mode(self) -> ToshibaAcMode:
        """Return the mode."""
        return self.fcu_state.ac_mode

    async def set_ac_mode(self, val: ToshibaAcMode) -> None:
        """Set the mode."""
        state = ToshibaAcFcuState()
        state.ac_mode = val
        await self.send_state_to_ac(state)

    async def turn_on_in_mode(self, val: ToshibaAcMode) -> None:
        """Turn the unit on in a mode, with one command."""
        state = ToshibaAcFcuState()
        state.ac_status = ToshibaAcStatus.ON
        state.ac_mode = val
        await self.send_state_to_ac(state)

    @property
    def ac_temperature(self) -> int | None:
        """Return the setpoint. In 8 °C mode the wire value is 16 degrees above it."""
        value = self.fcu_state.ac_temperature
        if value is not None and self.in_8c_mode and not self._is_commercial:
            return value - 16
        return value

    @property
    def in_8c_mode(self) -> bool:
        """Return whether the 8 °C mode is on, which commercial units call frost protection.

        A unit can go on reporting it in another mode, where it means nothing.
        """
        return (
            self.ac_mode == ToshibaAcMode.HEAT
            and self.ac_merit_a == ToshibaAcMeritA.HEATING_8C
        )

    @property
    def _is_commercial(self) -> bool:
        """Return whether this is a light commercial, VRF or IMS unit."""
        return self.ac_model_id in COMMERCIAL_MODELS

    def _target_after_8c(self, mode: ToshibaAcMode) -> int:
        """Return the setpoint that goes with leaving 8 °C mode, for the mode after it."""
        if not self._is_commercial:
            return self._target_before_8c or TARGET_LEAVING_8C
        low, high = self._commercial_limits_in(mode)
        target = self._target_before_8c or COMMERCIAL_TARGET_LEAVING_8C
        return min(max(target, low), high)

    def _target_for_new_mode(self, mode: ToshibaAcMode) -> int | None:
        """Return the setpoint that a mode needs, or None if the one there can stay."""
        target = self.ac_temperature
        if not self._is_commercial or target is None:
            return None
        low, high = self._commercial_limits_in(mode)
        return None if low <= target <= high else min(max(target, low), high)

    def _commercial_limits_in(self, mode: ToshibaAcMode) -> tuple[int, int]:
        """Return the limits of the setpoint of a commercial unit in a mode.

        The widest ones of all its modes for one without a setpoint, such as the fan or
        NONE, since a setpoint of any of them can stay there.
        """
        modes = {mode} if mode in TARGET_MODES else set(self._supported.ac_mode)
        limits = [
            self.details.target_limits.get(mode.name, COMMERCIAL_LIMITS)
            for mode in modes & TARGET_MODES
        ] or [COMMERCIAL_LIMITS]
        return min(low for low, _ in limits), max(high for _, high in limits)

    def _commercial_frost_limits(self) -> tuple[int, int] | None:
        """Return the only setpoint of the frost protection, if it is on.

        In one that is not offered here, the limits of the room show, and a setpoint of
        those ends it.
        """
        target = self.details.frost_target
        if (
            target is None
            or not self.in_8c_mode
            or ToshibaAcMeritA.HEATING_8C not in self._supported.ac_merit_a
        ):
            return None
        return target, target

    @property
    def commercial_limits(self) -> tuple[int, int] | None:
        """Return the limits of the setpoint now, or None if the unit is not commercial."""
        if not self._is_commercial:
            return None
        return self._commercial_frost_limits() or self._commercial_limits_in(
            self.ac_mode
        )

    @property
    def commercial_range(self) -> tuple[int, int] | None:
        """Return the limits over all modes, or None if the unit is not commercial.

        One action can set a mode and a setpoint, and Home Assistant checks that against
        the limits from before the action. The frost protection only shows its own
        setpoint, as on the home units.
        """
        if not self._is_commercial:
            return None
        return self._commercial_frost_limits() or self._commercial_limits_in(
            ToshibaAcMode.NONE
        )

    async def set_ac_temperature(self, val: int | float | None) -> None:
        """Set the setpoint, rounded to a whole degree."""
        state = ToshibaAcFcuState()
        state.ac_temperature = val
        await self.send_state_to_ac(state)

    @property
    def ac_fan_mode(self) -> ToshibaAcFanMode:
        """Return the fan mode."""
        return self.fcu_state.ac_fan_mode

    async def set_ac_fan_mode(self, val: ToshibaAcFanMode) -> None:
        """Set the fan mode."""
        state = ToshibaAcFcuState()
        state.ac_fan_mode = val
        await self.send_state_to_ac(state)

    @property
    def ac_swing_mode(self) -> ToshibaAcSwingMode:
        """Return the swing mode."""
        return self.fcu_state.ac_swing_mode

    async def set_ac_swing_mode(self, val: ToshibaAcSwingMode) -> None:
        """Set the swing mode."""
        state = ToshibaAcFcuState()
        state.ac_swing_mode = val
        await self.send_state_to_ac(state)

    @property
    def supports_independent_swing(self) -> bool:
        """Return whether the unit has separate vertical and horizontal swing.

        Either it says so, and its Wi-Fi adapter too, as the app requires, or it
        reported that encoding once. Sticky, because units report the legacy bytes
        again after a legacy preset command.
        """
        if self.fcu_state.uses_independent_swing:
            self._seen_independent_swing = True
        return self._seen_independent_swing or (
            self._declares_independent_vanes and self.details.fix_grill_support
        )

    @property
    def ac_vertical_swing_mode(self) -> ToshibaAcVerticalSwingMode:
        """Return the vertical swing."""
        return self.fcu_state.ac_vertical_swing_mode

    async def set_ac_vertical_swing_mode(self, val: ToshibaAcVerticalSwingMode) -> None:
        """Set the vertical swing."""
        await self._set_independent_swing(val, self.ac_horizontal_swing_mode)

    @property
    def ac_horizontal_swing_mode(self) -> ToshibaAcHorizontalSwingMode:
        """Return the horizontal swing."""
        return self.fcu_state.ac_horizontal_swing_mode

    async def set_ac_horizontal_swing_mode(
        self, val: ToshibaAcHorizontalSwingMode
    ) -> None:
        """Set the horizontal swing."""
        await self._set_independent_swing(self.ac_vertical_swing_mode, val)

    async def _set_independent_swing(
        self,
        vertical: ToshibaAcVerticalSwingMode,
        horizontal: ToshibaAcHorizontalSwingMode,
    ) -> None:
        """Set both swing axes, on a unit that reported having them."""
        if not self.supports_independent_swing:
            _LOGGER.warning("[%s] Independent swing is not supported", self.name)
            return
        state = ToshibaAcFcuState()
        state.set_ac_independent_swing(vertical, horizontal)
        await self.send_state_to_ac(state)

    @property
    def ac_power_selection(self) -> ToshibaAcPowerSelection:
        """Return the power selection."""
        return self.fcu_state.ac_power_selection

    async def set_ac_power_selection(self, val: ToshibaAcPowerSelection) -> None:
        """Set the power selection."""
        state = ToshibaAcFcuState()
        state.ac_power_selection = val
        await self.send_state_to_ac(state)

    @property
    def ac_merit_b(self) -> ToshibaAcMeritB:
        """Return merit B."""
        return self.fcu_state.ac_merit_b

    async def set_ac_merit_b(self, val: ToshibaAcMeritB) -> None:
        """Set merit B."""
        state = ToshibaAcFcuState()
        state.ac_merit_b = val
        await self.send_state_to_ac(state)

    @property
    def ac_merit_a(self) -> ToshibaAcMeritA:
        """Return merit A."""
        return self.fcu_state.ac_merit_a

    async def set_ac_merit_a(self, val: ToshibaAcMeritA) -> None:
        """Set merit A."""
        state = ToshibaAcFcuState()
        state.ac_merit_a = val
        await self.send_state_to_ac(state)

    @property
    def ac_air_pure_ion(self) -> ToshibaAcAirPureIon:
        """Return the air purifier state."""
        return self.fcu_state.ac_air_pure_ion

    async def set_ac_air_pure_ion(self, val: ToshibaAcAirPureIon) -> None:
        """Set the air purifier."""
        state = ToshibaAcFcuState()
        state.ac_air_pure_ion = val
        await self.send_state_to_ac(state)

    @property
    def ac_indoor_temperature(self) -> int | None:
        """Return the indoor temperature."""
        return self.fcu_state.ac_indoor_temperature

    @property
    def ac_outdoor_temperature(self) -> int | None:
        """Return the outdoor temperature."""
        return self.fcu_state.ac_outdoor_temperature

    @property
    def reports_faults(self) -> bool:
        """Return whether the unit tells if it has a fault."""
        return self.fcu_state.ac_fault is not None

    @property
    def fault_code(self) -> str | None:
        """Return the fault as the Toshiba app and the remote show it, or None."""
        fault = self.fcu_state.ac_fault
        if not fault:
            return None
        if self._is_commercial and fault >= 0x40:
            return f"{COMMERCIAL_FAULT_LETTERS[(fault >> 5) - 2]}{fault & 0x1F:02}"
        return f"{fault:02X}"

    @property
    def ac_self_cleaning(self) -> ToshibaAcSelfCleaning:
        """Return the self cleaning state."""
        return self.fcu_state.ac_self_cleaning

    @property
    def ac_wireless_led(self) -> ToshibaAcWirelessLed:
        """Return the wireless LED state."""
        return self.fcu_state.ac_wireless_led

    async def set_ac_wireless_led(self, val: ToshibaAcWirelessLed) -> None:
        """Set the wireless LED."""
        state = ToshibaAcFcuState()
        state.ac_wireless_led = val
        await self.send_state_to_ac(state)

    @property
    def ac_energy_consumption(self) -> ToshibaAcDeviceEnergyConsumption | None:
        """Return the energy used since the start of the year."""
        return self._ac_energy_consumption

    @property
    def on_state_changed_callback(self) -> ToshibaAcCallback[ToshibaAcDevice]:
        """Return the callbacks for a change of the state or the connection."""
        return self._on_state_changed_callback

    @property
    def ac_heartbeat(self) -> ToshibaAcHeartbeat | None:
        """Return the last heartbeat, or None before the first one on this connection."""
        return self._ac_heartbeat

    @property
    def on_heartbeat_callback(self) -> ToshibaAcCallback[ToshibaAcDevice]:
        """Return the callbacks for every heartbeat."""
        return self._on_heartbeat_callback

    @property
    def on_energy_consumption_changed_callback(
        self,
    ) -> ToshibaAcCallback[ToshibaAcDevice]:
        """Return the callbacks for a new energy reading."""
        return self._on_energy_consumption_changed_callback

    @property
    def supported(self) -> ToshibaAcFeatures:
        """Return what the unit supports.

        Not every unit with H.DA declares it, so it is also learned from the unit
        reporting it. Sticky, like supports_independent_swing.
        """
        if (
            self.fcu_state.ac_swing_mode == ToshibaAcSwingMode.HADA
            and ToshibaAcSwingMode.HADA not in self._supported.ac_swing_mode
        ):
            self._supported.ac_swing_mode.append(ToshibaAcSwingMode.HADA)
        return self._supported
