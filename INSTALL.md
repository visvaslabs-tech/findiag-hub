# Findiag hub: install and use (29 Dec 2026)

The hub is its own small app on the Ubuntu server, separate from AskMyCFO, Finain and Personal365. It:
- listens on `127.0.0.1:8091` only, so it isn't open to the internet;
- reads AskMyCFO's files read-only;
- doesn't change nginx, the firewall or the other sites.

Everything below is pasted into the server terminal as **root**.

---

## 1. Upload
With WinSCP, put `findiag-hub_2026-12-29.zip` in `/root/askmycfo/deploy/`.

## 2. Install
```
cd /root/askmycfo/deploy && rm -rf findiag-hub && unzip -q findiag-hub_2026-12-29.zip && bash findiag-hub/deploy/install.sh
```
It ends with **"Done. The hub is running on 127.0.0.1:8091"**.

If it says the port is used, run this, then paste step 2 again:
```
mkdir -p /var/www/findiag-hub && echo HUB_PORT=8092 > /var/www/findiag-hub/hub.env
```
After that, use 8092 instead of 8091 everywhere below.

## 3. Make the owner account
Use your own email and name:
```
cd /var/www/findiag-hub/app && /var/www/findiag-hub/venv/bin/python3 tools/hub.py make-owner you@askmycfo.ai "Your Name"
```
It prints a set-up link like `http://localhost:8091/setup/...`. Keep it for step 4. It works once, within 48 hours.

## 4. Open the hub from your laptop
The hub has no web address yet, so you reach it through a private tunnel over your server login.

1. On your Windows laptop, open **PowerShell**.
2. Paste this, putting your server's IP address in place of `SERVER_IP`, and type your server password when asked:
   ```
   ssh -L 8091:127.0.0.1:8091 root@SERVER_IP
   ```
3. Leave that window open.
4. Open the set-up link from step 3 in Chrome on the laptop.
5. Choose a password. In **Google Authenticator** or **Microsoft Authenticator** on your phone, tap **+**, scan the picture, and type the 6-digit code.

From then on: open the PowerShell tunnel, go to **http://localhost:8091**, and sign in with your email, password and phone code.

If you use PuTTY instead: go to Connection → SSH → Tunnels. Set Source port `8091` and Destination `127.0.0.1:8091`, click **Add**, then connect as usual.

## 5. Bring in AskMyCFO
This reads AskMyCFO's users, sign-ins and payments. It changes nothing in AskMyCFO.
```
cd /var/www/findiag-hub/app && /var/www/findiag-hub/venv/bin/python3 tools/hub.py sync-askmycfo
```
After this it repeats by itself every 10 minutes. From now on, each new AskMyCFO sign-in is added to the hub's history.

## 6. Connect Razorpay (payments for all three products)
> **Never click "Regenerate key" in Razorpay.** It would stop payments on all three sites.

The hub needs the same **live** key that Finain or Personal365 already uses for real payments. It only reads with it.

1. Open the hub's settings file:
   ```
   nano /var/www/findiag-hub/hub.env
   ```
2. Remove the `#` in front of `RAZORPAY_KEY_ID=` and `RAZORPAY_KEY_SECRET=`.
3. Copy the live key id and secret in from that product's own settings file on the server.
4. Save with Ctrl+O, Enter, then Ctrl+X.
5. Don't send these values in a chat or a screenshot.

Then read all payments since 1 Jan 2024:
```
cd /var/www/findiag-hub/app && /var/www/findiag-hub/venv/bin/python3 tools/hub.py sync-razorpay --full
```
In the hub, open **Team & access → Which product each payment belongs to**:
- **Confirm** each guessed plan.
- Pick a product for any row marked "Needs a product".

## 7. Finain Academy and Personal365
Their users come in when their code is connected, which needs a small change in each app; see `client/README.md`.

