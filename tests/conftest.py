"""Fixtures: run the real Go hassbridge binary against a fake luna-send."""

from __future__ import annotations

import functools
import hashlib
import http.server
import threading
import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
import sys
import time
import urllib.request

import pytest

ROOT = Path(__file__).resolve().parent.parent
FAKE = ROOT / "tests" / "fake_tv"
# The bridge binary under test. Default: a sibling checkout of webos-hassbridge
# built with `make build`. CI sets HASSBRIDGE_TEST_BINARY.
BINARY = Path(
    os.environ.get("HASSBRIDGE_TEST_BINARY")
    or ROOT.parent / "webos-hassbridge" / "dist" / "bin" / "hassbridge-linux-amd64"
)


MAC = "a8:23:fe:12:34:56"  # the fake TV's Ethernet MAC


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Bridge:
    def __init__(self, tmp: Path) -> None:
        self.port = _free_port()
        self.tmp = tmp
        self.state = tmp / "state"
        self.run = tmp / "run"
        self.state.mkdir()
        self.sysfs = self._fake_sysfs(tmp / "sysroot")
        # The TV's remote-control (SSAP) gateway: a closed port unless the
        # gateway fixture starts the fake one.
        self.ssap = f"ws://127.0.0.1:{_free_port()}"
        self.luna_log = tmp / "luna.log"
        self.write_config()
        self.proc: subprocess.Popen | None = None

    @staticmethod
    def _fake_sysfs(root: Path) -> Path:
        """The TV's MAC comes from /sys/class/net/eth0, so give it one instead of
        relying on the test machine's interface names (CI runners vary).
        /proc and the thermal zones stay real."""
        net = root / "sys" / "class" / "net" / "eth0"
        net.mkdir(parents=True)
        (net / "address").write_text(MAC + "\n")
        (net / "operstate").write_text("up\n")
        (root / "proc").symlink_to("/proc")
        (root / "sys" / "class" / "thermal").symlink_to("/sys/class/thermal")
        return root

    def write_config(self, **overrides) -> None:
        cfg = {"port": self.port, "bind": "127.0.0.1", "allowShell": True,
               "storagePath": "/", "lunaAllow": ["*"],
               "homebrewRepos": []}  # no update checks (never the real internet) unless a test asks
        cfg.update(overrides)
        (self.state / "config.json").write_text(json.dumps(cfg))

    def env(self) -> dict:
        return dict(os.environ, HASSBRIDGE_DIR=str(self.state), HASSBRIDGE_RUN=str(self.run),
                    LUNA_SEND=str(FAKE / "luna-send"), FAKE_LUNA_LOG=str(self.luna_log),
                    FAKE_SETTINGS=str(self.tmp / "settings.json"),
                    FAKE_POWER=str(self.tmp / "power"),
                    FAKE_FG=str(self.tmp / "fg"),
                    FAKE_STEAL=str(self.tmp / "steal"),
                    FAKE_AUDIO=str(self.tmp / "audio.json"),
                    FAKE_MEDIA=str(self.tmp / "media.json"),
                    HASSBRIDGE_HB_APPS=str(self.tmp / "hb_apps"),
                    HASSBRIDGE_HB_START_DELAY="0", HASSBRIDGE_HB_RECHECK="0",
                    FAKE_HB_REPO=str(self.tmp / "repo" / "apps.json"),
                    FAKE_HB_MODE=str(self.tmp / "hb_mode"),
                    HASSBRIDGE_HOME_FILE=str(self.tmp / "homechooser_home"),
                    HASSBRIDGE_SYSFS=str(self.sysfs),
                    HASSBRIDGE_SSAP=self.ssap,
                    HASSBRIDGE_REMOTE_PROMPT_TIMEOUT="3")

    def boot_env(self) -> dict:
        """Like the Homebrew Channel boot hook: a PATH without /usr/bin and no
        LUNA_SEND. luna-send must then be found by absolute path."""
        env = self.env()
        env.pop("LUNA_SEND")
        env["PATH"] = "/nonexistent"
        env["HASSBRIDGE_LUNA_CANDIDATES"] = f"/nonexistent/luna-send:{FAKE / 'luna-send'}"
        return env

    def start(self, boot: bool = False) -> None:
        log = self.tmp / "bridge.log"
        subscribed = log.read_text().count("subscribed foreground-app") if log.exists() else 0
        self.proc = subprocess.Popen(
            [str(BINARY), "serve"], env=self.boot_env() if boot else self.env(),
            stdout=open(self.tmp / "bridge.log", "a"), stderr=subprocess.STDOUT,
        )
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        for _ in range(50):
            try:
                urllib.request.urlopen(f"https://127.0.0.1:{self.port}/health", timeout=0.5, context=ctx)
                break
            except OSError:
                time.sleep(0.1)
        else:
            raise RuntimeError("bridge did not start:\n" + log.read_text())
        # On a real TV the bridge has been running for a while before anything is
        # launched. Wait until it follows the foreground app, or a slow CI runner
        # can launch an app and have it displaced before the bridge is watching.
        for _ in range(100):
            if log.read_text().count("subscribed foreground-app") > subscribed:
                return
            time.sleep(0.1)
        raise RuntimeError("bridge never subscribed to the foreground app:\n" + log.read_text())

    def stop(self) -> None:
        if self.proc:
            self.proc.kill()
            self.proc.wait()
            self.proc = None

    def cli(self, *args: str) -> str:
        return subprocess.run([str(BINARY), *args], env=self.env(), capture_output=True,
                              text=True, check=False).stdout.strip()

    def set_power(self, state: str) -> None:
        """Simulated TV power state (the bridge's subscription follows it)."""
        (self.tmp / "power").write_text(state)

    def set_foreground(self, app_id: str) -> None:
        (self.tmp / "fg").write_text(app_id)

    def set_media(self, *items: tuple[str, str]) -> None:
        """What webOS's media service reports: (app_id, playState) pairs."""
        (self.tmp / "media.json").write_text(json.dumps([{"appId": a, "playState": p} for a, p in items]))

    def media(self) -> list[dict]:
        p = self.tmp / "media.json"
        return json.loads(p.read_text()) if p.exists() else []

    def foreground(self) -> str:
        return (self.tmp / "fg").read_text().strip()

    def steal_focus_once(self, app_id: str) -> None:
        """The next launch gets pre-empted by app_id ~0.7 s later (like Luma on wake)."""
        (self.tmp / "steal").write_text(app_id)

    def slow_launch(self, seconds: float) -> None:
        """luna-send takes this long to return from a launch."""
        (self.tmp / "launch_delay").write_text(str(seconds))

    def set_home_app(self, app_id: str) -> None:
        """What Homebrew Channel's home chooser made the home screen."""
        (self.tmp / "homechooser_home").write_text(app_id + "\n")

    def audio(self) -> dict:
        p = self.tmp / "audio.json"
        return json.loads(p.read_text()) if p.exists() else {}

    def set_audio(self, **kw) -> None:
        (self.tmp / "audio.json").write_text(json.dumps(kw))

    def power(self) -> str:
        return (self.tmp / "power").read_text().strip()

    def pairing_code(self) -> str:
        return (self.run / "pairing-code").read_text().strip()

    def clients(self) -> list[dict]:
        p = self.state / "clients.json"
        return json.loads(p.read_text()) if p.exists() else []

    def luna_calls(self) -> list[dict]:
        if not self.luna_log.exists():
            return []
        return [json.loads(l) for l in self.luna_log.read_text().splitlines() if l]


