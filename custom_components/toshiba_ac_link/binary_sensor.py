"""Binary sensor platform for the Toshiba AC Link integration."""

from __future__ import annotations

from collections.abc import Mapping
import logging
from typing import Any

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from .toshiba.device import ToshibaAcDevice
from .toshiba.properties import (
    ToshibaAcSelfCleaning,
)

from . import ToshibaConfigEntry
from .entity import ToshibaAcStateEntity

_LOGGER = logging.getLogger(__name__)

# Updates are pushed, and each command only sends one message to the cloud
PARALLEL_UPDATES = 0


# ---------------------------
#   async_setup_entry
# ---------------------------
async def async_setup_entry(
    _hass: HomeAssistant,
    config_entry: ToshibaConfigEntry,
    async_add_devices: AddConfigEntryEntitiesCallback,
) -> None:
    """Add binary sensor entities for passed config_entry in HA."""
    device_manager = config_entry.runtime_data
    new_entities: list[BinarySensorEntity] = []

    devices: list[ToshibaAcDevice] = await device_manager.get_devices()
    for device in devices:
        # Support is only visible in the reported state: no report means the unit
        # has no self cleaning function.
        if device.ac_self_cleaning is not ToshibaAcSelfCleaning.NONE:
            new_entities.append(ToshibaAcSelfCleaningEntity(device))
        else:
            _LOGGER.debug("AC device %s does not support self cleaning", device.name)
        if device.reports_faults:
            new_entities.append(ToshibaAcProblemEntity(device))

    if new_entities:
        _LOGGER.info("Adding %d binary sensor entities", len(new_entities))
        async_add_devices(new_entities)


# ---------------------------
#   ToshibaAcSelfCleaningEntity
# ---------------------------
class ToshibaAcSelfCleaningEntity(ToshibaAcStateEntity, BinarySensorEntity):
    """Report whether the AC is self cleaning."""

    _attr_has_entity_name = True
    _attr_translation_key = "self_cleaning"
    _attr_device_class = BinarySensorDeviceClass.RUNNING

    def __init__(self, device: ToshibaAcDevice) -> None:
        """Initialize the binary sensor."""
        super().__init__(device)
        self._attr_unique_id = f"{device.ac_unique_id}_self_cleaning"

    @property
    def is_on(self) -> bool:
        """Return True if the AC is self cleaning."""
        return self._device.ac_self_cleaning == ToshibaAcSelfCleaning.ON


# ---------------------------
#   ToshibaAcProblemEntity
# ---------------------------
class ToshibaAcProblemEntity(ToshibaAcStateEntity, BinarySensorEntity):
    """Report whether the unit has a fault, and its code."""

    # Its name comes from the device class, which Home Assistant translates
    _attr_has_entity_name = True
    _attr_device_class = BinarySensorDeviceClass.PROBLEM
    _attr_entity_category = EntityCategory.DIAGNOSTIC

    def __init__(self, device: ToshibaAcDevice) -> None:
        """Initialize the binary sensor."""
        super().__init__(device)
        self._attr_unique_id = f"{device.ac_unique_id}_problem"

    @property
    def is_on(self) -> bool:
        """Return True if the unit reports a fault."""
        return self._device.fault_code is not None

    @property
    def extra_state_attributes(self) -> Mapping[str, Any]:
        """Return the code of the fault, which the README explains."""
        return {"error_code": self._device.fault_code}
