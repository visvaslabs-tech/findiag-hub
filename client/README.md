# Connecting a product to the Findiag hub

Do this once in each product: Finain Academy, Personal365, and later AskMyCFO (for time spent). It adds four small calls and one script. If the hub is stopped, the product keeps working and the events are sent later.

## 1. Key
On the server:
```
cd /var/www/findiag-hub/app && /var/www/findiag-hub/venv/bin/python3 tools/hub.py product-key finain
```
It prints two lines. Add them, plus `FINDIAG_HUB_PRODUCT=finain`, to that product's own env file on the server:
```
FINDIAG_HUB_URL=http://127.0.0.1:8091
FINDIAG_HUB_KEY=...
FINDIAG_HUB_PRODUCT=finain
```
Use `personal365` or `askmycfo` for the other products.

## 2. Code (Python / Flask)
Copy `findiag_hub_client.py` next to the app's `app.py`, then:

```python
import findiag_hub_client as hub

# after a new account is created
hub.signup(email, name, source=request.args.get("utm_source") or request.referrer or "")

# after a successful sign-in (not when an admin opens someone's account)
hub.login(email)

# on sign-out
hub.logout(email)

# once, where the app is created, for time spent
app.register_blueprint(hub.beat_blueprint(lambda: session.get("email")))
```

`session.get("email")` must return the signed-in person's email, or None. Use whatever the app keeps in its session.

## 3. Time spent
Copy `heartbeat.js` into the app's `static/` folder. Add this line to the template for signed-in pages:
```html
<script src="/static/heartbeat.js" defer></script>
```
If the app checks a CSRF token on POST requests, also set `window.FINDIAG_HUB_CSRF` to the token on the page. Otherwise, exempt `/hub/beat` from the check.

## What is sent
Only these, signed with the product's key:
- email and name
- the time
- the page path, without anything after `?`
- phone or computer
- where a new account came from (for example `google`)
- the visitor's IP address, at sign-up, sign-in and first page view; the hub uses it once to find the city, then throws it away

Never sent: passwords, form contents, page contents.
