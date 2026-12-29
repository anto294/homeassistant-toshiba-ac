# Copyright 2022 Kamil Sroka

# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at

#     http://www.apache.org/licenses/LICENSE-2.0

# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

from __future__ import annotations

import logging
import struct
import typing as t

from .properties import (
    ToshibaAcAirPureIon,
    ToshibaAcFanMode,
    ToshibaAcMeritA,
    ToshibaAcMeritB,
    ToshibaAcMode,
    ToshibaAcPowerSelection,
    ToshibaAcSelfCleaning,
    ToshibaAcStatus,
    ToshibaAcSwingMode,
)
from .properties import pretty_enum_name

logger = logging.getLogger(__name__)

# Light commercial, VRF and IMS units
COMMERCIAL_MODELS = frozenset({"5", "6", "7"})

# The modes of a commercial unit, in the bits of its OpeMode
COMMERCIAL_MODE_BITS = {
    0x20: ToshibaAcMode.AUTO,
    0x02: ToshibaAcMode.COOL,
    0x04: ToshibaAcMode.DRY,
    0x01: ToshibaAcMode.FAN,
    0x08: ToshibaAcMode.HEAT,
}


class ToshibaAcFeatures:
    MERIT_BITS_STRUCT = struct.Struct("????????????????")

    DISABLED_AC_MERIT_B_FOR_MODE: t.Dict[ToshibaAcMode, t.List[ToshibaAcMeritB]] = {
        ToshibaAcMode.AUTO: [
            ToshibaAcMeritB.FIREPLACE_1,
            ToshibaAcMeritB.FIREPLACE_2,
        ],
        ToshibaAcMode.COOL: [
            ToshibaAcMeritB.FIREPLACE_1,
            ToshibaAcMeritB.FIREPLACE_2,
        ],
        ToshibaAcMode.DRY: [
            ToshibaAcMeritB.FIREPLACE_1,
            ToshibaAcMeritB.FIREPLACE_2,
        ],
        ToshibaAcMode.HEAT: [],
        ToshibaAcMode.FAN: [
            ToshibaAcMeritB.FIREPLACE_1,
            ToshibaAcMeritB.FIREPLACE_2,
        ],
    }

    DISABLED_AC_MERIT_A_FOR_MODE: t.Dict[ToshibaAcMode, t.List[ToshibaAcMeritA]] = {
        ToshibaAcMode.AUTO: [
            ToshibaAcMeritA.HEATING_8C,
            ToshibaAcMeritA.SLEEP_CARE,
            ToshibaAcMeritA.FLOOR,
        ],
        ToshibaAcMode.COOL: [
            ToshibaAcMeritA.HEATING_8C,
            ToshibaAcMeritA.SLEEP_CARE,
            ToshibaAcMeritA.FLOOR,
        ],
        ToshibaAcMode.DRY: [
            ToshibaAcMeritA.HIGH_POWER,
            ToshibaAcMeritA.ECO,
            ToshibaAcMeritA.CDU_SILENT_1,
            ToshibaAcMeritA.CDU_SILENT_2,
            ToshibaAcMeritA.HEATING_8C,
            ToshibaAcMeritA.SLEEP_CARE,
            ToshibaAcMeritA.FLOOR,
        ],
        ToshibaAcMode.HEAT: [],
        ToshibaAcMode.FAN: [
            ToshibaAcMeritA.HIGH_POWER,
            ToshibaAcMeritA.ECO,
            ToshibaAcMeritA.CDU_SILENT_1,
            ToshibaAcMeritA.CDU_SILENT_2,
            ToshibaAcMeritA.HEATING_8C,
            ToshibaAcMeritA.SLEEP_CARE,
            ToshibaAcMeritA.FLOOR,
        ],
    }

    def __init__(
        self,
        ac_status: t.List[ToshibaAcStatus],
        ac_mode: t.List[ToshibaAcMode],
        ac_fan_mode: t.List[ToshibaAcFanMode],
        ac_swing_mode: t.List[ToshibaAcSwingMode],
        ac_power_selection: t.List[ToshibaAcPowerSelection],
        ac_merit_b: t.List[ToshibaAcMeritB],
        ac_merit_a: t.List[ToshibaAcMeritA],
        ac_air_pure_ion: t.List[ToshibaAcAirPureIon],
        ac_self_cleaning: t.List[ToshibaAcSelfCleaning],
        ac_energy_report: bool,
    ) -> None:
        self._ac_status = ac_status
        self._ac_mode = ac_mode
        self._ac_fan_mode = ac_fan_mode
        self._ac_swing_mode = ac_swing_mode
        self._ac_power_selection = ac_power_selection
        self._ac_merit_b = ac_merit_b
        self._ac_merit_a = ac_merit_a
        self._ac_air_pure_ion = ac_air_pure_ion
        self._ac_self_cleaning = ac_self_cleaning
        self._ac_energy_report = ac_energy_report

    @classmethod
    def from_merit_string_and_model(
        cls,
        merit_feature_hexstring: str,
        ac_model_id: str,
        operation_modes: t.Optional[int] = None,
        has_vanes: bool = True,
        has_frost_target: bool = True,
    ) -> ToshibaAcFeatures:
        if ac_model_id in COMMERCIAL_MODELS:
            return cls._of_commercial_unit(
                merit_feature_hexstring, operation_modes, has_vanes, has_frost_target
            )

        s_ac_status = list(ToshibaAcStatus)
        s_ac_mode = [ToshibaAcMode.NONE]
        s_ac_fan_mode = list(ToshibaAcFanMode)
        s_ac_swing_mode = [
            ToshibaAcSwingMode.NONE,
            ToshibaAcSwingMode.OFF,
            ToshibaAcSwingMode.SWING_VERTICAL,
        ]
        s_ac_power_selection = list(ToshibaAcPowerSelection)
        s_ac_merit_b = [ToshibaAcMeritB.NONE, ToshibaAcMeritB.OFF]
        s_ac_merit_a = [
            ToshibaAcMeritA.NONE,
            ToshibaAcMeritA.OFF,
            ToshibaAcMeritA.SLEEP_CARE,
            ToshibaAcMeritA.COMFORT,
        ]
        s_ac_pure_ion = [ToshibaAcAirPureIon.NONE, ToshibaAcAirPureIon.OFF]
        s_ac_self_cleaning = list(ToshibaAcSelfCleaning)
        s_ac_energy_report = False

        # Make sure merit feature string has 4 characters
        merit_feature_hexstring = f"{merit_feature_hexstring:<04.4}"

        merit_bits = ToshibaAcFeatures.MERIT_BITS_STRUCT.unpack(
            bytes.fromhex(
                "0" + "0".join(f"{int(merit_feature_hexstring, base=16):016b}")
            )
        )

        s_ac_mode.extend(
            {
                (False, False): [
                    ToshibaAcMode.AUTO,
                    ToshibaAcMode.COOL,
                    ToshibaAcMode.DRY,
                    ToshibaAcMode.FAN,
                    ToshibaAcMode.HEAT,
                ],
                (False, True): [ToshibaAcMode.HEAT],
                (True, False): [
                    ToshibaAcMode.AUTO,
                    ToshibaAcMode.COOL,
                    ToshibaAcMode.DRY,
                    ToshibaAcMode.FAN,
                ],
                (True, True): [
                    ToshibaAcMode.AUTO,
                    ToshibaAcMode.COOL,
                    ToshibaAcMode.DRY,
                    ToshibaAcMode.FAN,
                    ToshibaAcMode.HEAT,
                ],
            }[(merit_bits[6], merit_bits[7])]
        )

        if ac_model_id in ("2", "3"):
            s_ac_merit_a.append(ToshibaAcMeritA.HIGH_POWER)
            s_ac_merit_a.append(ToshibaAcMeritA.ECO)

            if merit_bits[0]:
                s_ac_merit_a.append(ToshibaAcMeritA.FLOOR)

            if merit_bits[1]:
                s_ac_swing_mode.append(ToshibaAcSwingMode.SWING_HORIZONTAL)
                s_ac_swing_mode.append(ToshibaAcSwingMode.SWING_VERTICAL_AND_HORIZONTAL)

            if merit_bits[2]:
                s_ac_merit_a.append(ToshibaAcMeritA.CDU_SILENT_1)
                s_ac_merit_a.append(ToshibaAcMeritA.CDU_SILENT_2)

            if merit_bits[3]:
                s_ac_pure_ion.append(ToshibaAcAirPureIon.ON)

            if merit_bits[4]:
                s_ac_merit_b.append(ToshibaAcMeritB.FIREPLACE_1)
                s_ac_merit_b.append(ToshibaAcMeritB.FIREPLACE_2)

            if merit_bits[5]:
                s_ac_merit_a.append(ToshibaAcMeritA.HEATING_8C)

            if merit_bits[13]:
                s_ac_swing_mode.append(ToshibaAcSwingMode.HADA)

        if ac_model_id == "3":
            if merit_bits[14]:
                s_ac_swing_mode.append(ToshibaAcSwingMode.FIXED_1)
                s_ac_swing_mode.append(ToshibaAcSwingMode.FIXED_2)
                s_ac_swing_mode.append(ToshibaAcSwingMode.FIXED_3)
                s_ac_swing_mode.append(ToshibaAcSwingMode.FIXED_4)
                s_ac_swing_mode.append(ToshibaAcSwingMode.FIXED_5)
                # H.DA has a bit of its own, above, but a Daiseikai 10 was seen with
                # 7c03, which lacks it. So ToshibaAcDevice also learns it from what a
                # unit reports. This bit says nothing about it: a Haori has 7c02.

            if merit_bits[15]:
                s_ac_energy_report = True

        return cls(
            s_ac_status,
            s_ac_mode,
            s_ac_fan_mode,
            s_ac_swing_mode,
            s_ac_power_selection,
            s_ac_merit_b,
            s_ac_merit_a,
            s_ac_pure_ion,
            s_ac_self_cleaning,
            s_ac_energy_report,
        )

    @classmethod
    def _of_commercial_unit(
        cls,
        merit_feature_hexstring: str,
        operation_modes: t.Optional[int],
        has_vanes: bool,
        has_frost_target: bool,
    ) -> ToshibaAcFeatures:
        """Read a commercial unit, whose merit string has other meanings.

        Its modes are a field of their own. Without that field all are offered, since
        nothing else tells which ones it lacks. The frost protection needs the target
        that goes with it, which nothing can guess.
        """
        merit = int(f"{merit_feature_hexstring:<04.4}", base=16)
        modes = [
            mode
            for bit, mode in COMMERCIAL_MODE_BITS.items()
            if operation_modes and operation_modes & bit
        ]
        five_speeds = merit & 0x01
        fan_modes = [
            ToshibaAcFanMode.NONE,
            ToshibaAcFanMode.AUTO,
            ToshibaAcFanMode.LOW,
            *([ToshibaAcFanMode.MEDIUM_LOW] if five_speeds else []),
            ToshibaAcFanMode.MEDIUM,
            *([ToshibaAcFanMode.MEDIUM_HIGH] if five_speeds else []),
            ToshibaAcFanMode.HIGH,
        ]
        merit_a = [ToshibaAcMeritA.NONE, ToshibaAcMeritA.OFF]
        if merit & 0x0100 and has_frost_target:
            merit_a.append(ToshibaAcMeritA.HEATING_8C)
        pure_ion = [ToshibaAcAirPureIon.NONE, ToshibaAcAirPureIon.OFF]
        if merit & 0x80:
            pure_ion.append(ToshibaAcAirPureIon.ON)

        return cls(
            list(ToshibaAcStatus),
            [ToshibaAcMode.NONE, *(modes or COMMERCIAL_MODE_BITS.values())],
            fan_modes,
            (
                [
                    ToshibaAcSwingMode.NONE,
                    ToshibaAcSwingMode.OFF,
                    ToshibaAcSwingMode.SWING_VERTICAL,
                ]
                if has_vanes
                else [ToshibaAcSwingMode.NONE]
            ),
            (
                list(ToshibaAcPowerSelection)
                if merit & 0x02
                else [ToshibaAcPowerSelection.NONE]
            ),
            [ToshibaAcMeritB.NONE, ToshibaAcMeritB.OFF],
            merit_a,
            pure_ion,
            list(ToshibaAcSelfCleaning),
            bool(merit & 0x20),
        )

    @staticmethod
    def declares_independent_vanes(
        merit_feature_hexstring: str, ac_model_id: str
    ) -> bool:
        """Return whether the unit says that its two vanes move apart.

        On the commercial models the same bit means that the unit reports its energy.
        """
        merit = int(f"{merit_feature_hexstring:<04.4}", base=16)
        return ac_model_id == "3" and bool(merit & 0x20)

    def for_ac_mode(self, ac_mode: ToshibaAcMode) -> ToshibaAcFeatures:
        # An unknown mode byte decodes to NONE, which disables nothing
        filtered_ac_merit_b = [
            merit_b
            for merit_b in self.ac_merit_b
            if merit_b not in self.DISABLED_AC_MERIT_B_FOR_MODE.get(ac_mode, [])
        ]
        filtered_ac_merit_a = [
            merit_a
            for merit_a in self.ac_merit_a
            if merit_a not in self.DISABLED_AC_MERIT_A_FOR_MODE.get(ac_mode, [])
        ]

        return ToshibaAcFeatures(
            self.ac_status,
            self.ac_mode,
            self.ac_fan_mode,
            self.ac_swing_mode,
            self.ac_power_selection,
            filtered_ac_merit_b,
            filtered_ac_merit_a,
            self.ac_air_pure_ion,
            self.ac_self_cleaning,
            self.ac_energy_report,
        )

    @property
    def ac_status(self) -> t.List[ToshibaAcStatus]:
        return self._ac_status

    @property
    def ac_mode(self) -> t.List[ToshibaAcMode]:
        return self._ac_mode

    @property
    def ac_fan_mode(self) -> t.List[ToshibaAcFanMode]:
        return self._ac_fan_mode

    @property
    def ac_swing_mode(self) -> t.List[ToshibaAcSwingMode]:
        return self._ac_swing_mode

    @property
    def ac_power_selection(self) -> t.List[ToshibaAcPowerSelection]:
        return self._ac_power_selection

    @property
    def ac_merit_b(self) -> t.List[ToshibaAcMeritB]:
        return self._ac_merit_b

    @property
    def ac_merit_a(self) -> t.List[ToshibaAcMeritA]:
        return self._ac_merit_a

    @property
    def ac_air_pure_ion(self) -> t.List[ToshibaAcAirPureIon]:
        return self._ac_air_pure_ion

    @property
    def ac_self_cleaning(self) -> t.List[ToshibaAcSelfCleaning]:
        return self._ac_self_cleaning

    @property
    def ac_energy_report(self) -> bool:
        return self._ac_energy_report

    def __str__(self) -> str:
        return ", ".join(
            (
                f"Supported AC statuses: {{{', '.join(pretty_enum_name(e) for e in self.ac_status)}}}",
                f"Supported AC modes: {{{', '.join(pretty_enum_name(e) for e in self.ac_mode)}}}",
                f"Supported AC fan modes: {{{', '.join(pretty_enum_name(e) for e in self.ac_fan_mode)}}}",
                f"Supported AC swing modes: {{{', '.join(pretty_enum_name(e) for e in self.ac_swing_mode)}}}",
                f"Supported AC power selections: {{{', '.join(pretty_enum_name(e) for e in self.ac_power_selection)}}}",
                f"Supported AC merit B: {{{', '.join(pretty_enum_name(e) for e in self.ac_merit_b)}}}",
                f"Supported AC merit A: {{{', '.join(pretty_enum_name(e) for e in self.ac_merit_a)}}}",
                f"Supported AC air pure ion: {{{', '.join(pretty_enum_name(e) for e in self.ac_air_pure_ion)}}}",
                f"Supported AC self cleaning: {{{', '.join(pretty_enum_name(e) for e in self.ac_self_cleaning)}}}",
                f"Supported AC energy report: {'Yes' if self.ac_energy_report else 'No'}",
            )
        )
