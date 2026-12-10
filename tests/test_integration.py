"""End-to-end tests: real HA core + real Go bridge binary + fake luna-send."""

from __future__ import annotations

import asyncio
import json
import ssl

import aiohttp
import pytest

from homeassistant import config_entries
from homeassistant.const import CONF_HOST, CONF_PORT, STATE_UNAVAILABLE
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.exceptions import HomeAssistantError, ServiceValidationError
from homeassistant.helpers import entity_registry as er

from custom_components.webos_bridge.button import _magic_packet
from custom_components.webos_bridge.const import DOMAIN
from custom_components.webos_bridge.security import (
    build_ssl_context,
    generate_client_identity,
    normalize_code,
    pair_macs,
)

pytestmark = pytest.mark.enable_socket


async def _wait_for(hass: HomeAssistant, entity_id: str, value: str, timeout: float = 8) -> None:
    for _ in range(int(timeout * 10)):
        await hass.async_block_till_done()
        st = hass.states.get(entity_id)
        if st and st.state == value:
            return
        await asyncio.sleep(0.1)
    st = hass.states.get(entity_id)
    raise AssertionError(f"{entity_id} is {st.state if st else None!r}, expected {value!r}")


async def _wait_attr(hass: HomeAssistant, entity_id: str, attr: str, value, timeout: float = 8) -> None:
    for _ in range(int(timeout * 10)):
        await hass.async_block_till_done()
        st = hass.states.get(entity_id)
        if st and st.attributes.get(attr) == value:
            return
        await asyncio.sleep(0.1)
    st = hass.states.get(entity_id)
    raise AssertionError(f"{entity_id}.{attr} is {st.attributes.get(attr) if st else None!r}, expected {value!r}")


async def _start_flow(hass: HomeAssistant, port: int) -> dict:
    result = await hass.config_entries.flow.async_init(
        DOMAIN, context={"source": config_entries.SOURCE_USER}
    )
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {CONF_HOST: "127.0.0.1", CONF_PORT: port}
    )
    return result


async def _pair(hass: HomeAssistant, bridge) -> config_entries.ConfigEntry:
    result = await _start_flow(hass, bridge.port)
    assert result["type"] is FlowResultType.FORM and result["step_id"] == "pair", result
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": bridge.pairing_code().lower()}  # sloppy typing is fine
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY, result
    assert result["title"] == "LG OLED77G36LA"
    await hass.async_block_till_done()
    return result["result"]


def _ids(hass, entry) -> dict[str, str]:
    return {e.unique_id.split("_", 1)[1]: e.entity_id
            for e in er.async_entries_for_config_entry(er.async_get(hass), entry.entry_id)}


# --------------------------------------------------------------- pairing


async def test_pairing_shows_code_on_tv(hass: HomeAssistant, bridge) -> None:
    entry = await _pair(hass, bridge)
    toasts = [c["payload"]["message"] for c in bridge.luna_calls() if c["uri"].endswith("createToast")]
    assert "Home Assistant pairing code:" in toasts[0]
    assert toasts[-1].startswith("Home Assistant paired")
    clients = bridge.clients()
    assert len(clients) == 1 and clients[0]["name"] == entry.data["client_name"]
    assert not (bridge.run / "pairing-code").exists()   # code destroyed after use
    assert "BEGIN CERTIFICATE" in entry.data["tv_cert"]
    assert "token" not in json.dumps(dict(entry.data)).lower()


async def test_wrong_code_then_lockout(hass: HomeAssistant, bridge) -> None:
    result = await _start_flow(hass, bridge.port)
    first_code = bridge.pairing_code()
    bad = "0000-0000-0000-0000" if first_code != "0000-0000-0000-0000" else "1111-1111-1111-1111"
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": "abc"})
    assert result["errors"] == {"code": "code_format"}           # not even sent to the TV
    for _ in range(2):
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": bad})
        assert result["errors"] == {"base": "invalid_code"}
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": bad})
    assert result["errors"] == {"base": "pairing_expired"}       # 3rd miss burns the code
    new_code = bridge.pairing_code()
    assert new_code != first_code                                # ...and a fresh one is shown
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": first_code})
    assert result["errors"] == {"base": "invalid_code"}          # old code is dead
    result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": new_code})
    assert result["type"] is FlowResultType.CREATE_ENTRY
    assert len(bridge.clients()) == 1


