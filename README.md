# Findiag admin hub

One admin page for Findiag Innovations covering AskMyCFO, Finain Academy and Personal365:
- sign-ups, sign-ins and time spent per person and per product
- who paid how much, and for which product (one Razorpay account)
- old data from AskMyCFO, Razorpay and CSV imports
- Google Analytics for all three sites

Install and use: **INSTALL.md**. Connecting a product's code: **client/README.md**.

| Part | Where |
|---|---|
| Web app (Flask, gunicorn, 127.0.0.1 only) | `app.py`, `templates/`, `static/` |
| Database (one SQLite file) | `hub/db.py` → `/var/www/findiag-hub/data/hub.sqlite3` |
| Numbers for each screen | `hub/metrics.py` |
| Sign-in: password + phone code (TOTP), max 6 people | `hub/auth.py` |
| Events from the products (signed with HMAC) | `hub/ingest.py`, `POST /ingest` |
| AskMyCFO history (read-only, no AskMyCFO change) | `hub/sync_askmycfo.py` |
| Razorpay payments (read-only) | `hub/sync_razorpay.py` |
| Google Analytics totals | `hub/sync_ga.py` |
| Server commands | `tools/hub.py` |
| Install / update | `deploy/install.sh` |

## Privacy
- Never recorded: passwords, typed text, page contents, or product users' IP addresses. A page address is stored without anything after `?`, and ids inside it are blanked.
- Detailed activity is kept for 12 months by default (6 or 24 can be chosen in Team & access), then rolled into monthly totals.
- A person can be removed on request (Users → person → Remove from hub). Anything new about them is ignored afterwards.
- Hub sign-ins are logged with a shortened network address.
- Keys are kept only in `/var/www/findiag-hub/hub.env` (600) and the GA key file, never in code or a ZIP.

## Access levels
- **Owner:** everything, including Team & access.
- **Full access:** everything except managing the team.
- **Users & traffic, no revenue:** no Revenue page and no amounts anywhere.
