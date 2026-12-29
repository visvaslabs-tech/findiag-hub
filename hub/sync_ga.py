"""Read Google Analytics 4 numbers for the three sites (Website traffic page).

Uses the Google Analytics Data API with a Google Cloud service account that
has Viewer access on each GA property. Its JSON key file stays on the server
(GA_CREDENTIALS in hub.env, default data/ga-service-account.json, mode 600).
Property ids are set per product on the Products page (or GA_PROPERTY_<CODE>).
Only totals come back from Google; GA never gives the hub anything about a
single person.
"""
from __future__ import annotations

import os
from datetime import date, timedelta
from pathlib import Path
from typing import Any, Dict, List

from . import db

SCOPE = "https://www.googleapis.com/auth/analytics.readonly"
API = "https://analyticsdata.googleapis.com/v1beta/properties/{}:runReport"


def credentials_path() -> Path:
    return Path(os.environ.get("GA_CREDENTIALS") or db.data_dir() / "ga-service-account.json")


def configured() -> bool:
    return credentials_path().exists()


def _session():
    from google.oauth2 import service_account
    from google.auth.transport.requests import AuthorizedSession
    creds = service_account.Credentials.from_service_account_file(
        str(credentials_path()), scopes=[SCOPE])
    return AuthorizedSession(creds)


def _report(s, prop: str, body: Dict[str, Any]) -> List[Dict[str, Any]]:
    r = s.post(API.format(prop), json=body, timeout=60)
    if r.status_code != 200:
        raise RuntimeError(f"GA property {prop}: {r.status_code} {r.text[:300]}")
    rows = []
    data = r.json()
    dims = [d["name"] for d in data.get("dimensionHeaders", [])]
    mets = [m["name"] for m in data.get("metricHeaders", [])]
    for row in data.get("rows", []) or []:
        rec = {dims[i]: v.get("value") for i, v in enumerate(row.get("dimensionValues", []))}
        for i, v in enumerate(row.get("metricValues", [])):
            try:
                rec[mets[i]] = float(v.get("value") or 0)
            except ValueError:
                rec[mets[i]] = 0
        rows.append(rec)
    return rows


def property_for(c, code: str) -> str:
    r = c.execute("SELECT ga_property FROM products WHERE code=?", (code,)).fetchone()
    prop = (r["ga_property"] if r else "") or os.environ.get(f"GA_PROPERTY_{code.upper()}", "")
    return "".join(ch for ch in prop if ch.isdigit())


def run(full: bool = False) -> Dict[str, Any]:
    if not configured():
        raise RuntimeError(f"No GA key file at {credentials_path()}")
    s = _session()
    out: Dict[str, Any] = {}
    with db.session() as c:
        props = {code: property_for(c, code) for code in db.PRODUCT_NAMES}
    days_back = 420 if full else 35
    start = (date.today() - timedelta(days=days_back)).isoformat()
    for code, prop in props.items():
        if not prop:
            out[code] = "no property id"
            continue
        daily = _report(s, prop, {
            "dateRanges": [{"startDate": start, "endDate": "today"}],
            "dimensions": [{"name": "date"}],
            "metrics": [{"name": "activeUsers"}, {"name": "newUsers"}, {"name": "sessions"},
                        {"name": "userEngagementDuration"}],
            "limit": 1000})
        parts = {
            "channel": ("sessionDefaultChannelGroup", ["activeUsers", "sessions"], 12),
            "page": ("pagePath", ["screenPageViews", "activeUsers"], 15),
            "city": ("city", ["activeUsers", "sessions"], 15),
            "device": ("deviceCategory", ["activeUsers", "sessions"], 5),
            "country": (("countryId", "country"), ["activeUsers", "sessions"], 250),
            "continent": ("continent", ["activeUsers", "sessions"], 10),
        }
        breakdown = {}
        for kind, (dim, mets, lim) in parts.items():
            order = mets[0]
            dims = list(dim) if isinstance(dim, tuple) else [dim]
            breakdown[kind] = _report(s, prop, {
                "dateRanges": [{"startDate": "30daysAgo", "endDate": "today"}],
                "dimensions": [{"name": d} for d in dims], "metrics": [{"name": m} for m in mets],
                "orderBys": [{"metric": {"metricName": order}, "desc": True}], "limit": lim})
        with db.session() as c:
            for r in daily:
                d = r["date"]
                day = f"{d[:4]}-{d[4:6]}-{d[6:]}"
                c.execute("""INSERT INTO ga_daily(product,day,visitors,new_users,sessions,engaged_seconds)
                             VALUES (?,?,?,?,?,?) ON CONFLICT(product,day) DO UPDATE SET
                             visitors=excluded.visitors,new_users=excluded.new_users,
                             sessions=excluded.sessions,engaged_seconds=excluded.engaged_seconds""",
                          (code, day, int(r.get("activeUsers", 0)), int(r.get("newUsers", 0)),
                           int(r.get("sessions", 0)), int(r.get("userEngagementDuration", 0))))
            for kind, rows in breakdown.items():
                c.execute("DELETE FROM ga_breakdown WHERE product=? AND kind=? AND days=30", (code, kind))
                dim = parts[kind][0]
                for r in rows:
                    if isinstance(dim, tuple):          # country: keep "IN|India" so the map can place it
                        label = f'{(r.get(dim[0]) or "")[:2]}|{r.get(dim[1]) or "(not set)"}'[:120]
                    else:
                        label = (r.get(dim) or "(not set)")[:120]
                    c.execute("""INSERT OR REPLACE INTO ga_breakdown(product,kind,label,days,visitors,
                                 sessions,views,updated) VALUES (?,?,?,30,?,?,?,?)""",
                              (code, kind, label, int(r.get("activeUsers", 0)), int(r.get("sessions", 0)),
                               int(r.get("screenPageViews", 0)), db.now()))
            db.set_setting(c, "ga_last_ok", str(db.now()))
        out[code] = f"{len(daily)} days"
    return out