async def test_unpaired_clients_rejected(hass: HomeAssistant, bridge) -> None:
    await _pair(hass, bridge)
    url = f"https://127.0.0.1:{bridge.port}"
    stranger = await hass.async_add_executor_job(generate_client_identity, "intruder")
    ctx_with_cert = await hass.async_add_executor_job(build_ssl_context, None, stranger)
    ctx_no_cert = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx_no_cert.check_hostname, ctx_no_cert.verify_mode = False, ssl.CERT_NONE
    async with aiohttp.ClientSession() as s:
        for ctx in (ctx_with_cert, ctx_no_cert):
            for method, path in (("GET", "/state"), ("POST", "/luna"), ("POST", "/exec"),
                                 ("POST", "/reboot"), ("GET", "/events"), ("GET", "/info")):
                async with s.request(method, url + path, ssl=ctx, json={"command": "id"}) as r:
                    assert r.status == 401, (path, r.status)
        # plain HTTP gets nothing but a "use HTTPS" error
        async with s.get(f"http://127.0.0.1:{bridge.port}/state") as r:
            assert r.status == 400
            assert b"power" not in await r.read()
    assert not any(c["uri"].endswith("machineReboot") for c in bridge.luna_calls())


def _server_identity(name: str):
    """A well-formed self-signed server certificate, like the real TV's."""
    import datetime as dt

    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import ec
    from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

    from custom_components.webos_bridge.security import ClientIdentity

    key = ec.generate_private_key(ec.SECP256R1())
    n = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder().subject_name(n).issuer_name(n).public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1)).not_valid_after(now + dt.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None), critical=True)
        .add_extension(x509.KeyUsage(True, False, False, False, False, True, False, False, False), critical=True)
        .add_extension(x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]), critical=False)
        .sign(key, hashes.SHA256())
    )
    return ClientIdentity(
        cert.public_bytes(serialization.Encoding.PEM).decode(),
        key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                          serialization.NoEncryption()).decode(),
    )


async def _mitm_proxy(target_port: int, recorded: list[bytes]):
    """A TLS-terminating man in the middle with its own certificates."""
    loop = asyncio.get_running_loop()
    srv_id = await loop.run_in_executor(None, _server_identity, "hassbridge evil")
    cli_id = await loop.run_in_executor(None, generate_client_identity, "evil-ha")
    import os
    import tempfile
    d = tempfile.mkdtemp()
    open(os.path.join(d, "c"), "w").write(srv_id.cert_pem)
    open(os.path.join(d, "k"), "w").write(srv_id.key_pem)
    server_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    server_ctx.load_cert_chain(os.path.join(d, "c"), os.path.join(d, "k"))
    server_ctx.verify_mode = ssl.CERT_NONE
    upstream_ctx = await loop.run_in_executor(None, build_ssl_context, None, cli_id)

    async def pump(src, dst):
        try:
            while data := await src.read(65536):
                recorded.append(data)
                dst.write(data)
                await dst.drain()
        except (ConnectionError, ssl.SSLError):
            pass
        finally:
            dst.close()

    async def handle(r, w):
        ur, uw = await asyncio.open_connection("127.0.0.1", target_port, ssl=upstream_ctx)
        await asyncio.gather(pump(r, uw), pump(ur, w))

    server = await asyncio.start_server(handle, "127.0.0.1", 0, ssl=server_ctx)
    return server, server.sockets[0].getsockname()[1]


async def test_man_in_the_middle_cannot_pair(hass: HomeAssistant, bridge) -> None:
    recorded: list[bytes] = []
    server, port = await _mitm_proxy(bridge.port, recorded)
    async with server:
        result = await _start_flow(hass, port)
        assert result["step_id"] == "pair"
        code = bridge.pairing_code()
        # The user types the genuine code from the genuine TV...
        result = await hass.config_entries.flow.async_configure(result["flow_id"], {"code": code})
        # ...but the TV sees a different certificate pair, so the proof fails.
        assert result["errors"] == {"base": "invalid_code"}
    assert bridge.clients() == []
    assert not hass.config_entries.async_entries(DOMAIN)
    # The attacker decrypted everything, yet the code never crossed the wire.
    traffic = b"".join(recorded)
    assert b"pair/finish" in traffic
    for form in (code, normalize_code(code), code.replace("-", "")):
        assert form.encode() not in traffic


async def test_fake_tv_cannot_prove_itself(hass: HomeAssistant, bridge, monkeypatch) -> None:
    """Something that accepts any MAC but doesn't know the code is rejected by HA."""
    from custom_components.webos_bridge import api

    async def fake_finish(self, *args, **kwargs):
        return {"server_mac": "00" * 32}

    monkeypatch.setattr(api.BridgeClient, "pair_finish", fake_finish)
    result = await _start_flow(hass, bridge.port)
    result = await hass.config_entries.flow.async_configure(
        result["flow_id"], {"code": bridge.pairing_code()}
    )
    assert result["errors"] == {"base": "tv_proof_failed"}
    assert not hass.config_entries.async_entries(DOMAIN)


