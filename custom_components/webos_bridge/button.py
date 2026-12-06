"""Buttons for webOS Bridge: reboot and Wake-on-LAN."""

from __future__ import annotations

import socket

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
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
    entities: list[ButtonEntity] = [RebootButton(entry)]
    macs = (entry.runtime_data.info.get("mac") or {})
    if macs.get("active") or macs.get("ethernet") or macs.get("wifi"):
        entities.append(WakeButton(entry))
    async_add_entities(entities)


class RebootButton(BridgeEntity, ButtonEntity):
    _attr_translation_key = "reboot"
    _attr_device_class = ButtonDeviceClass.RESTART
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, entry: BridgeConfigEntry) -> None:
        super().__init__(entry, "reboot")

    async def async_press(self) -> None:
        try:
            await self.coordinator.client.reboot()
        except BridgeError as err:
            raise HomeAssistantError(f"reboot failed: {err}") from err


def _magic_packet(mac: str) -> bytes:
    hexmac = mac.replace(":", "").replace("-", "")
    if len(hexmac) != 12:
        raise ValueError(f"invalid MAC {mac}")
    return bytes.fromhex("ff" * 6 + hexmac * 16)


def _send_wol(macs: list[str]) -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for mac in macs:
            packet = _magic_packet(mac)
            for port in (9, 7):
                sock.sendto(packet, ("255.255.255.255", port))


class WakeButton(BridgeEntity, ButtonEntity):
    """Sends Wake-on-LAN. Needs 'Turn on via Wi-Fi/LAN' enabled on the TV."""

    _attr_translation_key = "wake"
    _available_when_off = True

    def __init__(self, entry: BridgeConfigEntry) -> None:
        super().__init__(entry, "wake")
        macs = entry.runtime_data.info.get("mac") or {}
        # Send to both interfaces: whichever the TV is listening on will wake it.
        self._macs = [m for m in {macs.get("ethernet"), macs.get("wifi"), macs.get("active")} if m]

    async def async_press(self) -> None:
        await self.hass.async_add_executor_job(_send_wol, self._macs)
