#!/usr/bin/env python3
"""Findiag hub — server commands.

    PY=/var/www/findiag-hub/venv/bin/python3
    cd /var/www/findiag-hub/app
    $PY tools/hub.py status                     what the hub holds, what's connected
    $PY tools/hub.py make-owner <email> "<name>"  owner account; prints a one-time set-up link
    $PY tools/hub.py new-link <email>           new set-up link (lost phone / forgot password)
    $PY tools/hub.py product-key <product>      key a product uses to send events (askmycfo|finain|personal365)
    $PY tools/hub.py sync-askmycfo              AskMyCFO users, sign-ins, payments (read-only)
    $PY tools/hub.py sync-razorpay [--full]     payments from Razorpay (--full: from RAZORPAY_FROM)
    $PY tools/hub.py sync-ga [--full]           Google Analytics totals (--full: last 14 months)
    $PY tools/hub.py sync-all                   what cron runs every 10 minutes
    $PY tools/hub.py update-geo                 download this month's free city list (DB-IP) for Locations
    $PY tools/hub.py import-csv <product> <file.csv>   users from a CSV (Personal365 Airtable export, Finain…)
    $PY tools/hub.py forget <email>             remove a person from the hub (privacy request)
    $PY tools/hub.py prune                      roll old detail into monthly totals
"""
from __future__ import annotations

import csv
import os
import sys
import traceback
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from hub.config import load_env_file  # noqa: E402

load_env_file()

from hub import auth, db  # noqa: E402


def _stamp() -> str:
    from datetime import datetime
    return datetime.now(db.IST).strftime("%Y-%m-%d %H:%M:%S")


def _t(ts) -> str:
    from hub import metrics
    return metrics.when(int(ts or 0)) if ts else "-"


def _base_url() -> str:
    return os.environ.get("HUB_PUBLIC_URL", "").rstrip("/") or f"http://localhost:{os.environ.get('HUB_PORT', '8091')}"


def cmd_status(_args):
    with db.session() as c:
        q = lambda sql, *a: c.execute(sql, a).fetchone()[0]
        print(f"Database: {db.db_path()}")
        print(f"People: {q('SELECT COUNT(*) FROM people')}   payments: {q('SELECT COUNT(*) FROM payments')} "
              f"(not matched to a product: {q('SELECT COUNT(*) FROM payments WHERE product=?', '')})")
        print(f"Hub accounts: {q('SELECT COUNT(*) FROM admins WHERE active=1')} of {db.MAX_SEATS} "
              f"(phone code on: {q('SELECT COUNT(*) FROM admins WHERE totp_on=1')})")
        for r in c.execute("SELECT * FROM products"):
            members = q("SELECT COUNT(*) FROM memberships WHERE product=?", r["code"])
            key = "yes" if r["ingest_key"] else "no"
            print(f"  {r['name']:<15} accounts {members:>6}   event key: {key:<3}  "
                  f"last event: {_t(r['last_event'])}   last sync: {_t(r['last_sync'])}   GA property: {r['ga_property'] or '-'}")
        print(f"Razorpay key set: {'yes' if os.environ.get('RAZORPAY_KEY_ID') else 'no'}   "
              f"last read: {_t(int(db.get_setting(c, 'razorpay_last_ok', '0') or 0))}")
        from hub import sync_ga
        print(f"GA key file: {'found' if sync_ga.configured() else 'not found'} ({sync_ga.credentials_path()})")
        from hub import geo
        print(f"City list: {'ready' if geo.available() else 'not downloaded (run update-geo)'}   "
              f"city from sign-ins: {'on' if db.get_setting(c, 'geo_enabled', '1') == '1' else 'off'}   "
              f"people with a city: {q('SELECT COUNT(*) FROM people WHERE city<>?', '')}")
        print(f"Keep detailed activity: {db.get_setting(c, 'retention_months', '12')} months")