async def test_tv_identity_change_requires_repair(hass: HomeAssistant, bridge) -> None:
    entry = await _pair(hass, bridge)
    # simulate a reinstall: new TLS identity, paired clients wiped
    bridge.stop()
    for f in ("server.crt", "server.key", "clients.json"):
        (bridge.state / f).unlink()
    bridge.start()
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    assert entry.state is config_entries.ConfigEntryState.SETUP_ERROR
    flows = [f for f in hass.config_entries.flow.async_progress() if f["context"]["source"] == "reauth"]
    assert len(flows) == 1
    result = await hass.config_entries.flow.async_configure(flows[0]["flow_id"], {})
    assert result["step_id"] == "pair"
    result = await hass.config_entries.flow.async_configure(
        flows[0]["flow_id"], {"code": bridge.pairing_code()}
    )
    assert result["type"] is FlowResultType.ABORT and result["reason"] == "reauth_successful"
    await hass.async_block_till_done()
    assert entry.state is config_entries.ConfigEntryState.LOADED


async def test_cli_unpair_revokes_immediately(hass: HomeAssistant, bridge) -> None:
    entry = await _pair(hass, bridge)
    assert "Home Assistant" in bridge.cli("clients")
    assert bridge.cli("unpair", "--all") == "removed 1 client(s)"
    with pytest.raises(HomeAssistantError, match="not paired"):
        await hass.services.async_call(
            DOMAIN, "luna_call", {"uri": "luna://com.example.svc/x"}, blocking=True, return_response=True
        )
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    assert any(f["context"]["source"] == "reauth" for f in hass.config_entries.flow.async_progress())


async def test_luna_allowlist(hass: HomeAssistant, bridge) -> None:
    bridge.stop()
    bridge.write_config(lunaAllow=["luna://com.webos.service.tvpower/*"], allowShell=False)
    bridge.start()
    await _pair(hass, bridge)
    with pytest.raises(HomeAssistantError, match="not in lunaAllow"):
        await hass.services.async_call(
            DOMAIN, "luna_call", {"uri": "luna://com.example.svc/x"}, blocking=True, return_response=True
        )
    resp = await hass.services.async_call(
        DOMAIN, "luna_call", {"uri": "luna://com.webos.service.tvpower/power/turnOffScreen"},
        blocking=True, return_response=True,
    )
    assert resp["response"]["returnValue"] is True
    with pytest.raises(HomeAssistantError, match="shell access is disabled"):
        await hass.services.async_call(
            DOMAIN, "run_command", {"command": "id"}, blocking=True, return_response=True
        )


# --------------------------------------------------------- functionality


async def test_full_lifecycle(hass: HomeAssistant, bridge) -> None:
    entry = await _pair(hass, bridge)
    ids = _ids(hass, entry)
    assert set(ids) >= {
        "power_state", "foreground_app", "soc_temperature", "memory_used", "cpu_load",
        "storage_free", "last_boot", "online", "reboot", "wake", "screen", "toast", "keep_awake",
        "app", "tv",
    }
    await _wait_for(hass, ids["foreground_app"], "Netflix")
    await _wait_for(hass, ids["power_state"], "screen_off")
    assert hass.states.get(ids["online"]).state == "on"
    assert float(hass.states.get(ids["memory_used"]).state) > 0

    resp = await hass.services.async_call(
        DOMAIN, "luna_call", {"uri": "luna://com.example.svc/doThing", "payload": {"x": 1}},
        blocking=True, return_response=True,
    )
    assert resp == {"response": {"returnValue": True, "echo": {"x": 1}}}
    resp = await hass.services.async_call(
        DOMAIN, "run_command", {"command": "echo hello; exit 3"}, blocking=True, return_response=True
    )
    assert resp["stdout"] == "hello\n" and resp["exit_code"] == 3

    await hass.services.async_call(
        "notify", "send_message",
        {"entity_id": ids["toast"], "title": "Door", "message": "Someone is here"}, blocking=True,
    )
    toast = [c for c in bridge.luna_calls() if c["uri"].endswith("createToast")]
    assert toast[-1]["payload"]["message"] == "Door: Someone is here"

    await hass.services.async_call("button", "press", {"entity_id": ids["reboot"]}, blocking=True)
    await asyncio.sleep(1)
    assert any(c["uri"].endswith("machineReboot") for c in bridge.luna_calls())

    bridge.stop()
    await _wait_for(hass, ids["power_state"], "off", timeout=15)
    assert hass.states.get(ids["online"]).state == "off"
    assert hass.states.get(ids["foreground_app"]).state == STATE_UNAVAILABLE
    bridge.start()
    await _wait_for(hass, ids["power_state"], "screen_off", timeout=40)
    await _wait_for(hass, ids["foreground_app"], "Netflix")
    assert await hass.config_entries.async_unload(entry.entry_id)


