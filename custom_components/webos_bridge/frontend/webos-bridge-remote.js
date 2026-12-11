/*
 * webOS Bridge remote card.
 *
 * A remote for TVs set up with the webOS Bridge integration: d-pad and OK,
 * back, home, settings, playback, volume, channel and power. It sends the
 * TV's own button names through the integration's remote entity, and
 * play/pause through the media player (which knows whether the app in front
 * is playing).
 *
 *   type: custom:webos-bridge-remote
 *   entity: remote.lg_tv_remote        # or the TV's media_player; optional
 *
 * When the integration's "Tapping the TV opens the remote" option is on,
 * opening the TV's details anywhere in Home Assistant shows this remote as a
 * pop-up instead; its Details button still opens the usual dialog.
 *
 * Served by the integration itself: no dashboard resource needed.
 */

const VERSION = "1.6.0";
const DOMAIN = "webos_bridge";
const REPEAT_DELAY = 400; // ms before a held button starts repeating
const REPEAT_EVERY = 180; // ms between repeats

const fire = (node, type, detail) =>
  node.dispatchEvent(new CustomEvent(type, { detail, bubbles: true, composed: true }));

/** The TV's remote and media player entities, from either one or the device. */
function resolveEntities(hass, entityId) {
  const reg = hass.entities || {};
  const ours = Object.values(reg).filter((e) => e.platform === DOMAIN);
  let device = entityId && reg[entityId] ? reg[entityId].device_id : null;
  if (!device) {
    const first = ours.find((e) => e.entity_id.startsWith("remote."));
    device = first ? first.device_id : null;
  }
  const find = (domain) => {
    const e = ours.find((x) => x.device_id === device && x.entity_id.startsWith(domain + "."));
    return e ? e.entity_id : null;
  };
  return { remote: find("remote"), player: find("media_player"), device };
}

const BUTTON_STYLE = `
  :host { display: block; }
  ha-card { display: block; padding: 16px 16px 20px; }
  .head { display: flex; align-items: center; gap: 12px; margin-bottom: 18px; }
  .titles { flex: 1; min-width: 0; }
  .name { font-size: 18px; font-weight: 500; color: var(--primary-text-color); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .sub { font-size: 14px; color: var(--secondary-text-color); white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  button {
    font: inherit; color: var(--primary-text-color); background: var(--secondary-background-color, rgba(127,127,127,.12));
    border: none; border-radius: 999px; cursor: pointer; display: inline-flex; align-items: center; justify-content: center;
    -webkit-tap-highlight-color: transparent; touch-action: manipulation; user-select: none; -webkit-user-select: none;
    transition: background-color .12s, transform .08s;
  }
  button:active, button.held { transform: scale(.94); background: color-mix(in srgb, var(--primary-color) 22%, var(--secondary-background-color, transparent)); }
  button:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
  button[disabled] { opacity: .4; cursor: default; }
  .round { width: 52px; height: 52px; }
  .power.on { color: var(--primary-color); }
  .pad {
    position: relative; width: 236px; height: 236px; margin: 0 auto 22px; border-radius: 50%;
    background: var(--secondary-background-color, rgba(127,127,127,.12));
  }
  .pad button.dir { position: absolute; width: 76px; height: 76px; background: transparent; border-radius: 50%; --mdc-icon-size: 34px; }
  .pad button.dir:active, .pad button.dir.held { background: color-mix(in srgb, var(--primary-color) 22%, transparent); }
  .up { top: 4px; left: 80px; } .down { bottom: 4px; left: 80px; }
  .left { left: 4px; top: 80px; } .right { right: 4px; top: 80px; }
  .ok {
    position: absolute; top: 70px; left: 70px; width: 96px; height: 96px; font-weight: 600; letter-spacing: .04em;
    background: var(--card-background-color, var(--ha-card-background, #fff)); box-shadow: 0 1px 3px rgba(0,0,0,.25);
  }
  .row { display: flex; justify-content: space-between; gap: 12px; margin: 0 auto 16px; max-width: 280px; }
  .row button { width: 64px; height: 52px; }
  .row .wide { flex: 1; }
  .rockers { display: grid; grid-template-columns: 64px 1fr 64px; gap: 12px; max-width: 280px; margin: 4px auto 0; align-items: center; }
  .rocker { display: flex; flex-direction: column; border-radius: 32px; overflow: hidden; background: var(--secondary-background-color, rgba(127,127,127,.12)); }
  .rocker button { width: 64px; height: 56px; border-radius: 0; background: transparent; }
  .rocker span { text-align: center; font-size: 11px; font-weight: 600; letter-spacing: .08em; color: var(--secondary-text-color); padding: 2px 0; }
  .middle { display: flex; justify-content: center; }
  .warn { margin: 0 0 14px; padding: 10px 12px; border-radius: 10px; font-size: 13px; color: var(--primary-text-color);
          background: color-mix(in srgb, var(--warning-color, orange) 18%, transparent); }
`;

