"""Pull payments from the one Razorpay account shared by all three products.

READ-ONLY use of the Razorpay API (it only lists plans, subscriptions,
invoices, customers and payments). Needs RAZORPAY_KEY_ID and
RAZORPAY_KEY_SECRET in the hub's own env file, put there by the owner.

Which product a payment belongs to:
  1. its subscription's plan, through the plan list in Team & access
  2. a "product" note on the payment/order (askmycfo | finain | personal365)
  3. the payment's description, also assignable in Team & access
  4. otherwise it shows as "Not matched yet" until someone assigns it.
"""
from __future__ import annotations

import base64
import json
import os
import time
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime
from typing import Any, Dict, Iterator, Optional

from . import db

API = "https://api.razorpay.com/v1"


class RazorpayError(RuntimeError):
    pass


def _auth() -> str:
    kid = os.environ.get("RAZORPAY_KEY_ID", "").strip()
    sec = os.environ.get("RAZORPAY_KEY_SECRET", "").strip()
    if not kid or not sec:
        raise RazorpayError("RAZORPAY_KEY_ID / RAZORPAY_KEY_SECRET are not set in hub.env")
    return "Basic " + base64.b64encode(f"{kid}:{sec}".encode()).decode()


def _get(path: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
    url = API + path + ("?" + urllib.parse.urlencode(params) if params else "")
    req = urllib.request.Request(url, headers={"Authorization": _auth(),
                                               "User-Agent": "findiag-hub/1"})
    for attempt in range(4):
        try:
            with urllib.request.urlopen(req, timeout=40) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            if e.code == 429 or e.code >= 500:
                time.sleep(2 * (attempt + 1))
                continue
            body = e.read().decode(errors="replace")[:300]
            raise RazorpayError(f"Razorpay said {e.code}: {body}")
        except urllib.error.URLError as e:
            if attempt == 3:
                raise RazorpayError(f"Could not reach Razorpay: {e.reason}")
            time.sleep(2)
    raise RazorpayError("Razorpay kept refusing (rate limit)")


def _pages(path: str, params: Optional[Dict[str, Any]] = None) -> Iterator[Dict[str, Any]]:
    skip = 0
    while True:
        p = dict(params or {}, count=100, skip=skip)
        items = _get(path, p).get("items") or []
        yield from items
        if len(items) < 100:
            return
        skip += 100


def guess_product(text: str) -> str:
    t = (text or "").lower().replace(" ", "")
    if "askmycfo" in t or "cfo" in t:
        return "askmycfo"
    if "finain" in t or "academy" in t or "course" in t:
        return "finain"
    if "personal365" in t or "p365" in t:
        return "personal365"
    return ""


def _note(notes: Any, *keys: str) -> str:
    if isinstance(notes, dict):
        for k in keys:
            v = notes.get(k)
            if v:
                return str(v)
    return ""


def _remember_key(c, key: str, label: str, guess: str, at: int) -> str:
    r = c.execute("SELECT product FROM plan_map WHERE match_key=?", (key,)).fetchone()
    if r is None:
        c.execute("INSERT INTO plan_map(match_key,label,product,guessed,seen_count,last_seen) "
                  "VALUES (?,?,?,?,1,?)", (key, label[:120], guess, 1 if guess else 0, at))
        return guess
    c.execute("UPDATE plan_map SET seen_count=seen_count+1, last_seen=MAX(last_seen,?), "
              "label=CASE WHEN label='' THEN ? ELSE label END WHERE match_key=?",
              (at, label[:120], key))
    return r["product"] or ""


def run(full: bool = False) -> Dict[str, int]:
    out = {"plans": 0, "subscriptions": 0, "payments": 0, "unmatched": 0}
    with db.session() as c:
        since_txt = db.get_setting(c, "razorpay_synced_to", "")
    if full or not since_txt:
        start = os.environ.get("RAZORPAY_FROM", "2024-01-01")
        frm = int(datetime.strptime(start, "%Y-%m-%d").replace(tzinfo=db.IST).timestamp())
    else:
        frm = int(since_txt) - 3 * 86400      # re-read 3 days: late captures/refunds
    to = db.now()

    plans: Dict[str, Dict[str, Any]] = {}
    for p in _pages("/plans"):
        item = p.get("item") or {}
        plans[p["id"]] = {"name": item.get("name") or p["id"], "amount": int(item.get("amount") or 0),
                          "period": p.get("period") or "", "interval": int(p.get("interval") or 1)}
    out["plans"] = len(plans)

    customers: Dict[str, str] = {}

    def customer_email(cid: str) -> str:
        if not cid:
            return ""
        if cid not in customers:
            try:
                customers[cid] = db.norm_email(_get(f"/customers/{cid}").get("email") or "")
            except RazorpayError:
                customers[cid] = ""
        return customers[cid]

    subs: Dict[str, Dict[str, Any]] = {}
    for s in _pages("/subscriptions"):
        subs[s["id"]] = s
    inv_sub: Dict[str, str] = {}
    for inv in _pages("/invoices", {"from": frm, "to": to}):
        if inv.get("payment_id") and inv.get("subscription_id"):
            inv_sub[inv["payment_id"]] = inv["subscription_id"]

    with db.session() as c:
        for pid_, p in plans.items():
            _remember_key(c, pid_, p["name"], guess_product(p["name"]), 0)
        for sid, s in subs.items():
            plan = plans.get(s.get("plan_id") or "", {})
            product = _remember_key(c, s.get("plan_id") or "", plan.get("name", ""),
                                    guess_product(plan.get("name", "")), 0) if s.get("plan_id") else ""
            product = product or _note(s.get("notes"), "product")
            if not product and _note(s.get("notes"), "plan_code"):
                product = "askmycfo"
            email = db.norm_email(_note(s.get("notes"), "user_email", "email")) \
                or customer_email(s.get("customer_id") or "")
            person = db.person_id(c, email) if email and not db.is_forgotten(c, email) else None
            c.execute("""INSERT INTO subscriptions(id,person_id,product,plan_id,status,amount_paise,
                         period,interval_n,current_end) VALUES (?,?,?,?,?,?,?,?,?)
                         ON CONFLICT(id) DO UPDATE SET person_id=COALESCE(excluded.person_id,subscriptions.person_id),
                         product=excluded.product, plan_id=excluded.plan_id, status=excluded.status,
                         amount_paise=excluded.amount_paise, period=excluded.period,
                         interval_n=excluded.interval_n, current_end=excluded.current_end""",
                      (sid, person, product, s.get("plan_id") or "", s.get("status") or "",
                       plan.get("amount", 0), plan.get("period", ""), plan.get("interval", 1),
                       int(s.get("current_end") or 0)))
            if person and product:
                db.membership(c, person, product, plan=plan.get("name", "")[:60],
                              status=s.get("status") or "", renews_at=int(s.get("current_end") or 0))
            out["subscriptions"] += 1

        for pay in _pages("/payments", {"from": frm, "to": to}):
            at = int(pay.get("created_at") or 0)
            sid = inv_sub.get(pay["id"], "")
            sub = subs.get(sid) or {}
            plan_id = sub.get("plan_id") or ""
            plan = plans.get(plan_id, {})
            if plan_id:
                key, label = plan_id, plan.get("name", plan_id)
            else:
                desc = (pay.get("description") or "").strip()[:60] or "(no description)"
                key, label = "desc:" + desc, desc
            product = _remember_key(c, key, label, guess_product(label), at)
            product = product or _note(pay.get("notes"), "product")
            if not product and (_note(pay.get("notes"), "plan_code") or _note(sub.get("notes"), "plan_code")):
                product = "askmycfo"
            if product not in db.PRODUCT_NAMES:
                product = ""
            email = db.norm_email(pay.get("email") or "") or db.norm_email(_note(pay.get("notes"), "user_email", "email"))
            if email and db.is_forgotten(c, email):
                email = ""
            person = db.person_id(c, email, at=at) if email else None
            status = pay.get("status") or ""
            refunded = int(pay.get("amount_refunded") or 0)
            if status == "refunded" or (refunded and refunded >= int(pay.get("amount") or 0)):
                status = "refunded"
            c.execute("""INSERT INTO payments(id,person_id,email,product,plan_id,plan_name,match_key,
                         subscription_id,amount_paise,refunded_paise,currency,status,method,created_at,source)
                         VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,'razorpay')
                         ON CONFLICT(id) DO UPDATE SET
                           person_id=COALESCE(excluded.person_id,payments.person_id),
                           email=CASE WHEN excluded.email<>'' THEN excluded.email ELSE payments.email END,
                           product=CASE WHEN excluded.product<>'' THEN excluded.product ELSE payments.product END,
                           plan_id=excluded.plan_id, plan_name=excluded.plan_name, match_key=excluded.match_key,
                           subscription_id=excluded.subscription_id, amount_paise=excluded.amount_paise,
                           refunded_paise=excluded.refunded_paise, status=excluded.status,
                           method=excluded.method, created_at=excluded.created_at, source='razorpay'""",
                      (pay["id"], person, email, product, plan_id, label, key, sid,
                       int(pay.get("amount") or 0), refunded, pay.get("currency") or "INR",
                       status, pay.get("method") or "", at))
            if person and product and status == "captured":
                db.membership(c, person, product)
            out["payments"] += 1
        out["unmatched"] = c.execute("SELECT COUNT(*) FROM payments WHERE product=''").fetchone()[0]
        db.set_setting(c, "razorpay_synced_to", str(to))
        db.set_setting(c, "razorpay_last_ok", str(db.now()))
    return out


def apply_mapping(c, match_key: str, product: str) -> int:
    """Owner assigned a plan/description to a product in Team & access."""
    c.execute("UPDATE plan_map SET product=?, guessed=0 WHERE match_key=?", (product, match_key))
    n = c.execute("UPDATE payments SET product=? WHERE match_key=? AND source='razorpay'",
                  (product, match_key)).rowcount
    c.execute("UPDATE subscriptions SET product=? WHERE plan_id=?", (product, match_key))
    if product:
        rows = c.execute("SELECT DISTINCT person_id FROM payments WHERE match_key=? AND person_id IS NOT NULL "
                         "AND status='captured'", (match_key,)).fetchall()
        for r in rows:
            db.membership(c, r["person_id"], product)
    return n