async def test_keep_awake_switch(hass: HomeAssistant, bridge) -> None:
    entry = await _pair(hass, bridge)
    sw = _ids(hass, entry)["keep_awake"]
    await _wait_for(hass, sw, "off")
    await hass.services.async_call("switch", "turn_on", {"entity_id": sw}, blocking=True)
    assert hass.states.get(sw).state == "on"
    assert json.loads((bridge.tmp / "settings.json").read_text())["alwaysOn"] == "on"
    await hass.services.async_call("switch", "turn_off", {"entity_id": sw}, blocking=True)
    assert json.loads((bridge.tmp / "settings.json").read_text())["alwaysOn"] == "off"


async def test_keep_awake_boolean_firmware(hass: HomeAssistant, bridge) -> None:
    (bridge.tmp / "settings.json").write_text(json.dumps({"alwaysOn": False}))
    entry = await _pair(hass, bridge)
    sw = _ids(hass, entry)["keep_awake"]
    await hass.services.async_call("switch", "turn_on", {"entity_id": sw}, blocking=True)
    assert json.loads((bridge.tmp / "settings.json").read_text())["alwaysOn"] is True


async def test_screenshot_camera(hass: HomeAssistant, bridge) -> None:
    from homeassistant.components.camera import async_get_image

    entry = await _pair(hass, bridge)
    ent_reg = er.async_get(hass)
    cam = _ids(hass, entry)["screen"]
    ent_reg.async_update_entity(cam, disabled_by=None)
    await hass.config_entries.async_reload(entry.entry_id)
    await hass.async_block_till_done()
    image = await async_get_image(hass, cam)
    assert image.content_type == "image/jpeg" and image.content.startswith(b"\xff\xd8")


# ------------------------------------------------------------ app launching


async def _paired_with_power(hass: HomeAssistant, bridge, state: str):
    bridge.stop()
    bridge.set_power(state)
    bridge.start()
    entry = await _pair(hass, bridge)
    await asyncio.sleep(0.5)
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    return entry


def _launches(bridge) -> list[str]:
    return [c["payload"]["id"] for c in bridge.luna_calls() if c["uri"].endswith("/launch")]


async def test_app_select(hass: HomeAssistant, bridge) -> None:
    entry = await _paired_with_power(hass, bridge, "Active")
    sel = _ids(hass, entry)["app"]
    st = hass.states.get(sel)
    assert st.attributes["options"] == ["Moonfin", "Netflix", "YouTube"]  # hidden apps left out
    await _wait_for(hass, sel, "Netflix")                                  # the foreground app
    await hass.services.async_call("select", "select_option",
                                   {"entity_id": sel, "option": "Moonfin"}, blocking=True)
    assert _launches(bridge) == ["org.moonfin.webos"]
    assert not any(c["uri"].endswith("powerOn") for c in bridge.luna_calls())  # already on


async def test_launch_wakes_from_active_standby(hass: HomeAssistant, bridge) -> None:
    bridge.set_foreground("com.webos.app.home")
    entry = await _paired_with_power(hass, bridge, "Active Standby")
    ids = _ids(hass, entry)
    await _wait_for(hass, ids["power_state"], "standby")
    resp = await hass.services.async_call(
        DOMAIN, "launch_app", {"app": "moonfin"}, blocking=True, return_response=True
    )
    assert resp == {"app_id": "org.moonfin.webos", "woke": True, "opened": True,
                    "relaunched": 0, "displaced_by": ""}
    uris = [c["uri"] for c in bridge.luna_calls()]
    assert uris.index("luna://com.webos.service.tvpower/power/powerOn") < uris.index(
        "luna://com.webos.applicationManager/launch")
    assert bridge.power() == "Active"
    await _wait_for(hass, ids["power_state"], "on")


async def test_launch_survives_launcher_stealing_focus(hass: HomeAssistant, bridge) -> None:
    """A home-screen launcher (like Luma) reopens itself just after wake."""
    bridge.stop()
    bridge.set_power("Active Standby")
    bridge.set_foreground("com.luma.home")
    bridge.set_home_app("com.luma.home")          # Luma is the home screen
    bridge.start()
    entry = await _pair(hass, bridge)
    bridge.steal_focus_once("com.luma.home")
    resp = await hass.services.async_call(
        DOMAIN, "launch_app", {"app": "YouTube"}, blocking=True, return_response=True
    )
    assert resp["woke"] is True
    assert _launches(bridge) == ["youtube.leanback.v4", "youtube.leanback.v4"]  # reclaimed once
    assert bridge.foreground() == "youtube.leanback.v4"
    await _wait_for(hass, _ids(hass, entry)["foreground_app"], "YouTube")


