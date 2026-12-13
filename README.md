# webOS Bridge for Home Assistant (rooted LG TVs)

> [!IMPORTANT]
> **This is an unofficial integration for rooted TVs, and it has only been tested on one model:** an LG OLED77G36LA (2023 G3, webOS 23, firmware 03.31.45), with Home Assistant 2026.12. It may work on other rooted LG TVs from 2022 onwards, but I can't confirm that. It is maintained by one person on a best-effort basis and is not affiliated with LG, Home Assistant or the webOS Homebrew project. Please report problems [here](https://github.com/synackray/ha-webos-bridge/issues).

Controls and monitors a rooted LG webOS TV from Home Assistant. It talks to the [webos-hassbridge](https://github.com/synackray/webos-hassbridge) service on the TV over mutual TLS 1.3, paired once with a code shown on the TV. There's no MQTT, no broker and no shared password.

It does what HA's built-in **LG webOS TV** integration does (power, volume, inputs, apps, remote buttons), plus what only root can do. The main difference: it can still reach the TV while it's off, so you can turn the TV on straight into an app from a scene or automation.

## What you get

| Entity                               | What it does                                                                          |
|--------------------------------------|---------------------------------------------------------------------------------------|
| `media_player.<tv>`                  | Power, volume, mute, and one source list: HDMI inputs, then apps. Shows *Playing* or *Paused* for the app in front, with play, pause and stop |
| `remote.<tv>_remote`                 | The remote's buttons: arrows, OK, back, home, menu, playback and more (see below)      |
| `select.<tv>_app`                    | The app in front. Pick one to open it, turning the TV on first. Works while the TV is off |
| `button.<tv>_turn_on`                | *Turn on*: wakes the screen from standby, or sends Wake-on-LAN when the TV is fully off |
| `switch.<tv>_stay_awake_when_off`    | LG's *Always Ready*. Keeps the TV reachable while it's off (see below)                |
| `sensor.<tv>_power_state`            | `on`, `screen_off`, `screen_saver`, `standby` or `off`. Updates instantly              |
| `sensor.<tv>_foreground_app`         | The app in front, with its app ID. Updates instantly                                  |
| `sensor.<tv>_soc_temperature`        | SoC temperature in °C                                                                  |
| `sensor.<tv>_memory_used`            | RAM in use, %                                                                          |
| `sensor.<tv>_cpu_load_1_min`         | 1-minute load average (5 and 15 minutes as attributes)                                 |
| `sensor.<tv>_storage_free`           | Free space on `/media/developer`                                                       |
| `sensor.<tv>_last_boot`              | When the TV last booted                                                                |
| `binary_sensor.<tv>_bridge_online`   | Whether the TV service is answering                                                    |
| `button.<tv>_reboot`                 | Reboots the TV                                                                         |
| `notify.<tv>_toast`                  | Shows a message on the TV, with `notify.send_message`                                  |
| `camera.<tv>_screen`                 | Screenshot of what's on screen. **Off by default.** Protected video shows as black     |
| `update.<tv>_<app>`                  | One per Homebrew app, with an Install button when the repository has a newer version (see below) |

`<tv>` is your TV's name, for example `lg_oled77g36la`.

### Remote card

webOS Bridge comes with a remote you can use instead of the real one: arrows and OK, back, home, settings, rewind, play/pause, fast-forward, volume, mute, channel up and down, and power. It shows what's on and whether it's playing, and holding an arrow, volume or channel button keeps it going.

**Tap the TV anywhere in Home Assistant and the remote pops up** in place of the usual details dialog. Its **Details** button still opens that dialog. If you'd rather keep the normal behaviour, turn off *Tapping the TV opens the remote* in the integration's options.

You can also put it on a dashboard as a card. It's in the card picker as **webOS Bridge remote**, or in YAML:

```yaml
type: custom:webos-bridge-remote
entity: remote.lg_oled77g36la_remote
```

The integration loads the card itself, so there's no dashboard resource to add, and it updates along with the integration.

### Remote buttons

`remote.send_command` presses buttons on the TV, so you can build a remote card or navigate menus from a script:

```yaml
action: remote.send_command
target:
  entity_id: remote.lg_oled77g36la_remote
data:
  command: [DOWN, DOWN, OK]
  delay_secs: 0.3
```

The button names are LG's own, the same as the built-in LG integration uses: `UP`, `DOWN`, `LEFT`, `RIGHT`, `ENTER` (or `OK`), `BACK`, `EXIT`, `HOME`, `MENU`, `QMENU` (or `SETTINGS`), `INFO`, `PLAY`, `PAUSE`, `STOP`, `REWIND`, `FASTFORWARD`, `VOLUMEUP`, `VOLUMEDOWN`, `MUTE`, the colour buttons, `0` to `9` and a few more. The full list is in the entity's `buttons` attribute. Anything else is refused before it reaches the TV.

**The first button you press makes the TV ask whether to allow remote control.** Accept it with the remote. You only do this once; after that buttons go straight through. Until then the entity's `allowed_on_tv` attribute is `false`. If nobody accepts within 90 seconds, the action fails with a message saying so.

### Play, pause and stop

The media player shows whether the app in front is playing or paused, as webOS reports it, and updates straight away. Its play, pause and stop go through webOS's media controls rather than the `PLAY` and `PAUSE` buttons, because apps such as Disney+ ignore those buttons. They use the same one-time permission as the remote buttons. Apps that don't report a play state (some games and the home screen) show as *On*.

### Homebrew app updates

Each Homebrew app on the TV shows up as an update, under *Settings → Updates* alongside everything else. When the Homebrew repository has a newer version, press **Install** and you can follow the download and install progress there.

The TV checks the repository every six hours. Pressing *Check for updates* in Home Assistant asks it to check sooner. Installs go through the Homebrew Channel itself, which checks every download against the repository's SHA-256 before installing, and the app that's open on the TV is never replaced mid-use.

To keep apps up to date without thinking about it, turn on *Install Homebrew app updates automatically* in the options. Waiting updates then install a couple of minutes after you switch the TV off, one at a time, while it's still in standby. They never install while it's being watched, and a failed update is tried again the next day. It doesn't use a fixed time because the TV can drop into deep sleep overnight, where it can't be reached. You can also call `update.install` from your own automations.

This needs the TV service 1.5.0 or newer.

### Sound through a soundbar

If the TV's sound goes to a soundbar over HDMI ARC or optical, the soundbar owns the volume level and the TV always reports 0. The media player then offers volume up, down and mute (passed through to the soundbar), but no volume slider. Use the soundbar's own integration for the level, for example Sonos.

## Actions

**`webos_bridge.launch_app`** opens an app by its title or app ID, turning the TV on first:

```yaml
action: webos_bridge.launch_app
data:
  app: Moonfin
```

If the TV is in standby, the service wakes the screen and opens the app as soon as the TV reports it's on. If the TV is fully off, it sends Wake-on-LAN and waits for the TV, for up to 60 seconds by default (`timeout`). The response says whether the app opened. If it never opened, the action fails, so an automation can notice.

A scene can do the same by setting the App select:

```yaml
scene:
  - name: Movie night
    entities:
      select.lg_oled77g36la_app: Moonfin
```

**`webos_bridge.luna_call`** runs a luna call on the TV and returns the response. The TV's `lunaAllow` setting limits which calls are allowed.

```yaml
action: webos_bridge.luna_call
data:
  uri: luna://com.webos.service.tvpower/power/turnOffScreen
  payload: {}
response_variable: result
```

**`webos_bridge.run_command`** runs a shell command on the TV as root and returns `stdout`, `stderr` and `exit_code`. It is off unless you turn on `allowShell` on the TV.

`config_entry_id` is only needed with more than one TV.

## Requirements

- A rooted LG webOS TV with [webos-hassbridge](https://github.com/synackray/webos-hassbridge) installed.
- Home Assistant 2026.2 or later.
- For Wake-on-LAN from full standby: *Settings → General → Devices → External Devices → TV On With Mobile → Turn on via Wi-Fi* on the TV (this also covers wired LAN).

## Install

1. Install the service on the TV. See [webos-hassbridge](https://github.com/synackray/webos-hassbridge#install).
2. In Home Assistant, open the HACS Marketplace, choose **Add from a GitHub link**, enter `https://github.com/synackray/ha-webos-bridge`, then install **webOS Bridge (rooted LG TV)**. HACS asks you to connect GitHub the first time.
3. Restart Home Assistant.
4. Go to *Settings → Devices & services → Add integration → webOS Bridge* and enter the TV's IP address.
5. The TV shows **Home Assistant pairing code: XXXX-XXXX-XXXX-XXXX**. Type it in. Case, dashes and O/0 or I/1 mix-ups don't matter. You have 3 minutes and 3 tries.

If the screen is off, get the code over SSH: `/home/root/hassbridge/hassbridge pair-code`. You can also check that the certificate fingerprint in the pairing dialog matches the one the TV installer printed.

Use the TV's IP address if Home Assistant can't resolve its hostname. Give the TV a DHCP reservation so the address doesn't change.

## Update

HACS offers new releases under *Settings → Updates*. Install the update and restart Home Assistant. The TV stays paired.

The TV service is updated separately, with its installer. See [webos-hassbridge](https://github.com/synackray/webos-hassbridge#update). Update the TV service first when a release needs both.

## Options

Under *Settings → Devices & services → webOS Bridge → Configure*:

| Option                         | Default               | What it does                                                         |
|--------------------------------|-----------------------|----------------------------------------------------------------------|
| Polling interval               | 15 s                  | How often stats refresh. Power and app changes are instant regardless |
| Reclaim focus after waking     | From the home screen only | What happens when something takes over right after the TV wakes into an app |
| Tapping the TV opens the remote | On                   | Opening the TV's details shows the remote instead (see *Remote card*) |
| Install Homebrew app updates automatically | Off       | Installs waiting Homebrew updates shortly after the TV is switched off |

Some home screens reopen themselves a moment after the TV wakes, which can push the app you asked for into the background. LG's own home screen does this, and so do custom home screens such as Luma. **From the home screen only** opens your app again in that case but leaves you alone if you pick another app yourself. **From any app** always opens it again, and **Off** never does.

## Staying reachable while the TV is off

By default, pressing power suspends the TV to RAM. The service on the TV freezes with everything else, `power_state` reads `off`, and only Wake-on-LAN reaches the TV.

Turn on **Stay awake when off** and the power button parks the TV in **Active Standby** instead. The screen is off, but the system and network keep running, so everything keeps working and `power_state` reads `standby`. Automations can still tell watching from not watching.

- The switch flips LG's own *Always Ready* setting, the same mechanism LG uses for AirPlay and HomeKit while the TV is off.
- OLED panel maintenance still runs in Active Standby.
- **Standby power:** around 12 W, against under 1 W when suspended.
- **Wallpaper:** in *Settings → General → Always Ready* on the TV, choose the option without the background screen, so no static image sits on the OLED panel.
- **Refresh reboot:** webOS reboots itself after about 24 hours of uptime, at the next switch-off. `power_state` shows `off` for a couple of minutes while it comes back.
- If the switch shows *unavailable*, your firmware doesn't expose the setting.

## Security

- **Pairing:** the code proves to both sides that they're talking to each other, without ever being sent. A man in the middle presents a different certificate, so pairing fails.
- **Afterwards:** mutual TLS 1.3 with both certificates pinned. The TV answers nothing but its health check and pairing to clients that haven't paired.
- **If the TV is reinstalled,** Home Assistant refuses its new certificate and asks you to pair again. It never trusts a new certificate silently.
- **Limit what Home Assistant can do on the TV:** keep `allowShell` off, narrow `lunaAllow`, and set `allowFrom` to your Home Assistant host.
- **Remote buttons:** the TV only takes remote buttons from clients it has allowed, through LG's second-screen service. The TV service connects to that on the TV itself (`127.0.0.1`), never across the network, and keeps the TV's key in its own folder. Removing `/home/root/hassbridge/remote-key.json` on the TV makes it ask again.
- **Backups:** Home Assistant's client key is stored in its config entries, like tokens for other integrations. If a backup leaks, run `hassbridge unpair --all` on the TV and pair again.

The full protocol and threat model are in the [webos-hassbridge README](https://github.com/synackray/webos-hassbridge#security).

## Troubleshooting

- **`power_state` is `off` and nothing responds:** the TV is suspended. Turn on *Stay awake when off*, or use *Turn on*.
- **Pairing says it can't reach the TV:** check the service on the TV is running (`/tmp/hassbridge.log` on the TV) and try the IP address instead of the hostname.
- **Home Assistant asks to pair again:** the TV was reinstalled or Home Assistant was unpaired. Follow the notice; your entities are kept.
- **Remote buttons do nothing and the action says nobody accepted:** the TV showed its "allow remote control?" prompt and it timed out or was declined. Press a button again and accept the prompt with the remote.
- **Logs:** *Settings → System → Logs*, filtered on `webos_bridge`.

## Development

The tests run a real Home Assistant against the real TV service binary, with a simulated TV in place of `luna-send`. They cover pairing, wrong codes and lockout, unpaired clients, a man-in-the-middle proxy, a fake TV, certificate changes, revocation, app launching and focus, the media player, and every entity. A shared test vector keeps the pairing proof in step with the Go implementation.

With `webos-hassbridge` checked out next to this repository:

```bash
make -C ../webos-hassbridge build
pip install -r requirements_test.txt
pytest
```

Or point `HASSBRIDGE_TEST_BINARY` at any build of the service.

## Notes

- **Pixel cleaning:** there's no documented luna call that starts it, so there's no button for it. You can read its counters with `luna_call` on `luna://com.webos.service.oledepl/getPixelRefresherInfoList` with `{"subscribe": false}`.
- Service names that differ between webOS releases are tried in order, with a fallback.

## Links

- TV service: <https://github.com/synackray/webos-hassbridge>
- webOS Homebrew project: <https://www.webosbrew.org>

## License

MIT, see [LICENSE](LICENSE).