def cmd_make_owner(args):
    if len(args) < 1:
        sys.exit('Usage: make-owner <email> "<name>"')
    email, name = db.norm_email(args[0]), (args[1] if len(args) > 1 else "")
    tok = auth.new_token()
    with db.session() as c:
        if c.execute("SELECT 1 FROM admins WHERE role='owner' AND email<>?", (email,)).fetchone():
            sys.exit("There is already an owner. Use new-link for them.")
        c.execute("""INSERT INTO admins(email,name,role,setup_token,setup_expires,created_at) VALUES (?,?,'owner',?,?,?)
                     ON CONFLICT(email) DO UPDATE SET role='owner', name=excluded.name, setup_token=excluded.setup_token,
                     setup_expires=excluded.setup_expires, totp_on=0""",
                  (email, name, tok, db.now() + 48 * 3600, db.now()))
    print("Owner account ready. Open this link within 48 hours to choose the password and connect your phone:")
    print(f"  {_base_url()}/setup/{tok}")


def cmd_new_link(args):
    if not args:
        sys.exit("Usage: new-link <email>")
    tok = auth.new_token()
    with db.session() as c:
        n = c.execute("UPDATE admins SET setup_token=?, setup_expires=?, totp_on=0, pw_hash='' WHERE email=?",
                      (tok, db.now() + 48 * 3600, db.norm_email(args[0]))).rowcount
    if not n:
        sys.exit("No hub account with that email.")
    print(f"New set-up link (48 hours; their old password and phone code stop working):\n  {_base_url()}/setup/{tok}")


def cmd_product_key(args):
    if not args or args[0] not in db.PRODUCT_NAMES:
        sys.exit("Usage: product-key askmycfo|finain|personal365")
    import secrets
    key = secrets.token_hex(32)
    with db.session() as c:
        c.execute("UPDATE products SET ingest_key=? WHERE code=?", (key, args[0]))
    print(f"Key for {db.PRODUCT_NAMES[args[0]]} (any older key stops working).")
    print("Put these two lines in that product's env file on the server — don't share them in chats or screenshots:")
    print(f"  FINDIAG_HUB_URL=http://127.0.0.1:{os.environ.get('HUB_PORT', '8091')}")
    print(f"  FINDIAG_HUB_KEY={key}")


def cmd_sync_askmycfo(_args):
    from hub import sync_askmycfo
    print(_stamp(), "askmycfo", sync_askmycfo.run())


def cmd_sync_razorpay(args):
    from hub import sync_razorpay
    print(_stamp(), "razorpay", sync_razorpay.run(full="--full" in args))


def cmd_sync_ga(args):
    from hub import sync_ga
    print(_stamp(), "ga", sync_ga.run(full="--full" in args))


def cmd_sync_all(_args):
    """Every step is independent: one failing never stops the others."""
    from hub import sync_askmycfo, sync_ga, sync_razorpay
    steps = []
    if sync_askmycfo.amc_dir().exists():
        steps.append(("askmycfo", lambda: sync_askmycfo.run()))
    if os.environ.get("RAZORPAY_KEY_ID") and os.environ.get("RAZORPAY_KEY_SECRET"):
        steps.append(("razorpay", lambda: sync_razorpay.run()))
    with db.session() as c:
        ga_due = db.now() - int(db.get_setting(c, "ga_last_try", "0") or 0) > 6 * 3600
        prune_due = db.now() - int(db.get_setting(c, "prune_last", "0") or 0) > 86400
    if sync_ga.configured() and ga_due:
        with db.session() as c:
            db.set_setting(c, "ga_last_try", str(db.now()))
        steps.append(("ga", lambda: sync_ga.run()))
    from hub import geo
    geo_age = (db.now() - int(geo.db_file().stat().st_mtime)) if geo.available() else None
    with db.session() as c:
        geo_try_due = db.now() - int(db.get_setting(c, "geo_last_try", "0") or 0) > 86400
    if (geo_age is None or geo_age > 32 * 86400) and geo_try_due:
        with db.session() as c:
            db.set_setting(c, "geo_last_try", str(db.now()))
        steps.append(("city list", lambda: geo.update()))
    if prune_due:
        def _prune():
            with db.session() as c:
                db.set_setting(c, "prune_last", str(db.now()))
                return db.prune(c)
        steps.append(("prune", _prune))
    failed = False
    for name, fn in steps:
        try:
            print(_stamp(), name, fn())
        except Exception as e:                      # keep going
            failed = True
            print(_stamp(), name, "FAILED:", e)
            traceback.print_exc(limit=2)
    sys.exit(1 if failed else 0)


