"""Homebrew app updates: the TV checks the repository, Home Assistant shows and installs."""

from __future__ import annotations

import asyncio
from datetime import timedelta
from unittest.mock import patch

import pytest

from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er

from custom_components.webos_bridge.api import BridgeError
from custom_components.webos_bridge.update import async_auto_update

from .test_integration import _pair

TWITCH = "twitch.adamffdev.v1"
LUMA = "com.ecklf.luma"
CUSTOM = "org.example.sideloaded"


def _setup_repo(repo) -> None:
    """Like the TV in the field: one update waiting, one current, one not in the repo."""
    repo.install_app(TWITCH, "1.3.1", "Twitch AdFree")
    repo.install_app(LUMA, "3.16.0", "Luma")
    repo.install_app(CUSTOM, "0.1.0", "Sideloaded")
    repo.publish(TWITCH, "1.6.6", "Twitch AdFree")
    repo.publish(LUMA, "3.16.0", "Luma")


def _update_id(hass: HomeAssistant, entry, app_id: str) -> str | None:
    return er.async_get(hass).async_get_entity_id("update", "webos_bridge", f"{entry.unique_id or entry.entry_id}_homebrew_{app_id}")


async def _wait(cond, timeout: float = 15) -> None:
    for _ in range(int(timeout / 0.1)):
        if cond():
            return
        await asyncio.sleep(0.1)
    assert cond(), "timed out"


async def _ready(hass: HomeAssistant, bridge, repo):
    _setup_repo(repo)
    entry = await _pair(hass, bridge)
    coordinator = entry.runtime_data.coordinator
    await coordinator.async_refresh_homebrew(check=True)
    await _wait(lambda: _update_id(hass, entry, TWITCH) and hass.states.get(_update_id(hass, entry, TWITCH)).state == "on")
    return entry, coordinator


async def test_homebrew_apps_show_as_updates(hass: HomeAssistant, bridge, repo) -> None:
    entry, _ = await _ready(hass, bridge, repo)
    twitch = hass.states.get(_update_id(hass, entry, TWITCH))
    assert twitch.state == "on"
    assert twitch.attributes["installed_version"] == "1.3.1"
    assert twitch.attributes["latest_version"] == "1.6.6"
    assert twitch.attributes["release_url"] == f"https://github.com/example/{TWITCH}"
    assert twitch.attributes["entity_picture"] == f"https://example.org/{TWITCH}.png"
    assert twitch.attributes["friendly_name"].endswith("Twitch AdFree")
    luma = hass.states.get(_update_id(hass, entry, LUMA))
    assert luma.state == "off" and luma.attributes["latest_version"] == "3.16.0"
    custom = hass.states.get(_update_id(hass, entry, CUSTOM))           # not in any repository
    assert custom.state == "off" and custom.attributes["latest_version"] == "0.1.0"
    assert repo.installs() == []                                         # nothing installed by itself


async def test_install_goes_through_the_homebrew_channel_with_the_repo_hash(hass: HomeAssistant, bridge, repo) -> None:
    entry, _ = await _ready(hass, bridge, repo)
    entity = _update_id(hass, entry, TWITCH)
    await hass.services.async_call("update", "install", {"entity_id": entity}, blocking=True)
    (call,) = repo.installs()
    manifest = repo.packages[TWITCH]["manifest"]
    assert call == {"ipkUrl": manifest["ipkUrl"], "ipkHash": manifest["ipkHash"]["sha256"], "id": TWITCH}
    assert repo.installed_version(TWITCH) == "1.6.6"
    await _wait(lambda: hass.states.get(entity).state == "off")
    assert hass.states.get(entity).attributes["installed_version"] == "1.6.6"


async def test_install_progress_is_shown(hass: HomeAssistant, bridge, repo) -> None:
    entry, _ = await _ready(hass, bridge, repo)
    entity = _update_id(hass, entry, TWITCH)
    repo.mode("slow")
    task = hass.async_create_task(hass.services.async_call("update", "install", {"entity_id": entity}, blocking=True))
    await _wait(lambda: hass.states.get(entity).attributes.get("in_progress") is True)
    await _wait(lambda: (hass.states.get(entity).attributes.get("update_percentage") or 0) > 0)
    await task
    assert hass.states.get(entity).state == "off"


async def test_a_mismatched_download_is_refused(hass: HomeAssistant, bridge, repo) -> None:
    entry, coordinator = await _ready(hass, bridge, repo)
    repo.publish(TWITCH, "1.6.6", "Twitch AdFree", bad_hash=True)        # the file no longer matches
    entity = _update_id(hass, entry, TWITCH)
    with pytest.raises(HomeAssistantError, match="checksum"):
        await hass.services.async_call("update", "install", {"entity_id": entity}, blocking=True)
    assert repo.installed_version(TWITCH) == "1.3.1"
    await _wait(lambda: "checksum" in (hass.states.get(entity).attributes.get("install_error") or ""))
    assert hass.states.get(entity).state == "on"                         # still offered


