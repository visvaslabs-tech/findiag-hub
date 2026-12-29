"""Data behind the charts and maps."""
from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timedelta
from typing import Any, Dict, List, Tuple

from . import db, geo
from .metrics import _pf, months_back, net_revenue, test_people

WEEKDAYS = ["Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun"]


def buckets(period: str) -> List[Tuple[str, int, int]]:
    """Time slots for trend charts: days, or weeks for 'year'."""
    now = datetime.now(db.IST)
    mid = now.replace(hour=0, minute=0, second=0, microsecond=0)
    out = []
    if period == "year":
        fy = now.year if now.month >= 4 else now.year - 1
        s = mid.replace(year=fy, month=4, day=1)
        s -= timedelta(days=s.weekday())
        while s <= now:
            e = s + timedelta(days=7)
            out.append((s.strftime("%d %b"), int(s.timestamp()), int(e.timestamp())))
            s = e
        return out
    days = {"today": 14, "7d": 7, "30d": 30}.get(period, 30)
    for i in range(days - 1, -1, -1):
        s = mid - timedelta(days=i)
        out.append((s.strftime("%d %b"), int(s.timestamp()), int((s + timedelta(days=1)).timestamp())))
    return out


def _slot(bk, ts):
    for i, (_, s, e) in enumerate(bk):
        if s <= ts < e:
            return i
    return None


def _day_ts(day: str) -> int:
    return int(datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=db.IST).timestamp()) + 3600


def trends(c, period: str, product: str) -> Dict[str, Any]:
    bk = buckets(period)
    s0, e0 = bk[0][1], bk[-1][2]
    tp = test_people(c)
    f, a = _pf(product)
    active = {code: [set() for _ in bk] for code in db.PRODUCT_NAMES}
    logins = [0] * len(bk)
    for r in c.execute(f"SELECT person_id, product, type, at FROM events WHERE at>=? AND at<? "
                       f"AND type IN ('login','signup'){f}", (s0, e0, *a)):
        i = _slot(bk, r["at"])
        if i is None or r["person_id"] in tp:
            continue
        active[r["product"]][i].add(r["person_id"])
        if r["type"] == "login":
            logins[i] += 1
    minutes = [0] * len(bk)
    for r in c.execute(f"SELECT person_id, product, day, minutes FROM activity_daily WHERE day>=? AND day<=?{f}",
                       (db.day_of(s0), db.day_of(e0 - 1), *a)):
        i = _slot(bk, _day_ts(r["day"]))
        if i is None or r["person_id"] in tp:
            continue
        active[r["product"]][i].add(r["person_id"])
        minutes[i] += r["minutes"] or 0
    signups = [0] * len(bk)
    for r in c.execute(f"SELECT m.signed_up_at FROM memberships m WHERE signed_up_at>=? AND signed_up_at<?"
                       f"{_pf(product, 'm.product')[0]} AND COALESCE(is_test,0)=0", (s0, e0, *_pf(product, 'm.product')[1])):
        i = _slot(bk, r[0])
        if i is not None:
            signups[i] += 1
    revenue = [0] * len(bk)
    for r in c.execute(f"SELECT created_at, amount_paise-refunded_paise FROM payments WHERE status IN ('captured','refunded') "
                       f"AND created_at>=? AND created_at<?{f}", (s0, e0, *a)):
        i = _slot(bk, r[0])
        if i is not None:
            revenue[i] += (r[1] or 0) / 100
    total_active = [len(set().union(*[active[code][i] for code in active])) for i in range(len(bk))]
    return {"labels": [b[0] for b in bk],
            "active": {code: [len(x) for x in v] for code, v in active.items() if not product or code == product},
            "active_total": total_active, "logins": logins, "minutes": minutes, "signups": signups,
            "revenue": revenue, "unit": "week" if period == "year" else "day"}