class Repo:
    """A fake Homebrew repository (webosbrew's JSON format) and the TV's
    installed Homebrew apps."""

    def __init__(self, bridge: "Bridge") -> None:
        self.bridge = bridge
        self.dir = bridge.tmp / "repo"
        self.dir.mkdir(exist_ok=True)
        self.apps_dir = bridge.tmp / "hb_apps"
        self.apps_dir.mkdir(exist_ok=True)
        self.packages: dict[str, dict] = {}
        handler = functools.partial(http.server.SimpleHTTPRequestHandler, directory=str(self.dir))
        handler.log_message = lambda *a: None
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/apps.json"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self._write()

    def install_app(self, app_id: str, version: str, title: str | None = None) -> None:
        """An app already on the TV."""
        d = self.apps_dir / app_id
        d.mkdir(exist_ok=True)
        (d / "appinfo.json").write_text(json.dumps({"id": app_id, "title": title or app_id, "version": version}))

    def installed_version(self, app_id: str) -> str:
        return json.loads((self.apps_dir / app_id / "appinfo.json").read_text())["version"]

    def publish(self, app_id: str, version: str, title: str | None = None, bad_hash: bool = False) -> None:
        """A release in the repository. bad_hash: the download won't match the published hash."""
        sha = hashlib.sha256(f"{app_id}-{version}".encode()).hexdigest()
        manifest = {"id": app_id, "version": version, "title": title or app_id,
                    "sourceUrl": f"https://github.com/example/{app_id}",
                    "ipkUrl": f"https://github.com/example/{app_id}/releases/download/{version}/{app_id}.ipk",
                    "ipkHash": {"sha256": sha}, "ipkSize": 123456}
        if bad_hash:
            manifest["realSha256"] = "0" * 64
        self.packages[app_id] = {"id": app_id, "title": title or app_id,
                                 "iconUri": f"https://example.org/{app_id}.png", "manifest": manifest}
        self._write()

    def mode(self, mode: str) -> None:
        """ok | slow | stall | noop, for the fake Homebrew Channel install."""
        (self.bridge.tmp / "hb_mode").write_text(mode)

    def _write(self) -> None:
        (self.dir / "apps.json").write_text(json.dumps({"paging": {}, "packages": list(self.packages.values())}))

    def installs(self) -> list[dict]:
        return [c["payload"] for c in self.bridge.luna_calls() if c["uri"].endswith("hbchannel.service/install")]

    def stop(self) -> None:
        self.server.shutdown()


