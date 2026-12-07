# ha-webos-bridge

A Home Assistant integration for **rooted** LG webOS TVs. It talks to the [webos-hassbridge](https://github.com/synackray/webos-hassbridge) service running on the TV, using mutual TLS 1.3 and one-time code pairing. There's no MQTT, no broker and no shared token.

It covers what HA's built-in **LG webOS TV** integration does (power, volume, inputs, apps) plus what only root can see and do, including waking the TV straight into an app.

Built for an LG OLED77G36LA (G3, webOS 23).

## What you get

| Entity | Notes |
|---|---|
| `sensor.…_power_state` | `on`, `screen_off`, `screen_saver`, `standby`, `off`, `other`. Raw webOS state in attributes. Pushed live. |
| `sensor.…_foreground_app` | App title (e.g. *Netflix*); `app_id` attribute. Pushed live. |
| `sensor.…_soc_temperature` | Hottest thermal zone, °C. |
| `sensor.…_memory_used` | % of RAM in use. |
| `sensor.…_cpu_load` | 1-min load average (5/15-min as attributes). |
| `sensor.…_storage_free` | Free space on `/media/developer`. |
| `sensor.…_last_boot` | Boot timestamp. |
| `binary_sensor.…_bridge_online` | Is the bridge answering. |
| `switch.…_stay_awake_when_off` | LG's *Always Ready*: keeps the TV reachable while "off" (see below). |
| `button.…_reboot` | Reboots the TV. |
| `media_player.…` | Power (standby, not shutdown), volume and mute, and one source list: HDMI inputs then apps. With sound on a soundbar over ARC/optical there's no volume slider: the soundbar owns the level. |
| `select.…_app` | The foreground app; choose one to open it, turning the TV on first if needed. Stays usable while the TV is off. |
| `button.…_wake` | *Turn on*: wakes the screen from standby, or sends Wake-on-LAN when the TV is fully off. |
| `camera.…_screen` | Screenshot. **Disabled by default.** DRM video captures as black. |
| `notify.…_toast` | Use with `notify.send_message` to pop a toast on the TV. |

Stats refresh every 15 s; you can change this under *Configure*. Power and app changes arrive instantly regardless.

Also under *Configure*: **Reclaim focus after waking.** When HA turns the TV on to open an app, some home screens (LG's, or a custom one like Luma) reopen themselves a moment later. By default the app is opened again only if the home screen took over, so switching apps yourself right after the TV wakes is left alone. You can also pick *From any app* or *Off*. If an app never opens at all, the action fails with an error so automations can notice.

### Actions

**`webos_bridge.luna_call`** runs a luna call on the TV and returns the response. The TV's `lunaAllow` setting limits which URIs are allowed.

```yaml
action: webos_bridge.luna_call
data:
  uri: luna://com.webos.service.tvpower/power/turnOffScreen
  payload: {}
response_variable: result
```

**`webos_bridge.launch_app`** opens an app by its title or app ID, turning the TV on first. From standby (*Stay awake when off*) the bridge wakes the screen and opens the app as soon as the TV reports it's on. From full suspend it sends Wake-on-LAN and waits for the bridge (up to `timeout`, default 60 s).

```yaml
action: webos_bridge.launch_app
data:
  app: Moonfin
```

A scene can do the same by setting the App select:

```yaml
scene:
  - name: Movie night
    entities:
      select.lg_oled77g36la_app: Moonfin
```

**`webos_bridge.run_command`** runs a shell command as root and returns `stdout`, `stderr` and `exit_code`. It's off unless `allowShell` is enabled on the TV.

`config_entry_id` is only needed with more than one TV.

## Install

1. Install the service on the TV: see [webos-hassbridge](https://github.com/synackray/webos-hassbridge#install).
2. **HACS:** *HACS → ⋮ → Custom repositories →* add `https://github.com/synackray/ha-webos-bridge` as type *Integration*, then install **webOS Bridge (rooted LG TV)**. **Manual:** copy `custom_components/webos_bridge` into `config/custom_components/`.
3. Restart HA, then go to *Settings → Devices & services → Add integration → webOS Bridge* and enter the TV's IP.
4. The TV shows **Home Assistant pairing code: XXXX-XXXX-XXXX-XXXX**. Type it in; case, dashes and O/0 or I/1 mix-ups don't matter. You have 3 minutes and 3 tries. If the screen is off, run `/home/root/hassbridge/hassbridge pair-code` on the TV over SSH.

Optionally, check that the certificate fingerprint shown in the pairing dialog matches the one the TV installer printed.

If the TV is reinstalled or you revoke HA on the TV, HA shows a *re-pair* notice. Entities and history are kept.

## Security, briefly

- **Pairing:** the code proves to both sides that they're talking to each other, without ever being sent. HA sends a proof (HMAC) keyed by the code that covers both certificate fingerprints. The TV checks it against the certificates it actually sees and answers with its own proof. A man in the middle presents a different certificate, so pairing fails. This is covered by a test with a real TLS-intercepting proxy, which also checks that the code never appears on the wire.
- **Afterwards:** mutual TLS 1.3 with both certificates pinned. The TV answers nothing but `/health` and pairing to unpaired clients, and HA trusts nothing but the TV's own certificate.
- **Limiting what HA can do:** on the TV, keep `allowShell` off, narrow `lunaAllow` and set `allowFrom` to your HA host.
- **Backups:** HA's client key is stored in its config entries, as tokens are for other integrations. If a backup leaks, run `hassbridge unpair --all` on the TV and re-pair.

The full protocol and threat model are in the [webos-hassbridge README](https://github.com/synackray/webos-hassbridge#security).

## Staying reachable while the TV is off

By default, pressing power **suspends the TV to RAM**. The bridge freezes with everything else, `power_state` reads `off`, and only Wake-on-LAN reaches the TV.

Turn on **Stay awake when off** and the power button parks the TV in **Active Standby** instead: screen off, system and network running. Every sensor, toasts, actions and the live stream keep working, and `power_state` reads `standby`, so automations can still tell watching from not watching.

- The switch flips LG's own *Always Ready* setting (`general.alwaysOn`, 2022+ models), the same mechanism LG uses for AirPlay and HomeKit while off. The bridge deliberately does **not** refuse the TV's suspend votes: community testing found that doing so makes the TV cut power and cold-boot.
- OLED panel maintenance (the short compensation cycle after switch-off) still runs in Active Standby.
- **Standby power:** about 12 W was measured on a 2022 42" C2, against well under 1 W suspended. Expect a bit more on a 77" G3.
- **Wallpaper:** in *Settings → General → Always Ready*, choose the option **without the background screen**, so no static image sits on the OLED panel.
- **Refresh reboot:** webOS reboots itself after about 24 h of uptime, at the next switch-off. The bridge comes back on its own after a couple of minutes.
- **Forced power-off:** some newer firmwares (webOS 24/25) can cut power about 4 h after such a reboot. It's untested on webOS 23. *Wake* or the remote brings the TV back.
- If the switch shows *unavailable*, your firmware doesn't expose `alwaysOn`. Check on the TV with: `luna-send -n 1 -f luna://com.webos.settingsservice/getSystemSettings '{"category":"general","keys":["alwaysOn"]}'`

**Waking from full suspend:** *Wake* sends Wake-on-LAN. It needs *Settings → General → Devices → External Devices → TV On With Mobile → Turn on via Wi-Fi* (this also covers wired LAN).

## Development

The tests run a real Home Assistant core against the real TV service binary, with a fake `luna-send` standing in for the TV. They cover pairing, wrong codes and lockout, unpaired clients, a man-in-the-middle proxy, a fake TV, certificate change and re-pair, revocation, the luna allowlist, every entity, and a pairing test vector shared with the Go implementation.

With `webos-hassbridge` checked out next to this repo:

```sh
make -C ../webos-hassbridge build
pip install -r requirements_test.txt
pytest
```

Or point `HASSBRIDGE_TEST_BINARY` at any build of the service.

## Notes

- **Pixel cleaning:** there's no documented luna call that *starts* Pixel Cleaning, so there's no button for it. You can read the counters with `luna_call` on `luna://com.webos.service.oledepl/getPixelRefresherInfoList` (`{"subscribe": false}`).
- Tested with Home Assistant 2026.2 against a simulated TV. It hasn't yet run on a physical G3.

## License

MIT