async def _woken_launch(hass, bridge, thief: str, reclaim: str | None = None, app: str = "YouTube"):
    bridge.stop()
    bridge.set_power("Active Standby")
    bridge.set_foreground("com.luma.home")
    bridge.set_home_app("com.luma.home")
    bridge.start()
    entry = await _pair(hass, bridge)
    if reclaim:
        result = await hass.config_entries.options.async_init(entry.entry_id)
        await hass.config_entries.options.async_configure(
            result["flow_id"], {"scan_interval": 15, "reclaim_focus": reclaim}
        )
        await hass.async_block_till_done()
    if thief:
        bridge.steal_focus_once(thief)
    return await hass.services.async_call(
        DOMAIN, "launch_app", {"app": app}, blocking=True, return_response=True
    )


async def test_reclaim_home_leaves_other_apps_alone(hass: HomeAssistant, bridge) -> None:
    """Default: something that isn't the home screen (likely you) keeps focus."""
    resp = await _woken_launch(hass, bridge, thief="netflix")
    assert resp["opened"] is True and resp["relaunched"] == 0
    assert resp["displaced_by"] == "netflix"
    assert _launches(bridge) == ["youtube.leanback.v4"]


async def test_displaced_before_launch_returns_still_counts_as_opened(
    hass: HomeAssistant, bridge
) -> None:
    """The app opens and is displaced before the launch call returns (seen on slow CI)."""
    bridge.slow_launch(1.0)                       # the thief strikes at 0.7 s
    resp = await _woken_launch(hass, bridge, thief="netflix")
    assert resp["opened"] is True and resp["displaced_by"] == "netflix"


async def test_slow_launch_home_takeover_is_still_reclaimed(hass: HomeAssistant, bridge) -> None:
    bridge.slow_launch(1.0)
    resp = await _woken_launch(hass, bridge, thief="com.luma.home")
    assert resp["opened"] is True and resp["relaunched"] == 1
    assert bridge.foreground() == "youtube.leanback.v4"


async def test_reclaim_any(hass: HomeAssistant, bridge) -> None:
    resp = await _woken_launch(hass, bridge, thief="netflix", reclaim="any")
    assert resp["relaunched"] == 1 and resp["displaced_by"] == ""
    assert bridge.foreground() == "youtube.leanback.v4"


async def test_reclaim_off(hass: HomeAssistant, bridge) -> None:
    resp = await _woken_launch(hass, bridge, thief="com.luma.home", reclaim="off")
    assert resp["relaunched"] == 0 and resp["displaced_by"] == "com.luma.home"
    assert _launches(bridge) == ["youtube.leanback.v4"]


async def test_app_that_never_opens_is_an_error(hass: HomeAssistant, bridge) -> None:
    with pytest.raises(HomeAssistantError, match="did not open"):
        await _woken_launch(hass, bridge, thief="", app="com.example.stubborn")
    assert _launches(bridge) == ["com.example.stubborn", "com.example.stubborn"]  # one retry


async def test_no_focus_fight_when_tv_already_on(hass: HomeAssistant, bridge) -> None:
    """Without a wake there's no guard: switching apps by hand isn't overridden."""
    bridge.stop()
    bridge.set_power("Active")
    bridge.set_foreground("netflix")
    bridge.start()
    await _pair(hass, bridge)
    bridge.steal_focus_once("com.luma.home")
    await hass.services.async_call(DOMAIN, "launch_app", {"app": "YouTube"}, blocking=True)
    await asyncio.sleep(1.5)
    assert _launches(bridge) == ["youtube.leanback.v4"]
    assert bridge.foreground() == "com.luma.home"


async def test_launch_wakes_from_full_suspend(hass: HomeAssistant, bridge, monkeypatch) -> None:
    from custom_components.webos_bridge import coordinator as coord

    bridge.set_foreground("netflix")             # fake TV tracks the foreground app
    entry = await _paired_with_power(hass, bridge, "Active")
    ids = _ids(hass, entry)
    bridge.stop()                                            # TV suspended: bridge unreachable
    await _wait_for(hass, ids["power_state"], "off", timeout=15)
    assert hass.states.get(ids["app"]).state != STATE_UNAVAILABLE  # still usable while off

    sent: list[list[str]] = []

    def fake_wol(macs):
        sent.append(macs)
        if len(sent) == 1:
            bridge.start()                                   # the TV boots up after the packet

    monkeypatch.setattr(coord, "send_wol", fake_wol)
    await hass.services.async_call("select", "select_option",
                                   {"entity_id": ids["app"], "option": "YouTube"}, blocking=True)
    assert sent and sent[0]                                  # Wake-on-LAN went to the TV's MACs
    assert _launches(bridge) == ["youtube.leanback.v4"]      # reached the foreground: no relaunch
    assert bridge.foreground() == "youtube.leanback.v4"


