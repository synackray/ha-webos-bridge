"""Toast notifications for webOS Bridge."""

from __future__ import annotations

from homeassistant.components.notify import NotifyEntity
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
    async_add_entities([ToastNotify(entry)])


class ToastNotify(BridgeEntity, NotifyEntity):
    _attr_translation_key = "toast"

    def __init__(self, entry: BridgeConfigEntry) -> None:
        super().__init__(entry, "toast")

    async def async_send_message(self, message: str, title: str | None = None) -> None:
        text = f"{title}: {message}" if title else message
        try:
            await self.coordinator.client.toast(text)
        except BridgeError as err:
            raise HomeAssistantError(f"could not show toast: {err}") from err
