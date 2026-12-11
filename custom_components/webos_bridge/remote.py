"""Remote: send the TV's remote buttons (arrows, OK, back, home, playback...).

The first key press makes the TV ask, once, whether to allow remote control
(LG's second-screen prompt). Accept it with the remote; after that keys go
through without asking.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from homeassistant.components.remote import (
    ATTR_DELAY_SECS,
    ATTR_NUM_REPEATS,
    DEFAULT_DELAY_SECS,
    RemoteEntity,
)
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import BridgeError
from .const import CONF_OPEN_REMOTE, DEFAULT_OPEN_REMOTE
from .coordinator import BridgeConfigEntry
from .entity import BridgeEntity

# The buttons the TV understands (LG's names, as in the LG webOS TV integration).
BUTTONS = (
    "UP", "DOWN", "LEFT", "RIGHT", "ENTER", "BACK", "EXIT", "HOME", "MENU", "QMENU",
    "INFO", "GUIDE", "LIST", "DASH", "MYAPPS", "RECENT", "INPUT_HUB",
    "PLAY", "PAUSE", "STOP", "REWIND", "FASTFORWARD", "RECORD",
    "VOLUMEUP", "VOLUMEDOWN", "MUTE", "CHANNELUP", "CHANNELDOWN",
    "RED", "GREEN", "YELLOW", "BLUE", "ASTERISK", "CC", "SAP", "AD",
    "ASPECT_RATIO", "3D_MODE", "LIVE_ZOOM", "MAGNIFIER_ZOOM", "SCREEN_REMOTE",
    "TELETEXT", "TEXTOPTION", "PROGRAM", "POWER", "NETFLIX", "AMAZON",
    "0", "1", "2", "3", "4", "5", "6", "7", "8", "9",
)
# Friendlier names people reach for, mapped to LG's.
ALIASES = {"OK": "ENTER", "SELECT": "ENTER", "SETTINGS": "QMENU", "PLAYPAUSE": "PLAY"}


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BridgeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities([TVRemote(entry)])


class TVRemote(BridgeEntity, RemoteEntity):
    """The TV's remote control."""

    _attr_translation_key = "remote"
    _available_when_off = True  # so "turn on" works from a remote card

    def __init__(self, entry: BridgeConfigEntry) -> None:
        super().__init__(entry, "remote")

    @property
    def is_on(self) -> bool:
        return self.tv_on

    @property
    def extra_state_attributes(self) -> dict[str, Any]:
        return {
            "buttons": list(BUTTONS),
            "allowed_on_tv": bool(self._entry.runtime_data.info.get("remote_paired")),
            # Read by the remote card: open the remote when the TV is tapped.
            "open_on_tap": self._entry.options.get(CONF_OPEN_REMOTE, DEFAULT_OPEN_REMOTE),
        }

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_turn_on()

    async def async_turn_off(self, **kwargs: Any) -> None:
        if not self.tv_online:
            return
        try:
            await self.coordinator.client.power_off()
        except BridgeError as err:
            raise HomeAssistantError(f"could not turn the TV off: {err}") from err
        await self.coordinator.async_request_refresh()

    async def async_send_command(self, command: Iterable[str], **kwargs: Any) -> None:
        keys = []
        for c in command:
            k = str(c).strip().upper()
            keys.append(ALIASES.get(k, k))
        repeats = max(1, int(kwargs.get(ATTR_NUM_REPEATS, 1)))
        delay = float(kwargs.get(ATTR_DELAY_SECS, DEFAULT_DELAY_SECS))
        await self.coordinator.async_send_keys(keys * repeats, delay)
        if not self._entry.runtime_data.info.get("remote_paired"):
            self._entry.runtime_data.info["remote_paired"] = True  # the TV accepted the prompt
            self.async_write_ha_state()
