"""Base entity for webOS Bridge."""

from __future__ import annotations

from homeassistant.helpers.device_registry import CONNECTION_NETWORK_MAC, DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import DOMAIN
from .coordinator import BridgeConfigEntry, BridgeCoordinator

ON_STATES = {"Active", "Screen Saver", "Screen Off"}  # Screen Off: picture off, sound on


def device_info_for(entry: BridgeConfigEntry) -> DeviceInfo:
    info = entry.runtime_data.info
    macs = info.get("mac") or {}
    connections = {
        (CONNECTION_NETWORK_MAC, m) for m in (macs.get("ethernet"), macs.get("wifi")) if m
    }
    return DeviceInfo(
        identifiers={(DOMAIN, entry.unique_id or entry.entry_id)},
        connections=connections,
        manufacturer="LG Electronics",
        model=info.get("model"),
        name=entry.title,
        sw_version=info.get("firmware"),
        hw_version=info.get("board"),
        configuration_url=None,
    )


class BridgeEntity(CoordinatorEntity[BridgeCoordinator]):
    """Common base: device info, unique id, availability."""

    _attr_has_entity_name = True
    # Entities that keep reporting while the TV is off (e.g. power state).
    _available_when_off = False

    def __init__(self, entry: BridgeConfigEntry, key: str) -> None:
        super().__init__(entry.runtime_data.coordinator)
        self._entry = entry
        self._attr_unique_id = f"{entry.unique_id or entry.entry_id}_{key}"
        self._attr_device_info = device_info_for(entry)

    @property
    def tv_online(self) -> bool:
        return bool(self.coordinator.data and self.coordinator.data.get("online"))

    @property
    def tv_on(self) -> bool:
        if not self.tv_online:
            return False
        power = (self.coordinator.data.get("power") or {}).get("state")
        return power is None or power in ON_STATES

    @property
    def available(self) -> bool:
        if not super().available:
            return False
        return self._available_when_off or self.tv_online
