"""Findiag admin hub — one admin page for AskMyCFO, Finain Academy and Personal365.

Runs as its own small service, separate from the three products, and listens
on 127.0.0.1 only. See INSTALL.md.
"""
from __future__ import annotations

import csv
import io
import json
import os
import secrets
from datetime import timedelta
from functools import wraps
from pathlib import Path

from flask import (Flask, Response, abort, flash, g, jsonify, redirect, render_template,
                   request, session, url_for)

from hub import auth, charts, db, ingest, metrics, visuals


from hub.config import load_env_file

load_env_file()

app = Flask(__name__)
app.secret_key = os.environ.get("HUB_SECRET") or secrets.token_hex(32)
app.config.update(
    PERMANENT_SESSION_LIFETIME=timedelta(hours=8),
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE="Lax",
    SESSION_COOKIE_SECURE=os.environ.get("HUB_COOKIE_SECURE", "0") == "1",
    SESSION_COOKIE_NAME="findiag_hub",
    MAX_CONTENT_LENGTH=2 * 1024 * 1024,
)
db.init()

app.jinja_env.globals.update(
    inr=metrics.inr, count=metrics.count, when=metrics.when, ago=metrics.ago,
    date_label=metrics.date_label, minutes_label=metrics.minutes_label,
    PRODUCT_NAMES=db.PRODUCT_NAMES, PRODUCT_COLORS=db.PRODUCT_COLORS, ROLES=auth.ROLES,
    PERIODS=metrics.PERIODS, MAX_SEATS=db.MAX_SEATS, charts=charts, WEEKDAYS=visuals.WEEKDAYS,
)


# ── security helpers ────────────────────────────────────────────────────
@app.after_request
def _headers(resp):
    resp.headers["X-Frame-Options"] = "DENY"
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "no-referrer"
    resp.headers["Cache-Control"] = "no-store"
    resp.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        "font-src https://fonts.gstatic.com; img-src 'self' data:; script-src 'self'; "
        "frame-ancestors 'none'; form-action 'self'")
    return resp


def csrf_token() -> str:
    if "_csrf" not in session:
        session["_csrf"] = secrets.token_urlsafe(24)
    return session["_csrf"]


app.jinja_env.globals["csrf_token"] = csrf_token


@app.before_request
def _csrf_check():
    if request.method == "POST" and request.endpoint not in ("ingest_route",):
        tok = request.form.get("_csrf") or request.headers.get("X-CSRF")
        if not tok or not secrets.compare_digest(tok, session.get("_csrf", "")):
            abort(400, "This form expired. Go back, refresh the page and try again.")


def current_admin():
    if "admin" in g:
        return g.admin
    g.admin = None
    aid = session.get("admin_id")
    if aid:
        with db.session() as c:
            r = c.execute("SELECT * FROM admins WHERE id=? AND active=1", (aid,)).fetchone()
        if r and r["totp_on"] and session.get("pw_stamp") == r["pw_hash"][-16:]:
            g.admin = dict(r)
        else:
            session.clear()
    return g.admin


def login_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        if not current_admin():
            return redirect(url_for("login", next=request.path))
        return fn(*a, **kw)
    return wrapper


def can_see_revenue() -> bool:
    a = current_admin()
    return bool(a and a["role"] in ("owner", "full"))


def owner_required(fn):
    @wraps(fn)
    def wrapper(*a, **kw):
        adm = current_admin()
        if not adm:
            return redirect(url_for("login", next=request.path))
        if adm["role"] != "owner":
            abort(403)
        return fn(*a, **kw)
    return wrapper


@app.context_processor
def _ctx():
    return {"me": current_admin(), "see_revenue": can_see_revenue()}


def _log_signin(c, email: str, ok: bool, note: str = "") -> None:
    c.execute("INSERT INTO signin_log(email,at,ok,note,ip) VALUES (?,?,?,?,?)",
              (email[:120], db.now(), 1 if ok else 0, note[:80],
               auth.short_ip(request.headers.get("X-Real-IP") or request.remote_addr or "")))


