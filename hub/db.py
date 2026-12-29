"""Findiag hub database (one SQLite file).

Privacy by design:
  * No passwords, typed text, page contents or IP addresses of product users
    are stored. People are known by email, name, and optional city/country.
  * Detailed activity is kept for `retention_months` (default 12), then rolled
    up into monthly totals (see prune()).
  * forget_person() removes a person and everything about them.
"""
from __future__ import annotations

import os
import sqlite3
import time
from contextlib import contextmanager
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, Iterator, Optional
from zoneinfo import ZoneInfo

IST = ZoneInfo("Asia/Kolkata")

PRODUCTS = [
    # code, name, colour
    ("askmycfo", "AskMyCFO", "#E8590C"),
    ("finain", "Finain Academy", "#0B7F80"),
    ("personal365", "Personal365", "#6047C2"),
]
PRODUCT_NAMES = {c: n for c, n, _ in PRODUCTS}
PRODUCT_COLORS = {c: col for c, _, col in PRODUCTS}

MAX_SEATS = 6

SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (
    key   TEXT PRIMARY KEY,
    value TEXT
);
CREATE TABLE IF NOT EXISTS products (
    code        TEXT PRIMARY KEY,
    name        TEXT NOT NULL,
    color       TEXT NOT NULL,
    site_url    TEXT DEFAULT '',
    ingest_key  TEXT DEFAULT '',
    last_event  INTEGER DEFAULT 0,
    last_sync   INTEGER DEFAULT 0,
    ga_property TEXT DEFAULT ''
);
CREATE TABLE IF NOT EXISTS people (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    email       TEXT NOT NULL UNIQUE,
    name        TEXT DEFAULT '',
    city        TEXT DEFAULT '',
    country     TEXT DEFAULT '',
    first_seen  INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS memberships (
    person_id     INTEGER NOT NULL,
    product       TEXT NOT NULL,
    signed_up_at  INTEGER DEFAULT 0,
    last_login_at INTEGER DEFAULT 0,
    last_seen_at  INTEGER DEFAULT 0,
    plan          TEXT DEFAULT '',
    status        TEXT DEFAULT '',
    renews_at     INTEGER DEFAULT 0,
    source        TEXT DEFAULT '',
    is_test       INTEGER DEFAULT 0,
    PRIMARY KEY (person_id, product)
);
CREATE TABLE IF NOT EXISTS events (
    id         INTEGER PRIMARY KEY AUTOINCREMENT,
    person_id  INTEGER NOT NULL,
    product    TEXT NOT NULL,
    type       TEXT NOT NULL,      -- signup | login | logout
    at         INTEGER NOT NULL,
    detail     TEXT DEFAULT '',
    UNIQUE (person_id, product, type, at)
);
CREATE INDEX IF NOT EXISTS events_at ON events(at);
CREATE INDEX IF NOT EXISTS events_person ON events(person_id);
CREATE TABLE IF NOT EXISTS activity_daily (
    person_id  INTEGER NOT NULL,
    product    TEXT NOT NULL,
    day        TEXT NOT NULL,      -- YYYY-MM-DD (India time)
    minutes    INTEGER DEFAULT 0,
    page_views INTEGER DEFAULT 0,
    phone      INTEGER DEFAULT 0,
    PRIMARY KEY (person_id, product, day)
);
CREATE TABLE IF NOT EXISTS page_daily (
    product TEXT NOT NULL,
    page    TEXT NOT NULL,
    day     TEXT NOT NULL,
    views   INTEGER DEFAULT 0,
    PRIMARY KEY (product, page, day)
);
CREATE TABLE IF NOT EXISTS activity_monthly (
    product    TEXT NOT NULL,
    month      TEXT NOT NULL,      -- YYYY-MM
    people     INTEGER DEFAULT 0,
    minutes    INTEGER DEFAULT 0,
    page_views INTEGER DEFAULT 0,
    logins     INTEGER DEFAULT 0,
    PRIMARY KEY (product, month)
);
CREATE TABLE IF NOT EXISTS payments (
    id              TEXT PRIMARY KEY,   -- Razorpay payment id
    person_id       INTEGER,
    email           TEXT DEFAULT '',
    product         TEXT DEFAULT '',    -- '' = not matched yet
    plan_id         TEXT DEFAULT '',
    plan_name       TEXT DEFAULT '',
    match_key       TEXT DEFAULT '',
    subscription_id TEXT DEFAULT '',
    amount_paise    INTEGER DEFAULT 0,
    refunded_paise  INTEGER DEFAULT 0,
    currency        TEXT DEFAULT 'INR',
    status          TEXT DEFAULT '',    -- captured | failed | refunded | authorized
    method          TEXT DEFAULT '',
    created_at      INTEGER DEFAULT 0,
    source          TEXT DEFAULT ''     -- razorpay | askmycfo
);
CREATE INDEX IF NOT EXISTS payments_at ON payments(created_at);
CREATE INDEX IF NOT EXISTS payments_person ON payments(person_id);
CREATE TABLE IF NOT EXISTS subscriptions (
    id           TEXT PRIMARY KEY,
    person_id    INTEGER,
    product      TEXT DEFAULT '',
    plan_id      TEXT DEFAULT '',
    status       TEXT DEFAULT '',
    amount_paise INTEGER DEFAULT 0,
    period       TEXT DEFAULT '',     -- monthly | yearly | weekly | daily
    interval_n   INTEGER DEFAULT 1,
    current_end  INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS plan_map (
    match_key  TEXT PRIMARY KEY,      -- Razorpay plan id, or 'desc:<text>'
    label      TEXT DEFAULT '',
    product    TEXT DEFAULT '',       -- '' = still to assign
    guessed    INTEGER DEFAULT 0,
    seen_count INTEGER DEFAULT 0,
    last_seen  INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS admins (
    id            INTEGER PRIMARY KEY AUTOINCREMENT,
    email         TEXT NOT NULL UNIQUE,
    name          TEXT DEFAULT '',
    role          TEXT NOT NULL,      -- owner | full | limited
    pw_hash       TEXT DEFAULT '',
    totp_secret   TEXT DEFAULT '',
    totp_on       INTEGER DEFAULT 0,
    active        INTEGER DEFAULT 1,
    setup_token   TEXT DEFAULT '',
    setup_expires INTEGER DEFAULT 0,
    created_at    INTEGER DEFAULT 0,
    last_signin   INTEGER DEFAULT 0
);
CREATE TABLE IF NOT EXISTS signin_log (
    id     INTEGER PRIMARY KEY AUTOINCREMENT,
    email  TEXT DEFAULT '',
    at     INTEGER NOT NULL,
    ok     INTEGER NOT NULL,
    note   TEXT DEFAULT '',
    ip     TEXT DEFAULT ''            -- shortened (last part removed)
);
CREATE TABLE IF NOT EXISTS person_places (
    person_id INTEGER NOT NULL,
    city      TEXT NOT NULL DEFAULT '',
    region    TEXT NOT NULL DEFAULT '',
    country   TEXT NOT NULL DEFAULT '',
    cc        TEXT DEFAULT '',
    lat       REAL,
    lon       REAL,
    product   TEXT DEFAULT '',     -- product they last used from here
    first_at  INTEGER DEFAULT 0,
    last_at   INTEGER DEFAULT 0,
    times     INTEGER DEFAULT 0,
    PRIMARY KEY (person_id, city, region, country)
);
CREATE TABLE IF NOT EXISTS ga_daily (
    product   TEXT NOT NULL,
    day       TEXT NOT NULL,
    visitors  INTEGER DEFAULT 0,
    new_users INTEGER DEFAULT 0,
    sessions  INTEGER DEFAULT 0,
    engaged_seconds INTEGER DEFAULT 0,
    PRIMARY KEY (product, day)
);
CREATE TABLE IF NOT EXISTS ga_breakdown (
    product   TEXT NOT NULL,
    kind      TEXT NOT NULL,          -- channel | page | city | device
    label     TEXT NOT NULL,
    days      INTEGER NOT NULL,       -- window this row covers (30)
    visitors  INTEGER DEFAULT 0,
    sessions  INTEGER DEFAULT 0,
    views     INTEGER DEFAULT 0,
    updated   INTEGER DEFAULT 0,
    PRIMARY KEY (product, kind, label, days)
);
"""


def data_dir() -> Path:
    return Path(os.environ.get("HUB_DATA_DIR") or Path(__file__).resolve().parent.parent.parent / "data")


def db_path() -> Path:
    return data_dir() / "hub.sqlite3"


def connect() -> sqlite3.Connection:
    p = db_path()
    p.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(p), timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=30000")
    # DELETE journal (not WAL): the web app and the root-run sync job share
    # the file without leaving root-owned -wal/-shm files behind.
    conn.execute("PRAGMA journal_mode=DELETE")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def session() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


MIGRATIONS = [  # (table, column, definition) added in later releases
    ("people", "region", "TEXT DEFAULT ''"), ("people", "cc", "TEXT DEFAULT ''"),
    ("people", "lat", "REAL"), ("people", "lon", "REAL"),
    ("events", "city", "TEXT DEFAULT ''"), ("events", "region", "TEXT DEFAULT ''"),
]


def init() -> None:
    with session() as c:
        c.executescript(SCHEMA)
        for table, col, defn in MIGRATIONS:
            cols = {r[1] for r in c.execute(f"PRAGMA table_info({table})")}
            if col not in cols:
                c.execute(f"ALTER TABLE {table} ADD COLUMN {col} {defn}")
        c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES ('geo_enabled','1')")
        for code, name, color in PRODUCTS:
            c.execute("INSERT OR IGNORE INTO products(code,name,color) VALUES (?,?,?)",
                      (code, name, color))
        c.execute("INSERT OR IGNORE INTO settings(key,value) VALUES ('retention_months','12')")


def get_setting(c: sqlite3.Connection, key: str, default: str = "") -> str:
    r = c.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    return r["value"] if r and r["value"] is not None else default


def set_setting(c: sqlite3.Connection, key: str, value: str) -> None:
    c.execute("INSERT INTO settings(key,value) VALUES (?,?) "
              "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (key, value))


# ── time helpers ────────────────────────────────────────────────────────
def now() -> int:
    return int(time.time())


def day_of(ts: int) -> str:
    return datetime.fromtimestamp(ts, IST).strftime("%Y-%m-%d")


def month_of(ts: int) -> str:
    return datetime.fromtimestamp(ts, IST).strftime("%Y-%m")


def parse_time(v: Any) -> int:
    """Accept epoch seconds/ms, ISO text or 'YYYY-MM-DD HH:MM:SS' (India time)."""
    if v in (None, "", 0):
        return 0
    if isinstance(v, (int, float)):
        v = float(v)
        return int(v / 1000) if v > 1e11 else int(v)
    s = str(v).strip()
    if s.isdigit():
        return parse_time(int(s))
    s2 = s.replace("Z", "+00:00")
    for fmt in (None, "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d",
                "%d/%m/%Y %H:%M", "%d/%m/%Y", "%m/%d/%Y %I:%M%p", "%m/%d/%Y"):
        try:
            d = datetime.fromisoformat(s2) if fmt is None else datetime.strptime(s, fmt)
            if d.tzinfo is None:
                d = d.replace(tzinfo=IST)
            return int(d.timestamp())
        except ValueError:
            continue
    return 0


# ── people & activity ───────────────────────────────────────────────────
def norm_email(e: str) -> str:
    return (e or "").strip().lower()


def person_id(c: sqlite3.Connection, email: str, name: str = "", at: int = 0,
              city: str = "", country: str = "") -> Optional[int]:
    email = norm_email(email)
    if not email or "@" not in email:
        return None
    r = c.execute("SELECT id,name,first_seen,city,country FROM people WHERE email=?",
                  (email,)).fetchone()
    if r:
        upd = {}
        if name and not r["name"]:
            upd["name"] = name.strip()[:120]
        if at and (not r["first_seen"] or at < r["first_seen"]):
            upd["first_seen"] = at
        if city and not r["city"]:
            upd["city"] = city[:80]
        if country and not r["country"]:
            upd["country"] = country[:80]
        if upd:
            sets = ",".join(f"{k}=?" for k in upd)
            c.execute(f"UPDATE people SET {sets} WHERE id=?", (*upd.values(), r["id"]))
        return r["id"]
    cur = c.execute("INSERT INTO people(email,name,first_seen,city,country) VALUES (?,?,?,?,?)",
                    (email, (name or "").strip()[:120], at or now(), city[:80], country[:80]))
    return cur.lastrowid


def membership(c: sqlite3.Connection, pid: int, product: str, **fields: Any) -> None:
    c.execute("INSERT OR IGNORE INTO memberships(person_id,product) VALUES (?,?)", (pid, product))
    r = c.execute("SELECT * FROM memberships WHERE person_id=? AND product=?",
                  (pid, product)).fetchone()
    upd: Dict[str, Any] = {}
    for k, v in fields.items():
        if v in (None, ""):
            continue
        if k == "signed_up_at":
            if v and (not r[k] or v < r[k]):
                upd[k] = v
        elif k in ("last_login_at", "last_seen_at"):
            if v and v > (r[k] or 0):
                upd[k] = v
        else:
            upd[k] = v
    if "last_login_at" in upd and upd["last_login_at"] > (r["last_seen_at"] or 0):
        upd.setdefault("last_seen_at", upd["last_login_at"])
    if upd:
        sets = ",".join(f"{k}=?" for k in upd)
        c.execute(f"UPDATE memberships SET {sets} WHERE person_id=? AND product=?",
                  (*upd.values(), pid, product))


def add_event(c: sqlite3.Connection, pid: int, product: str, typ: str, at: int,
              detail: str = "", place: Optional[Dict[str, Any]] = None) -> bool:
    place = place or {}
    cur = c.execute("INSERT OR IGNORE INTO events(person_id,product,type,at,detail,city,region) "
                    "VALUES (?,?,?,?,?,?,?)", (pid, product, typ, at, detail[:200],
                                              str(place.get("city") or "")[:80], str(place.get("region") or "")[:80]))
    return cur.rowcount > 0


def record_place(c: sqlite3.Connection, pid: int, product: str, place: Optional[Dict[str, Any]], at: int) -> None:
    """City-level only: city, state, country and the city's centre point."""
    if not place or not (place.get("city") or place.get("country")):
        return
    city, region, country = (str(place.get(k) or "")[:80] for k in ("city", "region", "country"))
    lat, lon = place.get("lat"), place.get("lon")
    lat = round(float(lat), 2) if lat not in (None, "") else None
    lon = round(float(lon), 2) if lon not in (None, "") else None
    c.execute("""INSERT INTO person_places(person_id,city,region,country,cc,lat,lon,product,first_at,last_at,times)
                 VALUES (?,?,?,?,?,?,?,?,?,?,1) ON CONFLICT(person_id,city,region,country) DO UPDATE SET
                 times=times+1, last_at=MAX(last_at,excluded.last_at), first_at=MIN(first_at,excluded.first_at),
                 product=CASE WHEN excluded.last_at>=last_at THEN excluded.product ELSE product END,
                 lat=COALESCE(excluded.lat,lat), lon=COALESCE(excluded.lon,lon)""",
              (pid, city, region, country, str(place.get("cc") or "")[:2], lat, lon, product, at, at))
    latest = c.execute("SELECT MAX(last_at) FROM person_places WHERE person_id=?", (pid,)).fetchone()[0]
    if at >= (latest or 0):
        c.execute("UPDATE people SET city=?, region=?, country=?, cc=?, lat=?, lon=? WHERE id=?",
                  (city, region, country, str(place.get("cc") or "")[:2], lat, lon, pid))


def add_activity(c: sqlite3.Connection, pid: int, product: str, at: int,
                 minutes: int = 0, page_views: int = 0, phone: bool = False) -> None:
    d = day_of(at)
    c.execute("INSERT INTO activity_daily(person_id,product,day,minutes,page_views,phone) "
              "VALUES (?,?,?,?,?,?) ON CONFLICT(person_id,product,day) DO UPDATE SET "
              "minutes=minutes+excluded.minutes, page_views=page_views+excluded.page_views, "
              "phone=MAX(phone,excluded.phone)", (pid, product, d, minutes, page_views, int(phone)))


def add_page_view(c: sqlite3.Connection, product: str, page: str, at: int) -> None:
    page = clean_page(page)
    if not page:
        return
    c.execute("INSERT INTO page_daily(product,page,day,views) VALUES (?,?,?,1) "
              "ON CONFLICT(product,page,day) DO UPDATE SET views=views+1",
              (product, page, day_of(at)))


def clean_page(page: str) -> str:
    """Keep only the path: no query string (it can hold personal data), and
    long ids are replaced so a page never identifies a record."""
    import re
    p = (page or "").split("?")[0].split("#")[0].strip()[:200]
    if not p.startswith("/"):
        return ""
    p = re.sub(r"/[0-9a-fA-F-]{8,}", "/…", p)
    p = re.sub(r"/rec[A-Za-z0-9]{10,}", "/…", p)
    p = re.sub(r"/\d{3,}", "/…", p)
    p = re.sub(r"/[^/]*@[^/]*", "/…", p)
    return p


# ── privacy ─────────────────────────────────────────────────────────────
def forget_person(c: sqlite3.Connection, pid: int) -> None:
    """Remove a person from the hub. Payments stay for the company's accounts
    but lose the link to the person and their email."""
    c.execute("DELETE FROM events WHERE person_id=?", (pid,))
    c.execute("DELETE FROM activity_daily WHERE person_id=?", (pid,))
    c.execute("DELETE FROM person_places WHERE person_id=?", (pid,))
    c.execute("DELETE FROM memberships WHERE person_id=?", (pid,))
    c.execute("UPDATE payments SET person_id=NULL, email='' WHERE person_id=?", (pid,))
    c.execute("UPDATE subscriptions SET person_id=NULL WHERE person_id=?", (pid,))
    email = c.execute("SELECT email FROM people WHERE id=?", (pid,)).fetchone()
    c.execute("DELETE FROM people WHERE id=?", (pid,))
    if email:
        forgotten = get_setting(c, "forgotten", "")
        import hashlib
        h = hashlib.sha256(email["email"].encode()).hexdigest()[:24]
        if h not in forgotten.split(","):
            set_setting(c, "forgotten", (forgotten + "," + h).strip(","))


def is_forgotten(c: sqlite3.Connection, email: str) -> bool:
    import hashlib
    h = hashlib.sha256(norm_email(email).encode()).hexdigest()[:24]
    return h in get_setting(c, "forgotten", "").split(",")


def prune(c: sqlite3.Connection) -> Dict[str, int]:
    """Roll detailed activity older than the retention window into monthly
    totals, then delete the detail."""
    months = int(get_setting(c, "retention_months", "12") or 12)
    cutoff_dt = datetime.now(IST) - timedelta(days=int(months * 30.4))
    cutoff_day = cutoff_dt.strftime("%Y-%m-%d")
    cutoff_ts = int(cutoff_dt.timestamp())
    rows = c.execute("""
        SELECT product, substr(day,1,7) AS month, COUNT(DISTINCT person_id) AS people,
               SUM(minutes) AS minutes, SUM(page_views) AS pv
        FROM activity_daily WHERE day < ? GROUP BY product, month""", (cutoff_day,)).fetchall()
    for r in rows:
        c.execute("""INSERT INTO activity_monthly(product,month,people,minutes,page_views)
                     VALUES (?,?,?,?,?) ON CONFLICT(product,month) DO UPDATE SET
                     people=MAX(people,excluded.people), minutes=minutes+excluded.minutes,
                     page_views=page_views+excluded.page_views""",
                  (r["product"], r["month"], r["people"], r["minutes"] or 0, r["pv"] or 0))
    logins = c.execute("""SELECT product, strftime('%Y-%m', at, 'unixepoch', '+330 minutes') AS month,
                          COUNT(*) AS n FROM events WHERE type='login' AND at < ?
                          GROUP BY product, month""", (cutoff_ts,)).fetchall()
    for r in logins:
        c.execute("""INSERT INTO activity_monthly(product,month,logins) VALUES (?,?,?)
                     ON CONFLICT(product,month) DO UPDATE SET logins=logins+excluded.logins""",
                  (r["product"], r["month"], r["n"]))
    a = c.execute("DELETE FROM activity_daily WHERE day < ?", (cutoff_day,)).rowcount
    b = c.execute("DELETE FROM events WHERE type IN ('login','logout') AND at < ?",
                  (cutoff_ts,)).rowcount
    p = c.execute("DELETE FROM page_daily WHERE day < ?", (cutoff_day,)).rowcount
    c.execute("DELETE FROM person_places WHERE last_at < ?", (cutoff_ts,))
    c.execute("DELETE FROM signin_log WHERE at < ?", (now() - 365 * 86400,))
    return {"activity_rows": a, "login_events": b, "page_rows": p}
