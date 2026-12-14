#!/bin/bash
set -euo pipefail
archive=${1:-/tmp/local-first-ai-gateway-linux-x64.tar.gz}
config_file=${2:-}
umask 022
if systemctl is-active --quiet ollama-gateway.service; then
  echo "Legacy gateway is active; use deploy/systemd/bootstrap-updater.sh to migrate." >&2
  exit 1
fi
if [[ ! -f "$archive" ]]; then
  echo "Archive not found: $archive" >&2
  exit 1
fi
if [[ -n "$config_file" && ! -f "$config_file" ]]; then
  echo "Configuration file not found: $config_file" >&2
  exit 1
fi
if [[ -z "$config_file" && ! -f /opt/local-first-ai-gateway/appsettings.Production.json ]]; then
  echo "Supply a local production configuration as the second argument on first installation." >&2
  exit 1
fi
apt-get update
icu_pkg=$(apt-cache pkgnames libicu | grep -E '^libicu[0-9]+$' | sort -V | tail -n 1 || true)
ssl_pkg=$(apt-cache show libssl3t64 >/dev/null 2>&1 && echo libssl3t64 || echo libssl3)
apt-get install -y ca-certificates libc6 libgcc-s1 libgssapi-krb5-2 ${icu_pkg:-libicu76} "$ssl_pkg" libstdc++6 tzdata
if ! id local-first-ai-gateway >/dev/null 2>&1; then
  useradd --system --user-group --home-dir /var/lib/local-first-ai-gateway --shell /usr/sbin/nologin local-first-ai-gateway
fi
install -d -m 0755 /opt/local-first-ai-gateway
install -d -m 0700 -o local-first-ai-gateway -g local-first-ai-gateway /var/lib/local-first-ai-gateway/cache
if systemctl is-active --quiet local-first-ai-gateway; then systemctl stop local-first-ai-gateway; fi
tar -xzf "$archive" -C /opt/local-first-ai-gateway --no-same-owner --no-same-permissions \
  --exclude='appsettings.Production.json' --exclude='./appsettings.Production.json'
chown -R root:root /opt/local-first-ai-gateway
chmod -R go-w /opt/local-first-ai-gateway
chmod 0755 /opt/local-first-ai-gateway /opt/local-first-ai-gateway/LocalFirstAiGateway
if [[ -n "$config_file" ]]; then
  # The source file must be separate from the installed destination.
  if [[ ! "$config_file" -ef /opt/local-first-ai-gateway/appsettings.Production.json ]]; then
    install -m 0640 -o root -g local-first-ai-gateway "$config_file" /opt/local-first-ai-gateway/appsettings.Production.json
  fi
fi
chown root:local-first-ai-gateway /opt/local-first-ai-gateway/appsettings.Production.json
chmod 0640 /opt/local-first-ai-gateway/appsettings.Production.json
cat >/etc/systemd/system/local-first-ai-gateway.service <<'UNIT'
[Unit]
Description=Local First AI Gateway
Wants=network-online.target
After=network-online.target

[Service]
Type=simple
User=local-first-ai-gateway
Group=local-first-ai-gateway
WorkingDirectory=/opt/local-first-ai-gateway
ExecStart=/opt/local-first-ai-gateway/LocalFirstAiGateway
Environment=ASPNETCORE_ENVIRONMENT=Production
Restart=on-failure
RestartSec=5
StateDirectory=local-first-ai-gateway
UMask=0077
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true

[Install]
WantedBy=multi-user.target
UNIT
systemctl daemon-reload
systemctl enable --now local-first-ai-gateway
systemctl status local-first-ai-gateway --no-pager