def revenue_share(c, s: int, e: int, product: str = "") -> List[Dict[str, Any]]:
    parts = [{"code": code, "label": name, "value": net_revenue(c, s, e, code) / 100}
             for code, name in db.PRODUCT_NAMES.items() if not product or code == product]
    if not product:
        other = net_revenue(c, s, e) / 100 - sum(p["value"] for p in parts)
        if other > 0:
            parts.append({"code": "", "label": "Not matched yet", "value": other})
    return parts


def revenue_trend(c, months: int = 12, product: str = "") -> Dict[str, Any]:
    mb = months_back(months)
    return {"labels": [m[0] for m in mb],
            "series": {code: [net_revenue(c, s, e, code) / 100 for _, s, e in mb]
                       for code in db.PRODUCT_NAMES if not product or code == product}}


def methods(c, s: int, e: int, product: str = "") -> List[Dict[str, Any]]:
    f, a = _pf(product)
    names = {"upi": "UPI", "card": "Card", "netbanking": "Net banking", "wallet": "Wallet", "emi": "EMI", "": "Not known"}
    return [{"label": names.get(r[0] or "", (r[0] or "").title()), "value": (r[1] or 0) / 100, "n": r[2]}
            for r in c.execute(f"SELECT method, SUM(amount_paise-refunded_paise), COUNT(*) FROM payments "
                               f"WHERE status IN ('captured','refunded') AND created_at>=? AND created_at<?{f} "
                               f"GROUP BY method ORDER BY 2 DESC", (s, e, *a))]


def status_counts(c, s: int, e: int, product: str = "") -> List[Dict[str, Any]]:
    f, a = _pf(product)
    names = {"captured": "Paid", "failed": "Failed", "refunded": "Refunded", "authorized": "Started"}
    return [{"label": names.get(r[0], r[0]), "value": r[1]} for r in c.execute(
        f"SELECT status, COUNT(*) FROM payments WHERE created_at>=? AND created_at<?{f} GROUP BY status ORDER BY 2 DESC",
        (s, e, *a))]


def signups_weekly(c, weeks: int = 12, product: str = "") -> List[Dict[str, Any]]:
    today = datetime.now(db.IST).replace(hour=0, minute=0, second=0, microsecond=0)
    start = today - timedelta(days=today.weekday() + 7 * (weeks - 1))
    rows = []
    for w in range(weeks):
        s = start + timedelta(days=7 * w)
        e = s + timedelta(days=7)
        per = {}
        for code in db.PRODUCT_NAMES:
            if product and code != product:
                continue
            per[code] = c.execute("SELECT COUNT(*) FROM memberships WHERE product=? AND signed_up_at>=? AND signed_up_at<? "
                                  "AND COALESCE(is_test,0)=0", (code, int(s.timestamp()), int(e.timestamp()))).fetchone()[0]
        rows.append({"label": s.strftime("%d %b"), "per": per})
    return rows


def signin_heat(c, product: str = "", days: int = 90) -> List[List[int]]:
    f, a = _pf(product)
    m = [[0] * 24 for _ in range(7)]
    for (at,) in c.execute(f"SELECT at FROM events WHERE type='login' AND at>=?{f}", (db.now() - days * 86400, *a)):
        d = datetime.fromtimestamp(at, db.IST)
        m[d.weekday()][d.hour] += 1
    return m


def cohorts(c, product: str = "", months: int = 6) -> List[Dict[str, Any]]:
    """Of the people who signed up in a month, how many were active in each
    month after (0 = the month they joined)."""
    f, a = _pf(product)
    tp = test_people(c)
    mb = months_back(months)
    active_month: Dict[int, set] = defaultdict(set)
    for r in c.execute(f"SELECT person_id, at FROM events WHERE type IN ('login','signup'){f}", a):
        active_month[r[0]].add(db.month_of(r[1]))
    for r in c.execute(f"SELECT person_id, substr(day,1,7) FROM activity_daily WHERE 1=1{f}", a):
        active_month[r[0]].add(r[1])
    month_keys = [datetime.fromtimestamp(s, db.IST).strftime("%Y-%m") for _, s, _ in mb]
    out = []
    for idx, (label, s, e) in enumerate(mb):
        people = {r[0] for r in c.execute(f"SELECT person_id FROM memberships WHERE signed_up_at>=? AND signed_up_at<?{f}",
                                          (s, e, *a))} - tp
        cells = []
        for k in range(months - idx):
            mk = month_keys[idx + k]
            n = sum(1 for p in people if mk in active_month.get(p, ()))
            cells.append({"n": n, "pct": (n / len(people) * 100) if people else 0})
        out.append({"label": datetime.fromtimestamp(s, db.IST).strftime("%b %Y"), "size": len(people), "cells": cells})
    return out


