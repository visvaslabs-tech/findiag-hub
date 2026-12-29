"""Bring AskMyCFO's users, sign-ins and payments into the hub.

Reads AskMyCFO's own files READ-ONLY; nothing in AskMyCFO is changed and its
code needs no change. Run every 10 minutes from cron (see INSTALL.md). Each
run notices new sign-ups and new sign-ins since the last run, so the hub
builds a sign-in history from now on.

Files read (folder from ASKMYCFO_DATA_DIR, default /var/www/askmycfo/shared/data):
  db/tables/user.json         users (falls back to user.json.bak)
  last_login.json, signups.json  older local sign-in / sign-up stores
  billing_state.sqlite3       Razorpay payments AskMyCFO has recorded
"""
from __future__ import annotations

import json
import os
import sqlite3
from pathlib import Path
from typing import Any, Dict, List

from . import db

PRODUCT = "askmycfo"


def amc_dir() -> Path:
    return Path(os.environ.get("ASKMYCFO_DATA_DIR") or "/var/www/askmycfo/shared/data")


def _read_json(p: Path) -> Any:
    for cand in (p, p.with_name(p.name + ".bak")):
        try:
            if cand.exists():
                return json.loads(cand.read_text(encoding="utf-8"))
        except (ValueError, OSError):
            continue
    return None


def _f(fields: Dict[str, Any], *names: str) -> Any:
    for n in names:
        for k in (n, n + "_Prod"):
            v = fields.get(k)
            if v not in (None, "", []):
                return v
    return None


def _truthy(v: Any) -> bool:
    return str(v).strip().lower() in ("1", "true", "yes", "checked", "y")


def load_users() -> List[Dict[str, Any]]:
    data = _read_json(amc_dir() / "db" / "tables" / "user.json") or {}
    recs = data.get("records") or {}
    if isinstance(recs, dict):
        recs = list(recs.values())
    return [r for r in recs if isinstance(r, dict)]


def run() -> Dict[str, int]:
    base = amc_dir()
    if not base.exists():
        raise FileNotFoundError(f"AskMyCFO data folder not found: {base}")
    users = load_users()
    last_logins = _read_json(base / "last_login.json") or {}
    signups = _read_json(base / "signups.json") or {}
    out = {"users": 0, "new_people": 0, "logins_added": 0, "signups_added": 0, "payments": 0}
    with db.session() as c:
        before = c.execute("SELECT COUNT(*) FROM people").fetchone()[0]
        for rec in users:
            f = rec.get("fields") or {}
            email = db.norm_email(str(_f(f, "email") or ""))
            if not email or "@" not in email or db.is_forgotten(c, email):
                continue
            first = str(_f(f, "first_name") or "").strip()
            last = str(_f(f, "last_name") or "").strip()
            name = (first + " " + last).strip()
            signed = (db.parse_time(_f(f, "Signed up on"))
                      or db.parse_time((signups.get(email) or {}).get("epoch"))
                      or db.parse_time(rec.get("createdTime"))
                      or db.parse_time(_f(f, "created time")))
            login = max(db.parse_time(_f(f, "Last login")),
                        db.parse_time((last_logins.get(email) or {}).get("epoch")))
            pid = db.person_id(c, email, name, signed)
            if not pid:
                continue
            out["users"] += 1
            plan = str(_f(f, "Subscription Plan") or "")
            cycle = str(_f(f, "Billing Cycle") or "")
            if plan and cycle:
                plan = f"{plan} ({cycle.lower()})"
            status = str(_f(f, "Subscription Status") or "")
            renews = db.parse_time(_f(f, "Subscription Current Period End"))
            prev = c.execute("SELECT last_login_at FROM memberships WHERE person_id=? AND product=?",
                             (pid, PRODUCT)).fetchone()
            db.membership(c, pid, PRODUCT, signed_up_at=signed, last_login_at=login,
                          plan=plan, status=status, renews_at=renews,
                          is_test=1 if _truthy(_f(f, "Test account")) else 0)
            if not _truthy(_f(f, "Test account")):
                c.execute("UPDATE memberships SET is_test=0 WHERE person_id=? AND product=?",
                          (pid, PRODUCT))
            if signed and db.add_event(c, pid, PRODUCT, "signup", signed):
                out["signups_added"] += 1
            if login and (not prev or login > (prev["last_login_at"] or 0)):
                if db.add_event(c, pid, PRODUCT, "login", login):
                    out["logins_added"] += 1
        out["new_people"] = c.execute("SELECT COUNT(*) FROM people").fetchone()[0] - before
        out["payments"] = _payments(c, base / "billing_state.sqlite3")
        c.execute("UPDATE products SET last_sync=? WHERE code=?", (db.now(), PRODUCT))
    return out


def _payments(c: sqlite3.Connection, path: Path) -> int:
    if not path.exists():
        return 0
    src = sqlite3.connect(f"file:{path}?mode=ro", uri=True, timeout=10)
    src.row_factory = sqlite3.Row
    try:
        rows = src.execute("SELECT * FROM billing_payments").fetchall()
    except sqlite3.Error:
        rows = []
    finally:
        src.close()
    n = 0
    for r in rows:
        email = db.norm_email(r["email"] or "")
        if email and db.is_forgotten(c, email):
            email = ""
        pid = db.person_id(c, email) if email else None
        status = (r["status"] or "").lower()
        at = int(r["paid_at"] or r["received_at"] or 0)
        c.execute("""INSERT INTO payments(id,person_id,email,product,plan_name,match_key,
                     subscription_id,amount_paise,currency,status,method,created_at,source)
                     VALUES (?,?,?,?,?,?,?,?,?,?,?,?, 'askmycfo')
                     ON CONFLICT(id) DO UPDATE SET
                       product=CASE WHEN payments.product='' THEN excluded.product ELSE payments.product END,
                       person_id=COALESCE(payments.person_id, excluded.person_id),
                       email=CASE WHEN payments.email='' THEN excluded.email ELSE payments.email END,
                       plan_name=CASE WHEN payments.plan_name='' THEN excluded.plan_name ELSE payments.plan_name END""",
                  (r["payment_id"], pid, email, PRODUCT, r["plan_code"] or "",
                   "", r["subscription_id"] or "", int(r["amount_paise"] or 0),
                   r["currency"] or "INR", status, r["method"] or "", at))
        n += 1
    return n
