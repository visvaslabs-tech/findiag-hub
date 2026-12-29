"""Numbers for the hub screens."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional, Tuple

from . import db

PERIODS = [("today", "Today"), ("7d", "7 days"), ("30d", "30 days"), ("year", "This year")]
PERIOD_LABEL = dict(PERIODS)


# ── formatting ──────────────────────────────────────────────────────────
def inr(paise: int, short: bool = False) -> str:
    rupees = (paise or 0) / 100
    neg = rupees < 0
    rupees = abs(rupees)
    if short and rupees >= 1e7:
        s = f"₹{rupees / 1e7:.2f} Cr"
    elif short and rupees >= 1e5:
        s = f"₹{rupees / 1e5:.2f} L"
    else:
        n = f"{rupees:.0f}"
        if len(n) > 3:
            head, tail = n[:-3], n[-3:]
            groups = []
            while len(head) > 2:
                groups.insert(0, head[-2:])
                head = head[:-2]
            if head:
                groups.insert(0, head)
            n = ",".join(groups) + "," + tail
        s = "₹" + n
    return ("−" if neg else "") + s


def count(n: int) -> str:
    return inr(int(n) * 100).lstrip("₹")


def minutes_label(m: int) -> str:
    m = int(m or 0)
    if m < 60:
        return f"{m} min"
    h, mm = divmod(m, 60)
    return f"{h} h {mm:02d} min" if h < 100 else f"{count(h)} h"


def when(ts: int) -> str:
    if not ts:
        return "—"
    d = datetime.fromtimestamp(ts, db.IST)
    today = datetime.now(db.IST).date()
    if d.date() == today:
        return "Today " + d.strftime("%H:%M")
    if d.date() == today - timedelta(days=1):
        return "Yesterday " + d.strftime("%H:%M")
    if d.year == today.year:
        return d.strftime("%d %b %H:%M")
    return d.strftime("%d %b %Y")


def date_label(ts: int) -> str:
    if not ts:
        return "—"
    return datetime.fromtimestamp(ts, db.IST).strftime("%d %b %Y")


def ago(ts: int) -> str:
    if not ts:
        return "never"
    s = db.now() - ts
    if s < 120:
        return "just now"
    if s < 3600:
        return f"{s // 60} minutes ago"
    if s < 86400 * 2:
        return f"{s // 3600} hours ago"
    return f"{s // 86400} days ago"


def delta(cur: float, prev: float) -> Tuple[str, str]:
    """('+12%', 'up'|'down'|'flat'|'new')."""
    if not prev:
        return ("Nothing in the previous period" if cur else "No change"), "none"
    ch = (cur - prev) / prev * 100
    if abs(ch) < 0.5:
        return "0%", "flat"
    return (f"+{ch:.0f}%" if ch > 0 else f"−{abs(ch):.0f}%"), ("up" if ch > 0 else "down")


# ── periods ─────────────────────────────────────────────────────────────
def period_range(period: str) -> Tuple[int, int, int, int]:
    """(start, end, prev_start, prev_end) as epoch seconds, India time."""
    now = datetime.now(db.IST)
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    if period == "today":
        start = midnight
    elif period == "7d":
        start = midnight - timedelta(days=6)
    elif period == "year":
        fy = now.year if now.month >= 4 else now.year - 1
        start = midnight.replace(year=fy, month=4, day=1)
    else:
        start = midnight - timedelta(days=29)
    s, e = int(start.timestamp()), int(now.timestamp())
    length = e - s
    if period == "year":
        ps = int(start.replace(year=start.year - 1).timestamp())
        return s, e, ps, ps + length
    return s, e, s - length, s


def _pf(product: str, col: str = "product") -> Tuple[str, tuple]:
    if product and product in db.PRODUCT_NAMES:
        return f" AND {col}=?", (product,)
    return "", ()


def _not_test(alias: str = "m") -> str:
    return f" AND COALESCE({alias}.is_test,0)=0"


def test_people(c) -> set:
    return {r[0] for r in c.execute("SELECT DISTINCT person_id FROM memberships WHERE is_test=1")}


# ── building blocks ─────────────────────────────────────────────────────
def net_revenue(c, s: int, e: int, product: str = "") -> int:
    f, a = _pf(product)
    r = c.execute(f"""SELECT COALESCE(SUM(amount_paise-refunded_paise),0) FROM payments
                      WHERE status IN ('captured','refunded') AND created_at>=? AND created_at<?{f}""",
                  (s, e, *a)).fetchone()
    return int(r[0] or 0)


def signups(c, s: int, e: int, product: str = "") -> int:
    f, a = _pf(product, "m.product")
    return c.execute(f"""SELECT COUNT(*) FROM memberships m WHERE signed_up_at>=? AND signed_up_at<?
                         {f}{_not_test()}""", (s, e, *a)).fetchone()[0]


def active_people(c, s: int, e: int, product: str = "") -> int:
    f, a = _pf(product)
    d1, d2 = db.day_of(s), db.day_of(e)
    tp = test_people(c)
    ids = {r[0] for r in c.execute(f"SELECT DISTINCT person_id FROM events WHERE type IN ('login','signup') "
                                   f"AND at>=? AND at<?{f}", (s, e, *a))}
    ids |= {r[0] for r in c.execute(f"SELECT DISTINCT person_id FROM activity_daily WHERE day>=? AND day<=?{f}",
                                    (d1, d2, *a))}
    ids |= {r[0] for r in c.execute(f"SELECT person_id FROM memberships WHERE last_seen_at>=? AND last_seen_at<?{f}",
                                    (s, e, *a))}
    return len(ids - tp)


def logins(c, s: int, e: int, product: str = "") -> int:
    f, a = _pf(product)
    return c.execute(f"SELECT COUNT(*) FROM events WHERE type='login' AND at>=? AND at<?{f}",
                     (s, e, *a)).fetchone()[0]


def minutes(c, s: int, e: int, product: str = "") -> int:
    f, a = _pf(product)
    return int(c.execute(f"SELECT COALESCE(SUM(minutes),0) FROM activity_daily WHERE day>=? AND day<=?{f}",
                         (db.day_of(s), db.day_of(e), *a)).fetchone()[0] or 0)


def visitors(c, s: int, e: int, product: str = "") -> Optional[int]:
    f, a = _pf(product)
    r = c.execute(f"SELECT COUNT(*), COALESCE(SUM(visitors),0) FROM ga_daily WHERE day>=? AND day<=?{f}",
                  (db.day_of(s), db.day_of(e), *a)).fetchone()
    return int(r[1]) if r[0] else None


def first_payment_people(c, s: int, e: int, product: str = "") -> int:
    f, a = _pf(product)
    return c.execute(f"""SELECT COUNT(*) FROM (SELECT person_id, product, MIN(created_at) AS first
                         FROM payments WHERE status IN ('captured','refunded') AND person_id IS NOT NULL{f}
                         GROUP BY person_id{', product' if product else ''})
                         WHERE first>=? AND first<?""", (*a, s, e)).fetchone()[0]


def paying_ids(c, product: str = "") -> set:
    f, a = _pf(product)
    since = db.now() - 35 * 86400
    ids = {r[0] for r in c.execute(f"SELECT DISTINCT person_id FROM subscriptions WHERE person_id IS NOT NULL "
                                   f"AND status IN ('active','authenticated'){f}", a)}
    ids |= {r[0] for r in c.execute(f"SELECT DISTINCT person_id FROM payments WHERE person_id IS NOT NULL "
                                    f"AND status='captured' AND created_at>=?{f}", (since, *a))}
    ids |= {r[0] for r in c.execute(f"SELECT DISTINCT person_id FROM memberships WHERE lower(status)='active'"
                                    f"{f}{_not_test('memberships')}", a)}
    return ids - test_people(c)


def months_back(n: int) -> List[Tuple[str, int, int]]:
    now = datetime.now(db.IST)
    first = now.replace(day=1, hour=0, minute=0, second=0, microsecond=0)
    out = []
    for i in range(n - 1, -1, -1):
        y, m = first.year, first.month - i
        while m <= 0:
            m += 12
            y -= 1
        s = first.replace(year=y, month=m)
        ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
        e = first.replace(year=ny, month=nm)
        out.append((s.strftime("%b"), int(s.timestamp()), int(e.timestamp())))
    return out


def revenue_by_month(c, n: int = 6, product: str = "") -> List[Dict[str, Any]]:
    rows = []
    for label, s, e in months_back(n):
        per = {code: net_revenue(c, s, e, code) for code in db.PRODUCT_NAMES}
        if product:
            per = {k: (v if k == product else 0) for k, v in per.items()}
        unmatched = net_revenue(c, s, e) - sum(net_revenue(c, s, e, k) for k in db.PRODUCT_NAMES) if not product else 0
        rows.append({"label": label, "per": per, "unmatched": unmatched,
                     "total": sum(per.values()) + unmatched, "start": s})
    top = max([r["total"] for r in rows] + [1])
    for r in rows:
        r["h"] = round(r["total"] / top * 100, 1)
        r["total_label"] = inr(r["total"], short=True) if r["total"] else "₹0"
    return rows


# ── screens ─────────────────────────────────────────────────────────────
def home(c, product: str, period: str, can_see_revenue: bool) -> Dict[str, Any]:
    s, e, ps, pe = period_range(period)
    k = []
    if can_see_revenue:
        cur, prev = net_revenue(c, s, e, product), net_revenue(c, ps, pe, product)
        k.append(("Revenue", inr(cur, short=True), delta(cur, prev), "/revenue"))
    for label, fn, href in (("Sign-ups", signups, "/users"), ("Active users", active_people, "/users"),
                            ("Sign-ins", logins, "/users")):
        cur, prev = fn(c, s, e, product), fn(c, ps, pe, product)
        k.append((label, count(cur), delta(cur, prev), href))
    cur, prev = minutes(c, s, e, product), minutes(c, ps, pe, product)
    k.append(("Time spent", minutes_label(cur), delta(cur, prev), "/users"))
    kpis = [{"label": a, "value": b, "delta": d[0], "dir": d[1], "href": h} for a, b, d, h in k]

    vis = visitors(c, s, e, product)
    su = signups(c, s, e, product)
    paid = first_payment_people(c, s, e, product)
    top = max(vis or 0, su, paid, 1)
    funnel = [
        {"label": "Website visitors", "value": count(vis) if vis is not None else "Not connected",
         "w": (vis or 0) / top * 100, "note": "From Google Analytics" if vis is not None
         else "Connect Google Analytics on Website traffic"},
        {"label": "Signed up", "value": count(su), "w": su / top * 100,
         "note": (f"{su / vis * 100:.1f}% of visitors" if vis else "New accounts in this period")},
        {"label": "Paid for the first time", "value": count(paid), "w": paid / top * 100,
         "note": (f"{paid / su * 100:.1f}% of sign-ups" if su else "First payment in this period")},
    ]
    return {"kpis": kpis, "funnel": funnel,
            "months": revenue_by_month(c, 6, product) if can_see_revenue else [],
            "activity": latest_activity(c, product, 10, can_see_revenue),
            "attention": attention(c, product, can_see_revenue)}


def latest_activity(c, product: str, limit: int, can_see_revenue: bool) -> List[Dict[str, Any]]:
    f, a = _pf(product, "e.product")
    tp = test_people(c)
    rows = []
    for r in c.execute(f"""SELECT e.type, e.at, e.product, p.id AS pid, p.name, p.email FROM events e
                           JOIN people p ON p.id=e.person_id WHERE e.type IN ('signup','login'){f}
                           ORDER BY e.at DESC LIMIT ?""", (*a, limit * 3)):
        if r["pid"] in tp:
            continue
        rows.append({"at": r["at"], "product": r["product"], "pid": r["pid"],
                     "who": r["name"] or r["email"], "email": r["email"],
                     "what": "Signed up" if r["type"] == "signup" else "Signed in", "kind": r["type"]})
    if can_see_revenue:
        f2, a2 = _pf(product, "y.product")
        for r in c.execute(f"""SELECT y.*, p.name, p.id AS pid FROM payments y LEFT JOIN people p ON p.id=y.person_id
                               WHERE y.status IN ('captured','failed','refunded'){f2}
                               ORDER BY y.created_at DESC LIMIT ?""", (*a2, limit)):
            what = {"captured": "Paid", "failed": "Payment failed", "refunded": "Refunded"}[r["status"]]
            rows.append({"at": r["created_at"], "product": r["product"], "pid": r["pid"],
                         "who": r["name"] or r["email"] or "Unknown payer", "email": r["email"],
                         "what": f"{what} {inr(r['amount_paise'])}", "kind": r["status"]})
    rows.sort(key=lambda x: x["at"], reverse=True)
    return rows[:limit]


def attention(c, product: str, can_see_revenue: bool) -> List[Dict[str, Any]]:
    f, a = _pf(product)
    now = db.now()
    out = []
    if can_see_revenue:
        failed = c.execute(f"""SELECT COUNT(*) FROM payments f WHERE status='failed' AND created_at>=?{f}
                               AND f.person_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM payments g
                               WHERE g.person_id=f.person_id AND g.status='captured' AND g.created_at>f.created_at)""",
                           (now - 30 * 86400, *a)).fetchone()[0]
        out.append({"label": "Failed payments, not paid since", "value": failed, "href": "/revenue?status=failed",
                    "tone": "bad" if failed else "ok"})
    inactive = len(inactive_paying(c, product))
    out.append({"label": "Paying but not seen for 30 days", "value": inactive, "href": "/users?filter=inactive",
                "tone": "warn" if inactive else "ok"})
    unpaid = len(signed_not_paid(c, product, 30))
    out.append({"label": "Signed up in 30 days, not paid", "value": unpaid, "href": "/users?filter=never_paid",
                "tone": "info"})
    ren = c.execute(f"""SELECT COUNT(*) FROM memberships WHERE renews_at>=? AND renews_at<?{f}{_not_test('memberships')}""",
                    (now, now + 7 * 86400, *a)).fetchone()[0]
    out.append({"label": "Renewals due in 7 days", "value": ren, "href": "/users?filter=renewing", "tone": "info"})
    return out


def last_seen_map(c, product: str = "") -> Dict[int, int]:
    f, a = _pf(product)
    out: Dict[int, int] = {}
    for r in c.execute(f"SELECT person_id, MAX(MAX(last_seen_at), MAX(last_login_at)) FROM memberships "
                       f"WHERE 1=1{f} GROUP BY person_id", a):
        out[r[0]] = r[1] or 0
    return out


def inactive_paying(c, product: str = "") -> set:
    seen = last_seen_map(c, product)
    cutoff = db.now() - 30 * 86400
    return {p for p in paying_ids(c, product) if seen.get(p, 0) < cutoff}


def signed_not_paid(c, product: str = "", days: int = 0) -> set:
    f, a = _pf(product, "m.product")
    cond = " AND m.signed_up_at>=?" if days else ""
    args = (db.now() - days * 86400,) if days else ()
    ids = {r[0] for r in c.execute(f"SELECT person_id FROM memberships m WHERE 1=1{f}{cond}{_not_test()}",
                                   (*a, *args))}
    paid = {r[0] for r in c.execute("SELECT DISTINCT person_id FROM payments WHERE status IN ('captured','refunded') "
                                    "AND person_id IS NOT NULL")}
    return ids - paid - paying_ids(c)


# ── revenue ─────────────────────────────────────────────────────────────
def mrr(c, product: str = "") -> int:
    f, a = _pf(product)
    total = 0.0
    for r in c.execute(f"SELECT amount_paise, period, interval_n FROM subscriptions "
                       f"WHERE status IN ('active','authenticated'){f}", a):
        n = max(int(r["interval_n"] or 1), 1)
        per = {"monthly": 1, "yearly": 12, "weekly": 12 / 52, "daily": 1 / 30}.get(r["period"] or "monthly", 1) * n
        total += (r["amount_paise"] or 0) / per
    return int(total)


def revenue(c, product: str, period: str) -> Dict[str, Any]:
    s, e, ps, pe = period_range(period)
    f, a = _pf(product)
    cur, prev = net_revenue(c, s, e, product), net_revenue(c, ps, pe, product)
    renewals = c.execute(f"""SELECT COUNT(*) FROM payments p WHERE status='captured' AND created_at>=? AND created_at<?
                             AND subscription_id<>''{f} AND EXISTS (SELECT 1 FROM payments q WHERE
                             q.subscription_id=p.subscription_id AND q.status='captured' AND q.created_at<p.created_at)""",
                         (s, e, *a)).fetchone()[0]
    failed = c.execute(f"SELECT COUNT(*), COALESCE(SUM(amount_paise),0) FROM payments WHERE status='failed' "
                       f"AND created_at>=? AND created_at<?{f}", (s, e, *a)).fetchone()
    refunds = c.execute(f"SELECT COUNT(*), COALESCE(SUM(refunded_paise),0) FROM payments WHERE refunded_paise>0 "
                        f"AND created_at>=? AND created_at<?{f}", (s, e, *a)).fetchone()
    newpay = first_payment_people(c, s, e, product)
    d = delta(cur, prev)
    kpis = [
        {"label": "Revenue", "value": inr(cur), "note": d[0] + ("" if d[1] == "none" else " vs previous period"), "dir": d[1]},
        {"label": "Monthly recurring", "value": inr(mrr(c, product)), "note": "Active subscriptions, per month"},
        {"label": "Renewals", "value": count(renewals), "note": "Repeat subscription payments"},
        {"label": "New paying customers", "value": count(newpay), "note": "First payment in this period"},
        {"label": "Failed payments", "value": inr(failed[1]), "note": f"{failed[0]} payments", "tone": "bad" if failed[0] else ""},
        {"label": "Refunds", "value": inr(refunds[1]), "note": f"{refunds[0]} payments"},
    ]
    months = months_back(6)
    table = []
    for code, name in db.PRODUCT_NAMES.items():
        if product and code != product:
            continue
        vals = [net_revenue(c, ms, me, code) for _, ms, me in months]
        table.append({"code": code, "name": name, "vals": vals, "total": sum(vals)})
    if not product:
        vals = []
        for _, ms, me in months:
            vals.append(net_revenue(c, ms, me) - sum(net_revenue(c, ms, me, k) for k in db.PRODUCT_NAMES))
        if any(vals):
            table.append({"code": "", "name": "Not matched yet", "vals": vals, "total": sum(vals)})
    totals = [sum(r["vals"][i] for r in table) for i in range(len(months))]
    plans = c.execute(f"""SELECT COALESCE(NULLIF(plan_name,''),'(no plan)') AS plan, product,
                          COUNT(*) AS n, COUNT(DISTINCT person_id) AS people,
                          COALESCE(SUM(amount_paise-refunded_paise),0) AS net
                          FROM payments WHERE status IN ('captured','refunded') AND created_at>=? AND created_at<?{f}
                          GROUP BY plan, product ORDER BY net DESC LIMIT 20""", (s, e, *a)).fetchall()
    return {"kpis": kpis, "months": [m[0] for m in months], "table": table, "totals": totals,
            "plans": [dict(r) for r in plans], "range": (s, e)}


def payments_list(c, product: str, status: str, s: int, e: int, page: int, per: int = 25,
                  q: str = "") -> Tuple[List[Dict[str, Any]], int]:
    f, a = _pf(product, "y.product")
    cond, args = f, list(a)
    if status in ("captured", "failed", "refunded", "authorized"):
        cond += " AND y.status=?"
        args.append(status)
    if status == "unmatched":
        cond += " AND y.product=''"
    if q:
        cond += " AND (y.email LIKE ? OR p.name LIKE ? OR y.id LIKE ?)"
        args += [f"%{q}%"] * 3
    base = f"FROM payments y LEFT JOIN people p ON p.id=y.person_id WHERE y.created_at>=? AND y.created_at<?{cond}"
    total = c.execute(f"SELECT COUNT(*) {base}", (s, e, *args)).fetchone()[0]
    rows = c.execute(f"SELECT y.*, p.name {base} ORDER BY y.created_at DESC LIMIT ? OFFSET ?",
                     (s, e, *args, per, max(page - 1, 0) * per)).fetchall()
    return [dict(r) for r in rows], total


# ── users ───────────────────────────────────────────────────────────────
def people_rows(c, product: str = "") -> List[Dict[str, Any]]:
    tp = test_people(c)
    mem: Dict[int, List[Dict[str, Any]]] = {}
    for r in c.execute("SELECT * FROM memberships"):
        mem.setdefault(r["person_id"], []).append(dict(r))
    paid: Dict[int, int] = {}
    for r in c.execute("SELECT person_id, SUM(amount_paise-refunded_paise) FROM payments "
                       "WHERE status IN ('captured','refunded') AND person_id IS NOT NULL GROUP BY person_id"):
        paid[r[0]] = int(r[1] or 0)
    failed = {r[0] for r in c.execute("SELECT DISTINCT person_id FROM payments f WHERE status='failed' AND created_at>=? "
                                      "AND NOT EXISTS (SELECT 1 FROM payments g WHERE g.person_id=f.person_id "
                                      "AND g.status='captured' AND g.created_at>f.created_at)", (db.now() - 30 * 86400,))}
    mins: Dict[int, int] = {}
    for r in c.execute("SELECT person_id, SUM(minutes) FROM activity_daily WHERE day>=? GROUP BY person_id",
                       (db.day_of(db.now() - 29 * 86400),)):
        mins[r[0]] = int(r[1] or 0)
    paying = paying_ids(c)
    now = db.now()
    out = []
    for r in c.execute("SELECT * FROM people ORDER BY first_seen DESC"):
        pid = r["id"]
        if pid in tp:
            continue
        ms = mem.get(pid, [])
        if product and not any(m["product"] == product for m in ms):
            continue
        signed = min([m["signed_up_at"] for m in ms if m["signed_up_at"]] or [r["first_seen"] or 0])
        seen = max([max(m["last_seen_at"] or 0, m["last_login_at"] or 0) for m in ms] or [0])
        renews = min([m["renews_at"] for m in ms if (m["renews_at"] or 0) >= now] or [0])
        is_paying = pid in paying
        if pid in failed:
            status, tone = "Payment failed", "bad"
        elif is_paying and seen < now - 30 * 86400:
            status, tone = "Paying, inactive", "warn"
        elif is_paying:
            status, tone = "Paying", "ok"
        elif paid.get(pid):
            status, tone = "Paid before", "muted"
        else:
            status, tone = "Not paid", "muted"
        out.append({"id": pid, "name": r["name"], "email": r["email"], "city": r["city"],
                    "products": sorted({m["product"] for m in ms} | set()),
                    "signed": signed, "seen": seen, "minutes": mins.get(pid, 0),
                    "paid": paid.get(pid, 0), "paying": is_paying, "failed": pid in failed,
                    "status": status, "tone": tone, "renews": renews})
    return out


def filter_people(rows: List[Dict[str, Any]], flt: str, q: str) -> List[Dict[str, Any]]:
    now = db.now()
    if q:
        ql = q.lower()
        rows = [r for r in rows if ql in (r["email"] or "").lower() or ql in (r["name"] or "").lower()]
    if flt == "paying":
        rows = [r for r in rows if r["paying"]]
    elif flt == "never_paid":
        rows = [r for r in rows if not r["paid"] and not r["paying"]]
    elif flt == "inactive":
        rows = [r for r in rows if r["paying"] and r["seen"] < now - 30 * 86400]
    elif flt == "failed":
        rows = [r for r in rows if r["failed"]]
    elif flt == "multi":
        rows = [r for r in rows if len(r["products"]) > 1]
    elif flt == "renewing":
        rows = [r for r in rows if r["renews"] and r["renews"] < now + 7 * 86400]
    return rows


def person(c, pid: int, can_see_revenue: bool) -> Optional[Dict[str, Any]]:
    p = c.execute("SELECT * FROM people WHERE id=?", (pid,)).fetchone()
    if not p:
        return None
    mem = {r["product"]: dict(r) for r in c.execute("SELECT * FROM memberships WHERE person_id=?", (pid,))}
    pays = [dict(r) for r in c.execute("SELECT * FROM payments WHERE person_id=? ORDER BY created_at DESC", (pid,))]
    cards = []
    for code, name in db.PRODUCT_NAMES.items():
        m = mem.get(code)
        if not m:
            cards.append({"code": code, "name": name, "member": False})
            continue
        logins_n = c.execute("SELECT COUNT(*) FROM events WHERE person_id=? AND product=? AND type='login'",
                             (pid, code)).fetchone()[0]
        mins = c.execute("SELECT COALESCE(SUM(minutes),0) FROM activity_daily WHERE person_id=? AND product=? AND day>=?",
                         (pid, code, db.day_of(db.now() - 29 * 86400))).fetchone()[0]
        paid = sum(x["amount_paise"] - x["refunded_paise"] for x in pays
                   if x["product"] == code and x["status"] in ("captured", "refunded"))
        cards.append({"code": code, "name": name, "member": True, "signed": m["signed_up_at"],
                      "seen": max(m["last_seen_at"] or 0, m["last_login_at"] or 0), "plan": m["plan"],
                      "status": m["status"], "renews": m["renews_at"], "logins": logins_n,
                      "minutes": int(mins or 0), "paid": paid, "test": m["is_test"]})
    timeline = []
    for r in c.execute("SELECT * FROM events WHERE person_id=? ORDER BY at DESC LIMIT 60", (pid,)):
        timeline.append({"at": r["at"], "product": r["product"],
                         "what": {"signup": "Signed up", "login": "Signed in", "logout": "Signed out"}.get(r["type"], r["type"])})
    if can_see_revenue:
        for x in pays[:30]:
            what = {"captured": "Paid", "failed": "Payment failed", "refunded": "Refunded",
                    "authorized": "Payment started"}.get(x["status"], x["status"])
            timeline.append({"at": x["created_at"], "product": x["product"],
                             "what": f"{what} {inr(x['amount_paise'])}" + (f" · {x['plan_name']}" if x["plan_name"] else "")})
    timeline.sort(key=lambda t: t["at"], reverse=True)
    days = []
    today = datetime.now(db.IST).date()
    daymap: Dict[str, Dict[str, int]] = {}
    for r in c.execute("SELECT day, product, minutes FROM activity_daily WHERE person_id=? AND day>=?",
                       (pid, (today - timedelta(days=13)).isoformat())):
        daymap.setdefault(r["day"], {})[r["product"]] = r["minutes"]
    for i in range(13, -1, -1):
        d = today - timedelta(days=i)
        per = daymap.get(d.isoformat(), {})
        days.append({"label": d.strftime("%d"), "per": per, "total": sum(per.values())})
    top = max([d["total"] for d in days] + [1])
    for d in days:
        d["h"] = d["total"] / top * 100
    total_paid = sum(x["amount_paise"] - x["refunded_paise"] for x in pays if x["status"] in ("captured", "refunded"))
    return {"p": dict(p), "cards": cards, "payments": pays if can_see_revenue else [], "timeline": timeline[:60],
            "days": days, "total_paid": total_paid,
            "logins": c.execute("SELECT COUNT(*) FROM events WHERE person_id=? AND type='login'", (pid,)).fetchone()[0],
            "minutes30": sum(cd.get("minutes", 0) for cd in cards),
            "n_products": sum(1 for cd in cards if cd["member"])}


def person_export(c, pid: int) -> Dict[str, Any]:
    p = c.execute("SELECT * FROM people WHERE id=?", (pid,)).fetchone()
    if not p:
        return {}
    q = lambda sql: [dict(r) for r in c.execute(sql, (pid,))]
    return {"person": dict(p),
            "products": q("SELECT * FROM memberships WHERE person_id=?"),
            "events": q("SELECT product,type,at FROM events WHERE person_id=? ORDER BY at"),
            "activity_by_day": q("SELECT product,day,minutes,page_views FROM activity_daily WHERE person_id=? ORDER BY day"),
            "payments": q("SELECT id,product,plan_name,amount_paise,refunded_paise,currency,status,method,created_at "
                          "FROM payments WHERE person_id=? ORDER BY created_at"),
            "note": "Everything the Findiag hub holds about this person. Times are unix seconds; amounts in paise."}


# ── products ────────────────────────────────────────────────────────────
def products(c, can_see_revenue: bool) -> List[Dict[str, Any]]:
    s, e, ps, pe = period_range("30d")
    out = []
    for r in c.execute("SELECT * FROM products ORDER BY rowid"):
        code = r["code"]
        f, a = _pf(code)
        members = c.execute(f"SELECT COUNT(*) FROM memberships m WHERE 1=1{f}{_not_test()}", a).fetchone()[0]
        su, act = signups(c, s, e, code), active_people(c, s, e, code)
        rev = net_revenue(c, s, e, code) if can_see_revenue else None
        pay = len(paying_ids(c, code))
        mins = minutes(c, s, e, code)
        lg = logins(c, s, e, code)
        plans_n = c.execute("SELECT COUNT(*) FROM plan_map WHERE product=?", (code,)).fetchone()[0]
        last_pay = c.execute("SELECT MAX(created_at) FROM payments WHERE product=?", (code,)).fetchone()[0] or 0
        ga_rows = c.execute("SELECT COUNT(*), MAX(day) FROM ga_daily WHERE product=?", (code,)).fetchone()
        vis = visitors(c, s, e, code)
        out.append({**dict(r), "members": members, "signups": su, "active": act, "revenue": rev,
                    "paying": pay, "minutes": mins, "logins": lg, "plans": plans_n, "last_pay": last_pay,
                    "ga_days": ga_rows[0], "ga_last": ga_rows[1], "visitors": vis,
                    "conv": (su / vis * 100) if vis else None,
                    "arpu": (rev / pay) if (rev and pay) else None})
    return out


# ── traffic ─────────────────────────────────────────────────────────────
def traffic(c, product: str) -> Dict[str, Any]:
    f, a = _pf(product)
    s, e, ps, pe = period_range("30d")
    d1, d2, p1, p2 = db.day_of(s), db.day_of(e), db.day_of(ps), db.day_of(pe - 1)
    def sums(x, y):
        return c.execute(f"SELECT COALESCE(SUM(visitors),0), COALESCE(SUM(new_users),0), COALESCE(SUM(sessions),0), "
                         f"COALESCE(SUM(engaged_seconds),0) FROM ga_daily WHERE day>=? AND day<=?{f}", (x, y, *a)).fetchone()
    cur, prev = sums(d1, d2), sums(p1, p2)
    kp = []
    for i, label in ((0, "Visitors"), (1, "New visitors"), (2, "Visits")):
        dd = delta(cur[i], prev[i])
        kp.append({"label": label, "value": count(cur[i]), "delta": dd[0], "dir": dd[1]})
    avg = (cur[3] / cur[0]) if cur[0] else 0
    kp.append({"label": "Time per visitor", "value": f"{int(avg // 60)}m {int(avg % 60):02d}s", "delta": "", "dir": "flat"})
    su = signups(c, s, e, product)
    kp.append({"label": "Visitors who signed up", "value": f"{su / cur[0] * 100:.1f}%" if cur[0] else "—",
               "delta": f"{su} sign-ups", "dir": "flat"})
    weeks = []
    today = datetime.now(db.IST).date()
    start = today - timedelta(days=today.weekday() + 7 * 11)
    for w in range(12):
        ws = start + timedelta(days=7 * w)
        we = ws + timedelta(days=6)
        per = {}
        for code in db.PRODUCT_NAMES:
            if product and code != product:
                continue
            per[code] = c.execute("SELECT COALESCE(SUM(visitors),0) FROM ga_daily WHERE product=? AND day>=? AND day<=?",
                                  (code, ws.isoformat(), we.isoformat())).fetchone()[0]
        weeks.append({"label": ws.strftime("%d %b"), "per": per, "total": sum(per.values())})
    top = max([w["total"] for w in weeks] + [1])
    for w in weeks:
        w["h"] = w["total"] / top * 100

    def breakdown(kind: str, limit: int) -> List[Dict[str, Any]]:
        return [dict(r) for r in c.execute(
            f"SELECT label, SUM(visitors) AS visitors, SUM(sessions) AS sessions, SUM(views) AS views FROM ga_breakdown "
            f"WHERE kind=? AND days=30{f} GROUP BY label ORDER BY {'views' if kind == 'page' else 'visitors'} DESC LIMIT ?",
            (kind, *a, limit))]
    channels = breakdown("channel", 10)
    # sign-ups and revenue by where people came from (products send `source`)
    src = {}
    for r in c.execute(f"SELECT m.source, m.person_id FROM memberships m WHERE m.signed_up_at>=?{_pf(product, 'm.product')[0]}"
                       f"{_not_test()}", (s, *_pf(product, 'm.product')[1])):
        ch = channel_of(r["source"])
        src.setdefault(ch, set()).add(r["person_id"])
    paid_people = {r[0]: r[1] for r in c.execute(
        f"SELECT person_id, SUM(amount_paise-refunded_paise) FROM payments WHERE status IN ('captured','refunded') "
        f"AND person_id IS NOT NULL{f} GROUP BY person_id", a)}
    names = {ch["label"] for ch in channels} | set(src)
    rows = []
    for name in names:
        g = next((ch for ch in channels if ch["label"] == name), {"visitors": 0, "sessions": 0})
        ppl = src.get(name, set())
        payers = [p for p in ppl if p in paid_people]
        rows.append({"label": name, "visitors": g["visitors"] or 0, "signups": len(ppl), "paid": len(payers),
                     "revenue": sum(paid_people[p] for p in payers)})
    rows.sort(key=lambda r: (r["visitors"], r["signups"]), reverse=True)
    devices = breakdown("device", 5)
    dev_total = sum(d["visitors"] or 0 for d in devices) or 1
    for d in devices:
        d["pct"] = (d["visitors"] or 0) / dev_total * 100
    # whole world: visitors per country (GA) with the hub's own sign-ups and payments per country
    tp = test_people(c)
    pcc = {r[0]: (r[1] or "").upper() for r in c.execute("SELECT id, cc FROM people")}
    su_cc, pay_cc, rev_cc = defaultdict(int), defaultdict(set), defaultdict(int)
    for r in c.execute(f"SELECT person_id FROM memberships m WHERE signed_up_at>=?{_pf(product, 'm.product')[0]}"
                       f"{_not_test()}", (s, *_pf(product, 'm.product')[1])):
        if pcc.get(r[0]):
            su_cc[pcc[r[0]]] += 1
    for pid_, amt in paid_people.items():
        if pid_ in tp or not pcc.get(pid_):
            continue
        pay_cc[pcc[pid_]].add(pid_)
        rev_cc[pcc[pid_]] += amt
    countries = []
    for r in breakdown("country", 250):
        cc, _, name = (r["label"] or "|").partition("|")
        countries.append({"cc": cc.upper(), "label": name or cc, "visitors": r["visitors"] or 0,
                          "sessions": r["sessions"] or 0, "signups": su_cc.get(cc.upper(), 0),
                          "paid": len(pay_cc.get(cc.upper(), ())), "revenue": rev_cc.get(cc.upper(), 0)})
    vis_total = sum(x["visitors"] for x in countries) or 1
    for x in countries:
        x["share"] = x["visitors"] / vis_total * 100
    continents = breakdown("continent", 10)
    last = int(db.get_setting(c, "ga_last_ok", "0") or 0)
    return {"countries": countries, "continents": continents, "n_countries": len(countries),
            "kpis": kp, "weeks": weeks, "sources": rows[:10], "pages": breakdown("page", 10),
            "cities": breakdown("city", 10), "devices": devices, "last": last,
            "has_data": c.execute(f"SELECT COUNT(*) FROM ga_daily WHERE 1=1{f}", a).fetchone()[0] > 0}


def channel_of(source: str) -> str:
    """Map a product's sign-up `source` (utm source/medium or referrer host) to
    Google Analytics' channel names, so the two can sit in one table."""
    s = (source or "").lower()
    if not s or s in ("direct", "(direct)", "none"):
        return "Direct"
    if any(k in s for k in ("cpc", "ppc", "paid", "gclid", "ads")):
        return "Paid Search" if "google" in s or "gclid" in s or "bing" in s else "Paid Social"
    if any(k in s for k in ("google", "bing", "duckduckgo", "yahoo")):
        return "Organic Search"
    if any(k in s for k in ("linkedin", "instagram", "facebook", "fb", "twitter", "x.com", "t.co", "youtube", "whatsapp")):
        return "Organic Social"
    if "mail" in s or "newsletter" in s:
        return "Email"
    return "Referral"
