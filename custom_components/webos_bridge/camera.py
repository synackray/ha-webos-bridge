"""Screenshot camera for webOS Bridge."""

from __future__ import annotations

import logging

from homeassistant.components.camera import Camera
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import BridgeError
from .coordinator import BridgeConfigEntry
from .entity import BridgeEntity

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BridgeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([ScreenshotCamera(entry)])


class ScreenshotCamera(BridgeEntity, Camera):
    """Grabs a still of what's on screen (DRM-protected video shows black)."""

    _attr_translation_key = "screen"
    _attr_frame_interval = 10
    # Off by default: it captures the screen each time a dashboard shows it.
    _attr_entity_registry_enabled_default = False

    def __init__(self, entry: BridgeConfigEntry) -> None:
        BridgeEntity.__init__(self, entry, "screen")
        Camera.__init__(self)
        self.content_type = "image/jpeg"

    async def async_camera_image(
        self, width: int | None = None, height: int | None = None
    ) -> bytes | None:
        if not self.tv_online:
            return None
        try:
            return await self.coordinator.client.screenshot(width, height)
        except BridgeError as err:
            _LOGGER.debug("Screenshot failed: %s", err)
            return None
