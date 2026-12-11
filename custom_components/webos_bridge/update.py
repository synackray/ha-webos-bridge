"""Updates for the Homebrew apps on the TV.

The TV service checks the Homebrew repositories itself and installs through
the Homebrew Channel's own install service, which checks each download
against the repository's SHA-256. Only apps already on the TV are offered,
and an app that's open on the TV isn't replaced.
"""

from __future__ import annotations

import logging
from typing import Any

from homeassistant.components.update import UpdateEntity, UpdateEntityFeature
from homeassistant.core import HomeAssistant, callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.event import async_track_time_change

from .const import AUTO_HOMEBREW_AT, CONF_AUTO_HOMEBREW, DEFAULT_AUTO_HOMEBREW
from .coordinator import BridgeConfigEntry, BridgeCoordinator
from .entity import ON_STATES, BridgeEntity

_LOGGER = logging.getLogger(__name__)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BridgeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    coordinator = entry.runtime_data.coordinator
    known: set[str] = set()

    @callback
    def add_new() -> None:
        new = [a["id"] for a in coordinator.homebrew.get("apps") or [] if a.get("id") and a["id"] not in known]
        if new:
            known.update(new)
            async_add_entities(HomebrewUpdate(entry, app_id) for app_id in new)

    add_new()
    entry.async_on_unload(coordinator.async_add_listener(add_new))
    if not known:
        hass.async_create_task(coordinator.async_refresh_homebrew())

    if entry.options.get(CONF_AUTO_HOMEBREW, DEFAULT_AUTO_HOMEBREW):
        hour, minute = AUTO_HOMEBREW_AT

        async def nightly(_now: Any) -> None:
            await async_auto_update(coordinator)

        entry.async_on_unload(async_track_time_change(hass, nightly, hour=hour, minute=minute, second=0))


async def async_auto_update(coordinator: BridgeCoordinator) -> list[str]:
    """Install every pending Homebrew update, one at a time, unless someone is
    watching. Returns the apps updated."""
    data = coordinator.data or {}
    if not data.get("online"):
        _LOGGER.info("Homebrew auto-update skipped: the TV isn't reachable")
        return []
    if (data.get("power") or {}).get("state") in ON_STATES:
        _LOGGER.info("Homebrew auto-update skipped: the TV is in use")
        return []
    await coordinator.async_refresh_homebrew(check=True)
    updated = []
    for app in list(coordinator.homebrew.get("apps") or []):
        if not app.get("update_available"):
            continue
        try:
            await coordinator.async_homebrew_update(app["id"])
            updated.append(app["id"])
            _LOGGER.info("Homebrew auto-update: %s updated to %s", app["id"], app.get("latest"))
        except HomeAssistantError as err:
            _LOGGER.warning("Homebrew auto-update: %s", err)
    return updated


class HomebrewUpdate(BridgeEntity, UpdateEntity):
    """One Homebrew app on the TV."""

    _attr_supported_features = UpdateEntityFeature.INSTALL | UpdateEntityFeature.PROGRESS
    _available_when_off = True  # versions are known while the TV is in standby

    def __init__(self, entry: BridgeConfigEntry, app_id: str) -> None:
        super().__init__(entry, f"homebrew_{app_id}")
        self._app_id = app_id

    @property
    def _app(self) -> dict[str, Any]:
        return self.coordinator.homebrew_app(self._app_id) or {}

    @property
    def name(self) -> str:
        return self._app.get("title") or self._app_id

    @property
    def available(self) -> bool:
        return super().available and bool(self._app)

    @property
    def title(self) -> str | None:
        return self._app.get("title")

    @property
    def installed_version(self) -> str | None:
        return self._app.get("installed")

    @property
    def latest_version(self) -> str | None:
        app = self._app
        # Not in any configured repository: nothing newer to offer.
        return app.get("latest") if app.get("update_available") else app.get("installed")

    @property
    def release_url(self) -> str | None:
        return self._app.get("release_url")

    @property
    def entity_picture(self) -> str | None:
        return self._app.get("icon_url")

    @property
    def in_progress(self) -> bool:
        st = self._app.get("installing") or {}
        return bool(st) and not st.get("done")

    @property
    def update_percentage(self) -> int | None:
        st = self._app.get("installing") or {}
        return st.get("progress") if self.in_progress else None

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        app = self._app
        st = app.get("installing") or {}
        attrs = {"app_id": self._app_id, "repository": app.get("repo")}
        if st:
            attrs["install_status"] = st.get("status")
            if st.get("error"):
                attrs["install_error"] = st.get("error")
        return attrs

    async def async_install(self, version: str | None, backup: bool, **kwargs: Any) -> None:
        await self.coordinator.async_homebrew_update(self._app_id)
