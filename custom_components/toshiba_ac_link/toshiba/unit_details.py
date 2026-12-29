"""What the list of units tells about a unit besides its state.

The Toshiba app 6.13.0 reads these fields. Toshiba documents none of them, and may not
send them for every unit, so each one can be missing or hold anything. One with an
unexpected value counts as missing: it must never cost the unit itself.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import Any

# Hex bytes that mean "no data"
_NO_DATA = frozenset({0xFE, 0xFF})

# A field that is not used could be filled up, and no target is outside these
_LOWEST_TARGET = 5
_HIGHEST_TARGET = 40

# What a unit does not lose when a list lacks it, by the names in UnitDetails, next to its
# models and limits. The hours of the filter are not among these: their count really ends.
_LASTING = (
    "fix_grill_support",
    "silent_night",
    "operation_modes",
    "has_vanes",
    "frost_target",
)

# The modes that have their own limits, by the start of the field names
_LIMITED_MODES = ("Auto", "Cool", "Dry", "Heat")


# ---------------------------
#   _byte
# ---------------------------
def _byte(value: Any) -> int | None:
    """Return the number in a hex byte, or None without one."""
    try:
        number = int(value, 16) if isinstance(value, str) else -1
    except ValueError:
        return None
    return number if 0 <= number <= 0xFF and number not in _NO_DATA else None


# ---------------------------
#   _target
# ---------------------------
def _target(value: Any) -> int | None:
    """Return a target temperature in a hex byte, or None without a likely one."""
    number = _byte(value)
    if number is None or not _LOWEST_TARGET <= number <= _HIGHEST_TARGET:
        return None
    return number


# ---------------------------
#   _text
# ---------------------------
def _text(value: Any) -> str | None:
    """Return a name or a serial number, or None for an empty or filled up one."""
    if not isinstance(value, str) or not value.strip().strip("0fF- "):
        return None
    return value.strip()


# ---------------------------
#   _object
# ---------------------------
def _object(unit: Mapping[str, Any], key: str) -> Mapping[str, Any]:
    """Return an object inside a unit, or an empty one."""
    value = unit.get(key)
    return value if isinstance(value, Mapping) else {}


# ---------------------------
#   _limits
# ---------------------------
def _limits(unit: Mapping[str, Any]) -> dict[str, tuple[int, int]]:
    """Return the lowest and highest target of the modes that have both."""
    limits = {}
    for mode in _LIMITED_MODES:
        low = _target(unit.get(f"{mode}_temp_min"))
        high = _target(unit.get(f"{mode}_temp_max"))
        if low is not None and high is not None and low <= high:
            limits[mode.upper()] = (low, high)
    return limits


# ---------------------------
#   _filter_hours_left
# ---------------------------
def _filter_hours_left(unit: Mapping[str, Any]) -> int | None:
    """Return the hours until the filter needs cleaning, or None if nothing counts them."""
    timer = _object(unit, "FilterCleaning")
    setting, counted = timer.get("SettingHour"), timer.get("CountingHour")
    if timer.get("IsRunning") is not True:
        return None
    if type(setting) is not int or type(counted) is not int:
        return None
    return max(0, setting - counted)


# ---------------------------
#   _silent_night
# ---------------------------
def _silent_night(unit: Mapping[str, Any]) -> bool | None:
    """Return whether the silent night is on now, or None if the unit does not tell."""
    schedule = _object(unit, "SilentNight")
    enabled, operating = schedule.get("IsEnable"), schedule.get("IsOperate")
    if not isinstance(enabled, bool) or not isinstance(operating, bool):
        return None
    return enabled and operating


# ---------------------------
#   UnitIdentity
# ---------------------------
@dataclass(frozen=True)
class UnitIdentity:
    """The models and serial numbers of the two parts of a unit, where it tells them."""

    indoor_model: str | None = None
    indoor_serial: str | None = None
    outdoor_model: str | None = None
    outdoor_serial: str | None = None

    @classmethod
    def from_unit(cls, unit: Mapping[str, Any]) -> UnitIdentity:
        """Read a unit as the list, or the answer about that unit, describes it."""
        indoor = _object(unit, "Fcu")
        outdoor = _object(unit, "Cdu")
        return cls(
            _text(indoor.get("model_name")),
            _text(indoor.get("serial_number")),
            _text(outdoor.get("model_name")),
            _text(outdoor.get("serial_number")),
        )

    def or_else(self, other: UnitIdentity) -> UnitIdentity:
        """Return this one, completed with what only the other one tells."""
        return UnitIdentity(
            self.indoor_model or other.indoor_model,
            self.indoor_serial or other.indoor_serial,
            self.outdoor_model or other.outdoor_model,
            self.outdoor_serial or other.outdoor_serial,
        )


# ---------------------------
#   UnitDetails
# ---------------------------
@dataclass(frozen=True)
class UnitDetails:
    """The optional fields of one unit in the list. None means that it is not known."""

    # The fields that held something, by Toshiba's names, to learn what is sent
    field_names: tuple[str, ...] = ()
    identity: UnitIdentity = UnitIdentity()
    # Whether the Wi-Fi adapter accepts commands for both vanes in one byte
    fix_grill_support: bool = False
    # Whether hours of the filter are counted, and what is left while they are
    has_filter_timer: bool = False
    filter_hours_left: int | None = None
    silent_night: bool | None = None
    # Only commercial units have these
    operation_modes: int | None = None
    has_vanes: bool = True
    target_limits: Mapping[str, tuple[int, int]] = field(
        default_factory=dict, hash=False
    )
    frost_target: int | None = None

    @classmethod
    def from_unit(cls, unit: Mapping[str, Any]) -> UnitDetails:
        """Read a unit as the list of units describes it."""
        support = _object(unit, "FunctionSettingsSupport")
        return cls(
            field_names=tuple(
                sorted(key for key, value in unit.items() if value not in (None, ""))
            ),
            identity=UnitIdentity.from_unit(unit),
            fix_grill_support=support.get("FixGrillSupport") is True,
            has_filter_timer=support.get("FilterCleaningSupport") is True,
            filter_hours_left=_filter_hours_left(unit),
            silent_night=_silent_night(unit),
            operation_modes=_byte(unit.get("OpeMode")),
            has_vanes=_byte(unit.get("FlapSetting")) != 0,
            target_limits=_limits(unit),
            frost_target=_target(unit.get("Frost_protect_temp")),
        )

    def or_else(self, other: UnitDetails) -> UnitDetails:
        """Return these, completed with what only the other ones tell for good."""
        unknown = UnitDetails()
        return replace(
            self,
            identity=self.identity.or_else(other.identity),
            target_limits={**other.target_limits, **self.target_limits},
            **{
                name: getattr(other, name)
                for name in _LASTING
                if getattr(self, name) == getattr(unknown, name)
            },
        )
