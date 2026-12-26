#!/usr/bin/env bash
set -euo pipefail

echo "Installing pve-update-agent..."
mkdir -p /opt/pve-update-agent /var/lib/pve-update-agent

curl -fsSL https://raw.githubusercontent.com/Mineralwasse/ha-proxmox-updates/main/proxmox-agent/agent.py \
  -o /opt/pve-update-agent/agent.py
chmod +x /opt/pve-update-agent/agent.py

if [ ! -f /opt/pve-update-agent/.env ]; then
  TOKEN=$(openssl rand -hex 20)
  cat <<EOF > /opt/pve-update-agent/.env
API_TOKEN=${TOKEN}
BACKUP_DIR=/var/lib/vz/dump
PORT=8099
EOF
  chmod 600 /opt/pve-update-agent/.env
  echo "Generated API_TOKEN: ${TOKEN}"
else
  echo "Existing /opt/pve-update-agent/.env kept."
fi

if [ ! -f /opt/pve-update-agent/stacks.json ]; then
  echo "{}" > /opt/pve-update-agent/stacks.json
  echo "Created empty /opt/pve-update-agent/stacks.json (add your Docker Compose stacks there)."
fi

cat <<'EOF' > /etc/systemd/system/pve-update-agent.service
[Unit]
Description=Proxmox LXC & Docker Update Agent for Home Assistant
After=network.target

[Service]
Type=simple
EnvironmentFile=/opt/pve-update-agent/.env
ExecStart=/usr/bin/python3 /opt/pve-update-agent/agent.py
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF

systemctl daemon-reload
systemctl enable --now pve-update-agent
sleep 2
curl -fsS http://127.0.0.1:8099/health && echo ""
echo "Done! Check /opt/pve-update-agent/.env for your API_TOKEN."
