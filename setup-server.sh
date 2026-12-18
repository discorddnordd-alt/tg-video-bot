#!/bin/bash
# Run this ON the Oracle Ubuntu VM after uploading the bot files.
# Usage: bash setup-server.sh
set -e

BOT_DIR="$HOME/tg-video-bot"
mkdir -p "$BOT_DIR"

# Install system deps (idempotent)
sudo apt-get update -y
sudo apt-get install -y python3 python3-venv python3-pip

# If files are sitting in the current directory, use them; else expect them in BOT_DIR
if [ -f "bot.py" ]; then
  cp bot.py .env requirements.txt "$BOT_DIR/" 2>/dev/null || true
fi
cd "$BOT_DIR"

python3 -m venv venv
./venv/bin/pip install -q -r requirements.txt

# systemd service — auto-restart on crash and on VM reboot
sudo tee /etc/systemd/system/tg-video-bot.service > /dev/null <<EOF
[Unit]
Description=Telegram Video Downloader Bot
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=$USER
WorkingDirectory=$BOT_DIR
ExecStart=$BOT_DIR/venv/bin/python $BOT_DIR/bot.py
Restart=always
RestartSec=5
EnvironmentFile=$BOT_DIR/.env

[Install]
WantedBy=multi-user.target
EOF

sudo systemctl daemon-reload
sudo systemctl enable --now tg-video-bot
sleep 3
sudo systemctl status tg-video-bot --no-pager | head -15
echo ""
echo "✅ Bot is running. Check logs with: journalctl -u tg-video-bot -f"
