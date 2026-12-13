"""webOS Bridge: Home Assistant integration for rooted LG webOS TVs."""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntryState
from homeassistant.const import CONF_HOST, CONF_PORT, Platform
from homeassistant.loader import async_get_integration
from homeassistant.core import (
    HomeAssistant,
    ServiceCall,
    ServiceResponse,
    SupportsResponse,
)
from homeassistant.exceptions import (
    ConfigEntryAuthFailed,
    HomeAssistantError,
    ServiceValidationError,
)
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.typing import ConfigType

from .api import BridgeAuthError, BridgeClient, BridgeError
from .const import (
    CONF_CLIENT_CERT,
    CONF_CLIENT_KEY,
    CONF_TV_CERT,
    ATTR_APP,
    ATTR_APP_ID,
    ATTR_COMMAND,
    ATTR_CONFIG_ENTRY_ID,
    ATTR_PAYLOAD,
    ATTR_TIMEOUT,
    ATTR_URI,
    ATTR_WAKE,
    CARD_URL,
    CONF_SCAN_INTERVAL,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
    SERVICE_LAUNCH_APP,
    SERVICE_LUNA_CALL,
    SERVICE_RUN_COMMAND,
)
from .coordinator import BridgeConfigEntry, BridgeCoordinator, BridgeRuntime
from .security import ClientIdentity, build_ssl_context

_LOGGER = logging.getLogger(__name__)

PLATFORMS: list[Platform] = [
    Platform.BINARY_SENSOR,
    Platform.BUTTON,
    Platform.CAMERA,
    Platform.MEDIA_PLAYER,
    Platform.NOTIFY,
    Platform.REMOTE,
    Platform.SELECT,
    Platform.SENSOR,
    Platform.SWITCH,
    Platform.UPDATE,
]

CONFIG_SCHEMA = cv.config_entry_only_config_schema(DOMAIN)

LUNA_CALL_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Required(ATTR_URI): vol.All(cv.string, vol.Match(r"^(luna|palm)://[\w.\-]+/.+")),
        vol.Optional(ATTR_PAYLOAD, default={}): dict,
        vol.Optional(ATTR_APP_ID): cv.string,
        vol.Optional(ATTR_TIMEOUT, default=15): vol.All(vol.Coerce(int), vol.Range(min=1, max=120)),
    }
)

LAUNCH_APP_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Required(ATTR_APP): cv.string,
        vol.Optional(ATTR_WAKE, default=True): cv.boolean,
        vol.Optional(ATTR_TIMEOUT, default=60): vol.All(vol.Coerce(int), vol.Range(min=10, max=180)),
    }
)

RUN_COMMAND_SCHEMA = vol.Schema(
    {
        vol.Optional(ATTR_CONFIG_ENTRY_ID): cv.string,
        vol.Required(ATTR_COMMAND): cv.string,
        vol.Optional(ATTR_TIMEOUT, default=30): vol.All(vol.Coerce(int), vol.Range(min=1, max=300)),
    }
)


def _resolve_entry(hass: HomeAssistant, call: ServiceCall) -> BridgeConfigEntry:
    entry_id = call.data.get(ATTR_CONFIG_ENTRY_ID)
    entries: list[BridgeConfigEntry] = [
        e
        for e in hass.config_entries.async_entries(DOMAIN)
        if e.state is ConfigEntryState.LOADED
    ]
    if entry_id:
        for entry in entries:
            if entry.entry_id == entry_id:
                return entry
        raise ServiceValidationError(
            translation_domain=DOMAIN,
            translation_key="entry_not_found",
            translation_placeholders={"entry_id": entry_id},
        )
    if len(entries) == 1:
        return entries[0]
    raise ServiceValidationError(
        translation_domain=DOMAIN, translation_key="entry_required"
    )