def locations(c, product: str = "") -> Dict[str, Any]:
    tp = test_people(c)
    if product:
        ids = {r[0] for r in c.execute("SELECT person_id FROM memberships WHERE product=?", (product,))}
    else:
        ids = {r[0] for r in c.execute("SELECT id FROM people")}
    ids -= tp
    rows = [dict(r) for r in c.execute("SELECT id, city, region, country, cc, lat, lon FROM people")
            if r["id"] in ids]
    mem = defaultdict(set)
    for r in c.execute("SELECT person_id, product FROM memberships"):
        mem[r[0]].add(r[1])
    located = [r for r in rows if r["city"] or r["country"]]
    states, cities, countries = defaultdict(int), {}, defaultdict(int)
    for r in located:
        countries[r["country"] or "Not known"] += 1
        if (r["cc"] or "").upper() == "IN" or r["country"] == "India":
            if r["region"]:
                states[r["region"]] += 1
        key = (r["city"] or "(city not known)", r["region"], r["country"])
        cc = cities.setdefault(key, {"city": key[0], "region": key[1], "country": key[2], "n": 0,
                                     "lat": r["lat"], "lon": r["lon"], "per": defaultdict(int)})
        cc["n"] += 1
        for p in mem.get(r["id"], ()):
            if not product or p == product:
                cc["per"][p] += 1
    city_list = sorted(cities.values(), key=lambda x: -x["n"])
    bubbles = [{"label": f'{x["city"]}, {x["region"]}' if x["region"] else x["city"], "n": x["n"],
                "lat": x["lat"], "lon": x["lon"]} for x in city_list
               if x["lat"] is not None and x["country"] == "India"]     # India map shows Indian cities only
    f, a = _pf(product, "e.product")
    recent = [dict(r) for r in c.execute(
        f"SELECT e.at, e.type, e.product, e.city, e.region, p.id AS pid, p.name, p.email FROM events e "
        f"JOIN people p ON p.id=e.person_id WHERE e.type IN ('login','signup') AND e.city<>''{f} "
        f"ORDER BY e.at DESC LIMIT 25", a) if r["pid"] not in tp]
    # sign-ins per state over the last 30 days (activity, not just accounts)
    state_logins = defaultdict(int)
    for r in c.execute(f"SELECT e.region FROM events e WHERE e.type='login' AND e.region<>'' AND e.at>=?{f}",
                       (db.now() - 30 * 86400, *a)):
        state_logins[r[0]] += 1
    by_cc = defaultdict(int)
    for r in located:
        if r["cc"]:
            by_cc[r["cc"].upper()] += 1
    world = [{"cc": k, "n": v, "label": geo.country_name(k)} for k, v in sorted(by_cc.items(), key=lambda x: -x[1])]
    return {"world": world, "total": len(rows), "located": len(located), "states": dict(states), "cities": city_list[:20],
            "n_cities": len([x for x in city_list if x["city"] != "(city not known)"]),
            "countries": sorted(countries.items(), key=lambda x: -x[1]), "bubbles": bubbles[:60],
            "recent": recent, "state_logins": dict(state_logins),
            "states_sorted": sorted(states.items(), key=lambda x: -x[1])}


def person_places(c, pid: int) -> List[Dict[str, Any]]:
    return [dict(r) for r in c.execute("SELECT * FROM person_places WHERE person_id=? ORDER BY last_at DESC", (pid,))]


def product_sparks(c) -> Dict[str, List[int]]:
    t = trends(c, "30d", "")
    return t["active"]
