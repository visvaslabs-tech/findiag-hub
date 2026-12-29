"""City-level location from an IP address — the IP itself is never stored.

Uses the free DB-IP "IP to City Lite" database (CC BY 4.0, https://db-ip.com),
kept on the server at data/geo/dbip-city-lite.mmdb and refreshed monthly by
`tools/hub.py update-geo`. Lookups happen on the server; nothing is sent to
any outside service. Result: city, state, country, and the city's centre
point (rounded), never a street or a precise position.
"""
from __future__ import annotations

import gzip
import ipaddress
import json
import os
import shutil
import urllib.request
from datetime import date
from functools import lru_cache
from pathlib import Path
from typing import Dict, Optional

from . import db

DB_URL = "https://download.db-ip.com/free/dbip-city-lite-{ym}.mmdb.gz"

# DB-IP / common spellings -> state names used on the India map
STATE_ALIASES = {
    "national capital territory of delhi": "Delhi", "nct of delhi": "Delhi", "new delhi": "Delhi",
    "orissa": "Odisha", "pondicherry": "Puducherry", "uttaranchal": "Uttarakhand",
    "ladakh": "Jammu and Kashmir", "union territory of jammu and kashmir": "Jammu and Kashmir",
    "dadra and nagar haveli and daman and diu": "Dadra and Nagar Haveli",
    "andaman and nicobar": "Andaman and Nicobar Islands", "telengana": "Telangana",
}


def db_file() -> Path:
    return db.data_dir() / "geo" / "dbip-city-lite.mmdb"


def available() -> bool:
    return db_file().exists()


@lru_cache(maxsize=1)
def _reader(mtime: float):
    import maxminddb
    return maxminddb.open_database(str(db_file()))


def state_name(region: str) -> str:
    r = (region or "").strip()
    return STATE_ALIASES.get(r.lower(), r)


def lookup(ip: str) -> Optional[Dict[str, object]]:
    try:
        addr = ipaddress.ip_address((ip or "").split(",")[0].strip())
    except ValueError:
        return None
    if addr.is_private or addr.is_loopback or addr.is_reserved or addr.is_link_local:
        return None
    if not available():
        return None
    try:
        rec = _reader(db_file().stat().st_mtime).get(str(addr)) or {}
    except Exception:
        return None
    name = lambda d: ((d or {}).get("names") or {}).get("en", "")
    loc = rec.get("location") or {}
    subs = rec.get("subdivisions") or [{}]
    out = {
        "city": name(rec.get("city"))[:80],
        "region": state_name(name(subs[0]))[:80],
        "country": name(rec.get("country"))[:80],
        "cc": ((rec.get("country") or {}).get("iso_code") or "")[:2],
        "lat": round(float(loc["latitude"]), 2) if "latitude" in loc else None,
        "lon": round(float(loc["longitude"]), 2) if "longitude" in loc else None,
    }
    return out if (out["city"] or out["country"]) else None


def update(month: Optional[str] = None) -> str:
    """Download this month's free city database (falls back to last month)."""
    target = db_file()
    target.parent.mkdir(parents=True, exist_ok=True)
    today = date.today()
    from datetime import timedelta
    months = [month] if month else [today.strftime("%Y-%m"),
                                     (today.replace(day=1) - timedelta(days=1)).strftime("%Y-%m")]
    last_err = ""
    for ym in months:
        url = DB_URL.format(ym=ym)
        tmp_gz = target.with_suffix(".mmdb.gz.part")
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "findiag-hub/1"})
            with urllib.request.urlopen(req, timeout=120) as r, open(tmp_gz, "wb") as fh:
                shutil.copyfileobj(r, fh)
            tmp = target.with_suffix(".mmdb.part")
            with gzip.open(tmp_gz, "rb") as src, open(tmp, "wb") as dst:
                shutil.copyfileobj(src, dst)
            import maxminddb
            maxminddb.open_database(str(tmp)).close()          # check it opens before swapping in
            os.replace(tmp, target)
            tmp_gz.unlink(missing_ok=True)
            _reader.cache_clear()
            return f"City database {ym} ready ({target.stat().st_size // 1_000_000} MB)"
        except Exception as e:
            last_err = f"{ym}: {e}"
            tmp_gz.unlink(missing_ok=True)
    raise RuntimeError(f"Could not download the city database ({last_err})")


@lru_cache(maxsize=1)
def india_map() -> Dict[str, object]:
    return json.loads((Path(__file__).parent / "data" / "india_map.json").read_text(encoding="utf-8"))


def to_xy(lat: float, lon: float):
    f = india_map()["fit"]
    return (f["x"][0] * lon + f["x"][1] * lat + f["x"][2],
            f["y"][0] * lon + f["y"][1] * lat + f["y"][2])


def in_india_frame(lat, lon) -> bool:
    return lat is not None and lon is not None and 6 <= lat <= 37.5 and 67.5 <= lon <= 98


# ── world map (dots, no borders) ─────────────────────────────────────────
@lru_cache(maxsize=1)
def world_map() -> Dict[str, object]:
    return json.loads((Path(__file__).parent / "data" / "world_map.json").read_text(encoding="utf-8"))


def world_xy(lat: float, lon: float):
    """Equal Earth projection, same frame as data/world_map.json."""
    import math
    A1, A2, A3, A4 = 1.340264, -0.081106, 0.000893, 0.003796
    M = math.sqrt(3) / 2

    def ee(la, lo):
        th = math.asin(M * math.sin(math.radians(la)))
        t2 = th * th
        t6 = t2 ** 3
        return (math.radians(lo) * math.cos(th) / (M * (A1 + 3 * A2 * t2 + t6 * (7 * A3 + 9 * A4 * t2))),
                th * (A1 + A2 * t2 + t6 * (A3 + A4 * t2)))
    m = world_map()
    xmax = ee(0, 180)[0]
    s = m["w"] / (2 * xmax)
    yt = ee(m["lat_top"], 0)[1]
    x, y = ee(max(min(lat, m["lat_top"]), m["lat_bottom"]), lon)
    return (x + xmax) * s, (yt - y) * s


def country_point(cc: str = "", lat=None, lon=None):
    c = world_map()["centroids"].get((cc or "").upper())
    if c:
        return c[0], c[1]
    if lat is not None and lon is not None:
        return world_xy(float(lat), float(lon))
    return None


def country_name(cc: str) -> str:
    c = world_map()["centroids"].get((cc or "").upper())
    return c[2] if c else cc
