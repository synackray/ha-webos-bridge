"""Data coordinator: periodic polling plus a live push stream from the TV."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
from datetime import timedelta
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator

from .api import BridgeAuthError, BridgeClient, BridgeConnectionError, BridgeError
from .const import DOMAIN, SSE_MAX_BACKOFF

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

    async def _async_update_data(self) -> dict[str, Any]:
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
        self._was_online = True
        return {**state, "online": True}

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
        data = dict(self.data or {})
        changed = False
        for key in ("power", "app"):
            if key in event and event[key] is not None and data.get(key) != event[key]:
                data[key] = event[key]
                changed = True
        if not data.get("online"):
            data["online"] = True
            changed = True
        if changed:
            self.async_set_updated_data(data)
