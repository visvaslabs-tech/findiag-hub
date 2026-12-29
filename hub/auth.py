"""Hub sign-in: password + 6-digit code from a phone authenticator app."""
from __future__ import annotations

import base64
import hashlib
import hmac
import secrets
import struct
import time
from typing import Optional
from urllib.parse import quote

from werkzeug.security import check_password_hash, generate_password_hash

ROLES = {
    "owner": "Owner",
    "full": "Full access",
    "limited": "Users & traffic, no revenue",
}


def hash_password(pw: str) -> str:
    return generate_password_hash(pw, method="pbkdf2:sha256:600000")


def check_password(pw_hash: str, pw: str) -> bool:
    if not pw_hash:
        # constant-ish time even for unknown accounts
        check_password_hash(hash_password("x"), pw or "")
        return False
    return check_password_hash(pw_hash, pw or "")


def password_problem(pw: str) -> Optional[str]:
    if len(pw or "") < 10:
        return "Use at least 10 characters."
    if pw.lower() == pw or pw.upper() == pw or not any(ch.isdigit() for ch in pw):
        return "Mix upper and lower case letters and at least one number."
    return None


# ── TOTP (RFC 6238), works with Google Authenticator, Microsoft Authenticator, Authy
def new_totp_secret() -> str:
    return base64.b32encode(secrets.token_bytes(20)).decode().rstrip("=")


def _hotp(secret: str, counter: int) -> str:
    key = base64.b32decode(secret + "=" * (-len(secret) % 8), casefold=True)
    mac = hmac.new(key, struct.pack(">Q", counter), hashlib.sha1).digest()
    o = mac[-1] & 0x0F
    code = (struct.unpack(">I", mac[o:o + 4])[0] & 0x7FFFFFFF) % 1_000_000
    return f"{code:06d}"


def check_totp(secret: str, code: str, window: int = 1) -> bool:
    code = "".join(ch for ch in (code or "") if ch.isdigit())
    if not secret or len(code) != 6:
        return False
    step = int(time.time()) // 30
    return any(hmac.compare_digest(_hotp(secret, step + d), code)
               for d in range(-window, window + 1))


def totp_now(secret: str) -> str:            # used by tests only
    return _hotp(secret, int(time.time()) // 30)


def totp_uri(secret: str, email: str) -> str:
    label = quote(f"Findiag hub:{email}")
    return f"otpauth://totp/{label}?secret={secret}&issuer=Findiag%20hub&digits=6&period=30"


def qr_svg(uri: str) -> str:
    try:
        import io
        import segno
        buf = io.BytesIO()
        segno.make(uri, error="m").save(buf, kind="svg", scale=5, border=2, dark="#101B2B")
        return buf.getvalue().decode()
    except Exception:
        return ""


def new_token() -> str:
    return secrets.token_urlsafe(32)


def short_ip(ip: str) -> str:
    """Keep only the network part of an address for the hub sign-in log."""
    ip = (ip or "").split(",")[0].strip()
    if ":" in ip:
        return ":".join(ip.split(":")[:3]) + ":…"
    parts = ip.split(".")
    return ".".join(parts[:3]) + ".…" if len(parts) == 4 else ""