def _too_many_tries(c, email: str) -> bool:
    n = c.execute("SELECT COUNT(*) FROM signin_log WHERE email=? AND ok=0 AND at>?",
                  (email, db.now() - 15 * 60)).fetchone()[0]
    return n >= 5


def _arg_product() -> str:
    p = request.args.get("product", "")
    return p if p in db.PRODUCT_NAMES else ""


def _arg_period(default: str = "30d") -> str:
    p = request.args.get("period", default)
    return p if p in metrics.PERIOD_LABEL else default


# ── sign in ─────────────────────────────────────────────────────────────
@app.route("/login", methods=["GET", "POST"])
def login():
    with db.session() as c:
        if not c.execute("SELECT COUNT(*) FROM admins").fetchone()[0]:
            return render_template("message.html", title="Hub not set up yet",
                                   text="Create the owner account on the server first: "
                                        "see “Make the owner account” in INSTALL.md.")
    if request.method == "POST":
        email = db.norm_email(request.form.get("email", ""))
        pw = request.form.get("password", "")
        with db.session() as c:
            if _too_many_tries(c, email):
                flash("Too many wrong tries. Wait 15 minutes and try again.", "bad")
                return render_template("login.html", step="password", email=email)
            r = c.execute("SELECT * FROM admins WHERE email=? AND active=1", (email,)).fetchone()
            if not r or not auth.check_password(r["pw_hash"], pw) or not r["totp_on"]:
                _log_signin(c, email, False, "wrong password")
                flash("That email and password don't match.", "bad")
                return render_template("login.html", step="password", email=email)
        session.clear()
        session["pending_id"] = r["id"]
        session["pending_until"] = db.now() + 300
        session["next"] = request.args.get("next") or ""
        return redirect(url_for("login_code"))
    return render_template("login.html", step="password", email="")


@app.route("/login/code", methods=["GET", "POST"])
def login_code():
    pid = session.get("pending_id")
    if not pid or session.get("pending_until", 0) < db.now():
        session.clear()
        flash("Start again with your email and password.", "bad")
        return redirect(url_for("login"))
    with db.session() as c:
        r = c.execute("SELECT * FROM admins WHERE id=? AND active=1", (pid,)).fetchone()
        if not r:
            session.clear()
            return redirect(url_for("login"))
        if request.method == "POST":
            if _too_many_tries(c, r["email"]):
                session.clear()
                flash("Too many wrong tries. Wait 15 minutes and try again.", "bad")
                return redirect(url_for("login"))
            if not auth.check_totp(r["totp_secret"], request.form.get("code", "")):
                _log_signin(c, r["email"], False, "wrong code")
                flash("That code didn't work. Use the newest code in your authenticator app.", "bad")
                return render_template("login.html", step="code", email=r["email"])
            _log_signin(c, r["email"], True)
            c.execute("UPDATE admins SET last_signin=? WHERE id=?", (db.now(), r["id"]))
            nxt = session.get("next") or ""
            session.clear()
            session.permanent = True
            session["admin_id"] = r["id"]
            session["pw_stamp"] = r["pw_hash"][-16:]
            return redirect(nxt if nxt.startswith("/") and not nxt.startswith("//") else url_for("home"))
    return render_template("login.html", step="code", email=r["email"])


@app.route("/logout", methods=["POST"])
def logout():
    session.clear()
    return redirect(url_for("login"))


