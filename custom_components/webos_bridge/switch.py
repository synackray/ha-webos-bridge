"""Switch: keep the TV (and this bridge) awake while it is "off"."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import BridgeError
from .coordinator import BridgeConfigEntry
from .entity import BridgeEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BridgeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([KeepAwakeSwitch(entry)])


class KeepAwakeSwitch(BridgeEntity, SwitchEntity):
    """Toggles LG's Always Ready setting (general.alwaysOn).

    On: the power button parks the TV in Active Standby (screen off, system
    and network running), so the bridge stays reachable. Off: the TV suspends
    and the bridge is frozen until the TV is turned on again.
    """

    _attr_translation_key = "keep_awake"
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: BridgeConfigEntry) -> None:
        super().__init__(entry, "keep_awake")

    @property
    def available(self) -> bool:
        return super().available and (self.coordinator.data or {}).get("keep_awake") is not None

    @property
    def is_on(self) -> bool | None:
        return (self.coordinator.data or {}).get("keep_awake")

    async def _set(self, enabled: bool) -> None:
        try:
            result = await self.coordinator.client.set_keep_awake(enabled)
        except BridgeError as err:
            raise HomeAssistantError(f"could not change Always Ready: {err}") from err
        data: dict[str, Any] = dict(self.coordinator.data or {})
        data["keep_awake"] = result.get("keep_awake")
        self.coordinator.async_set_updated_data(data)

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self._set(True)

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self._set(False)
