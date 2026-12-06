"""Sensors for webOS Bridge."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    EntityCategory,
    UnitOfInformation,
    UnitOfTemperature,
)
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback

from .const import POWER_STATE_MAP, POWER_STATES
from .coordinator import BridgeConfigEntry
from .entity import BridgeEntity


def _power_state(d: dict[str, Any]) -> str:
    if not d.get("online"):
        return "off"
    raw = ((d.get("power") or {}).get("state") or "").strip().lower()
    if not raw:
        return "on"  # bridge answered but no power event yet: the TV is running
    return POWER_STATE_MAP.get(raw, "other")


def _app(d: dict[str, Any]) -> str | None:
    app = d.get("app") or {}
    return app.get("title") or app.get("id") or None


def _boot_time(d: dict[str, Any]) -> datetime | None:
    ts = d.get("boot_time")
    return datetime.fromtimestamp(ts, tz=timezone.utc) if ts else None


def _nested(*keys: str) -> Callable[[dict[str, Any]], Any]:
    def get(d: dict[str, Any]) -> Any:
        cur: Any = d
        for k in keys:
            if not isinstance(cur, dict):
                return None
            cur = cur.get(k)
        return cur

    return get


@dataclass(frozen=True, kw_only=True)
class BridgeSensorDescription(SensorEntityDescription):
    value_fn: Callable[[dict[str, Any]], Any]
    attrs_fn: Callable[[dict[str, Any]], dict[str, Any] | None] = lambda d: None
    available_when_off: bool = False


SENSORS: tuple[BridgeSensorDescription, ...] = (
    BridgeSensorDescription(
        key="power_state",
        translation_key="power_state",
        device_class=SensorDeviceClass.ENUM,
        options=POWER_STATES,
        value_fn=_power_state,
        attrs_fn=lambda d: {
            "raw_state": (d.get("power") or {}).get("state"),
            "processing": (d.get("power") or {}).get("processing"),
            "reason": (d.get("power") or {}).get("reason"),
        },
        available_when_off=True,
    ),
    BridgeSensorDescription(
        key="foreground_app",
        translation_key="foreground_app",
        value_fn=_app,
        attrs_fn=lambda d: {"app_id": (d.get("app") or {}).get("id")},
    ),
    BridgeSensorDescription(
        key="soc_temperature",
        translation_key="soc_temperature",
        device_class=SensorDeviceClass.TEMPERATURE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfTemperature.CELSIUS,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: d.get("temperature_c"),
    ),
    BridgeSensorDescription(
        key="memory_used",
        translation_key="memory_used",
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=PERCENTAGE,
        suggested_display_precision=1,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_nested("memory", "used_pct"),
    ),
    BridgeSensorDescription(
        key="cpu_load",
        translation_key="cpu_load",
        state_class=SensorStateClass.MEASUREMENT,
        suggested_display_precision=2,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=lambda d: (d.get("load") or [None])[0],
        attrs_fn=lambda d: {
            "load_5m": (d.get("load") or [None, None])[1],
            "load_15m": (d.get("load") or [None, None, None])[2],
        },
    ),
    BridgeSensorDescription(
        key="storage_free",
        translation_key="storage_free",
        device_class=SensorDeviceClass.DATA_SIZE,
        state_class=SensorStateClass.MEASUREMENT,
        native_unit_of_measurement=UnitOfInformation.KIBIBYTES,
        suggested_unit_of_measurement=UnitOfInformation.GIBIBYTES,
        suggested_display_precision=2,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_nested("storage", "free_kb"),
        attrs_fn=lambda d: {"path": (d.get("storage") or {}).get("path")},
    ),
    BridgeSensorDescription(
        key="last_boot",
        translation_key="last_boot",
        device_class=SensorDeviceClass.TIMESTAMP,
        entity_category=EntityCategory.DIAGNOSTIC,
        value_fn=_boot_time,
    ),
)


async def async_setup_entry(
    hass: HomeAssistant,
    entry: BridgeConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    async_add_entities(BridgeSensor(entry, desc) for desc in SENSORS)


class BridgeSensor(BridgeEntity, SensorEntity):
    entity_description: BridgeSensorDescription

    def __init__(self, entry: BridgeConfigEntry, description: BridgeSensorDescription) -> None:
        super().__init__(entry, description.key)
        self.entity_description = description
        self._available_when_off = description.available_when_off

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator.data or {})

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        return self.entity_description.attrs_fn(self.coordinator.data or {})
