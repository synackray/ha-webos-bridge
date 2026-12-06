"""Buttons for webOS Bridge: reboot and Wake-on-LAN."""

from __future__ import annotations

from homeassistant.components.button import ButtonDeviceClass, ButtonEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .api import BridgeError
from .coordinator import BridgeConfigEntry
from .entity import BridgeEntity
from .wol import magic_packet as _magic_packet, send_wol, tv_macs  # noqa: F401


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


class WakeButton(BridgeEntity, ButtonEntity):
    """Turns the TV on.

    From Active Standby ("Stay awake when off") the bridge wakes the screen
    directly; from full suspend it sends Wake-on-LAN, which needs
    "Turn on via Wi-Fi/LAN" enabled on the TV.
    """

    _attr_translation_key = "wake"
    _available_when_off = True

    def __init__(self, entry: BridgeConfigEntry) -> None:
        super().__init__(entry, "wake")
        self._macs = tv_macs(entry.runtime_data.info)

    async def async_press(self) -> None:
        if self.tv_online:
            try:
                await self.coordinator.client.power_on()
            except BridgeError as err:
                raise HomeAssistantError(f"could not wake the TV: {err}") from err
            await self.coordinator.async_request_refresh()
            return
        await self.hass.async_add_executor_job(send_wol, self._macs)
