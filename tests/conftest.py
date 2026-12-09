"""Fixtures: run the real Go hassbridge binary against a fake luna-send."""

from __future__ import annotations

import json
import os
from pathlib import Path
import socket
import ssl
import subprocess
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
               "storagePath": "/", "lunaAllow": ["*"]}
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
                    HASSBRIDGE_HOME_FILE=str(self.tmp / "homechooser_home"),
                    HASSBRIDGE_SYSFS=str(self.sysfs))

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


@pytest.fixture
def bridge(socket_enabled, tmp_path):
    if not BINARY.exists():
        pytest.skip(f"bridge binary not found at {BINARY}: build webos-hassbridge or set HASSBRIDGE_TEST_BINARY")
    b = Bridge(tmp_path)
    b.start()
    yield b
    b.stop()
