#!/usr/bin/env bash
# Give the Findiag hub its own web address with https.
#   bash deploy/add-web-address.sh auto              free address, no domain needed (hub.<your-ip>.sslip.io)
#   bash deploy/add-web-address.sh hub.askmycfo.ai   your own name (add a DNS "A" record to this server's IP first)
# Adds ONE new nginx site (findiag-hub). Other sites, nginx defaults and the firewall are not changed.
set -euo pipefail

DOMAIN="${1:-}"
EMAIL="${2:-sales@askmycfo.ai}"
BASE=/var/www/findiag-hub
SITE=/etc/nginx/sites-available/findiag-hub

[ "$(id -u)" = "0" ] || { echo "Run as root."; exit 1; }
[ -n "$DOMAIN" ] || { echo "Usage: bash deploy/add-web-address.sh auto   (or your own name, e.g. hub.askmycfo.ai)"; exit 1; }
if [ "$DOMAIN" = "auto" ]; then
  IP=$(curl -4 -fsS --max-time 8 https://api.ipify.org 2>/dev/null || hostname -I | awk '{print $1}')
  [ -n "$IP" ] || { echo "Could not find this server's public IP."; exit 1; }
  DOMAIN="hub.${IP//./-}.sslip.io"     # free: sslip.io answers with the IP written in the name
  echo "Free address for this server: $DOMAIN"
fi
[ -f "$BASE/hub.env" ] || { echo "Install the hub first (deploy/install.sh)."; exit 1; }
command -v nginx >/dev/null || { echo "nginx is not installed on this server."; exit 1; }
PORT=$(grep -E '^HUB_PORT=' "$BASE/hub.env" | cut -d= -f2); PORT=${PORT:-8091}

echo "== 1. Checking that $DOMAIN points to this server"
DNS_IP=$(getent ahostsv4 "$DOMAIN" | awk 'NR==1{print $1}')
MY_IPS=$(hostname -I 2>/dev/null || true)
PUBLIC_IP=$(curl -4 -fsS --max-time 8 https://api.ipify.org 2>/dev/null || true)
if [ -z "$DNS_IP" ]; then
  echo "   $DOMAIN does not exist yet in DNS. Add the A record, wait 5-30 minutes, then run this again."; exit 1
fi
if ! echo " $MY_IPS $PUBLIC_IP " | grep -q " $DNS_IP "; then
  echo "   $DOMAIN points to $DNS_IP, but this server is ${PUBLIC_IP:-$MY_IPS}."
  echo "   Fix the A record (or wait for it to update), then run this again."; exit 1
fi
echo "   OK: $DOMAIN -> $DNS_IP"

echo "== 2. nginx site for $DOMAIN"
if [ -f "$SITE" ] && ! grep -q "server_name $DOMAIN;" "$SITE"; then
  cp "$SITE" "$SITE.bak_$(date +%Y%m%d_%H%M%S)"
fi
if ! grep -q "server_name $DOMAIN;" "$SITE" 2>/dev/null; then
cat > "$SITE" <<EOF
# Findiag hub (added by deploy/add-web-address.sh)
server {
    listen 80;
    server_name $DOMAIN;

    client_max_body_size 5m;
    location = /ingest { deny all; }      # products send events on 127.0.0.1 only

    location / {
        proxy_pass http://127.0.0.1:$PORT;
        proxy_set_header Host \$host;
        proxy_set_header X-Real-IP \$remote_addr;
        proxy_set_header X-Forwarded-For \$proxy_add_x_forwarded_for;
        proxy_set_header X-Forwarded-Proto \$scheme;
        proxy_read_timeout 120s;
    }
}
EOF
fi
ln -sf "$SITE" /etc/nginx/sites-enabled/findiag-hub
if ! nginx -t 2>/tmp/findiag-nginx-test.txt; then
  cat /tmp/findiag-nginx-test.txt
  rm -f /etc/nginx/sites-enabled/findiag-hub
  echo "!! nginx did not accept the new site, so it was taken out again. Nothing else changed. Show this to Claude."
  exit 1
fi
systemctl reload nginx

echo "== 3. https certificate"
if ! command -v certbot >/dev/null; then
  apt-get install -y certbot python3-certbot-nginx
fi
SCHEME=https
if ! certbot --nginx -d "$DOMAIN" --redirect --non-interactive --agree-tos -m "$EMAIL" --keep-until-expiring; then
  SCHEME=http
  echo "!! The free https certificate could not be issued right now (see the lines above)."
  echo "   The hub will open on http for now. Don't use real passwords on it until https works:"
  echo "   run this same command again later to retry."
fi

echo "== 4. Hub settings for the new address"
set_env() {
  if grep -qE "^#?$1=" "$BASE/hub.env"; then
    sed -i "s|^#\?$1=.*|$1=$2|" "$BASE/hub.env"
  else
    echo "$1=$2" >> "$BASE/hub.env"
  fi
}
set_env HUB_PUBLIC_URL "$SCHEME://$DOMAIN"
set_env HUB_COOKIE_SECURE "$([ "$SCHEME" = https ] && echo 1 || echo 0)"
chmod 600 "$BASE/hub.env"
systemctl restart findiag-hub
sleep 2

if curl -fsS "$SCHEME://$DOMAIN/health" >/dev/null; then
  echo "== Done. Open $SCHEME://$DOMAIN in any browser."
else
  echo "!! $SCHEME://$DOMAIN did not answer yet. Wait a minute and open it in the browser; if it still fails, show Claude:"
  echo "   systemctl status findiag-hub --no-pager; journalctl -u findiag-hub -n 30 --no-pager"
fi
