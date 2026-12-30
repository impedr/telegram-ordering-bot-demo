#!/usr/bin/env bash
# Instalação 24h num servidor Ubuntu/Debian (VPS ou Oracle Cloud Always Free).
# Uso, dentro da pasta do bot já com o .env preenchido:
#   sudo bash deploy/install.sh
set -euo pipefail

APP_DIR=/opt/telegram-bot-vendas
SRC_DIR="$(cd "$(dirname "$0")/.." && pwd)"

if [ ! -f "$SRC_DIR/.env" ]; then
  echo "ERRO: falta o ficheiro .env (copia .env.example para .env e preenche)."
  exit 1
fi
if grep -q "ALTERA" "$SRC_DIR/.env"; then
  echo "ERRO: o .env ainda tem valores ALTERA por preencher."
  exit 1
fi

apt-get update -y
apt-get install -y python3 python3-venv

id telegram-bot >/dev/null 2>&1 || useradd --system --home "$APP_DIR" --shell /usr/sbin/nologin telegram-bot

mkdir -p "$APP_DIR"
cp "$SRC_DIR/bot.py" "$SRC_DIR/products.json" "$SRC_DIR/requirements.txt" "$SRC_DIR/.env" "$APP_DIR/"
# Não apagar pedidos existentes numa reinstalação
[ -f "$APP_DIR/orders.json" ] || echo "[]" > "$APP_DIR/orders.json"

python3 -m venv "$APP_DIR/venv"
"$APP_DIR/venv/bin/pip" install --quiet --upgrade pip
"$APP_DIR/venv/bin/pip" install --quiet -r "$APP_DIR/requirements.txt"

chown -R telegram-bot:telegram-bot "$APP_DIR"
chmod 600 "$APP_DIR/.env"

cp "$SRC_DIR/deploy/telegram-bot-vendas.service" /etc/systemd/system/
systemctl daemon-reload
systemctl enable --now telegram-bot-vendas

echo
echo "✅ Bot instalado e a correr 24h (arranca sozinho se o servidor reiniciar)."
echo "   Ver estado:   systemctl status telegram-bot-vendas"
echo "   Ver registos: journalctl -u telegram-bot-vendas -f"
echo "   Reiniciar:    systemctl restart telegram-bot-vendas"
echo "   Produtos:     /opt/telegram-bot-vendas/products.json"
echo "                 (ou pelos comandos /produtos_admin no Telegram)"