@app.route("/setup/<token>", methods=["GET", "POST"])
def setup(token):
    with db.session() as c:
        r = c.execute("SELECT * FROM admins WHERE setup_token=? AND active=1", (token,)).fetchone()
        if not r or r["setup_expires"] < db.now():
            return render_template("message.html", title="This link has expired",
                                   text="Ask the hub owner for a new set-up link.")
        secret = session.get("setup_secret") if session.get("setup_for") == r["id"] else None
        if not secret:
            secret = auth.new_totp_secret()
            session["setup_secret"], session["setup_for"] = secret, r["id"]
        err = None
        if request.method == "POST":
            pw, pw2 = request.form.get("password", ""), request.form.get("password2", "")
            err = auth.password_problem(pw)
            if not err and pw != pw2:
                err = "The two passwords are different."
            if not err and not auth.check_totp(secret, request.form.get("code", "")):
                err = "That code didn't work. Scan the picture again and type the newest code."
            if not err:
                c.execute("UPDATE admins SET pw_hash=?, totp_secret=?, totp_on=1, setup_token='', "
                          "setup_expires=0 WHERE id=?", (auth.hash_password(pw), secret, r["id"]))
                _log_signin(c, r["email"], True, "account set up")
                session.clear()
                flash("All set. Sign in with your email, password and phone code.", "ok")
                return redirect(url_for("login"))
        uri = auth.totp_uri(secret, r["email"])
        return render_template("setup.html", admin=dict(r), secret=secret, qr=auth.qr_svg(uri), err=err)


# ── screens ─────────────────────────────────────────────────────────────
@app.route("/")
@login_required
def home():
    product, period = _arg_product(), _arg_period("30d")
    with db.session() as c:
        data = metrics.home(c, product, period, can_see_revenue())
        fresh = _freshness(c)
        s, e, _, _ = metrics.period_range(period)
        t = visuals.trends(c, period, product)
        share = visuals.revenue_share(c, s, e, product) if can_see_revenue() else []
        loc = visuals.locations(c, product)
    return render_template("home.html", nav="home", product=product, period=period, d=data, fresh=fresh,
                           t=t, share=share, loc=loc)


def _freshness(c) -> dict:
    r = c.execute("SELECT MAX(last_sync), MAX(last_event) FROM products").fetchone()
    return {"products": max(r[0] or 0, r[1] or 0),
            "razorpay": int(db.get_setting(c, "razorpay_last_ok", "0") or 0),
            "ga": int(db.get_setting(c, "ga_last_ok", "0") or 0)}


@app.route("/revenue")
@login_required
def revenue_page():
    if not can_see_revenue():
        abort(403)
    product, period = _arg_product(), _arg_period("30d")
    status, q = request.args.get("status", ""), request.args.get("q", "").strip()[:60]
    page = max(int(request.args.get("page", "1") or 1), 1)
    with db.session() as c:
        d = metrics.revenue(c, product, period)
        s, e = d["range"]
        if status in ("failed", "unmatched", "refunded") and period != "year":
            s = 0
        rows, total = metrics.payments_list(c, product, status, s, e, page, q=q)
        fresh = _freshness(c)
        rs, re_, _, _ = metrics.period_range(period)
        v = {"trend": visuals.revenue_trend(c, 12, product), "share": visuals.revenue_share(c, rs, re_, product),
             "methods": visuals.methods(c, rs, re_, product), "status": visuals.status_counts(c, rs, re_, product),
             "daily": visuals.trends(c, period, product)}
    return render_template("revenue.html", nav="revenue", product=product, period=period, d=d,
                           rows=rows, total=total, page=page, status=status, q=q, fresh=fresh, v=v)


