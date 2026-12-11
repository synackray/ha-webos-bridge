"""The remote card: served by the integration, added to dashboards, and its behaviour (jsdom)."""

from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
from unittest.mock import patch

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.setup import async_setup_component

from custom_components.webos_bridge import async_register_card
from custom_components.webos_bridge.const import CARD_URL, CONF_OPEN_REMOTE

from .test_integration import _ids, _pair

ROOT = Path(__file__).parent.parent


async def test_card_is_served(hass: HomeAssistant, hass_client_no_auth) -> None:
    assert await async_setup_component(hass, "http", {})
    await async_register_card(hass)
    client = await hass_client_no_auth()
    resp = await client.get(CARD_URL)
    assert resp.status == 200
    body = await resp.text()
    assert 'customElements.define("webos-bridge-remote"' in body
    assert "CHANNELUP" in body and "CHANNELDOWN" in body


async def test_card_added_to_dashboards_with_version(hass: HomeAssistant) -> None:
    assert await async_setup_component(hass, "http", {})
    hass.config.components.add("frontend")
    with patch("homeassistant.components.frontend.add_extra_js_url") as add:
        await async_register_card(hass)
    version = (ROOT / "custom_components/webos_bridge/manifest.json").read_text()
    (url,) = add.call_args.args[1:]
    assert url.startswith(CARD_URL + "?v=") and url.split("=")[1] in version


async def test_tap_opens_remote_option(hass: HomeAssistant, bridge) -> None:
    entry = await _pair(hass, bridge)
    remote = _ids(hass, entry)["remote"]
    assert hass.states.get(remote).attributes["open_on_tap"] is True        # on by default
    result = await hass.config_entries.options.async_init(entry.entry_id)
    assert CONF_OPEN_REMOTE in result["data_schema"].schema
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], {"scan_interval": 30, "reclaim_focus": "home", CONF_OPEN_REMOTE: False}
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert hass.states.get(_ids(hass, entry)["remote"]).attributes["open_on_tap"] is False


def _jsdom() -> str | None:
    """A node_modules folder with jsdom: HASSBRIDGE_JSDOM, or the repo's own."""
    for d in (os.environ.get("HASSBRIDGE_JSDOM"), str(ROOT / "node_modules")):
        if d and (Path(d) / "jsdom").is_dir():
            return d
    return None


@pytest.mark.skipif(not shutil.which("node") or not _jsdom(), reason="needs node and jsdom (npm install jsdom)")
def test_card_behaviour_in_jsdom(tmp_path: Path) -> None:
    """Runs tests/card/remote_card.test.mjs: buttons, hold-to-repeat, play state, tap-to-open."""
    work = tmp_path / "repo"
    shutil.copytree(ROOT / "tests" / "card", work / "tests" / "card")
    shutil.copytree(ROOT / "custom_components", work / "custom_components")
    (work / "node_modules").symlink_to(_jsdom())
    out = subprocess.run(
        ["node", "--test", "tests/card/remote_card.test.mjs"], cwd=work, capture_output=True, text=True, timeout=120
    )
    assert out.returncode == 0, out.stdout[-4000:] + out.stderr[-2000:]