class WebosBridgeRemote extends HTMLElement {
  static getStubConfig(hass) {
    return { entity: resolveEntities(hass, null).remote || "" };
  }

  setConfig(config) {
    this._config = { ...(config || {}) };
    this._built = false;
    if (this._hass) this._render();
  }

  set hass(hass) {
    this._hass = hass;
    this._render();
  }

  get hass() {
    return this._hass;
  }

  getCardSize() {
    return 9;
  }

  getGridOptions() {
    return { columns: 6, min_columns: 4, rows: "auto" };
  }

  connectedCallback() {
    if (this._hass) this._render();
  }

  disconnectedCallback() {
    this._stopRepeat();
  }

  _render() {
    if (!this._hass || !this._config) return;
    if (!this.shadowRoot) this.attachShadow({ mode: "open" });
    const ids = resolveEntities(this._hass, this._config.entity);
    if (!this._built || ids.remote !== this._ids?.remote) {
      this._ids = ids;
      this._build();
    }
    this._update();
  }

  _build() {
    const ico = (i) => `<ha-icon icon="${i}"></ha-icon>`;
    const btn = (cls, key, icon, label, extra = "") =>
      `<button class="${cls}" data-key="${key}" aria-label="${label}" title="${label}" ${extra}>${icon}</button>`;
    const rep = 'data-repeat="1"';
    this.shadowRoot.innerHTML = `
      <style>${BUTTON_STYLE}</style>
      <ha-card>
        <div class="head">
          <div class="titles"><div class="name"></div><div class="sub"></div></div>
          ${btn("round power", "power", ico("mdi:power"), "Power")}
        </div>
        <div class="warn" hidden></div>
        <div class="pad">
          ${btn("dir up", "UP", ico("mdi:chevron-up"), "Up", rep)}
          ${btn("dir left", "LEFT", ico("mdi:chevron-left"), "Left", rep)}
          ${btn("ok", "ENTER", "OK", "OK")}
          ${btn("dir right", "RIGHT", ico("mdi:chevron-right"), "Right", rep)}
          ${btn("dir down", "DOWN", ico("mdi:chevron-down"), "Down", rep)}
        </div>
        <div class="row">
          ${btn("", "BACK", ico("mdi:arrow-u-left-top"), "Back")}
          ${btn("", "HOME", ico("mdi:home"), "Home")}
          ${btn("", "QMENU", ico("mdi:cog"), "Settings")}
        </div>
        <div class="row">
          ${btn("", "REWIND", ico("mdi:rewind"), "Rewind")}
          ${btn("wide playpause", "playpause", ico("mdi:play-pause"), "Play or pause")}
          ${btn("", "FASTFORWARD", ico("mdi:fast-forward"), "Fast forward")}
        </div>
        <div class="rockers">
          <div class="rocker">
            ${btn("", "vol_up", ico("mdi:plus"), "Volume up", rep)}
            <span>VOL</span>
            ${btn("", "vol_down", ico("mdi:minus"), "Volume down", rep)}
          </div>
          <div class="middle">${btn("round mute", "mute", ico("mdi:volume-high"), "Mute")}</div>
          <div class="rocker">
            ${btn("", "CHANNELUP", ico("mdi:chevron-up"), "Channel up", rep)}
            <span>CH</span>
            ${btn("", "CHANNELDOWN", ico("mdi:chevron-down"), "Channel down", rep)}
          </div>
        </div>
      </ha-card>`;
    for (const b of this.shadowRoot.querySelectorAll("button[data-key]")) this._wire(b);
    this._built = true;
  }

  /** Tap sends once; holding a repeat button keeps sending until released. */
  _wire(b) {
    const key = b.dataset.key;
    const repeat = !!b.dataset.repeat;
    b.addEventListener("pointerdown", (ev) => {
      if (ev.button !== 0 || b.disabled) return;
      ev.preventDefault();
      b.setPointerCapture?.(ev.pointerId);
      b.classList.add("held");
      this._press(key);
      if (repeat) {
        this._stopRepeat();
        this._repeatTimer = setTimeout(() => {
          this._repeatTimer = setInterval(() => this._press(key, true), REPEAT_EVERY);
        }, REPEAT_DELAY);
      }
    });
    const end = () => {
      b.classList.remove("held");
      this._stopRepeat();
    };
    b.addEventListener("pointerup", end);
    b.addEventListener("pointercancel", end);
    b.addEventListener("lostpointercapture", end);
    // Keyboard and assistive tech: a click without a pointer press.
    b.addEventListener("click", (ev) => {
      if (ev.detail === 0 && !b.disabled) this._press(key);
    });
  }

