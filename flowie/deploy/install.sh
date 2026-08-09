#!/usr/bin/env bash
# One-shot VPS setup. Run as root on a fresh Ubuntu box, after DNS for
# flowie.taasflow.com already points here (Caddy needs it for the certificate).
#
#   curl -fsSL https://raw.githubusercontent.com/.../deploy/install.sh | bash
# or just read it and do the six things by hand — it is short on purpose.
set -euo pipefail

DOMAIN="${DOMAIN:-flowie.taasflow.com}"
REPO="${REPO:-}"           # optional: git URL to clone into /opt/flowie
APP_DIR=/opt/flowie

echo "→ packages"
apt-get update -qq
apt-get install -y -qq curl ca-certificates fail2ban ufw git build-essential debian-keyring debian-archive-keyring apt-transport-https

echo "→ node 22"
if ! command -v node >/dev/null || [ "$(node -v | cut -d. -f1 | tr -d v)" -lt 20 ]; then
  curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
  apt-get install -y -qq nodejs
fi

echo "→ caddy"
if ! command -v caddy >/dev/null; then
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -qq && apt-get install -y -qq caddy
fi

echo "→ user + app"
id -u flowie >/dev/null 2>&1 || useradd --system --create-home --home-dir /home/flowie --shell /usr/sbin/nologin flowie
mkdir -p "$APP_DIR"
if [ -n "$REPO" ] && [ ! -d "$APP_DIR/.git" ]; then
  git clone "$REPO" "$APP_DIR"
fi
cd "$APP_DIR"
npm ci --omit=dev
mkdir -p "$APP_DIR/state"
chown -R flowie:flowie "$APP_DIR"

echo "→ secrets"
if [ ! -f "$APP_DIR/.env" ]; then
  cp "$APP_DIR/.env.example" "$APP_DIR/.env"
  chown flowie:flowie "$APP_DIR/.env"
  chmod 600 "$APP_DIR/.env"
  echo "   !! edit $APP_DIR/.env before starting — `npm run doctor` lists what's missing"
fi

echo "→ caddy config"
sed "s/flowie.taasflow.com/$DOMAIN/" "$APP_DIR/deploy/Caddyfile" > /etc/caddy/Caddyfile
systemctl reload caddy || systemctl restart caddy

echo "→ service"
cp "$APP_DIR/deploy/flowie.service" /etc/systemd/system/flowie.service
systemctl daemon-reload
systemctl enable flowie

echo "→ firewall (ssh + https only; the bot endpoint is behind caddy)"
ufw allow OpenSSH
ufw allow 443/tcp
ufw allow 80/tcp
ufw --force enable

echo "→ fail2ban"
systemctl enable --now fail2ban

cat <<EOF

Done. Next:
  1. edit $APP_DIR/.env
  2. sudo -u flowie npm --prefix $APP_DIR run doctor
  3. systemctl start flowie && journalctl -u flowie -f
  4. messaging endpoint for the Azure Bot resource: https://$DOMAIN/api/messages
EOF
