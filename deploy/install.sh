#!/usr/bin/env bash
# Findiag hub: first install AND every later update. Run as root from the unzipped folder:
#   bash deploy/install.sh
# Touches only /var/www/findiag-hub, its own service (findiag-hub) and one cron line.
# AskMyCFO, Finain, Personal365, nginx and the firewall are not changed.
set -euo pipefail

BASE=/var/www/findiag-hub
SRC="$(cd "$(dirname "$0")/.." && pwd)"
STAMP=$(date +%Y%m%d_%H%M%S)
SVC_USER=findiaghub

[ "$(id -u)" = "0" ] || { echo "Run as root."; exit 1; }
[ -f "$SRC/app.py" ] || { echo "Run this from the unzipped findiag-hub folder."; exit 1; }
command -v python3 >/dev/null || { echo "python3 is missing."; exit 1; }
python3 -c "import venv, ensurepip" 2>/dev/null || { echo "Install python venv first:  apt install -y python3-venv"; exit 1; }

PORT=8091
if [ -f "$BASE/hub.env" ]; then
  PORT=$(grep -E '^HUB_PORT=' "$BASE/hub.env" | cut -d= -f2 || echo 8091); PORT=${PORT:-8091}
fi
if ! systemctl is-active --quiet findiag-hub 2>/dev/null; then
  if ss -ltn 2>/dev/null | awk '{print $4}' | grep -qE "[:.]$PORT\$"; then
    echo "Port $PORT is already used by another program. Put a free port in $BASE/hub.env as HUB_PORT=... and run again."
    exit 1
  fi
fi

echo "== 1. Service user and folders"
id -u "$SVC_USER" >/dev/null 2>&1 || useradd --system --no-create-home --shell /usr/sbin/nologin "$SVC_USER"
mkdir -p "$BASE/data" "$BASE/backups"

echo "== 2. Code"
if [ -d "$BASE/app" ]; then
  tar -czf "$BASE/backups/app_before_$STAMP.tgz" -C "$BASE" app
  [ -f "$BASE/data/hub.sqlite3" ] && cp -p "$BASE/data/hub.sqlite3" "$BASE/backups/hub_before_$STAMP.sqlite3"
  rm -rf "$BASE/app.new"
fi
mkdir -p "$BASE/app.new"
( cd "$SRC" && tar --exclude='./data' --exclude='*.pyc' --exclude='__pycache__' -cf - . ) | tar -xf - -C "$BASE/app.new"
rm -rf "$BASE/app.old"; [ -d "$BASE/app" ] && mv "$BASE/app" "$BASE/app.old"
mv "$BASE/app.new" "$BASE/app"
rm -rf "$BASE/app.old"
find "$BASE/app" -type d -exec chmod 755 {} \; ; find "$BASE/app" -type f -exec chmod 644 {} \;
chmod 755 "$BASE/app/deploy/install.sh" "$BASE/app/tools/hub.py"

echo "== 3. Python packages (own venv; AskMyCFO's is not touched)"
[ -x "$BASE/venv/bin/python3" ] || python3 -m venv "$BASE/venv"
"$BASE/venv/bin/pip" install -q --upgrade pip
"$BASE/venv/bin/pip" install -q -r "$BASE/app/requirements.txt"

echo "== 4. Settings file"
touch "$BASE/hub.env"
# add any setting that is missing; existing lines (keys, port) are never changed
SECRET=$(python3 -c 'import secrets;print(secrets.token_hex(32))')
while IFS= read -r line; do
  case "$line" in ''|'#'*) continue ;; esac
  key=${line%%=*}
  if ! grep -qE "^#?$key=" "$BASE/hub.env"; then
    [ "$key" = "HUB_SECRET" ] && line="HUB_SECRET=$SECRET"
    [ "$key" = "HUB_PORT" ] && line="HUB_PORT=$PORT"
    echo "$line" >> "$BASE/hub.env"
  fi
done < "$BASE/app/hub.env.example"
for key in RAZORPAY_KEY_ID RAZORPAY_KEY_SECRET HUB_PUBLIC_URL HUB_COOKIE_SECURE; do
  grep -qE "^#?$key=" "$BASE/hub.env" || grep -E "^#$key=" "$BASE/app/hub.env.example" >> "$BASE/hub.env"
done
grep -q '^HUB_SECRET=change-me' "$BASE/hub.env" && sed -i "s/^HUB_SECRET=change-me/HUB_SECRET=$SECRET/" "$BASE/hub.env"
chown root:root "$BASE/hub.env"; chmod 600 "$BASE/hub.env"

echo "== 5. Database"
HUB_ENV_FILE="$BASE/hub.env" "$BASE/venv/bin/python3" "$BASE/app/tools/hub.py" init
chown -R "$SVC_USER:$SVC_USER" "$BASE/data"; chmod 750 "$BASE/data"
[ -f "$BASE/data/ga-service-account.json" ] && chmod 640 "$BASE/data/ga-service-account.json"
ls -1t "$BASE"/backups/app_before_*.tgz 2>/dev/null | tail -n +11 | xargs -r rm -f
ls -1t "$BASE"/backups/hub_before_*.sqlite3 2>/dev/null | tail -n +11 | xargs -r rm -f

echo "== 6. Service"
cp "$BASE/app/deploy/findiag-hub.service" /etc/systemd/system/findiag-hub.service
systemctl daemon-reload
systemctl enable --quiet findiag-hub
systemctl restart findiag-hub

echo "== 7. Sync every 10 minutes (cron)"
LINE="*/10 * * * * cd $BASE/app && HUB_ENV_FILE=$BASE/hub.env $BASE/venv/bin/python3 tools/hub.py sync-all >> /var/log/findiag-hub-sync.log 2>&1"
( crontab -l 2>/dev/null | grep -v 'findiag-hub/app && ' ; echo "$LINE" ) | crontab -

sleep 2
if curl -fsS "http://127.0.0.1:$PORT/health" >/dev/null; then
  echo "== Done. The hub is running on 127.0.0.1:$PORT (not open to the internet)."
else
  echo "!! The hub did not answer. Show this to Claude:  journalctl -u findiag-hub -n 40 --no-pager"
  exit 1
fi