async def test_launch_unknown_app(hass: HomeAssistant, bridge) -> None:
    from homeassistant.exceptions import ServiceValidationError

    await _paired_with_power(hass, bridge, "Active")
    with pytest.raises(ServiceValidationError, match="Not An App"):
        await hass.services.async_call(DOMAIN, "launch_app", {"app": "Not An App"}, blocking=True)
    resp = await hass.services.async_call(                  # unlisted ids are passed through
        DOMAIN, "launch_app", {"app": "netflix", "wake": False}, blocking=True, return_response=True
    )
    assert resp["app_id"] == "netflix"


async def test_turn_on_button(hass: HomeAssistant, bridge, monkeypatch) -> None:
    from custom_components.webos_bridge import coordinator as coord

    entry = await _paired_with_power(hass, bridge, "Active Standby")
    btn = _ids(hass, entry)["wake"]
    await hass.services.async_call("button", "press", {"entity_id": btn}, blocking=True)
    assert bridge.power() == "Active"                        # woken by the bridge, no WOL needed
    sent = []
    monkeypatch.setattr(coord, "send_wol", lambda macs: sent.append(macs))
    bridge.stop()
    await entry.runtime_data.coordinator.async_refresh()
    await hass.async_block_till_done()
    await hass.services.async_call("button", "press", {"entity_id": btn}, blocking=True)
    assert len(sent) == 1                                    # fully off: Wake-on-LAN


# ---------------------------------------------------------------- media player


async def test_media_player(hass: HomeAssistant, bridge) -> None:
    from homeassistant.components.media_player import MediaPlayerEntityFeature as F

    bridge.set_foreground("netflix")
    entry = await _paired_with_power(hass, bridge, "Active")
    mp = _ids(hass, entry)["tv"]
    st = hass.states.get(mp)
    assert st.state == "on"
    assert st.attributes["source_list"] == ["HDMI 1", "Sonos Sound Bar", "Moonfin", "Netflix", "YouTube"]
    await _wait_attr(hass, mp, "source", "Netflix")
    assert st.attributes["volume_level"] == 0.12 and st.attributes["is_volume_muted"] is False
    assert st.attributes["supported_features"] & F.VOLUME_SET

    async def call(service, **data):
        await hass.services.async_call("media_player", service, {"entity_id": mp, **data}, blocking=True)
        await hass.async_block_till_done()

    await call("volume_up")
    assert bridge.audio()["volume"] == 13
    await call("volume_mute", is_volume_muted=True)
    assert bridge.audio()["muteStatus"] is True
    await call("volume_set", volume_level=0.3)
    assert hass.states.get(mp).attributes["volume_level"] == 0.3

    await call("select_source", source="Sonos Sound Bar")             # an HDMI input
    assert bridge.foreground() == "com.webos.app.hdmi2"
    await _wait_attr(hass, mp, "source", "Sonos Sound Bar")             # pushed via the event stream

    await call("turn_off")                                              # standby, not shutdown
    assert bridge.power() == "Active Standby"
    assert not any(c["uri"].endswith("shutDown") for c in bridge.luna_calls())
    await _wait_for(hass, mp, "off")
    await call("turn_on")
    assert bridge.power() == "Active"
    await _wait_for(hass, mp, "on")


async def test_media_player_with_soundbar(hass: HomeAssistant, bridge) -> None:
    """Sound over ARC: the soundbar owns the level, so step + mute only."""
    from homeassistant.components.media_player import MediaPlayerEntityFeature as F

    bridge.set_audio(volume=0, soundOutput="external_arc")
    entry = await _paired_with_power(hass, bridge, "Active")
    st = hass.states.get(_ids(hass, entry)["tv"])
    assert "volume_level" not in st.attributes
    assert not st.attributes["supported_features"] & F.VOLUME_SET
    assert st.attributes["supported_features"] & F.VOLUME_STEP
    assert st.attributes["sound_output"] == "external_arc"


# ------------------------------------------------------------ boot environment


