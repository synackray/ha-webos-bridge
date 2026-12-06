"""Pairing and TLS for webOS Bridge.

See tv/src/security.go for the protocol. In short: HA pins the TV's
certificate and the TV pins HA's client certificate, and the binding between
the two is authenticated with a one-time code shown on the TV. The code is
only ever used as a MAC key and never sent.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass
import datetime as dt
import hashlib
import hmac
import os
import re
import secrets
import ssl
import tempfile

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import NameOID

CODE_RE = re.compile(r"^[0-9A-HJKMNP-TV-Z]{16}$")


def normalize_code(code: str) -> str:
    """Accept what a person types: lower case, dashes, spaces, O/I/L."""
    code = code.upper()
    for a, b in (("-", ""), (" ", ""), ("O", "0"), ("I", "1"), ("L", "1")):
        code = code.replace(a, b)
    return code


def is_valid_code(code: str) -> bool:
    return bool(CODE_RE.match(normalize_code(code)))


def fingerprint(der: bytes) -> str:
    return hashlib.sha256(der).hexdigest()


def pem_to_der(pem: str) -> bytes:
    return x509.load_pem_x509_certificate(pem.encode()).public_bytes(serialization.Encoding.DER)


def der_to_pem(der: bytes) -> str:
    return x509.load_der_x509_certificate(der).public_bytes(serialization.Encoding.PEM).decode()


def _pair_key(code: str) -> bytes:
    return hmac.new(normalize_code(code).encode(), b"hassbridge pairing v1", hashlib.sha256).digest()


def _transcript(pairing_id: str, tv_fp: str, client_fp: str, tv_nonce: str, client_nonce: str, name: str) -> bytes:
    return "\n".join(
        ["hassbridge-pair-v1", pairing_id, tv_fp, client_fp, tv_nonce, client_nonce, name]
    ).encode()


def pair_macs(
    code: str, pairing_id: str, tv_fp: str, client_fp: str, tv_nonce: str, client_nonce: str, name: str
) -> tuple[str, str]:
    """Return (client_mac, expected_server_mac)."""
    key = _pair_key(code)
    t = _transcript(pairing_id, tv_fp, client_fp, tv_nonce, client_nonce, name)
    client = hmac.new(key, b"client\n" + t, hashlib.sha256).hexdigest()
    server = hmac.new(key, b"server\n" + t, hashlib.sha256).hexdigest()
    return client, server


def new_nonce() -> str:
    return secrets.token_hex(16)


@dataclass
class ClientIdentity:
    cert_pem: str
    key_pem: str

    @property
    def fingerprint(self) -> str:
        return fingerprint(pem_to_der(self.cert_pem))


def generate_client_identity(name: str) -> ClientIdentity:
    """Self-signed ECDSA P-256 client certificate (blocking: run in executor)."""
    key = ec.generate_private_key(ec.SECP256R1())
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, name)])
    now = dt.datetime.now(dt.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(subject)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - dt.timedelta(days=1))
        .not_valid_after(now + dt.timedelta(days=365 * 100))
        .add_extension(x509.BasicConstraints(ca=False, path_length=None), critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([x509.oid.ExtendedKeyUsageOID.CLIENT_AUTH]), critical=False
        )
        .sign(key, hashes.SHA256())
    )
    return ClientIdentity(
        cert_pem=cert.public_bytes(serialization.Encoding.PEM).decode(),
        key_pem=key.private_bytes(
            serialization.Encoding.PEM,
            serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption(),
        ).decode(),
    )


def build_ssl_context(tv_cert_pem: str | None, client: ClientIdentity) -> ssl.SSLContext:
    """TLS 1.3 client context (blocking: run in executor).

    With ``tv_cert_pem`` the TV's self-signed certificate is the only trust
    anchor (certificate pinning). Without it (only while fetching the TV's
    certificate for pairing) nothing is verified; pairing then authenticates
    that certificate with the code.
    """
    ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    ctx.minimum_version = ssl.TLSVersion.TLSv1_3
    ctx.check_hostname = False  # identity is the pinned certificate, not the IP/hostname
    if tv_cert_pem:
        ctx.verify_mode = ssl.CERT_REQUIRED
        ctx.load_verify_locations(cadata=tv_cert_pem)
    else:
        ctx.verify_mode = ssl.CERT_NONE
    # ssl can only load a key from a file: use a private temp dir, delete at once
    with tempfile.TemporaryDirectory() as d:
        os.chmod(d, 0o700)
        cpath, kpath = os.path.join(d, "c.pem"), os.path.join(d, "k.pem")
        with open(cpath, "w", encoding="ascii") as f:
            f.write(client.cert_pem)
        with os.fdopen(os.open(kpath, os.O_WRONLY | os.O_CREAT, 0o600), "w", encoding="ascii") as f:
            f.write(client.key_pem)
        ctx.load_cert_chain(cpath, kpath)
    return ctx


async def fetch_tv_certificate(host: str, port: int, ctx: ssl.SSLContext) -> bytes:
    """Return the DER certificate the TV presents (unverified; pairing verifies it)."""
    reader, writer = await asyncio.wait_for(
        asyncio.open_connection(host, port, ssl=ctx), timeout=10
    )
    try:
        der = writer.get_extra_info("ssl_object").getpeercert(binary_form=True)
    finally:
        writer.close()
        try:
            await writer.wait_closed()
        except (ssl.SSLError, ConnectionError):
            pass
    if not der:
        raise ConnectionError("TV presented no certificate")
    return der
