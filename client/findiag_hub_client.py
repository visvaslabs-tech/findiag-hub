"""Send sign-ups, sign-ins and time spent to the Findiag hub.

Copy this one file into a product (AskMyCFO, Finain Academy, Personal365).
It never slows the product down or breaks it: events go into a small queue
file and a background thread sends them; if the hub is down they wait and go
later. Only email, name, time, page path and device type are sent — never
passwords, typed text or page contents. The visitor's IP address is passed
along so the hub can find their city; the hub drops it right after.

Settings (in the product's env file on the server):
    FINDIAG_HUB_URL=http://127.0.0.1:8091
    FINDIAG_HUB_KEY=<from: tools/hub.py product-key <product>>
    FINDIAG_HUB_PRODUCT=askmycfo | finain | personal365

Use:
    import findiag_hub_client as hub
    hub.signup(email, name, source=request.args.get("utm_source") or request.referrer)
    hub.login(email)
    hub.logout(email)

Time spent (Flask): register the blueprint and add heartbeat.js to the
signed-in pages:
    app.register_blueprint(hub.beat_blueprint(lambda: session.get("email")))
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import threading
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

_URL = os.environ.get("FINDIAG_HUB_URL", "").rstrip("/")
_KEY = os.environ.get("FINDIAG_HUB_KEY", "")
_PRODUCT = os.environ.get("FINDIAG_HUB_PRODUCT", "")
_QUEUE = Path(os.environ.get("FINDIAG_HUB_QUEUE") or "/tmp") / f"findiag-hub-{_PRODUCT or 'x'}.jsonl"
_LOCK = threading.Lock()
_WAKE = threading.Event()
_STARTED = False


def enabled() -> bool:
    return bool(_URL and _KEY and _PRODUCT)


def _put(ev: Dict[str, Any]) -> None:
    if not enabled() or not ev.get("email"):
        return
    ev.setdefault("at", int(time.time()))
    try:
        with _LOCK, _QUEUE.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
        _start()
        _WAKE.set()
    except OSError:
        pass


def signup(email: str, name: str = "", source: str = "", plan: str = "", ip: str = "", **kw: Any) -> None:
    _put({"type": "signup", "email": email, "name": name, "source": (source or "")[:60], "plan": plan,
          "ip": ip or _request_ip(), **_extra(kw)})


def login(email: str, ip: str = "", **kw: Any) -> None:
    _put({"type": "login", "email": email, "ip": ip or _request_ip(), **_extra(kw)})


def _request_ip() -> str:
    """The visitor's address, only so the hub can find their city. The hub
    throws it away after the lookup and never stores it."""
    try:
        from flask import has_request_context, request
        if not has_request_context():
            return ""
        return (request.headers.get("X-Real-IP") or request.headers.get("X-Forwarded-For", "").split(",")[0]
                or request.remote_addr or "").strip()
    except Exception:
        return ""


def logout(email: str) -> None:
    _put({"type": "logout", "email": email})


def heartbeat(email: str, page: str = "", device: str = "") -> None:
    _put({"type": "heartbeat", "email": email, "page": page[:200], "device": device})


def page_view(email: str, page: str, device: str = "") -> None:
    _put({"type": "page_view", "email": email, "page": page[:200], "device": device})


def profile(email: str, plan: str = "", status: str = "") -> None:
    _put({"type": "profile", "email": email, "plan": plan, "status": status})


def _extra(kw: Dict[str, Any]) -> Dict[str, Any]:
    return {k: str(v)[:80] for k, v in kw.items() if k in ("city", "country", "device", "name") and v}


def _send(events: List[Dict[str, Any]]) -> bool:
    body = json.dumps({"events": events}).encode()
    ts = str(int(time.time()))
    sig = hmac.new(_KEY.encode(), f"{ts}.".encode() + body, hashlib.sha256).hexdigest()
    req = urllib.request.Request(_URL + "/ingest", data=body, method="POST", headers={
        "Content-Type": "application/json", "X-Hub-Product": _PRODUCT, "X-Hub-Time": ts, "X-Hub-Signature": sig})
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return 200 <= r.status < 300
    except urllib.error.HTTPError as e:
        return e.code in (400, 401)        # bad data or key: drop, never retry forever
    except Exception:
        return False


def _flush() -> None:
    with _LOCK:
        if not _QUEUE.exists():
            return
        work = _QUEUE.with_suffix(".sending")
        if not work.exists():
            _QUEUE.replace(work)
    lines = [l for l in work.read_text(encoding="utf-8").splitlines() if l.strip()]
    events = []
    for l in lines:
        try:
            events.append(json.loads(l))
        except ValueError:
            pass
    for i in range(0, len(events), 200):
        if not _send(events[i:i + 200]):
            with _LOCK, _QUEUE.open("a", encoding="utf-8") as fh:   # put the rest back
                for ev in events[i:]:
                    fh.write(json.dumps(ev, ensure_ascii=False) + "\n")
            break
    work.unlink(missing_ok=True)


def _loop() -> None:
    while True:
        _WAKE.wait(30)
        _WAKE.clear()
        time.sleep(2)                       # gather a few events per request
        try:
            _flush()
        except Exception:
            pass


def _start() -> None:
    global _STARTED
    if not _STARTED:
        _STARTED = True
        threading.Thread(target=_loop, name="findiag-hub", daemon=True).start()


def beat_blueprint(get_email: Callable[[], Optional[str]]):
    """Flask blueprint with POST /hub/beat for heartbeat.js."""
    from flask import Blueprint, request
    bp = Blueprint("findiag_hub", __name__)

    @bp.route("/hub/beat", methods=["POST"])
    def beat():
        email = get_email()
        if email:
            data = request.get_json(silent=True) or {}
            ua = (request.headers.get("User-Agent") or "").lower()
            device = "phone" if any(k in ua for k in ("mobi", "android", "iphone", "ipad")) else "computer"
            heartbeat(email, page=str(data.get("page") or ""), device=device)
            if data.get("first"):
                _put({"type": "page_view", "email": email, "page": str(data.get("page") or "")[:200],
                      "device": device, "ip": _request_ip()})
        return ("", 204)

    return bp
