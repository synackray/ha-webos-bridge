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
from homeassistant.helpers.event import async_call_later

from .const import AUTO_HOMEBREW_DELAY, AUTO_HOMEBREW_RETRY, CONF_AUTO_HOMEBREW, DEFAULT_AUTO_HOMEBREW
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
        AutoUpdater(hass, entry, coordinator)


class AutoUpdater:
    """Installs waiting Homebrew updates while the TV is in standby.

    The TV sits in Active Standby for a while after it's switched off before
    it may drop into deep sleep (where it can't be reached), so updates go
    in a couple of minutes after it's switched off, or when one turns up
    while it's already in standby. Never while it's being watched. A failed
    update is retried the next day, not in a loop.
    """

    def __init__(self, hass: HomeAssistant, entry: BridgeConfigEntry, coordinator: BridgeCoordinator) -> None:
        self.hass = hass
        self.coordinator = coordinator
        self._timer: Any = None
        self._running = False
        self._tried: dict[tuple[str, str], float] = {}  # (app, version) -> when
        entry.async_on_unload(coordinator.async_add_listener(self._check))
        entry.async_on_unload(self._cancel)

    def _cancel(self) -> None:
        if self._timer:
            self._timer()
            self._timer = None

    def _pending(self) -> list[dict[str, Any]]:
        now = self.hass.loop.time()
        return [
            a for a in self.coordinator.homebrew.get("apps") or []
            if a.get("update_available")
            and now - self._tried.get((a["id"], a.get("latest") or ""), -1e12) > AUTO_HOMEBREW_RETRY.total_seconds()
        ]

    def _in_standby(self) -> bool:
        data = self.coordinator.data or {}
        return bool(data.get("online")) and (data.get("power") or {}).get("state") == "Active Standby"

    @callback
    def _check(self) -> None:
        if self._running or not self._in_standby() or not self._pending():
            self._cancel()
            return
        if self._timer is None:
            self._timer = async_call_later(self.hass, AUTO_HOMEBREW_DELAY.total_seconds(), self._run)

    async def _run(self, _now: Any) -> None:
        self._timer = None
        if self._running or not self._in_standby():
            return
        self._running = True
        try:
            for app in self._pending():
                self._tried[(app["id"], app.get("latest") or "")] = self.hass.loop.time()
            await async_auto_update(self.coordinator)
        finally:
            self._running = False


async def async_auto_update(coordinator: BridgeCoordinator) -> list[str]:
    """Install every pending Homebrew update, one at a time, unless someone is
    watching. Returns the apps updated."""
    _LOGGER.info("Homebrew auto-update: the TV is in standby, installing waiting updates")
    data = coordinator.data or {}
    if not data.get("online"):
        _LOGGER.warning("Homebrew auto-update skipped: the TV isn't reachable")
        return []
    if (data.get("power") or {}).get("state") in ON_STATES:
        _LOGGER.warning("Homebrew auto-update skipped: the TV is in use")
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