  _stopRepeat() {
    clearTimeout(this._repeatTimer);
    clearInterval(this._repeatTimer);
    this._repeatTimer = null;
  }

  _press(key, repeating = false) {
    if (!repeating) fire(this, "haptic", "light");
    const { remote, player } = this._ids;
    const st = player ? this._hass.states[player] : null;
    let call;
    switch (key) {
      case "power":
        call = ["media_player", st && st.state !== "off" ? "turn_off" : "turn_on", { entity_id: player }];
        break;
      case "playpause":
        call = ["media_player", "media_play_pause", { entity_id: player }];
        break;
      case "vol_up":
        call = ["media_player", "volume_up", { entity_id: player }];
        break;
      case "vol_down":
        call = ["media_player", "volume_down", { entity_id: player }];
        break;
      case "mute":
        call = ["media_player", "volume_mute", { entity_id: player, is_volume_muted: !(st && st.attributes.is_volume_muted) }];
        break;
      default:
        call = ["remote", "send_command", { entity_id: remote, command: key }];
    }
    if (!call[2].entity_id) return;
    Promise.resolve(this._hass.callService(call[0], call[1], call[2])).catch((err) => {
      this._stopRepeat();
      fire(this, "hass-notification", { message: (err && err.message) || String(err) });
    });
  }

  _update() {
    const root = this.shadowRoot;
    const { remote, player } = this._ids;
    const st = player ? this._hass.states[player] : null;
    const warn = root.querySelector(".warn");
    if (!remote || !player) {
      warn.hidden = false;
      warn.textContent = "No webOS Bridge TV found. Set entity: to the TV's remote or media player.";
    } else {
      warn.hidden = true;
    }
    const on = !!st && !["off", "unavailable", "unknown"].includes(st.state);
    root.querySelector(".name").textContent =
      this._config.name || (st && st.attributes.friendly_name) || "TV";
    const status = { playing: "Playing", paused: "Paused", on: "On", off: "Off", unavailable: "Unavailable" };
    const app = st && (st.attributes.app_name || st.attributes.source);
    const s = st ? status[st.state] || st.state : "";
    root.querySelector(".sub").textContent = on && app ? (["playing", "paused"].includes(st.state) ? `${app} · ${s}` : app) : s;
    const power = root.querySelector(".power");
    power.classList.toggle("on", on);
    const pp = root.querySelector(".playpause ha-icon");
    pp.setAttribute("icon", st && st.state === "playing" ? "mdi:pause" : st && st.state === "paused" ? "mdi:play" : "mdi:play-pause");
    root.querySelector(".mute ha-icon").setAttribute("icon", st && st.attributes.is_volume_muted ? "mdi:volume-off" : "mdi:volume-high");
    for (const b of root.querySelectorAll("button[data-key]")) {
      if (b.dataset.key !== "power") b.disabled = !on;
    }
  }
}

/* ------------------------------------------------------------- pop-up */

const DIALOG_STYLE = `
  :host { position: fixed; inset: 0; z-index: 9; display: flex; align-items: center; justify-content: center; }
  .backdrop { position: absolute; inset: 0; background: rgba(0,0,0,.45); animation: fade .15s ease-out; }
  .sheet {
    position: relative; width: min(380px, 100vw); max-height: 100vh; overflow-y: auto;
    border-radius: var(--ha-dialog-border-radius, 24px); background: var(--card-background-color, var(--ha-card-background, #fff));
    box-shadow: 0 8px 32px rgba(0,0,0,.35); animation: rise .18s ease-out; outline: none;
  }
  .bar { display: flex; justify-content: space-between; align-items: center; padding: 8px 8px 0; }
  .bar button { font: inherit; font-size: 14px; color: var(--primary-color); background: none; border: none; padding: 10px 12px;
                border-radius: 999px; cursor: pointer; display: inline-flex; align-items: center; gap: 6px; }
  .bar button.close { color: var(--primary-text-color); }
  webos-bridge-remote { --ha-card-box-shadow: none; --ha-card-border-width: 0; }
  @media (max-width: 450px) {
    :host { align-items: flex-end; }
    .sheet { border-radius: 24px 24px 0 0; padding-bottom: env(safe-area-inset-bottom); }
  }
  @media (prefers-reduced-motion: reduce) { .backdrop, .sheet { animation: none; } }
  @keyframes fade { from { opacity: 0 } }
  @keyframes rise { from { transform: translateY(16px); opacity: 0 } }
`;

