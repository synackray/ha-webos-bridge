"""Config flow for webOS Bridge: one-time code pairing."""

from __future__ import annotations

from collections.abc import Mapping
import hmac
import logging
import ssl
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import (
    ConfigEntry,
    ConfigFlow,
    ConfigFlowResult,
    OptionsFlow,
)
from homeassistant.const import CONF_HOST, CONF_PORT
from homeassistant.core import callback
from homeassistant.helpers import instance_id
from homeassistant.helpers.aiohttp_client import async_get_clientsession
from homeassistant.helpers.selector import (
    BooleanSelector,
    NumberSelector,
    NumberSelectorConfig,
    NumberSelectorMode,
    SelectSelector,
    SelectSelectorConfig,
    SelectSelectorMode,
)

from .api import BridgeClient, BridgeError, PairingError
from .const import (
    CONF_AUTO_HOMEBREW,
    DEFAULT_AUTO_HOMEBREW,
    CONF_OPEN_REMOTE,
    DEFAULT_OPEN_REMOTE,
    CONF_RECLAIM,
    DEFAULT_RECLAIM,
    RECLAIM_MODES,
    CONF_CLIENT_CERT,
    CONF_CLIENT_KEY,
    CONF_CLIENT_NAME,
    CONF_SCAN_INTERVAL,
    CONF_TV_CERT,
    DEFAULT_PORT,
    DEFAULT_SCAN_INTERVAL,
    DOMAIN,
)
from .security import (
    ClientIdentity,
    build_ssl_context,
    der_to_pem,
    fetch_tv_certificate,
    fingerprint,
    generate_client_identity,
    is_valid_code,
    new_nonce,
    pair_macs,
)

_LOGGER = logging.getLogger(__name__)

CODE_SCHEMA = vol.Schema({vol.Required("code"): str})


def _fp_display(fp: str) -> str:
    return ":".join(fp[i : i + 2] for i in range(0, 16, 2)).upper()