async def async_register_card(hass: HomeAssistant) -> None:
    """Serve the remote card and load it on every dashboard (no resource to add)."""
    path = Path(__file__).parent / "frontend" / "webos-bridge-remote.js"
    version = (await async_get_integration(hass, DOMAIN)).version  # cached by the loader, no file I/O
    from homeassistant.components.http import StaticPathConfig  # noqa: PLC0415

    await hass.http.async_register_static_paths([StaticPathConfig(CARD_URL, str(path), False)])
    if "frontend" in hass.config.components:
        from homeassistant.components.frontend import add_extra_js_url  # noqa: PLC0415

        add_extra_js_url(hass, f"{CARD_URL}?v={version}")  # version busts browser caches on update
    else:
        _LOGGER.debug("frontend not loaded; remote card served at %s but not added to dashboards", CARD_URL)


async def async_setup(hass: HomeAssistant, config: ConfigType) -> bool:
    """Register integration-wide actions and the remote card."""
    if getattr(hass, "http", None) is not None:
        await async_register_card(hass)

    async def _luna_call(call: ServiceCall) -> ServiceResponse:
        entry = _resolve_entry(hass, call)
        try:
            response = await entry.runtime_data.client.luna(
                call.data[ATTR_URI],
                call.data[ATTR_PAYLOAD],
                call.data.get(ATTR_APP_ID),
                call.data[ATTR_TIMEOUT],
            )
        except BridgeError as err:
            raise HomeAssistantError(f"luna call failed: {err}") from err
        return {"response": response}

    async def _run_command(call: ServiceCall) -> ServiceResponse:
        entry = _resolve_entry(hass, call)
        try:
            return await entry.runtime_data.client.run_command(
                call.data[ATTR_COMMAND], call.data[ATTR_TIMEOUT]
            )
        except BridgeError as err:
            raise HomeAssistantError(f"command failed: {err}") from err

    async def _launch_app(call: ServiceCall) -> ServiceResponse:
        entry = _resolve_entry(hass, call)
        return await entry.runtime_data.coordinator.async_launch(
            call.data[ATTR_APP], wake=call.data[ATTR_WAKE], timeout=call.data[ATTR_TIMEOUT]
        )

    hass.services.async_register(
        DOMAIN,
        SERVICE_LAUNCH_APP,
        _launch_app,
        schema=LAUNCH_APP_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_LUNA_CALL,
        _luna_call,
        schema=LUNA_CALL_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    hass.services.async_register(
        DOMAIN,
        SERVICE_RUN_COMMAND,
        _run_command,
        schema=RUN_COMMAND_SCHEMA,
        supports_response=SupportsResponse.OPTIONAL,
    )
    return True


async def async_setup_entry(hass: HomeAssistant, entry: BridgeConfigEntry) -> bool:
    """Set up a TV from a config entry."""
    ssl_context = await hass.async_add_executor_job(
        build_ssl_context,
        entry.data[CONF_TV_CERT],
        ClientIdentity(entry.data[CONF_CLIENT_CERT], entry.data[CONF_CLIENT_KEY]),
    )
    client = BridgeClient(
        async_get_clientsession(hass), entry.data[CONF_HOST], entry.data[CONF_PORT], ssl_context
    )

    # Static info is captured at config time so the TV may be off when HA starts.
    info: dict[str, Any] = dict(entry.data.get("info") or {})
    try:
        fresh = await client.get_info()
    except BridgeAuthError as err:
        raise ConfigEntryAuthFailed(str(err)) from err
    except BridgeError:
        _LOGGER.debug("TV is off during setup; using stored device info")
    else:
        if fresh.get("model"):
            info = fresh
            if entry.data.get("info") != fresh:
                hass.config_entries.async_update_entry(entry, data={**entry.data, "info": fresh})

    coordinator = BridgeCoordinator(
        hass,
        entry,
        client,
        entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL),
    )
    await coordinator.async_config_entry_first_refresh()
    entry.runtime_data = BridgeRuntime(client=client, coordinator=coordinator, info=info)

    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    entry.async_create_background_task(
        hass, coordinator.async_listen(), f"{DOMAIN}_events_{entry.entry_id}"
    )
    entry.async_on_unload(entry.add_update_listener(_async_options_updated))
    return True


async def _async_options_updated(hass: HomeAssistant, entry: BridgeConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: BridgeConfigEntry) -> bool:
    """Unload a config entry."""
    return await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
