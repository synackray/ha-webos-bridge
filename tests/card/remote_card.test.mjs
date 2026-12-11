// Tests for the remote card (custom_components/webos_bridge/frontend/webos-bridge-remote.js)
// in jsdom with a fake `hass`. Run: node --test tests/card/  (needs `npm install jsdom`)

import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { JSDOM } from "jsdom";

const CARD = readFileSync(
  fileURLToPath(new URL("../../custom_components/webos_bridge/frontend/webos-bridge-remote.js", import.meta.url)),
  "utf8",
);

function setup({ state = "playing", muted = false, openOnTap = true } = {}) {
  const dom = new JSDOM(`<!doctype html><body><home-assistant></home-assistant></body>`, { runScripts: "outside-only" });
  const { window } = dom;
  const calls = [];
  // jsdom objects come from another realm: compare as plain JSON.
  const hass = {
    entities: {
      "media_player.lg_tv": { entity_id: "media_player.lg_tv", platform: "webos_bridge", device_id: "dev1" },
      "remote.lg_tv_remote": { entity_id: "remote.lg_tv_remote", platform: "webos_bridge", device_id: "dev1" },
      "light.lamp": { entity_id: "light.lamp", platform: "hue", device_id: "dev2" },
    },
    states: {
      "media_player.lg_tv": { state, attributes: { friendly_name: "LG TV", app_name: "Moonfin", is_volume_muted: muted } },
      "remote.lg_tv_remote": { state: state === "off" ? "off" : "on", attributes: { open_on_tap: openOnTap } },
    },
    callService: async (domain, service, data) => {
      calls.push(JSON.parse(JSON.stringify([domain, service, data])));
    },
  };
  window.document.querySelector("home-assistant").hass = hass;
  window.eval(CARD);
  const card = window.document.createElement("webos-bridge-remote");
  card.setConfig({ entity: "remote.lg_tv_remote" });
  card.hass = hass;
  window.document.body.appendChild(card);
  const btn = (key) => card.shadowRoot.querySelector(`button[data-key="${key}"]`);
  const press = (key) => {
    const b = btn(key);
    b.dispatchEvent(new window.MouseEvent("pointerdown", { button: 0, bubbles: true }));
    b.dispatchEvent(new window.MouseEvent("pointerup", { button: 0, bubbles: true }));
  };
  return { window, hass, card, calls, btn, press };
}

test("buttons send the TV's own button names through the remote entity", () => {
  const { calls, press } = setup();
  for (const k of ["UP", "DOWN", "LEFT", "RIGHT", "ENTER", "BACK", "HOME", "QMENU", "CHANNELUP", "CHANNELDOWN", "REWIND", "FASTFORWARD"]) press(k);
  assert.deepEqual(
    calls.map((c) => c[2].command),
    ["UP", "DOWN", "LEFT", "RIGHT", "ENTER", "BACK", "HOME", "QMENU", "CHANNELUP", "CHANNELDOWN", "REWIND", "FASTFORWARD"],
  );
  assert.ok(calls.every(([d, s, data]) => d === "remote" && s === "send_command" && data.entity_id === "remote.lg_tv_remote"));
});

test("play/pause, volume and mute go through the media player", () => {
  const { calls, press } = setup({ muted: false });
  press("playpause");
  press("vol_up");
  press("vol_down");
  press("mute");
  assert.deepEqual(calls, [
    ["media_player", "media_play_pause", { entity_id: "media_player.lg_tv" }],
    ["media_player", "volume_up", { entity_id: "media_player.lg_tv" }],
    ["media_player", "volume_down", { entity_id: "media_player.lg_tv" }],
    ["media_player", "volume_mute", { entity_id: "media_player.lg_tv", is_volume_muted: true }],
  ]);
});

test("play/pause icon and subtitle follow the play state", () => {
  const { card, hass } = setup({ state: "playing" });
  const icon = () => card.shadowRoot.querySelector(".playpause ha-icon").getAttribute("icon");
  const sub = () => card.shadowRoot.querySelector(".sub").textContent;
  assert.equal(icon(), "mdi:pause");
  assert.equal(sub(), "Moonfin · Playing");
  hass.states["media_player.lg_tv"] = { ...hass.states["media_player.lg_tv"], state: "paused" };
  card.hass = { ...hass };
  assert.equal(icon(), "mdi:play");
  assert.equal(sub(), "Moonfin · Paused");
});

test("power toggles; other buttons are disabled while the TV is off", () => {
  const off = setup({ state: "off" });
  assert.equal(off.btn("UP").disabled, true);
  assert.equal(off.btn("power").disabled, false);
  off.press("UP");
  off.press("power");
  assert.deepEqual(off.calls, [["media_player", "turn_on", { entity_id: "media_player.lg_tv" }]]);
  const on = setup({ state: "on" });
  on.press("power");
  assert.deepEqual(on.calls, [["media_player", "turn_off", { entity_id: "media_player.lg_tv" }]]);
});

