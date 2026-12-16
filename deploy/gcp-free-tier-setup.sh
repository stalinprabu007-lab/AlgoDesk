#!/usr/bin/env bash
set -euo pipefail

# One-shot safe & fast setup script for Google Cloud Free Tier (e2-micro Ubuntu/Debian VM)
# Run as root or with sudo: sudo bash deploy/gcp-free-tier-setup.sh

APP_DIR="${APP_DIR:-/opt/algodesk}"
DATA_DIR="${DATA_DIR:-/var/lib/algodesk}"
BACKUP_DIR="${BACKUP_DIR:-/var/backups/algodesk}"
SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"

echo "==> [1/7] Configuring 2 GB swap safety net for 1 GB RAM Free Tier..."
if ! swapon --show | grep -q '/swapfile'; then
  fallocate -l 2G /swapfile || dd if=/dev/zero of=/swapfile bs=1M count=2048
  chmod 600 /swapfile
  mkswap /swapfile
  swapon /swapfile
  if ! grep -q '/swapfile' /etc/fstab; then
    echo '/swapfile none swap sw 0 0' >> /etc/fstab
  fi
  sysctl -w vm.swappiness=10 >/dev/null
  echo 'vm.swappiness=10' > /etc/sysctl.d/99-algodesk-swap.conf
fi

echo "==> [2/7] Installing Python 3, SQLite, Node.js 22 LTS, and Caddy..."
apt-get update -qq
apt-get install -y -qq curl ca-certificates gnupg python3 sqlite3 ufw rsync debian-keyring debian-archive-keyring apt-transport-https

if ! command -v node >/dev/null 2>&1 || [ "$(node -v | sed 's/v//' | cut -d. -f1)" -lt 22 ]; then
  curl -fsSL https://deb.nodesource.com/setup_22.x | bash -
  apt-get install -y -qq nodejs
fi

if ! command -v caddy >/dev/null 2>&1; then
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/gpg.key' | gpg --dearmor -o /usr/share/keyrings/caddy-stable-archive-keyring.gpg
  curl -1sLf 'https://dl.cloudsmith.io/public/caddy/stable/debian.deb.txt' > /etc/apt/sources.list.d/caddy-stable.list
  apt-get update -qq
  apt-get install -y -qq caddy
fi

echo "==> [3/7] Creating system user and persistent directories..."
if ! id -u algodesk >/dev/null 2>&1; then
  useradd --system --create-home --shell /usr/sbin/nologin algodesk
fi
mkdir -p "$APP_DIR" "$DATA_DIR" "$BACKUP_DIR"

echo "==> [4/7] Syncing AlgoDesk and building production frontend..."
systemctl stop algodesk >/dev/null 2>&1 || true
sleep 1

# Migrate legacy in-repo DB if persistent DB does not exist yet
if [ ! -f "$DATA_DIR/gammadesk.db" ]; then
  if [ -f "$APP_DIR/data/gammadesk.db" ]; then
    echo "Migrating existing $APP_DIR/data/gammadesk.db to $DATA_DIR/gammadesk.db..."
    sqlite3 "$APP_DIR/data/gammadesk.db" "PRAGMA wal_checkpoint(TRUNCATE);" >/dev/null 2>&1 || true
    cp -a "$APP_DIR/data/gammadesk.db" "$DATA_DIR/gammadesk.db"
  elif [ -f "$SRC_DIR/data/gammadesk.db" ]; then
    echo "Seeding initial database from $SRC_DIR/data/gammadesk.db to $DATA_DIR/gammadesk.db..."
    sqlite3 "$SRC_DIR/data/gammadesk.db" "PRAGMA wal_checkpoint(TRUNCATE);" >/dev/null 2>&1 || true
    cp -a "$SRC_DIR/data/gammadesk.db" "$DATA_DIR/gammadesk.db"
  fi
fi