@app.route("/revenue.csv")
@login_required
def revenue_csv():
    if not can_see_revenue():
        abort(403)
    product, period = _arg_product(), _arg_period("30d")
    s, e, _, _ = metrics.period_range(period)
    with db.session() as c:
        rows, _ = metrics.payments_list(c, product, request.args.get("status", ""), s, e, 1, per=100000)
    buf = io.StringIO()
    w = csv.writer(buf)
    w.writerow(["Date (India time)", "Payment id", "Name", "Email", "Product", "Plan", "Amount (Rs)",
                "Refunded (Rs)", "Status", "Method"])
    for r in rows:
        w.writerow([metrics.when(r["created_at"]), r["id"], r.get("name") or "", r["email"],
                    db.PRODUCT_NAMES.get(r["product"], "Not matched"), r["plan_name"],
                    f"{r['amount_paise'] / 100:.2f}", f"{r['refunded_paise'] / 100:.2f}", r["status"], r["method"]])
    return Response("\ufeff" + buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": f"attachment; filename=findiag-payments-{period}.csv"})


@app.route("/users")
@login_required
def users_page():
    product, flt = _arg_product(), request.args.get("filter", "")
    q = request.args.get("q", "").strip()[:80]
    page = max(int(request.args.get("page", "1") or 1), 1)
    with db.session() as c:
        allrows = metrics.people_rows(c, product)
        s, e, _, _ = metrics.period_range("30d")
        active = metrics.active_people(c, s, e, product)
        v = {"weekly": visuals.signups_weekly(c, 12, product), "heat": visuals.signin_heat(c, product),
             "cohorts": visuals.cohorts(c, product), "trend": visuals.trends(c, "30d", product)}
    counts = {k: len(metrics.filter_people(allrows, k, "")) for k in
              ("", "paying", "never_paid", "inactive", "failed", "multi")}
    rows = metrics.filter_people(allrows, flt, q)
    per = 25
    return render_template("users.html", nav="users", product=product, flt=flt, q=q, page=page,
                           rows=rows[(page - 1) * per: page * per], total=len(rows), per=per,
                           counts=counts, active=active, v=v)


@app.route("/users.csv")
@login_required
def users_csv():
    product, flt, q = _arg_product(), request.args.get("filter", ""), request.args.get("q", "")
    with db.session() as c:
        rows = metrics.filter_people(metrics.people_rows(c, product), flt, q)
    buf = io.StringIO()
    w = csv.writer(buf)
    head = ["Name", "Email", "Products", "Signed up", "Last seen", "Minutes (30 days)", "Status"]
    if can_see_revenue():
        head.insert(6, "Total paid (Rs)")
    w.writerow(head)
    for r in rows:
        line = [r["name"], r["email"], ", ".join(db.PRODUCT_NAMES[p] for p in r["products"]),
                metrics.date_label(r["signed"]), metrics.when(r["seen"]), r["minutes"], r["status"]]
        if can_see_revenue():
            line.insert(6, f"{r['paid'] / 100:.2f}")
        w.writerow(line)
    return Response("\ufeff" + buf.getvalue(), mimetype="text/csv",
                    headers={"Content-Disposition": "attachment; filename=findiag-users.csv"})


@app.route("/users/<int:pid>")
@login_required
def user_page(pid):
    with db.session() as c:
        d = metrics.person(c, pid, can_see_revenue())
        places = visuals.person_places(c, pid) if d else []
    if not d:
        abort(404)
    return render_template("user.html", nav="users", d=d, places=places)


@app.route("/users/<int:pid>/export")
@login_required
def user_export(pid):
    with db.session() as c:
        d = metrics.person_export(c, pid)
    if not d:
        abort(404)
    return Response(json.dumps(d, indent=2, ensure_ascii=False), mimetype="application/json",
                    headers={"Content-Disposition": f"attachment; filename=findiag-person-{pid}.json"})


@app.route("/users/<int:pid>/remove", methods=["POST"])
@owner_required
def user_remove(pid):
    if request.form.get("confirm", "").strip().lower() != "remove":
        flash("Type REMOVE to confirm.", "bad")
        return redirect(url_for("user_page", pid=pid))
    with db.session() as c:
        db.forget_person(c, pid)
    flash("Removed from the hub. Their activity is deleted and new data about them will be ignored.", "ok")
    return redirect(url_for("users_page"))


@app.route("/products")
@login_required
def products_page():
    with db.session() as c:
        rows = metrics.products(c, can_see_revenue())
        fresh = _freshness(c)
        t = visuals.trends(c, "30d", "")
    return render_template("products.html", nav="products", rows=rows, fresh=fresh, t=t)


@app.route("/products/<code>", methods=["POST"])
@owner_required
def product_update(code):
    if code not in db.PRODUCT_NAMES:
        abort(404)
    site = request.form.get("site_url", "").strip()[:200]
    if site and not site.startswith(("http://", "https://")):
        site = "https://" + site
    prop = "".join(ch for ch in request.form.get("ga_property", "") if ch.isdigit())[:20]
    with db.session() as c:
        c.execute("UPDATE products SET site_url=?, ga_property=? WHERE code=?", (site, prop, code))
    flash(f"Saved {db.PRODUCT_NAMES[code]}.", "ok")
    return redirect(url_for("products_page"))


@app.route("/locations")
@login_required
def locations_page():
    from hub import geo
    product = _arg_product()
    with db.session() as c:
        loc = visuals.locations(c, product)
        enabled = db.get_setting(c, "geo_enabled", "1") == "1"
    return render_template("locations.html", nav="locations", product=product, loc=loc,
                           geo_ready=geo.available(), geo_on=enabled)


@app.route("/traffic")
@login_required
def traffic_page():
    from hub import sync_ga
    product = _arg_product()
    with db.session() as c:
        d = metrics.traffic(c, product)
        props = {r["code"]: r["ga_property"] for r in c.execute("SELECT code, ga_property FROM products")}
    return render_template("traffic.html", nav="traffic", product=product, d=d,
                           ga_key=sync_ga.configured(), props=props)


@app.route("/team")
@login_required
def team_page():
    with db.session() as c:
        admins = [dict(r) for r in c.execute("SELECT * FROM admins ORDER BY role='owner' DESC, created_at")]
        plans = [dict(r) for r in c.execute("SELECT m.*, (SELECT COALESCE(SUM(amount_paise-refunded_paise),0) "
                                            "FROM payments p WHERE p.match_key=m.match_key AND p.status IN "
                                            "('captured','refunded')) AS net FROM plan_map m "
                                            "ORDER BY m.product='' DESC, m.guessed DESC, m.last_seen DESC")]
        log = [dict(r) for r in c.execute("SELECT * FROM signin_log ORDER BY at DESC LIMIT 20")]
        retention = db.get_setting(c, "retention_months", "12")
        geo_on = db.get_setting(c, "geo_enabled", "1") == "1"
    new_link = session.pop("new_link", None)
    return render_template("team.html", nav="team", admins=admins, plans=plans, log=log,
                           retention=retention, new_link=new_link, geo_on=geo_on,
                           seats=sum(1 for a in admins if a["active"]))


def _setup_link(token: str) -> str:
    base = os.environ.get("HUB_PUBLIC_URL", "").rstrip("/") or request.host_url.rstrip("/")
    return f"{base}/setup/{token}"


@app.route("/team/invite", methods=["POST"])
@owner_required
def team_invite():
    email = db.norm_email(request.form.get("email", ""))
    name = request.form.get("name", "").strip()[:80]
    role = request.form.get("role", "limited")
    if role not in ("full", "limited") or "@" not in email:
        flash("Enter a name, an email and an access level.", "bad")
        return redirect(url_for("team_page"))
    with db.session() as c:
        seats = c.execute("SELECT COUNT(*) FROM admins WHERE active=1").fetchone()[0]
        if seats >= db.MAX_SEATS:
            flash(f"All {db.MAX_SEATS} places are used. Remove someone first.", "bad")
            return redirect(url_for("team_page"))
        if c.execute("SELECT 1 FROM admins WHERE email=?", (email,)).fetchone():
            flash("That email already has a hub account.", "bad")
            return redirect(url_for("team_page"))
        tok = auth.new_token()
        c.execute("INSERT INTO admins(email,name,role,setup_token,setup_expires,created_at) VALUES (?,?,?,?,?,?)",
                  (email, name, role, tok, db.now() + 48 * 3600, db.now()))
    session["new_link"] = {"name": name or email, "link": _setup_link(tok)}
    return redirect(url_for("team_page"))


@app.route("/team/<int:aid>", methods=["POST"])
@owner_required
def team_change(aid):
    action = request.form.get("action", "")
    me = current_admin()
    with db.session() as c:
        r = c.execute("SELECT * FROM admins WHERE id=?", (aid,)).fetchone()
        if not r or r["role"] == "owner":
            flash("The owner account can't be changed here.", "bad")
            return redirect(url_for("team_page"))
        if action == "role" and request.form.get("role") in ("full", "limited"):
            c.execute("UPDATE admins SET role=? WHERE id=?", (request.form["role"], aid))
            flash(f"Access changed for {r['name'] or r['email']}.", "ok")
        elif action == "new_link":
            tok = auth.new_token()
            c.execute("UPDATE admins SET setup_token=?, setup_expires=?, totp_on=0, pw_hash='' WHERE id=?",
                      (tok, db.now() + 48 * 3600, aid))
            session["new_link"] = {"name": r["name"] or r["email"], "link": _setup_link(tok)}
        elif action == "remove":
            c.execute("DELETE FROM admins WHERE id=? AND id<>?", (aid, me["id"]))
            flash(f"{r['name'] or r['email']} can no longer sign in.", "ok")
    return redirect(url_for("team_page"))


@app.route("/team/plan", methods=["POST"])
@owner_required
def team_plan():
    from hub import sync_razorpay
    key, product = request.form.get("match_key", ""), request.form.get("product", "")
    if product not in db.PRODUCT_NAMES and product != "":
        abort(400)
    with db.session() as c:
        n = sync_razorpay.apply_mapping(c, key, product)
    flash(f"Saved. {n} payments updated.", "ok")
    return redirect(url_for("team_page") + "#plans")


@app.route("/team/privacy", methods=["POST"])
@owner_required
def team_privacy():
    if "geo" in request.form:
        on = request.form.get("geo") == "1"
        with db.session() as c:
            db.set_setting(c, "geo_enabled", "1" if on else "0")
        flash("City from sign-ins is on." if on else "City from sign-ins is off. No new locations will be recorded.", "ok")
        return redirect(url_for("team_page") + "#privacy")
    m = request.form.get("retention", "12")
    if m not in ("6", "12", "24"):
        abort(400)
    with db.session() as c:
        db.set_setting(c, "retention_months", m)
    flash(f"Detailed activity will be kept for {m} months, then only monthly totals.", "ok")
    return redirect(url_for("team_page") + "#privacy")


# ── events from the products ────────────────────────────────────────────
@app.route("/ingest", methods=["POST"])
def ingest_route():
    product = request.headers.get("X-Hub-Product", "")
    ok, why = ingest.verify(product, request.headers.get("X-Hub-Time", ""),
                            request.headers.get("X-Hub-Signature", ""), request.get_data())
    if not ok:
        return jsonify(ok=False, error=why), 401
    try:
        res = ingest.apply(product, request.get_data())
    except ValueError as e:
        return jsonify(ok=False, error=str(e)), 400
    return jsonify(ok=True, **res)


@app.route("/health")
def health():
    return jsonify(ok=True)


@app.errorhandler(403)
def _e403(e):
    return render_template("message.html", title="Not available for your access level",
                           text="Ask the hub owner if you need this."), 403


@app.errorhandler(404)
def _e404(e):
    return render_template("message.html", title="Page not found", text="Use the menu on the left."), 404


@app.errorhandler(400)
def _e400(e):
    return render_template("message.html", title="Something was wrong with that request",
                           text=getattr(e, "description", "") or ""), 400


if __name__ == "__main__":
    app.run(host="127.0.0.1", port=int(os.environ.get("HUB_PORT", "8091")), debug=False)
