"""App picker: shows the foreground app; choosing one opens it (waking the TV)."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .coordinator import BridgeConfigEntry
from .entity import BridgeEntity


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BridgeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([AppSelect(entry)])


class AppSelect(BridgeEntity, SelectEntity):
    """Choosing an option turns the TV on if needed and opens that app.

    Stays available while the TV is off (using the last known app list) so a
    scene or automation can wake the TV straight into an app.
    """

    _attr_translation_key = "app"
    _available_when_off = True

    def __init__(self, entry: BridgeConfigEntry) -> None:
        super().__init__(entry, "app")

    def _labels(self) -> dict[str, str]:
        """Option label -> app id. Duplicate titles get their id appended."""
        apps = self.coordinator.apps
        counts: dict[str, int] = {}
        for a in apps:
            counts[a["title"]] = counts.get(a["title"], 0) + 1
        return {
            (a["title"] if counts[a["title"]] == 1 else f"{a['title']} ({a['id']})"): a["id"]
            for a in apps
        }

    @property
    def available(self) -> bool:
        return super().available and bool(self.coordinator.apps)

    @property
    def options(self) -> list[str]:
        return list(self._labels())

    @property
    def current_option(self) -> str | None:
        if not self.tv_online:
            return None
        app_id = ((self.coordinator.data or {}).get("app") or {}).get("id")
        for label, aid in self._labels().items():
            if aid == app_id:
                return label
        return None  # e.g. live TV / an input, or a hidden system app

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_launch(self._labels()[option], wake=True)
