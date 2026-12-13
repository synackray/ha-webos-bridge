"""Constants for the webOS Bridge integration."""

from __future__ import annotations

from datetime import timedelta
from typing import Final

DOMAIN: Final = "webos_bridge"

DEFAULT_PORT: Final = 9877
DEFAULT_SCAN_INTERVAL: Final = 15  # seconds

CONF_MAC: Final = "mac"
CONF_TV_CERT: Final = "tv_cert"
CONF_CLIENT_CERT: Final = "client_cert"
CONF_CLIENT_KEY: Final = "client_key"
CONF_CLIENT_NAME: Final = "client_name"
CONF_MODEL: Final = "model"
CONF_DEVICE_ID: Final = "device_id"
CONF_SCAN_INTERVAL: Final = "scan_interval"
CONF_RECLAIM: Final = "reclaim_focus"
CONF_OPEN_REMOTE: Final = "open_remote_on_tap"
DEFAULT_RECLAIM: Final = "home"
DEFAULT_OPEN_REMOTE: Final = True
CONF_AUTO_HOMEBREW: Final = "auto_update_homebrew"
DEFAULT_AUTO_HOMEBREW: Final = False
# Automatic Homebrew updates: this long after the TV goes into standby (and
# still in standby), a failed update is tried again after AUTO_HOMEBREW_RETRY.
AUTO_HOMEBREW_DELAY: Final = timedelta(minutes=2)
AUTO_HOMEBREW_RETRY: Final = timedelta(hours=20)

HOMEBREW_REFRESH: Final = timedelta(minutes=5)
HOMEBREW_INSTALL_TIMEOUT: Final = timedelta(minutes=16)

# The remote card, served by the integration (frontend/webos-bridge-remote.js).
CARD_URL: Final = "/webos_bridge/webos-bridge-remote.js"
RECLAIM_MODES: Final = ["home", "any", "off"]

SSE_READ_TIMEOUT: Final = 45  # bridge pings every 15 s; silence for 45 s means the TV went away
SSE_MAX_BACKOFF: Final = timedelta(seconds=60)

# Raw webOS power states -> normalised sensor states
POWER_STATE_MAP: Final = {
    "active": "on",
    "screen off": "screen_off",
    "screen saver": "screen_saver",
    "active standby": "standby",
    "suspend": "standby",
    "power off": "off",
}
POWER_STATES: Final = ["on", "screen_off", "screen_saver", "standby", "off", "other"]

ATTR_CONFIG_ENTRY_ID: Final = "config_entry_id"
ATTR_URI: Final = "uri"
ATTR_PAYLOAD: Final = "payload"
ATTR_APP_ID: Final = "app_id"
ATTR_TIMEOUT: Final = "timeout"
ATTR_COMMAND: Final = "command"

SERVICE_LUNA_CALL: Final = "luna_call"
SERVICE_RUN_COMMAND: Final = "run_command"
SERVICE_LAUNCH_APP: Final = "launch_app"

ATTR_APP: Final = "app"
ATTR_WAKE: Final = "wake"