async def test_works_when_started_with_a_minimal_path(hass: HomeAssistant, bridge) -> None:
    """Regression: after a TV reboot the boot hook started the service with a
    PATH lacking /usr/bin, and every luna call failed with
    'exec: "luna-send": executable file not found in $PATH'."""
    bridge.stop()
    bridge.set_power("Active")
    bridge.start(boot=True)
    entry = await _pair(hass, bridge)          # pairing toasts go through luna-send
    ids = _ids(hass, entry)
    await hass.services.async_call("media_player", "turn_off", {"entity_id": ids["tv"]}, blocking=True)
    assert bridge.power() == "Active Standby"
    resp = await hass.services.async_call(       # children get a usable PATH too
        DOMAIN, "run_command", {"command": "command -v ls"}, blocking=True, return_response=True
    )
    assert resp["exit_code"] == 0 and resp["stdout"].strip().endswith("/ls")
    assert "using " in (bridge.tmp / "bridge.log").read_text()


def test_pairing_vector_matches_tv() -> None:
    """Same vector as security_test.go in webos-hassbridge."""
    assert pair_macs(
        "7k2q-m9xd-4htp-w3ra", "id123", "aa" * 32, "bb" * 32, "cc" * 16, "dd" * 16,
        "Home Assistant 1a2b3c4d",
    ) == (
        "0fc3600f687c914ac97077f09be15df5e01531bd0680ad902f7ef803c4bb9e27",
        "59adb94b0760588733e4fc13eeb0e3280c56fe3f9291d6613b5f6804b0cbe30d",
    )


def test_magic_packet() -> None:
    pkt = _magic_packet("aa:bb:cc:dd:ee:ff")
    assert len(pkt) == 102 and pkt[:6] == b"\xff" * 6




# ------------------------------------------------------------- remote keys


async def _press(hass, entry, *keys: str, **kw) -> None:
    await hass.services.async_call(
        "remote", "send_command",
        {"entity_id": _ids(hass, entry)["remote"], "command": list(keys), **kw},
        blocking=True,
    )


async def test_remote_first_key_prompts_once_then_remembers(hass: HomeAssistant, bridge, gateway) -> None:
    entry = await _pair(hass, bridge)
    remote = _ids(hass, entry)["remote"]
    assert hass.states.get(remote).state == "on"
    assert hass.states.get(remote).attributes["allowed_on_tv"] is False

    await _press(hass, entry, "UP", "ok", "Back")     # aliases and any case
    assert gateway.buttons(["UP", "ENTER", "BACK"]) == ["UP", "ENTER", "BACK"]
    assert gateway.prompts() == 1
    assert hass.states.get(remote).attributes["allowed_on_tv"] is True
    key_file = bridge.state / "remote-key.json"
    assert json.loads(key_file.read_text())["client_key"]
    assert key_file.stat().st_mode & 0o077 == 0                        # private
    toasts = [c["payload"]["message"] for c in bridge.luna_calls() if c["uri"].endswith("createToast")]
    assert any("Accept the prompt" in t for t in toasts)

    bridge.stop()                                      # the key survives a restart
    bridge.start()
    coordinator = entry.runtime_data.coordinator
    await coordinator.async_refresh()                  # drops HA's connection to the old process
    await coordinator.async_refresh()
    await _press(hass, entry, "HOME")
    assert gateway.buttons(["UP", "ENTER", "BACK", "HOME"]) == ["UP", "ENTER", "BACK", "HOME"]
    assert gateway.prompts() == 1
    assert gateway.registrations()[-1].startswith("signed key=fake-client-key")


async def test_remote_repeats_with_delay(hass: HomeAssistant, bridge, gateway) -> None:
    entry = await _pair(hass, bridge)
    await _press(hass, entry, "RIGHT", "DOWN", num_repeats=2, delay_secs=0.05)
    assert gateway.buttons(["RIGHT", "DOWN", "RIGHT", "DOWN"]) == ["RIGHT", "DOWN", "RIGHT", "DOWN"]


async def test_remote_prompt_denied(hass: HomeAssistant, bridge, gateway) -> None:
    entry = await _pair(hass, bridge)
    gateway.answer_prompt("deny")
    with pytest.raises(HomeAssistantError, match="accept the prompt on the TV"):
        await _press(hass, entry, "UP")
    assert gateway.buttons() == []
    assert not (bridge.state / "remote-key.json").exists()
    gateway.answer_prompt("accept")                    # second try, accepted
    await _press(hass, entry, "UP")
    assert gateway.buttons(["UP"]) == ["UP"] and gateway.prompts() == 2


async def test_remote_prompt_unanswered(hass: HomeAssistant, bridge, gateway) -> None:
    entry = await _pair(hass, bridge)
    gateway.answer_prompt("ignore")                    # nobody at the TV (3 s in tests, 90 s for real)
    with pytest.raises(HomeAssistantError, match="nobody accepted"):
        await _press(hass, entry, "UP")
    assert gateway.buttons() == []


