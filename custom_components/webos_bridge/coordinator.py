"""Data coordinator: periodic polling plus a live push stream from the TV."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .api import BridgeAuthError, BridgeClient, BridgeConnectionError, BridgeError
from .const import (
    CONF_RECLAIM,
    DEFAULT_RECLAIM,
    DOMAIN,
    HOMEBREW_INSTALL_TIMEOUT,
    HOMEBREW_REFRESH,
    SSE_MAX_BACKOFF,
)
from .wol import send_wol, tv_macs

APPS_REFRESH = timedelta(minutes=30)

_LOGGER = logging.getLogger(__name__)


@dataclass
class BridgeRuntime:
    """Objects stored on the config entry."""

    client: BridgeClient
    coordinator: BridgeCoordinator
    info: dict[str, Any]


type BridgeConfigEntry = ConfigEntry[BridgeRuntime]


class BridgeCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Polls /state and merges live /events updates.

    When the TV is unreachable (normally because it is off / suspended) the
    coordinator does NOT fail; it reports ``{"online": False}`` so the power
    sensor can say "off" instead of every entity going unavailable.
    """

    config_entry: BridgeConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: BridgeClient,
        scan_interval: int,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=timedelta(seconds=scan_interval),
        )
        self.client = client
        self._was_online: bool | None = None
        self.apps: list[dict[str, str]] = []
        self.inputs: list[dict[str, Any]] = []
        self._push_seq = 0  # bumped by every pushed event
        self._apps_fetched: float = 0.0
        self._apps_unsupported = False
        # Homebrew apps on the TV and their updates (kept while the TV is off).
        self.homebrew: dict[str, Any] = {}
        self._homebrew_fetched: float = 0.0
        self._homebrew_unsupported = False

    async def _async_update_data(self) -> dict[str, Any]:
        seq_at_start = self._push_seq
        try:
            state = await self.client.get_state()
        except BridgeAuthError as err:
            raise ConfigEntryAuthFailed(str(err)) from err
        except BridgeError as err:
            if self._was_online is not False:
                _LOGGER.info("TV at %s is not reachable (%s); treating it as off", self.client.host, err)
            self._was_online = False
            return {"online": False}
        if self._was_online is False:
            _LOGGER.info("TV at %s is reachable again", self.client.host)
        if self._push_seq != seq_at_start and self.data:
            # An event arrived while this poll was in flight: it's newer than
            # the poll's snapshot, so keep the pushed power/app state.
            for key in ("power", "app", "media"):
                if key in self.data:
                    state[key] = self.data[key]
        came_online = self._was_online is not True
        self._was_online = True
        if came_online or self.hass.loop.time() - self._apps_fetched > APPS_REFRESH.total_seconds():
            await self.async_refresh_apps()
        if came_online or self.hass.loop.time() - self._homebrew_fetched > HOMEBREW_REFRESH.total_seconds():
            await self.async_refresh_homebrew()
        return {**state, "online": True}

    async def async_refresh_homebrew(self, check: bool = False) -> None:
        """Fetch Homebrew apps and available updates (the TV checks its repositories itself)."""
        if self._homebrew_unsupported:
            return
        try:
            self.homebrew = await self.client.get_homebrew(check)
            self._homebrew_fetched = self.hass.loop.time()
        except BridgeAuthError:
            return
        except BridgeError as err:
            if getattr(err, "status", None) == 404:
                _LOGGER.info("The TV service is older than 1.5.0: no Homebrew updates until it's updated")
                self._homebrew_unsupported = True
            else:
                _LOGGER.debug("Could not read Homebrew apps: %s", err)
            return
        self.async_update_listeners()

    def homebrew_app(self, app_id: str) -> dict[str, Any] | None:
        return next((a for a in self.homebrew.get("apps") or [] if a.get("id") == app_id), None)

    async def async_homebrew_update(self, app_id: str, force: bool = False) -> None:
        """Update a Homebrew app and wait until it's installed (or fails)."""
        if not (self.data or {}).get("online"):
            raise HomeAssistantError("the TV is off")
        try:
            await self.client.update_homebrew(app_id, force)
        except BridgeError as err:
            raise HomeAssistantError(f"could not update {app_id}: {err}") from err
        app = self.homebrew_app(app_id)
        if app is not None:
            app["installing"] = {"status": "Starting…", "done": False}
            self.async_update_listeners()
        deadline = self.hass.loop.time() + HOMEBREW_INSTALL_TIMEOUT.total_seconds()
        while self.hass.loop.time() < deadline:
            await asyncio.sleep(2)
            await self.async_refresh_homebrew()
            st = (self.homebrew_app(app_id) or {}).get("installing") or {}
            if st.get("done"):
                if st.get("error"):
                    raise HomeAssistantError(f"{app_id} didn't update: {st['error']}")
                return
        raise HomeAssistantError(f"{app_id} is still updating; check the TV")

    async def async_refresh_apps(self) -> None:
        """Fetch the TV's visible apps (kept while the TV is off)."""
        if self._apps_unsupported:
            return
        try:
            self.apps = await self.client.get_apps()
            self._apps_fetched = self.hass.loop.time()
            try:
                self.inputs = await self.client.get_inputs()
            except BridgeError as err:
                _LOGGER.debug("Could not list inputs: %s", err)
        except BridgeAuthError:
            return  # the state poll reports this and starts re-pairing
        except BridgeError as err:
            if getattr(err, "status", None) == 404:
                _LOGGER.warning(
                    "The TV service is older than 1.1.0 and can't list apps; update webos-hassbridge"
                )
                self._apps_unsupported = True
            else:
                _LOGGER.debug("Could not list apps: %s", err)

    def resolve_app(self, app: str) -> str:
        """App title (case-insensitive) or app id -> app id."""
        wanted = app.strip()
        for a in self.apps:
            if a["id"] == wanted:
                return a["id"]
        matches = [a for a in self.apps if a["title"].casefold() == wanted.casefold()]
        if len(matches) == 1:
            return matches[0]["id"]
        if len(matches) > 1:
            raise ServiceValidationError(
                translation_domain=DOMAIN,
                translation_key="ambiguous_app",
                translation_placeholders={"app": app, "ids": ", ".join(m["id"] for m in matches)},
            )
        if "." in wanted and " " not in wanted:
            return wanted  # looks like an app id we haven't listed: let the TV decide
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="unknown_app",
            translation_placeholders={"app": app},
        )

    async def async_turn_on(self) -> None:
        """Screen on from standby, or Wake-on-LAN when the TV is fully off."""
        if (self.data or {}).get("online"):
            try:
                await self.client.power_on()
            except BridgeError as err:
                raise HomeAssistantError(f"could not wake the TV: {err}") from err
        else:
            macs = tv_macs(self.config_entry.runtime_data.info)
            if not macs:
                raise HomeAssistantError("the TV is off and its MAC address is unknown")
            await self.hass.async_add_executor_job(send_wol, macs)
        await self.async_request_refresh()

    async def async_launch(self, app: str, wake: bool = True, timeout: int = 60) -> dict[str, Any]:
        """Open an app, turning the TV on first when asked.

        Active Standby / screen off: the bridge wakes the screen itself.
        Fully off (bridge unreachable): Wake-on-LAN, then wait for the bridge.
        """
        app_id = self.resolve_app(app)
        woke_from_off = False
        if not (self.data or {}).get("online"):
            if not wake:
                raise HomeAssistantError("the TV is off; set wake: true to turn it on")
            macs = tv_macs(self.config_entry.runtime_data.info)
            if not macs:
                raise HomeAssistantError("the TV is off and its MAC address is unknown")
            await self.hass.async_add_executor_job(send_wol, macs)
            woke_from_off = True
            deadline = self.hass.loop.time() + timeout
            while True:
                await asyncio.sleep(2)
                try:
                    await self.client.get_state()
                    break
                except BridgeAuthError:
                    raise
                except BridgeError:
                    if self.hass.loop.time() > deadline:
                        raise HomeAssistantError(
                            f"the TV did not come on within {timeout} s of Wake-on-LAN"
                        ) from None
                    # repeat the packet now and then: the first can be missed
                    await self.hass.async_add_executor_job(send_wol, macs)
        try:
            result = await self.client.launch(
                app_id,
                wake=wake,
                guard=woke_from_off,
                reclaim=self.config_entry.options.get(CONF_RECLAIM, DEFAULT_RECLAIM),
            )
        except BridgeError as err:
            if getattr(err, "status", None) == 404:
                raise HomeAssistantError(
                    "the TV service is older than 1.1.0; update webos-hassbridge to launch apps"
                ) from err
            raise HomeAssistantError(f"could not open {app}: {err}") from err
        await self.async_request_refresh()
        if result.get("opened") is False:
            # Only known after a wake, when the bridge watched the foreground.
            raise HomeAssistantError(
                translation_domain=DOMAIN,
                translation_key="app_not_opened",
                translation_placeholders={
                    "app": app,
                    "current": result.get("displaced_by") or "nothing",
                },
            )
        out: dict[str, Any] = {"app_id": app_id, "woke": bool(result.get("woke")) or woke_from_off}
        for key in ("opened", "relaunched", "displaced_by"):
            if key in result:
                out[key] = result[key]
        return out

    async def async_send_keys(self, keys: list[str], delay_secs: float = 0) -> None:
        """Press remote buttons on the TV, in order."""
        if not (self.data or {}).get("online"):
            raise HomeAssistantError("the TV is off; turn it on before sending remote keys")
        delay_ms = max(0, min(5000, round(delay_secs * 1000)))
        for i in range(0, len(keys), 50):  # the bridge takes up to 50 per call
            if i and delay_ms:
                await asyncio.sleep(delay_ms / 1000)
            try:
                await self.client.send_keys(keys[i : i + 50], delay_ms)
            except BridgeError as err:
                status = getattr(err, "status", None)
                if status == 400:
                    raise ServiceValidationError(str(err)) from err
                if status == 409:  # the TV's own reason, e.g. prompt declined or not answered
                    raise HomeAssistantError(f"the TV didn't allow remote control: {err}") from err
                raise HomeAssistantError(f"could not send remote keys: {err}") from err

    async def async_media(self, action: str) -> None:
        """Play, pause or stop the app in front, through webOS's media controls."""
        if not (self.data or {}).get("online"):
            raise HomeAssistantError("the TV is off")
        try:
            await self.client.media(action)
        except BridgeError as err:
            if getattr(err, "status", None) == 409:
                raise HomeAssistantError(f"the TV didn't allow remote control: {err}") from err
            raise HomeAssistantError(f"could not {action} on the TV: {err}") from err

    async def async_listen(self) -> None:
        """Consume the push stream forever, reconnecting with backoff."""
        backoff = 2.0
        while True:
            try:
                first = True
                async for event in self.client.events():
                    if first:
                        first = False
                        backoff = 2.0
                        # fresh connection: pull the full state once
                        await self.async_request_refresh()
                    self._apply_event(event)
            except BridgeAuthError:
                _LOGGER.warning("The TV no longer accepts this Home Assistant; pair again")
                await self.async_request_refresh()  # raises reauth via the poll path
                backoff = SSE_MAX_BACKOFF.total_seconds()
            except BridgeConnectionError as err:
                _LOGGER.debug("Event stream from %s ended: %s", self.client.host, err)
                # the stream dropping is often the first sign the TV went to standby
                await self.async_request_refresh()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - never let the listener die
                _LOGGER.exception("Unexpected error in webOS Bridge event stream")
            await asyncio.sleep(backoff)
            backoff = min(backoff * 2, SSE_MAX_BACKOFF.total_seconds())

    def _apply_event(self, event: dict[str, Any]) -> None:
        if not isinstance(event, dict):
            return
        self._push_seq += 1
        data = dict(self.data or {})
        changed = False
        for key in ("power", "app"):
            if key in event and event[key] is not None and data.get(key) != event[key]:
                data[key] = event[key]
                changed = True
        if isinstance(event.get("homebrew"), dict):  # install progress
            app = self.homebrew_app(event["homebrew"].get("id"))
            if app is not None:
                app["installing"] = event["homebrew"].get("installing")
                self.async_update_listeners()
        if "homebrew_checked" in event:  # the TV finished checking its repositories
            self.hass.async_create_task(self.async_refresh_homebrew())
        # media is None when nothing is playing, so None is a real update here.
        if "media" in event and data.get("media") != event["media"]:
            data["media"] = event["media"]
            changed = True
        if not data.get("online"):
            data["online"] = True
            changed = True
        if changed:
            self.async_set_updated_data(data)
