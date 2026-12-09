#!/usr/bin/env bash
# Instala (ou atualiza) o U23 Scout num servidor Ubuntu/Debian. Correr como root a partir de /opt/u23-scout:
#   bash /opt/u23-scout/deploy/install.sh
set -euo pipefail
APP=/opt/u23-scout
cd "$APP"

[ -f .env ] || { echo "Falta $APP/.env (copia-o do teu PC)"; exit 1; }

apt-get update -qq
apt-get install -y -qq python3 python3-venv > /dev/null

id u23scout &>/dev/null || useradd --system --home "$APP" --shell /usr/sbin/nologin u23scout

python3 -m venv .venv
.venv/bin/pip install -q --upgrade pip
.venv/bin/pip install -q -r requirements.txt

mkdir -p state
[ -f state/seen.json ] || echo '{}' > state/seen.json
chown -R root:root "$APP"
chown -R u23scout:u23scout state
chown u23scout:u23scout .env
chmod 600 .env

cp deploy/u23-scout.service deploy/u23-scout.timer /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now u23-scout.timer

echo "Instalado. Próximas execuções:"
systemctl list-timers u23-scout.timer --no-pager
echo "Ver o que está a fazer:  journalctl -u u23-scout -f"