class WebosBridgeRemoteDialog extends HTMLElement {
  open(hass, entityId, detailsFor) {
    this._detailsFor = detailsFor;
    this.attachShadow({ mode: "open" });
    this.shadowRoot.innerHTML = `
      <style>${DIALOG_STYLE}</style>
      <div class="backdrop"></div>
      <div class="sheet" role="dialog" aria-modal="true" aria-label="Remote" tabindex="-1">
        <div class="bar">
          <button class="close" aria-label="Close"><ha-icon icon="mdi:close"></ha-icon></button>
          <button class="details"><ha-icon icon="mdi:information-outline"></ha-icon>Details</button>
        </div>
        <webos-bridge-remote></webos-bridge-remote>
      </div>`;
    this._card = this.shadowRoot.querySelector("webos-bridge-remote");
    this._card.setConfig({ entity: entityId });
    this._card.hass = hass;
    this.shadowRoot.querySelector(".backdrop").addEventListener("click", () => this.close());
    this.shadowRoot.querySelector(".close").addEventListener("click", () => this.close());
    this.shadowRoot.querySelector(".details").addEventListener("click", () => {
      this.close();
      openDetails(this._detailsFor);
    });
    this._onKey = (ev) => ev.key === "Escape" && this.close();
    window.addEventListener("keydown", this._onKey);
    document.body.appendChild(this);
    this.shadowRoot.querySelector(".sheet").focus({ preventScroll: true });
    // Keep the card's state live while open.
    this._tick = setInterval(() => {
      const h = getHass();
      if (h && h !== this._card.hass) this._card.hass = h;
    }, 300);
  }

  close() {
    clearInterval(this._tick);
    window.removeEventListener("keydown", this._onKey);
    this.remove();
  }
}

/* ------------------------------------------ open the remote on TV tap */

const BYPASS = Symbol("webos-bridge-details");

function getHass() {
  const ha = document.querySelector("home-assistant");
  return ha && ha.hass;
}

function openDetails(entityId) {
  const ev = new CustomEvent("hass-more-info", { detail: { entityId }, bubbles: true, composed: true });
  ev[BYPASS] = true;
  (document.querySelector("home-assistant") || document.body).dispatchEvent(ev);
}

/** The TV's remote entity if `entityId` is one of ours and the option is on. */
function remoteToOpen(hass, entityId) {
  const reg = hass && hass.entities && hass.entities[entityId];
  if (!reg || reg.platform !== DOMAIN) return null;
  if (!entityId.startsWith("media_player.") && !entityId.startsWith("remote.")) return null;
  const { remote } = resolveEntities(hass, entityId);
  const st = remote && hass.states[remote];
  return st && st.attributes.open_on_tap ? remote : null;
}

window.addEventListener(
  "hass-more-info",
  (ev) => {
    if (ev[BYPASS] || !ev.detail || !ev.detail.entityId) return;
    const hass = getHass();
    const remote = remoteToOpen(hass, ev.detail.entityId);
    if (!remote) return;
    ev.stopImmediatePropagation();
    ev.stopPropagation();
    document.querySelector("webos-bridge-remote-dialog")?.close();
    document.createElement("webos-bridge-remote-dialog").open(hass, remote, ev.detail.entityId);
  },
  true, // capture: before Home Assistant opens its own dialog
);

if (!customElements.get("webos-bridge-remote")) customElements.define("webos-bridge-remote", WebosBridgeRemote);
if (!customElements.get("webos-bridge-remote-dialog")) customElements.define("webos-bridge-remote-dialog", WebosBridgeRemoteDialog);

window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === "webos-bridge-remote")) {
  window.customCards.push({
    type: "webos-bridge-remote",
    name: "webOS Bridge remote",
    description: "Remote for an LG TV set up with webOS Bridge: d-pad, OK, back, home, playback, volume and channels.",
    preview: true,
  });
}

console.info(`%c webOS Bridge remote %c ${VERSION} `, "background:#a50034;color:#fff;border-radius:3px 0 0 3px", "background:#333;color:#fff;border-radius:0 3px 3px 0");