if [ -f "$DATA_DIR/gammadesk.db" ]; then
  PRE_TS="$(date +%F-%H%M%S)"
  sqlite3 "$DATA_DIR/gammadesk.db" "PRAGMA wal_checkpoint(TRUNCATE);" >/dev/null 2>&1 || true
  sqlite3 "$DATA_DIR/gammadesk.db" ".backup '$BACKUP_DIR/pre-update-$PRE_TS.db'" >/dev/null 2>&1 || cp -a "$DATA_DIR/gammadesk.db" "$BACKUP_DIR/pre-update-$PRE_TS.db" || true
  if ! sqlite3 "$DATA_DIR/gammadesk.db" "PRAGMA quick_check;" 2>/dev/null | grep -qx "ok"; then
    echo "Warning: $DATA_DIR/gammadesk.db failed quick_check; attempting REINDEX and .recover..."
    sqlite3 "$DATA_DIR/gammadesk.db" "REINDEX; PRAGMA wal_checkpoint(TRUNCATE);" >/dev/null 2>&1 || true
    if ! sqlite3 "$DATA_DIR/gammadesk.db" "PRAGMA quick_check;" 2>/dev/null | grep -qx "ok"; then
      mkdir -p "$BACKUP_DIR/corrupt-$PRE_TS"
      cp -a "$DATA_DIR"/gammadesk.db* "$BACKUP_DIR/corrupt-$PRE_TS/" 2>/dev/null || true
      rm -f "$DATA_DIR/gammadesk.db.recovered"
      if sqlite3 "$DATA_DIR/gammadesk.db" ".recover" 2>/dev/null | sqlite3 "$DATA_DIR/gammadesk.db.recovered" 2>/dev/null && [ -s "$DATA_DIR/gammadesk.db.recovered" ]; then
        rm -f "$DATA_DIR"/gammadesk.db*
        mv "$DATA_DIR/gammadesk.db.recovered" "$DATA_DIR/gammadesk.db"
        echo "Recovered $DATA_DIR/gammadesk.db successfully (original backed up to $BACKUP_DIR/corrupt-$PRE_TS/)."
      else
        rm -f "$DATA_DIR/gammadesk.db.recovered"
        echo "Kept existing $DATA_DIR/gammadesk.db for Python-level row salvage on startup (backup saved in $BACKUP_DIR/corrupt-$PRE_TS/)."
      fi
    fi
  fi
fi

rsync -a --delete \
  --exclude node_modules \
  --exclude dist \
  --exclude .git \
  --exclude '__pycache__' \
  --exclude '.pytest_cache' \
  --exclude 'public/assets/aistudio' \
  --exclude 'public/orb30m_comparison_report.pdf' \
  --exclude 'data/*.db*' \
  --exclude 'backend/*.db*' \
  --exclude '*.log' \
  "$SRC_DIR/" "$APP_DIR/"

cd "$APP_DIR"
npm install --no-audit --no-fund --legacy-peer-deps
npm run build
npm prune --omit=dev --legacy-peer-deps
chown -R algodesk:algodesk "$APP_DIR" "$DATA_DIR" "$BACKUP_DIR"
chmod 700 "$DATA_DIR" "$BACKUP_DIR"
chmod 600 "$DATA_DIR/.algodesk_key" 2>/dev/null || true

echo "==> [5/7] Installing systemd service and Caddy reverse proxy..."
cp "$APP_DIR/deploy/algodesk.service" /etc/systemd/system/algodesk.service
if [ -n "${DOMAIN:-}" ]; then
  sed "s|^:80 {|${DOMAIN} {|" "$APP_DIR/deploy/Caddyfile" > /etc/caddy/Caddyfile
  echo "Configured Caddy automatic HTTPS for domain: $DOMAIN"
else
  cp "$APP_DIR/deploy/Caddyfile" /etc/caddy/Caddyfile
fi
systemctl daemon-reload
systemctl enable algodesk
systemctl restart algodesk
systemctl enable --now caddy
systemctl restart caddy

echo "==> [6/7] Configuring daily SQLite WAL online backup & storage pruning..."
cat >/etc/cron.d/algodesk-backup <<'EOF'
15 16 * * 1-5 algodesk sqlite3 /var/lib/algodesk/gammadesk.db ".backup '/var/backups/algodesk/gammadesk-$(date +\%F).db'" && find /var/backups/algodesk -maxdepth 1 \( -name 'gammadesk-*.db' -o -name 'pre-update-*.db' -o -name 'before-recover-*.db' \) -mtime +7 -delete && find /var/backups/algodesk -maxdepth 1 -type d -name 'corrupt-*' -mtime +7 -exec rm -rf {} +
30 16 * * 1-5 root journalctl --vacuum-size=50M >/dev/null 2>&1 || true
EOF

echo "==> [7/7] Enabling firewall (SSH 22, HTTP 80, HTTPS 443 only)..."
ufw allow OpenSSH >/dev/null
ufw allow 80/tcp >/dev/null
ufw allow 443/tcp >/dev/null
ufw --force enable >/dev/null

echo ""
echo "Waiting for AlgoDesk service to start..."
for i in $(seq 1 15); do
  if curl -fsS http://127.0.0.1:3000/api/health >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

echo "AlgoDesk is live! Health check:"
curl -fsS http://127.0.0.1:3000/api/health && echo ""
echo "Access remotely via your Google Cloud VM External IP (http://<EXTERNAL_IP>) or configured domain."
