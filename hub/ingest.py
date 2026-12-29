"""Events sent by the products (POST /ingest).

Each product signs its request with its own key:
    X-Hub-Product:   askmycfo | finain | personal365
    X-Hub-Time:      unix seconds
    X-Hub-Signature: hex HMAC-SHA256(key, "<time>.<raw body>")
Body: {"events": [{"type": "signup|login|logout|page_view|heartbeat",
                   "email": "...", "name": "...", "at": 1767000000,
                   "page": "/dashboard", "device": "phone|computer",
                   "ip": "1.2.3.4" (used once to find the city, never stored),
                   "city": "...", "country": "...", "source": "google/organic",
                   "plan": "...", "status": "..."}]}
Anything else in an event is ignored, so a product can never send typed text
or page contents by mistake.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import time
from typing import Any, Dict, List, Tuple

from . import db, geo

ALLOWED = {"signup", "login", "logout", "page_view", "heartbeat", "profile"}
MAX_EVENTS = 500
MAX_SKEW = 600


def verify(product: str, ts: str, signature: str, body: bytes) -> Tuple[bool, str]:
    if product not in db.PRODUCT_NAMES:
        return False, "unknown product"
    try:
        t = int(ts)
    except (TypeError, ValueError):
        return False, "missing time"
    if abs(time.time() - t) > MAX_SKEW:
        return False, "time too far off"
    with db.session() as c:
        r = c.execute("SELECT ingest_key FROM products WHERE code=?", (product,)).fetchone()
    key = (r["ingest_key"] if r else "") or ""
    if not key:
        return False, "product has no key yet"
    want = hmac.new(key.encode(), f"{t}.".encode() + body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(want, (signature or "").strip().lower()):
        return False, "bad signature"
    return True, ""


def apply(product: str, body: bytes) -> Dict[str, int]:
    try:
        data = json.loads(body or b"{}")
    except ValueError:
        raise ValueError("body is not JSON")
    events: List[Dict[str, Any]] = data.get("events") if isinstance(data, dict) else None
    if not isinstance(events, list):
        raise ValueError("no events list")
    events = events[:MAX_EVENTS]
    out = {"accepted": 0, "skipped": 0}
    with db.session() as c:
        for ev in events:
            if not isinstance(ev, dict) or ev.get("type") not in ALLOWED:
                out["skipped"] += 1
                continue
            if apply_one(c, product, ev):
                out["accepted"] += 1
            else:
                out["skipped"] += 1
        c.execute("UPDATE products SET last_event=? WHERE code=?", (db.now(), product))
    return out


def apply_one(c, product: str, ev: Dict[str, Any]) -> bool:
    email = db.norm_email(str(ev.get("email") or ""))
    if not email or db.is_forgotten(c, email):
        return False
    at = db.parse_time(ev.get("at")) or db.now()
    if at > db.now() + 300:
        at = db.now()
    typ = ev["type"]
    pid = db.person_id(c, email, str(ev.get("name") or ""), at,
                       str(ev.get("city") or ""), str(ev.get("country") or ""))
    if not pid:
        return False
    phone = str(ev.get("device") or "").lower() in ("phone", "mobile", "tablet")
    place = _place(c, ev) if typ in ("signup", "login", "page_view") else None
    if place:
        db.record_place(c, pid, product, place, at)
    if typ == "signup":
        db.membership(c, pid, product, signed_up_at=at, last_seen_at=at,
                      source=str(ev.get("source") or "")[:60], plan=str(ev.get("plan") or "")[:60])
        db.add_event(c, pid, product, "signup", at, place=place)
    elif typ == "login":
        db.membership(c, pid, product, last_login_at=at)
        db.add_event(c, pid, product, "login", at, place=place)
    elif typ == "logout":
        db.membership(c, pid, product, last_seen_at=at)
        db.add_event(c, pid, product, "logout", at)
    elif typ == "page_view":
        db.membership(c, pid, product, last_seen_at=at)
        db.add_activity(c, pid, product, at, page_views=1, phone=phone)
        db.add_page_view(c, product, str(ev.get("page") or ""), at)
    elif typ == "heartbeat":
        db.membership(c, pid, product, last_seen_at=at)
        db.add_activity(c, pid, product, at, minutes=1, phone=phone)
    elif typ == "profile":
        db.membership(c, pid, product, plan=str(ev.get("plan") or "")[:60],
                      status=str(ev.get("status") or "")[:30])
    return True


def _place(c, ev: Dict[str, Any]):
    """City from the visitor's IP (looked up here, then dropped — never stored),
    or the city the product already knows."""
    if db.get_setting(c, "geo_enabled", "1") != "1":
        return None
    ip = str(ev.get("ip") or "")
    if ip:
        found = geo.lookup(ip)
        if found:
            return found
    if ev.get("city") or ev.get("country"):
        return {"city": str(ev.get("city") or ""), "region": geo.state_name(str(ev.get("region") or "")),
                "country": str(ev.get("country") or ""), "cc": str(ev.get("cc") or ""),
                "lat": ev.get("lat"), "lon": ev.get("lon")}
    return None


def sign(key: str, body: bytes, ts: int = 0) -> Tuple[str, str]:
    ts = ts or int(time.time())
    return str(ts), hmac.new(key.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
