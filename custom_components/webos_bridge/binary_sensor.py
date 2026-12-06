"""Binary sensors for webOS Bridge."""

from __future__ import annotations

from homeassistant.components.binary_sensor import (
    BinarySensorDeviceClass,
    BinarySensorEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import BridgeConfigEntry
from .entity import BridgeEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BridgeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([BridgeOnline(entry)])


class BridgeOnline(BridgeEntity, BinarySensorEntity):
    """On while the bridge on the TV answers."""

    _attr_translation_key = "online"
    _attr_device_class = BinarySensorDeviceClass.CONNECTIVITY
    _available_when_off = True

    def __init__(self, entry: BridgeConfigEntry) -> None:
        super().__init__(entry, "online")

    @property
    def is_on(self) -> bool:
        return self.tv_online