class WebOSBridgeConfigFlow(ConfigFlow, domain=DOMAIN):
    """Pair with the bridge on the TV."""

    VERSION = 1

    def __init__(self) -> None:
        self._host: str = ""
        self._port: int = DEFAULT_PORT
        self._identity: ClientIdentity | None = None
        self._client_name: str = ""
        self._tv_der: bytes = b""
        self._pairing: dict[str, Any] = {}
        self._client: BridgeClient | None = None

    async def _begin_pairing(self) -> str | None:
        """Fetch the TV cert, make our identity, ask the TV to show a code.

        Returns an error key, or None on success.
        """
        hass = self.hass
        if not self._client_name:
            iid = await instance_id.async_get(hass)
            self._client_name = f"Home Assistant {iid[:8]}"
        if self._identity is None:
            self._identity = await hass.async_add_executor_job(
                generate_client_identity, self._client_name
            )
        try:
            probe_ctx = await hass.async_add_executor_job(build_ssl_context, None, self._identity)
            self._tv_der = await fetch_tv_certificate(self._host, self._port, probe_ctx)
        except (OSError, TimeoutError, ssl.SSLError) as err:
            _LOGGER.debug("Could not reach bridge at %s:%s: %s", self._host, self._port, err)
            return "cannot_connect"
        # From here on, talk only to the exact certificate we will pair with.
        pinned_ctx = await hass.async_add_executor_job(
            build_ssl_context, der_to_pem(self._tv_der), self._identity
        )
        self._client = BridgeClient(
            async_get_clientsession(hass), self._host, self._port, pinned_ctx
        )
        try:
            self._pairing = await self._client.pair_start(self._client_name)
        except PairingError as err:
            return err.reason
        except BridgeError:
            return "cannot_connect"
        return None

    async def async_step_user(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            self._host = user_input[CONF_HOST].strip()
            self._port = int(user_input[CONF_PORT])
            if (err := await self._begin_pairing()) is None:
                return await self.async_step_pair()
            errors["base"] = err
        schema = vol.Schema(
            {
                vol.Required(CONF_HOST): str,
                vol.Required(CONF_PORT, default=DEFAULT_PORT): vol.All(
                    vol.Coerce(int), vol.Range(min=1, max=65535)
                ),
            }
        )
        return self.async_show_form(
            step_id="user",
            data_schema=self.add_suggested_values_to_schema(schema, user_input or {}),
            errors=errors,
        )

    async def async_step_pair(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        assert self._client is not None and self._identity is not None
        if user_input is not None:
            code = user_input["code"]
            if not is_valid_code(code):
                errors["code"] = "code_format"
            else:
                result = await self._finish(code)
                if isinstance(result, str):
                    if result == "pairing_expired":
                        # start over with a fresh code on the TV
                        if (err := await self._begin_pairing()) is not None:
                            errors["base"] = err
                        else:
                            errors["base"] = "pairing_expired"
                    else:
                        errors["base"] = result
                else:
                    return result

        return self.async_show_form(
            step_id="pair",
            data_schema=CODE_SCHEMA,
            errors=errors,
            description_placeholders={
                "host": self._host,
                "fingerprint": _fp_display(fingerprint(self._tv_der)),
                "client_name": self._client_name,
                "displayed": "" if self._pairing.get("displayed", True) else " (the TV could not show it, so use the SSH command below)",
            },
        )

    async def _finish(self, code: str) -> ConfigFlowResult | str:
        assert self._client is not None and self._identity is not None
        tv_fp = fingerprint(self._tv_der)
        client_nonce = new_nonce()
        client_mac, server_mac = pair_macs(
            code,
            self._pairing["pairing_id"],
            tv_fp,
            self._identity.fingerprint,
            self._pairing["tv_nonce"],
            client_nonce,
            self._client_name,
        )
        try:
            res = await self._client.pair_finish(
                self._pairing["pairing_id"], self._client_name, client_nonce, client_mac
            )
        except PairingError as err:
            return err.reason
        except BridgeError:
            return "cannot_connect"
        if not hmac.compare_digest(str(res.get("server_mac", "")), server_mac):
            # The TV accepted our MAC but could not prove it knows the code:
            # whatever answered is not the TV that showed the code.
            _LOGGER.error("Pairing with %s failed: the TV's proof did not verify", self._host)
            return "tv_proof_failed"

        try:
            info = await self._client.get_info()
        except BridgeError:
            return "cannot_connect"

        data = {
            CONF_HOST: self._host,
            CONF_PORT: self._port,
            CONF_TV_CERT: der_to_pem(self._tv_der),
            CONF_CLIENT_CERT: self._identity.cert_pem,
            CONF_CLIENT_KEY: self._identity.key_pem,
            CONF_CLIENT_NAME: self._client_name,
            "info": info,
        }
        if self.source == "reauth":
            entry = self._get_reauth_entry()
            if entry.unique_id and info.get("device_id") != entry.unique_id:
                return self.async_abort(reason="wrong_device")
            return self.async_update_reload_and_abort(entry, data=data)

        await self.async_set_unique_id(info["device_id"])
        self._abort_if_unique_id_configured(updates=data)
        title = f"LG {info['model']}" if info.get("model") else f"LG TV ({self._host})"
        return self.async_create_entry(title=title, data=data)

    async def async_step_reauth(
        self, entry_data: Mapping[str, Any]
    ) -> ConfigFlowResult:
        self._host = entry_data[CONF_HOST]
        self._port = entry_data[CONF_PORT]
        self._client_name = entry_data.get(CONF_CLIENT_NAME, "")
        return await self.async_step_reauth_confirm()

    async def async_step_reauth_confirm(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            self._identity = None  # always re-pair with a fresh key
            if (err := await self._begin_pairing()) is None:
                return await self.async_step_pair()
            errors["base"] = err
        return self.async_show_form(
            step_id="reauth_confirm",
            errors=errors,
            description_placeholders={"host": self._host},
        )

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> OptionsFlow:
        return WebOSBridgeOptionsFlow()


class WebOSBridgeOptionsFlow(OptionsFlow):
    """Options: polling interval."""

    async def async_step_init(
        self, user_input: dict[str, Any] | None = None
    ) -> ConfigFlowResult:
        if user_input is not None:
            return self.async_create_entry(
                data={
                    CONF_SCAN_INTERVAL: int(user_input[CONF_SCAN_INTERVAL]),
                    CONF_RECLAIM: user_input[CONF_RECLAIM],
                    CONF_OPEN_REMOTE: user_input[CONF_OPEN_REMOTE],
                    CONF_AUTO_HOMEBREW: user_input[CONF_AUTO_HOMEBREW],
                }
            )
        current = self.config_entry.options.get(CONF_SCAN_INTERVAL, DEFAULT_SCAN_INTERVAL)
        reclaim = self.config_entry.options.get(CONF_RECLAIM, DEFAULT_RECLAIM)
        open_remote = self.config_entry.options.get(CONF_OPEN_REMOTE, DEFAULT_OPEN_REMOTE)
        auto_homebrew = self.config_entry.options.get(CONF_AUTO_HOMEBREW, DEFAULT_AUTO_HOMEBREW)
        return self.async_show_form(
            step_id="init",
            data_schema=vol.Schema(
                {
                    vol.Required(CONF_SCAN_INTERVAL, default=current): NumberSelector(
                        NumberSelectorConfig(
                            min=5, max=300, step=1, mode=NumberSelectorMode.BOX,
                            unit_of_measurement="s",
                        )
                    ),
                    vol.Required(CONF_RECLAIM, default=reclaim): SelectSelector(
                        SelectSelectorConfig(
                            options=RECLAIM_MODES,
                            mode=SelectSelectorMode.LIST,
                            translation_key=CONF_RECLAIM,
                        )
                    ),
                    vol.Required(CONF_OPEN_REMOTE, default=open_remote): BooleanSelector(),
                    vol.Required(CONF_AUTO_HOMEBREW, default=auto_homebrew): BooleanSelector(),
                }
            ),
        )

