"""The diagnostic values of a unit's heartbeat.

Besides the indoor and outdoor temperature, a CMD_HEARTBEAT carries what the indoor
and outdoor units are doing. Toshiba documents none of it, and its app ignores it. The
meaning of most fields below comes from vmvelev/Toshiba-AC-control pull request 21, which
compared them with units that were running, stopped and off. The app's texts about faults
name the sensors TC, TD, TS and TE. That confirms two temperatures, and tells what the
suction and the outdoor coil ones are.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime

from .fcu_state import ToshibaAcFcuState

# Unsigned fields use these for "no data", such as while the outdoor unit is idle
NO_DATA_UNSIGNED = frozenset({254, 255})

# fcuFanRpm looks like tens of rpm: wall units read about 51 on quiet and 105 on
# high, and such fans run at roughly 500 to 1,100 rpm. This is inferred.
FAN_RPM_SCALE = 10


# ---------------------------
#   _value
# ---------------------------
def _value(data: Mapping[str, int], key: str) -> int | None:
    """Return a decoded value, or None if it is missing or means no data.

    Temperatures are signed bytes with the same encoding as the indoor and outdoor
    temperature of the state: 126 is -1 °C, and 127, -128 and -1 mean no data.
    """
    value = data.get(key)
    if value is None:
        return None
    if "Temp" in key:
        return ToshibaAcFcuState.AcTemperature.from_raw(value)
    return None if value in NO_DATA_UNSIGNED else value


# ---------------------------
#   ToshibaAcHeartbeat
# ---------------------------
@dataclass(frozen=True)
class ToshibaAcHeartbeat:
    """The last heartbeat of one indoor unit.

    A value is None when the heartbeat did not carry it, or said that there is no
    data. Zero is a real reading: a unit that reports heating with its fan and
    compressor at zero is not running.
    """

    received_at: datetime
    indoor_fan_speed: int | None = None
    indoor_coil_temperature: int | None = None
    compressor_frequency: int | None = None
    # cduIac as received: its unit is unknown
    compressor_current: int | None = None
    discharge_temperature: int | None = None
    suction_temperature: int | None = None
    outdoor_coil_temperature: int | None = None
    # Every decoded field, also those above before scaling, for diagnostics
    raw: Mapping[str, int] = field(default_factory=dict, hash=False)

    @classmethod
    def from_data(
        cls, data: Mapping[str, int], received_at: datetime
    ) -> ToshibaAcHeartbeat:
        """Return the heartbeat of the decoded bytes of a CMD_HEARTBEAT."""
        fan = _value(data, "fcuFanRpm")
        return cls(
            received_at=received_at,
            indoor_fan_speed=None if fan is None else fan * FAN_RPM_SCALE,
            indoor_coil_temperature=_value(data, "fcuTcTemp"),
            compressor_frequency=_value(data, "cduCompHz"),
            compressor_current=_value(data, "cduIac"),
            discharge_temperature=_value(data, "cduTdTemp"),
            suction_temperature=_value(data, "cduTsTemp"),
            outdoor_coil_temperature=_value(data, "cduTeTemp"),
            raw=dict(data),
        )
