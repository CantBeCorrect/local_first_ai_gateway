#!/bin/bash
set -euo pipefail
archive=${1:-/tmp/ollama-gateway-linux-x64.tar.gz}
config_file=${2:-}
umask 022
if [[ ! -f "$archive" ]]; then
  echo "Archive not found: $archive" >&2
  exit 1
fi
if [[ -n "$config_file" && ! -f "$config_file" ]]; then
  echo "Configuration file not found: $config_file" >&2
  exit 1
fi
if [[ -z "$config_file" && ! -f /opt/ollama-gateway/appsettings.Production.json ]]; then
  echo "Supply a local production configuration as the second argument on first installation." >&2
  exit 1
fi
apt-get update
apt-get install -y ca-certificates libc6 libgcc-s1 libgssapi-krb5-2 libicu76 libssl3t64 libstdc++6 tzdata
if ! id ollama-gateway >/dev/null 2>&1; then
  useradd --system --user-group --home-dir /var/lib/ollama-gateway --shell /usr/sbin/nologin ollama-gateway
fi
install -d -m 0755 /opt/ollama-gateway
install -d -m 0700 -o ollama-gateway -g ollama-gateway /var/lib/ollama-gateway/cache
if systemctl is-active --quiet ollama-gateway; then systemctl stop ollama-gateway; fi
tar -xzf "$archive" -C /opt/ollama-gateway --no-same-owner --no-same-permissions \
  --exclude='appsettings.Production.json' --exclude='./appsettings.Production.json'
chown -R root:root /opt/ollama-gateway
chmod -R go-w /opt/ollama-gateway
chmod 0755 /opt/ollama-gateway /opt/ollama-gateway/OllamaGateway
if [[ -n "$config_file" ]]; then
  # The source file must be separate from the installed destination.
  if [[ ! "$config_file" -ef /opt/ollama-gateway/appsettings.Production.json ]]; then
    install -m 0640 -o root -g ollama-gateway "$config_file" /opt/ollama-gateway/appsettings.Production.json
  fi
fi
chown root:ollama-gateway /opt/ollama-gateway/appsettings.Production.json
chmod 0640 /opt/ollama-gateway/appsettings.Production.json
cat >/etc/systemd/system/ollama-gateway.service <<'UNIT'
[Unit]
Description=Ollama Wake-on-LAN Gateway
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=ollama-gateway
Group=ollama-gateway
WorkingDirectory=/opt/ollama-gateway
ExecStart=/opt/ollama-gateway/OllamaGateway
Environment=ASPNETCORE_ENVIRONMENT=Production
Restart=on-failure
RestartSec=5
StateDirectory=ollama-gateway
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now ollama-gateway
systemctl status ollama-gateway --no-pager