test("holding an arrow repeats until released", async () => {
  const { window, calls, btn } = setup();
  const b = btn("DOWN");
  b.dispatchEvent(new window.MouseEvent("pointerdown", { button: 0, bubbles: true }));
  await new Promise((r) => setTimeout(r, 400 + 180 * 3 + 60));
  b.dispatchEvent(new window.MouseEvent("pointerup", { button: 0, bubbles: true }));
  const n = calls.length;
  assert.ok(n >= 3 && n <= 5, `expected 3-5 presses, got ${n}`);
  await new Promise((r) => setTimeout(r, 400));
  assert.equal(calls.length, n, "kept repeating after release");
});

test("OK doesn't repeat when held", async () => {
  const { window, calls, btn } = setup();
  btn("ENTER").dispatchEvent(new window.MouseEvent("pointerdown", { button: 0, bubbles: true }));
  await new Promise((r) => setTimeout(r, 800));
  btn("ENTER").dispatchEvent(new window.MouseEvent("pointerup", { button: 0, bubbles: true }));
  assert.equal(calls.length, 1);
});

test("keyboard activation sends once", () => {
  const { window, calls, btn } = setup();
  btn("ENTER").dispatchEvent(new window.MouseEvent("click", { detail: 0, bubbles: true }));
  assert.deepEqual(calls.map((c) => c[2].command), ["ENTER"]);
});

test("finds the TV from its media player, or on its own", () => {
  for (const entity of ["media_player.lg_tv", undefined]) {
    const { window, hass, calls } = setup();
    const card = window.document.createElement("webos-bridge-remote");
    card.setConfig({ entity });
    card.hass = hass;
    card.shadowRoot.querySelector('button[data-key="HOME"]').dispatchEvent(new window.MouseEvent("pointerdown", { button: 0 }));
    assert.equal(calls.at(-1)[2].entity_id, "remote.lg_tv_remote");
  }
});

test("a failed call is shown, not thrown", async () => {
  const { window, hass, card, press } = setup();
  hass.callService = async () => {
    throw new Error("the TV didn't allow remote control");
  };
  const seen = [];
  window.document.body.addEventListener("hass-notification", (e) => seen.push(e.detail.message));
  press("UP");
  await new Promise((r) => setTimeout(r, 10));
  assert.deepEqual(seen, ["the TV didn't allow remote control"]);
});

// ------------------------------------------------------------- tap opens the remote

function moreInfo(window, entityId) {
  const ha = window.document.querySelector("home-assistant");
  const opened = [];
  ha.addEventListener("hass-more-info", (e) => opened.push(e.detail.entityId));
  const tile = window.document.createElement("div");
  ha.appendChild(tile);
  tile.dispatchEvent(new window.CustomEvent("hass-more-info", { detail: { entityId }, bubbles: true, composed: true }));
  return opened;
}

test("tapping the TV opens the remote pop-up instead of the details dialog", () => {
  const { window } = setup();
  const opened = moreInfo(window, "media_player.lg_tv");
  assert.deepEqual(opened, [], "Home Assistant's dialog should not open");
  const dialog = window.document.querySelector("webos-bridge-remote-dialog");
  assert.ok(dialog, "remote pop-up not shown");
  assert.ok(dialog.shadowRoot.querySelector("webos-bridge-remote"));
  // Details opens Home Assistant's dialog, once, and closes the pop-up.
  dialog.shadowRoot.querySelector(".details").click();
  assert.deepEqual(opened, ["media_player.lg_tv"]);
  assert.equal(window.document.querySelector("webos-bridge-remote-dialog"), null);
});

test("Escape and the backdrop close the pop-up", () => {
  const { window } = setup();
  moreInfo(window, "media_player.lg_tv");
  window.dispatchEvent(new window.KeyboardEvent("keydown", { key: "Escape" }));
  assert.equal(window.document.querySelector("webos-bridge-remote-dialog"), null);
  moreInfo(window, "media_player.lg_tv");
  window.document.querySelector("webos-bridge-remote-dialog").shadowRoot.querySelector(".backdrop").click();
  assert.equal(window.document.querySelector("webos-bridge-remote-dialog"), null);
});

test("with the option off, or for other entities, Home Assistant's dialog opens as normal", () => {
  const off = setup({ openOnTap: false });
  assert.deepEqual(moreInfo(off.window, "media_player.lg_tv"), ["media_player.lg_tv"]);
  assert.equal(off.window.document.querySelector("webos-bridge-remote-dialog"), null);
  const on = setup();
  assert.deepEqual(moreInfo(on.window, "light.lamp"), ["light.lamp"]);
  assert.equal(on.window.document.querySelector("webos-bridge-remote-dialog"), null);
});
