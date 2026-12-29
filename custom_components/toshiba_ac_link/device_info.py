"""What Home Assistant shows about the device of a unit."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo

from .const import DOMAIN
from .toshiba.device import ToshibaAcDevice


# ---------------------------
#   unit_device_info
# ---------------------------
def unit_device_info(unit: ToshibaAcDevice) -> DeviceInfo:
    """Return the device of a unit, with its model name once Toshiba told it.

    Toshiba's own number for the kind of unit always shows, because the README and
    the diagnostics use it.
    """
    kind = f"Model {unit.ac_model_id}" if unit.ac_model_id else None
    model = unit.identity.indoor_model
    return DeviceInfo(
        identifiers={(DOMAIN, unit.ac_unique_id)},
        manufacturer="Toshiba",
        model=model or kind,
        model_id=kind if model else None,
        name=unit.name,
        serial_number=unit.identity.indoor_serial,
        sw_version=unit.firmware_version,
    )