@pytest.fixture
def repo(bridge):
    """The fake repository, with the bridge checking it."""
    r = Repo(bridge)
    bridge.stop()
    bridge.write_config(homebrewRepos=[r.url])
    bridge.start()
    yield r
    r.stop()


class Gateway:
    """The fake SSAP gateway (tests/fake_tv/ssap_gateway.py)."""

    def __init__(self, tmp: Path) -> None:
        self.tmp = tmp
        self.media_file = tmp / "media.json"  # the fake TV's media state (Bridge.set_media)
        self.dir = tmp / "ssap"
        self.dir.mkdir()
        self.port = _free_port()
        self.start()

    def start(self) -> None:
        """(Re)start on the same port, like the TV restarting its gateway."""
        tmp = self.tmp
        self.proc = subprocess.Popen(
            [sys.executable, str(FAKE / "ssap_gateway.py"), str(self.port), str(self.dir), str(self.media_file)],
            stdout=open(tmp / "ssap.log", "a"), stderr=subprocess.STDOUT,
        )
        for _ in range(100):
            try:
                socket.create_connection(("127.0.0.1", self.port), timeout=0.2).close()
                return
            except OSError:
                time.sleep(0.1)
        raise RuntimeError("fake gateway did not start:\n" + (tmp / "ssap.log").read_text())

    def _lines(self, name: str) -> list[str]:
        p = self.dir / name
        return p.read_text().splitlines() if p.exists() else []

    def _settled(self, name: str, expect: list[str] | None) -> list[str]:
        """The gateway logs from its own process a moment after the bridge
        returns, so wait (up to 3 s) for the expected entries."""
        for _ in range(30):
            got = self._lines(name)
            if expect is None or got == expect:
                return got
            time.sleep(0.1)
        return got

    def buttons(self, expect: list[str] | None = None) -> list[str]:
        return self._settled("buttons.log", expect)

    def prompts(self) -> int:
        return len(self._lines("prompts.log"))

    def registrations(self) -> list[str]:
        return self._lines("registrations.log")

    def media_controls(self, expect: list[str] | None = None) -> list[str]:
        return self._settled("media.log", expect)

    def answer_prompt(self, answer: str) -> None:
        """accept | deny | ignore"""
        (self.dir / "prompt").write_text(answer)

    def silence(self) -> None:
        (self.dir / "silent").write_text("1")

    def reject_signed(self) -> None:
        (self.dir / "reject_signed").write_text("1")

    def stop(self) -> None:
        self.proc.kill()
        self.proc.wait()


@pytest.fixture
def gateway(bridge, tmp_path):
    """Start the fake gateway and point the bridge at it. The first address is
    closed, like a TV whose wss port doesn't answer, so fallback is exercised."""
    g = Gateway(tmp_path)
    bridge.stop()
    bridge.ssap = f"wss://127.0.0.1:{_free_port()},ws://127.0.0.1:{g.port}"
    bridge.start()
    yield g
    g.stop()


@pytest.fixture
def bridge(socket_enabled, tmp_path):
    if not BINARY.exists():
        pytest.skip(f"bridge binary not found at {BINARY}: build webos-hassbridge or set HASSBRIDGE_TEST_BINARY")
    b = Bridge(tmp_path)
    b.start()
    yield b
    b.stop()
