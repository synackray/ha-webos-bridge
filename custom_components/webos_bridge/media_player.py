"""Media player for the TV: power, volume, mute, and inputs + apps as sources."""

from __future__ import annotations

from typing import Any

from homeassistant.components.media_player import (
    MediaPlayerDeviceClass,
    MediaPlayerEntity,
    MediaPlayerEntityFeature,
    MediaPlayerState,
)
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
    async_add_entities([TVMediaPlayer(entry)])


class TVMediaPlayer(BridgeEntity, MediaPlayerEntity):
    """The TV as a media player.

    Sources are the TV's inputs followed by its apps; picking one turns the
    TV on first when needed. With sound going to an external device (ARC or
    optical, e.g. a soundbar) the TV can step volume and mute but doesn't
    know the level, so there's no volume slider then.
    """

    _attr_name = None  # the device's name
    _attr_device_class = MediaPlayerDeviceClass.TV
    _available_when_off = True

    def __init__(self, entry: BridgeConfigEntry) -> None:
        super().__init__(entry, "tv")

    # ----------------------------------------------------------- helpers

    @property
    def _data(self) -> dict[str, Any]:
        return self.coordinator.data or {}

    @property
    def _audio(self) -> dict[str, Any]:
        return self._data.get("audio") or {}

    def _sources(self) -> dict[str, str]:
        """Source label -> app id. Inputs first, then apps; labels kept unique."""
        out: dict[str, str] = {}
        for i in self.coordinator.inputs:
            out[i.get("label") or i["id"]] = i["app_id"]
        for a in self.coordinator.apps:
            label = a["title"]
            if label in out:
                label = f"{label} ({a['id']})"
            out[label] = a["id"]
        return out

    # ------------------------------------------------------------ state

    @property
    def state(self) -> MediaPlayerState:
        return MediaPlayerState.ON if self.tv_on else MediaPlayerState.OFF

    @property
    def supported_features(self) -> MediaPlayerEntityFeature:
        f = (
            MediaPlayerEntityFeature.TURN_ON
            | MediaPlayerEntityFeature.TURN_OFF
            | MediaPlayerEntityFeature.SELECT_SOURCE
            # Playback goes to whatever app is in front, as remote keys.
            | MediaPlayerEntityFeature.PLAY
            | MediaPlayerEntityFeature.PAUSE
            | MediaPlayerEntityFeature.STOP
        )
        if self._audio:
            f |= MediaPlayerEntityFeature.VOLUME_STEP | MediaPlayerEntityFeature.VOLUME_MUTE
            if self._audio.get("level_known"):
                f |= MediaPlayerEntityFeature.VOLUME_SET
        return f

    @property
    def volume_level(self) -> float | None:
        a = self._audio
        if not a or not a.get("level_known") or not self.tv_online:
            return None
        return max(0.0, min(1.0, a.get("volume", 0) / (a.get("max") or 100)))

    @property
    def is_volume_muted(self) -> bool | None:
        if not self._audio or not self.tv_online:
            return None
        return bool(self._audio.get("muted"))

    @property
    def source_list(self) -> list[str]:
        return list(self._sources())

    @property
    def source(self) -> str | None:
        if self.state is not MediaPlayerState.ON:
            return None
        app_id = (self._data.get("app") or {}).get("id")
        for label, aid in self._sources().items():
            if aid == app_id:
                return label
        return None

    @property
    def app_id(self) -> str | None:
        return (self._data.get("app") or {}).get("id") if self.tv_online else None

    @property
    def app_name(self) -> str | None:
        return (self._data.get("app") or {}).get("title") if self.tv_online else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self._audio:
            return None
        return {"sound_output": self._audio.get("output")}

    # ---------------------------------------------------------- actions

    async def _call(self, coro, what: str) -> None:
        try:
            await coro
        except BridgeError as err:
            raise HomeAssistantError(f"could not {what}: {err}") from err
        await self.coordinator.async_request_refresh()

    async def async_turn_on(self) -> None:
        await self.coordinator.async_turn_on()

    async def async_turn_off(self) -> None:
        if not self.tv_online:
            return
        await self._call(self.coordinator.client.power_off(), "turn the TV off")

    async def _volume(self, action: str, what: str, **kw: Any) -> None:
        try:
            res = await self.coordinator.client.volume(action, **kw)
        except BridgeError as err:
            raise HomeAssistantError(f"could not {what}: {err}") from err
        if res.get("audio") is not None:  # the bridge answers with the new state
            data = dict(self.coordinator.data or {})
            data["audio"] = res["audio"]
            self.coordinator.async_set_updated_data(data)

    async def async_volume_up(self) -> None:
        await self._volume("up", "raise the volume")

    async def async_volume_down(self) -> None:
        await self._volume("down", "lower the volume")

    async def async_mute_volume(self, mute: bool) -> None:
        await self._volume("mute", "change mute", mute=mute)

    async def async_set_volume_level(self, volume: float) -> None:
        level = round(volume * (self._audio.get("max") or 100))
        await self._volume("set", "set the volume", level=level)

    # The TV doesn't report whether the app is playing, so play/pause
    # alternates from the last key this entity sent.
    _paused = False

    async def async_media_play(self) -> None:
        await self.coordinator.async_send_keys(["PLAY"])
        self._paused = False

    async def async_media_pause(self) -> None:
        await self.coordinator.async_send_keys(["PAUSE"])
        self._paused = True

    async def async_media_play_pause(self) -> None:
        if self._paused:
            await self.async_media_play()
        else:
            await self.async_media_pause()

    async def async_media_stop(self) -> None:
        await self.coordinator.async_send_keys(["STOP"])
        self._paused = False

    async def async_select_source(self, source: str) -> None:
        sources = self._sources()
        if source not in sources:
            raise HomeAssistantError(f"unknown source {source}")
        await self.coordinator.async_launch(sources[source], wake=True)