def _give_back_to_service_user() -> None:
    """Cron runs as root; keep every file in the data folder owned by the
    web service's user so it can always write the database."""
    if not hasattr(os, "geteuid") or os.geteuid() != 0:
        return
    try:
        import pwd
        u = pwd.getpwnam(os.environ.get("HUB_USER", "findiaghub"))
    except KeyError:
        return
    geo_dir = db.data_dir() / "geo"
    for p in [db.data_dir(), *db.data_dir().glob("hub.sqlite3*"), geo_dir, *(geo_dir.glob("*") if geo_dir.exists() else [])]:
        try:
            st = p.stat()
            if st.st_uid != u.pw_uid:
                os.chown(p, u.pw_uid, u.pw_gid)
        except OSError:
            pass


def cmd_update_geo(args):
    from hub import geo
    print(_stamp(), geo.update(args[0] if args else None))


def cmd_import_csv(args):
    if len(args) < 2 or args[0] not in db.PRODUCT_NAMES:
        sys.exit("Usage: import-csv askmycfo|finain|personal365 <file.csv>")
    product, path = args[0], Path(args[1])
    pick = lambda row, *names: next((row[k] for k in row if k and k.strip().lower() in names and row[k]), "")
    n = skipped = 0
    with path.open(encoding="utf-8-sig", newline="") as fh, db.session() as c:
        for row in csv.DictReader(fh):
            email = db.norm_email(pick(row, "email", "email address", "e-mail", "user email"))
            if not email or db.is_forgotten(c, email):
                skipped += 1
                continue
            name = pick(row, "name", "full name", "full_name") or \
                (pick(row, "first name", "first_name", "firstname") + " " + pick(row, "last name", "last_name", "lastname")).strip()
            signed = db.parse_time(pick(row, "signed up", "signed_up", "signed up on", "created", "created time",
                                        "created_at", "date joined", "joined", "signup date"))
            login = db.parse_time(pick(row, "last login", "last_login", "last sign-in", "last seen", "last_login_at"))
            pid = db.person_id(c, email, name, signed, pick(row, "city"), pick(row, "country"))
            db.membership(c, pid, product, signed_up_at=signed, last_login_at=login,
                          plan=pick(row, "plan", "subscription plan", "course"), status=pick(row, "status", "subscription status"))
            if signed:
                db.add_event(c, pid, product, "signup", signed)
            if login:
                db.add_event(c, pid, product, "login", login)
            n += 1
        c.execute("UPDATE products SET last_sync=? WHERE code=?", (db.now(), product))
    print(f"Imported {n} people into {db.PRODUCT_NAMES[product]} ({skipped} rows without an email skipped).")


def cmd_forget(args):
    if not args:
        sys.exit("Usage: forget <email>")
    with db.session() as c:
        r = c.execute("SELECT id FROM people WHERE email=?", (db.norm_email(args[0]),)).fetchone()
        if not r:
            sys.exit("No one with that email in the hub.")
        db.forget_person(c, r["id"])
    print("Removed. New data about this email will be ignored.")


def cmd_prune(_args):
    with db.session() as c:
        print(db.prune(c))


COMMANDS = {
    "status": cmd_status, "make-owner": cmd_make_owner, "new-link": cmd_new_link,
    "product-key": cmd_product_key, "sync-askmycfo": cmd_sync_askmycfo, "sync-razorpay": cmd_sync_razorpay,
    "sync-ga": cmd_sync_ga, "sync-all": cmd_sync_all, "import-csv": cmd_import_csv,
    "forget": cmd_forget, "update-geo": cmd_update_geo, "prune": cmd_prune, "init": lambda a: (db.init(), print("Database ready:", db.db_path())),
}

if __name__ == "__main__":
    if len(sys.argv) < 2 or sys.argv[1] not in COMMANDS:
        print(__doc__)
        sys.exit(0 if len(sys.argv) < 2 else 2)
    try:
        db.init()
        COMMANDS[sys.argv[1]](sys.argv[2:])
    finally:
        _give_back_to_service_user()