async def test_remote_unsigned_registration_fallback(hass: HomeAssistant, bridge, gateway) -> None:
    entry = await _pair(hass, bridge)
    gateway.reject_signed()                            # newer firmware
    await _press(hass, entry, "LEFT")
    assert gateway.buttons(["LEFT"]) == ["LEFT"]
    assert [r.split()[0] for r in gateway.registrations()] == ["signed", "unsigned"]


async def test_remote_unknown_button_is_rejected(hass: HomeAssistant, bridge, gateway) -> None:
    entry = await _pair(hass, bridge)
    with pytest.raises(ServiceValidationError, match="unknown button"):
        await _press(hass, entry, "UP", "rm -rf /")
    assert gateway.buttons() == []                     # nothing sent, not even UP
    assert gateway.prompts() == 0


async def test_remote_reconnects_after_gateway_restart(hass: HomeAssistant, bridge, gateway) -> None:
    entry = await _pair(hass, bridge)
    await _press(hass, entry, "UP")
    gateway.stop()
    gateway.start()
    await asyncio.sleep(0.5)
    await _press(hass, entry, "DOWN")
    assert gateway.buttons(["UP", "DOWN"]) == ["UP", "DOWN"]
    assert gateway.prompts() == 1                      # reconnected with the stored key


async def test_remote_gateway_not_answering(hass: HomeAssistant, bridge, gateway) -> None:
    """Silence isn't blamed on a prompt that was never shown."""
    entry = await _pair(hass, bridge)
    gateway.silence()
    with pytest.raises(HomeAssistantError, match="didn't answer") as err:
        await _press(hass, entry, "UP")
    assert "accept" not in str(err.value) and "prompt" not in str(err.value)
    assert gateway.prompts() == 0


async def test_remote_without_gateway(hass: HomeAssistant, bridge) -> None:
    entry = await _pair(hass, bridge)
    with pytest.raises(HomeAssistantError, match="remote-control service"):
        await _press(hass, entry, "UP")


async def _watching(hass, bridge, app: str, play_state: str):
    """TV on, `app` in front, its video in `play_state`."""
    bridge.stop()
    bridge.set_power("Active")
    bridge.set_foreground(app)
    bridge.set_media((app, play_state))
    bridge.start()
    entry = await _pair(hass, bridge)
    return entry, _ids(hass, entry)["tv"]


async def test_media_player_shows_play_state(hass: HomeAssistant, bridge) -> None:
    entry, tv = await _watching(hass, bridge, "youtube.leanback.v4", "playing")
    await _wait_for(hass, tv, "playing")
    bridge.set_media(("youtube.leanback.v4", "paused"))     # pushed, not polled
    await _wait_for(hass, tv, "paused")
    bridge.set_media(("netflix", "playing"))                # media from an app not in front
    await _wait_for(hass, tv, "on")
    bridge.set_media()                                      # nothing playing
    await _wait_for(hass, tv, "on")
    bridge.set_media(("youtube.leanback.v4", "playing"))
    await _wait_for(hass, tv, "playing")


async def test_media_player_play_pause_uses_media_controls(hass: HomeAssistant, bridge, gateway) -> None:
    entry, tv = await _watching(hass, bridge, "com.disney.disneyplus-prod", "playing")
    await _wait_for(hass, tv, "playing")
    await _press(hass, entry, "UP")                         # keys and media share one session

    async def toggle():
        await hass.services.async_call("media_player", "media_play_pause", {"entity_id": tv}, blocking=True)

    await toggle()                                          # playing -> pause
    await _wait_for(hass, tv, "paused")
    await toggle()                                          # paused -> play
    await _wait_for(hass, tv, "playing")
    await hass.services.async_call("media_player", "media_stop", {"entity_id": tv}, blocking=True)
    assert gateway.media_controls(["pause", "play", "stop"]) == ["pause", "play", "stop"]
    assert gateway.buttons(["UP"]) == ["UP"]                      # no PLAY/PAUSE buttons any more
    await _press(hass, entry, "DOWN")                       # and keys still work afterwards
    assert gateway.buttons(["UP", "DOWN"]) == ["UP", "DOWN"]


async def test_media_controls_pair_first_if_needed(hass: HomeAssistant, bridge, gateway) -> None:
    entry, tv = await _watching(hass, bridge, "youtube.leanback.v4", "paused")
    await hass.services.async_call("media_player", "media_play", {"entity_id": tv}, blocking=True)
    assert gateway.prompts() == 1 and gateway.media_controls(["play"]) == ["play"]
    await _wait_for(hass, tv, "playing")