Until then, you can load a CSV export. For Personal365, download a CSV of the users table from Airtable. Upload it with WinSCP to `/root/askmycfo/deploy/`, then:
```
cd /var/www/findiag-hub/app && /var/www/findiag-hub/venv/bin/python3 tools/hub.py import-csv personal365 /root/askmycfo/deploy/personal365_users.csv
```
The CSV needs an `email` column. These columns are used if present: name, signed up / created, last login, plan, status.

## 8. Google Analytics (Website traffic page)
1. In each site's GA property, add **sales@askmycfo.ai** as Administrator.
2. In Google Cloud, signed in as sales@askmycfo.ai:
   - create a project, turn on the **Google Analytics Data API**, and create a **service account**;
   - under Keys → Add key → JSON, download the file.
3. In each GA property, go to Admin → Property access management and add the service account's email as **Viewer**.
4. With WinSCP, upload the JSON file as `/var/www/findiag-hub/data/ga-service-account.json`. Then:
   ```
   chown findiaghub:findiaghub /var/www/findiag-hub/data/ga-service-account.json && chmod 640 /var/www/findiag-hub/data/ga-service-account.json
   ```
5. In the hub, on **Products → Edit**, type each site's GA property id: numbers only, from GA Admin → Property details.
6. Read 14 months of history:
   ```
   cd /var/www/findiag-hub/app && /var/www/findiag-hub/venv/bin/python3 tools/hub.py sync-ga --full
   ```

## 9. Locations (city of each sign-in)
Download the free city list once. After that it refreshes by itself every month.
```
cd /var/www/findiag-hub/app && /var/www/findiag-hub/venv/bin/python3 tools/hub.py update-geo
```
Cities then come from the sign-ins each product sends (client/README.md). This is city level only: the visitor's internet address is used once to find the city on your own server, then thrown away. The owner can switch it off in **Team & access → Privacy**.

AskMyCFO's old history has no cities, because it never kept addresses. Cities start from the day its sign-ins are connected.

---

## Everyday commands
```
cd /var/www/findiag-hub/app && /var/www/findiag-hub/venv/bin/python3 tools/hub.py status
tail -n 30 /var/log/findiag-hub-sync.log          # what the 10-minute sync did
systemctl status findiag-hub --no-pager           # is the hub running
```

- **Lost phone or forgot password:** run `tools/hub.py new-link their@email`, the same way as step 3. It prints a new set-up link.
- **Remove a person on request:** open them in Users and use **Remove from hub**, or run `tools/hub.py forget their@email`.

## Updating later
Upload the new ZIP and paste step 2 again. Your data, settings and accounts stay. A copy of the old code and database is kept in `/var/www/findiag-hub/backups/`.

## Open the hub in any browser (its own web address)
**No domain? Use the free address.** On the server:
```
cd /var/www/findiag-hub/app && bash deploy/add-web-address.sh auto
```
It gives the hub a free address made from the server's IP (like `hub.72-60-10-25.sslip.io`), with https. Open the address it prints. Nothing to buy or set up.

**Your own name instead (optional):**
1. Hostinger → **Domains → askmycfo.ai → DNS / Nameservers** → add a record:
   Type **A**, Name **hub**, Points to **your server's IP** (the same IP as askmycfo.ai), TTL **300**. Wait 5–30 minutes.
2. On the server:
   ```
   cd /var/www/findiag-hub/app && bash deploy/add-web-address.sh hub.askmycfo.ai
   ```
   It checks the address points to this server, adds one new nginx site (other sites are not touched), gets the free https certificate and switches the hub to the new address.
3. Open **https://hub.askmycfo.ai** from any computer or phone. Sign in with email, password and phone code.

## Removing the hub completely
```
systemctl disable --now findiag-hub; rm /etc/systemd/system/findiag-hub.service; crontab -l | grep -v 'findiag-hub/app && ' | crontab -; rm -rf /var/www/findiag-hub
```
