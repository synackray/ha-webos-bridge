"""Async client for the hassbridge service running on the TV."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
import json
import logging
import ssl
from typing import Any

import aiohttp

from .const import SSE_READ_TIMEOUT

_LOGGER = logging.getLogger(__name__)


class BridgeError(Exception):
    """Base error talking to the bridge."""


class BridgeConnectionError(BridgeError):
    """The TV / bridge could not be reached (usually: TV is off)."""


class BridgeAuthError(BridgeError):
    """This client is not paired, or the TV's certificate changed."""


class PairingError(BridgeError):
    """Pairing failed. ``reason`` is a translation key."""

    def __init__(self, reason: str, message: str = "") -> None:
        super().__init__(message or reason)
        self.reason = reason


_CERT_ERRORS = (aiohttp.ClientConnectorCertificateError, aiohttp.ServerFingerprintMismatch, ssl.SSLCertVerificationError)


class BridgeClient:
    """Thin wrapper around the bridge HTTP API."""

    def __init__(
        self, session: aiohttp.ClientSession, host: str, port: int, ssl_context: ssl.SSLContext
    ) -> None:
        self._session = session
        self.host = host
        self.port = port
        self._ssl = ssl_context
        self._base = f"https://{host}:{port}"

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: dict[str, Any] | None = None,
        timeout: float = 10,
        raw: bool = False,
    ) -> Any:
        try:
            async with self._session.request(
                method,
                self._base + path,
                json=json_body,
                ssl=self._ssl,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as resp:
                if resp.status == 401:
                    data = await resp.json(content_type=None)
                    raise BridgeAuthError(data.get("error") or "not paired")
                if raw and resp.status == 200:
                    return await resp.read()
                try:
                    data = await resp.json(content_type=None)
                except (json.JSONDecodeError, aiohttp.ContentTypeError) as err:
                    bad = BridgeError(f"invalid response from bridge ({resp.status})")
                    bad.status = resp.status  # type: ignore[attr-defined]
                    raise bad from err
                if resp.status >= 400:
                    err = BridgeError(data.get("error") or f"HTTP {resp.status}")
                    err.status = resp.status  # type: ignore[attr-defined]
                    raise err
                return data
        except _CERT_ERRORS as err:
            raise BridgeAuthError(f"TV certificate does not match the paired one ({err})") from err
        except (aiohttp.ClientError, TimeoutError) as err:
            raise BridgeConnectionError(str(err) or "connection failed") from err

    async def pair_start(self, client_name: str) -> dict[str, Any]:
        try:
            return await self._request("POST", "/pair/start", json_body={"client_name": client_name})
        except BridgeError as err:
            if getattr(err, "status", None) == 429:
                raise PairingError("rate_limited", str(err)) from err
            raise

    async def pair_finish(
        self, pairing_id: str, client_name: str, client_nonce: str, client_mac: str
    ) -> dict[str, Any]:
        try:
            return await self._request(
                "POST",
                "/pair/finish",
                json_body={
                    "pairing_id": pairing_id,
                    "client_name": client_name,
                    "client_nonce": client_nonce,
                    "client_mac": client_mac,
                },
            )
        except BridgeError as err:
            status = getattr(err, "status", None)
            if status == 403:
                raise PairingError("invalid_code", str(err)) from err
            if status == 410:
                raise PairingError("pairing_expired", str(err)) from err
            raise

    async def get_info(self) -> dict[str, Any]:
        return await self._request("GET", "/info")

    async def get_state(self) -> dict[str, Any]:
        return await self._request("GET", "/state")

    async def screenshot(self, width: int | None = None, height: int | None = None) -> bytes:
        query = ""
        if width and height:
            query = f"?width={width}&height={height}"
        return await self._request("GET", "/screenshot" + query, timeout=20, raw=True)

    async def toast(self, message: str) -> None:
        await self._request("POST", "/toast", json_body={"message": message})

    async def set_keep_awake(self, enabled: bool) -> dict[str, Any]:
        return await self._request("POST", "/keep-awake", json_body={"enabled": enabled})

    async def get_homebrew(self, check: bool = False) -> dict[str, Any]:
        """Installed Homebrew apps and what the repositories offer.
        check=True asks the TV to check the repositories now."""
        return await self._request("GET", "/homebrew?check=1" if check else "/homebrew")

    async def update_homebrew(self, app_id: str, force: bool = False) -> dict[str, Any]:
        """Start updating a Homebrew app; progress arrives through get_homebrew/events."""
        return await self._request("POST", "/homebrew/update", json_body={"id": app_id, "force": force})

    async def get_apps(self) -> list[dict[str, str]]:
        return (await self._request("GET", "/apps"))["apps"]

    async def get_inputs(self) -> list[dict[str, Any]]:
        return (await self._request("GET", "/inputs"))["inputs"]

    async def media(self, action: str) -> None:
        """play | pause | stop | rewind | fastForward, through webOS's media controls."""
        await self._request("POST", "/media", json_body={"action": action}, timeout=120)

    async def power_off(self) -> None:
        await self._request("POST", "/power-off")

    async def volume(
        self, action: str, *, level: int | None = None, mute: bool | None = None
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"action": action}
        if level is not None:
            body["level"] = level
        if mute is not None:
            body["mute"] = mute
        return await self._request("POST", "/volume", json_body=body)

    async def power_on(self) -> dict[str, Any]:
        return await self._request("POST", "/power-on", timeout=30)

    async def launch(
        self, app_id: str, wake: bool = True, guard: bool = False, reclaim: str = "home"
    ) -> dict[str, Any]:
        """Open an app.

        After a wake (or with ``guard``, when we woke the TV with Wake-on-LAN)
        the bridge watches for something taking focus back and relaunches,
        per ``reclaim``: "home" (only from the home screen), "any" or "off".
        """
        return await self._request(
            "POST",
            "/launch",
            json_body={"app_id": app_id, "wake": wake, "guard": guard, "reclaim": reclaim},
            timeout=60,
        )

    async def send_keys(self, keys: list[str], delay_ms: int = 0) -> dict[str, Any]:
        """Press remote buttons. The first press may wait for the TV's
        one-time remote-control prompt to be accepted (up to 90 s)."""
        return await self._request(
            "POST",
            "/key",
            json_body={"keys": keys, "delay_ms": delay_ms},
            timeout=120 + len(keys) * delay_ms / 1000,
        )

    async def reboot(self) -> None:
        await self._request("POST", "/reboot")

    async def luna(
        self,
        uri: str,
        payload: dict[str, Any] | None = None,
        app_id: str | None = None,
        timeout: int = 15,
    ) -> dict[str, Any]:
        body: dict[str, Any] = {"uri": uri, "payload": payload or {}, "timeout": timeout}
        if app_id:
            body["app_id"] = app_id
        result = await self._request("POST", "/luna", json_body=body, timeout=timeout + 5)
        return result["response"]

    async def run_command(self, command: str, timeout: int = 30) -> dict[str, Any]:
        return await self._request(
            "POST",
            "/exec",
            json_body={"command": command, "timeout": timeout},
            timeout=timeout + 5,
        )

    async def events(self) -> AsyncIterator[dict[str, Any]]:
        """Yield `update` events from the bridge's server-sent event stream.

        Raises BridgeConnectionError when the stream drops or goes silent.
        """
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=10, sock_read=SSE_READ_TIMEOUT)
        try:
            async with self._session.get(
                self._base + "/events", ssl=self._ssl, timeout=timeout
            ) as resp:
                if resp.status == 401:
                    raise BridgeAuthError("not paired")
                if resp.status != 200:
                    raise BridgeConnectionError(f"event stream returned HTTP {resp.status}")
                event = "message"
                data_lines: list[str] = []
                async for raw_line in resp.content:
                    line = raw_line.decode("utf-8", "replace").rstrip("\r\n")
                    if not line:
                        if data_lines and event == "update":
                            try:
                                yield json.loads("\n".join(data_lines))
                            except json.JSONDecodeError:
                                _LOGGER.debug("Ignoring malformed event: %s", data_lines)
                        event, data_lines = "message", []
                        continue
                    if line.startswith(":"):
                        continue  # keep-alive comment
                    field, _, value = line.partition(":")
                    value = value.removeprefix(" ")
                    if field == "event":
                        event = value
                    elif field == "data":
                        data_lines.append(value)
        except _CERT_ERRORS as err:
            raise BridgeAuthError(f"TV certificate does not match the paired one ({err})") from err
        except (aiohttp.ClientError, TimeoutError, asyncio.TimeoutError) as err:
            raise BridgeConnectionError(str(err) or "event stream lost") from err
        raise BridgeConnectionError("event stream closed")