async def test_the_app_on_screen_is_not_replaced(hass: HomeAssistant, bridge, repo) -> None:
    _setup_repo(repo)
    bridge.stop()
    bridge.set_foreground(TWITCH)
    bridge.start()
    entry = await _pair(hass, bridge)
    await entry.runtime_data.coordinator.async_refresh_homebrew(check=True)
    await _wait(lambda: _update_id(hass, entry, TWITCH) and hass.states.get(_update_id(hass, entry, TWITCH)).state == "on")
    with pytest.raises(HomeAssistantError, match="open on the TV"):
        await hass.services.async_call("update", "install", {"entity_id": _update_id(hass, entry, TWITCH)}, blocking=True)
    assert repo.installs() == []


async def test_only_installed_apps_with_a_newer_release_can_be_updated(hass: HomeAssistant, bridge, repo) -> None:
    entry, coordinator = await _ready(hass, bridge, repo)
    repo.publish("com.not.installed", "9.9.9")
    await coordinator.async_refresh_homebrew(check=True)
    for app_id, status in (("com.not.installed", 404), (LUMA, 409), (CUSTOM, 409), ("../../etc", 404)):
        with pytest.raises(BridgeError) as err:
            await coordinator.client.update_homebrew(app_id)
        assert err.value.status == status, app_id
    assert repo.installs() == []


async def test_insecure_repositories_are_refused(hass: HomeAssistant, bridge) -> None:
    bridge.stop()
    bridge.write_config(homebrewRepos=["http://repo.example.org/api/apps.json"])
    bridge.start()
    entry = await _pair(hass, bridge)
    client = entry.runtime_data.coordinator.client
    await client.get_homebrew(check=True)
    for _ in range(50):
        hb = await client.get_homebrew()
        if hb["errors"]:
            break
        await asyncio.sleep(0.1)
    assert any("only https" in e for e in hb["errors"])


async def test_auto_update_never_installs_while_watched(hass: HomeAssistant, bridge, repo) -> None:
    bridge.stop()
    bridge.set_power("Active")                                           # someone's watching
    bridge.start()
    entry, coordinator = await _ready(hass, bridge, repo)
    await coordinator.async_refresh()
    assert await async_auto_update(coordinator) == []
    assert repo.installs() == []
    bridge.set_power("Active Standby")                                   # watched, then switched off
    await _wait(lambda: (coordinator.data.get("power") or {}).get("state") == "Active Standby")
    assert await async_auto_update(coordinator) == [TWITCH]
    assert repo.installed_version(TWITCH) == "1.6.6"
    assert len(repo.installs()) == 1                                     # only the app with an update


async def _enable_auto(hass: HomeAssistant, entry) -> None:
    result = await hass.config_entries.options.async_init(entry.entry_id)
    await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"scan_interval": 5, "reclaim_focus": "home", "open_remote_on_tap": True, "auto_update_homebrew": True},
    )
    await hass.async_block_till_done()


async def test_auto_update_installs_after_the_tv_is_switched_off(hass: HomeAssistant, bridge, repo) -> None:
    """Regression: a fixed 03:30 run found the TV in deep sleep every night.
    Updates now go in shortly after it's switched off, while it's in standby."""
    bridge.stop()
    bridge.set_power("Active")
    bridge.start()
    with patch("custom_components.webos_bridge.update.AUTO_HOMEBREW_DELAY", timedelta(seconds=0.5)):
        entry, coordinator = await _ready(hass, bridge, repo)
        await _enable_auto(hass, entry)
        coordinator = entry.runtime_data.coordinator                     # reloaded with the option
        await coordinator.async_refresh_homebrew(check=True)
        await asyncio.sleep(2)
        assert repo.installs() == []                                     # being watched: nothing
        bridge.set_power("Active Standby")                               # switched off
        await _wait(lambda: repo.installed_version(TWITCH) == "1.6.6", timeout=20)
    assert len(repo.installs()) == 1


async def test_auto_update_tries_a_failing_update_once_a_day(hass: HomeAssistant, bridge, repo) -> None:
    bridge.stop()
    bridge.set_power("Active Standby")
    bridge.start()
    with patch("custom_components.webos_bridge.update.AUTO_HOMEBREW_DELAY", timedelta(seconds=0.5)):
        _setup_repo(repo)
        repo.publish(TWITCH, "1.6.6", "Twitch AdFree", bad_hash=True)
        entry = await _pair(hass, bridge)
        await _enable_auto(hass, entry)
        coordinator = entry.runtime_data.coordinator
        await coordinator.async_refresh_homebrew(check=True)
        await _wait(lambda: len(repo.installs()) == 1, timeout=20)
        for _ in range(4):                                               # more updates arrive: no retry loop
            await coordinator.async_refresh_homebrew(check=True)
            await coordinator.async_refresh()
            await asyncio.sleep(1)
    assert len(repo.installs()) == 1
    assert repo.installed_version(TWITCH) == "1.3.1"
