"""Wake-on-LAN magic packets."""

from __future__ import annotations

import socket


def magic_packet(mac: str) -> bytes:
    hexmac = mac.replace(":", "").replace("-", "")
    if len(hexmac) != 12:
        raise ValueError(f"invalid MAC {mac}")
    return bytes.fromhex("ff" * 6 + hexmac * 16)


def send_wol(macs: list[str]) -> None:
    """Send to every MAC of the TV: whichever interface it listens on wakes it."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        for mac in macs:
            packet = magic_packet(mac)
            for port in (9, 7):
                sock.sendto(packet, ("255.255.255.255", port))


def tv_macs(info: dict) -> list[str]:
    macs = info.get("mac") or {}
    return sorted({m for m in (macs.get("ethernet"), macs.get("wifi"), macs.get("active")) if m})
