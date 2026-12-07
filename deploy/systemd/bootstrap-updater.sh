#!/bin/bash
set -euo pipefail
umask 077
if [[ $EUID -ne 0 || $# -lt 2 || $# -gt 3 ]]; then
  echo "Usage (inside existing LXC, as root): $0 http://GATEWAY_IP:11434 LAN_CIDR [owner/repo]" >&2; exit 2
fi
url=$1
network=$2
repo=${3:-CantBeCorrect/local_first_ai_gateway}
[[ "$url" =~ ^http://[0-9.]+:[0-9]+/?$ && "$repo" =~ ^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$ ]] || exit 2
here=$(cd -- "$(dirname -- "$0")" && pwd)
app=/opt/local-first-ai-gateway
apt-get update
apt-get install -y ca-certificates curl jq python3 util-linux
python3 - "$network" <<'PY'
import ipaddress, sys
assert isinstance(ipaddress.ip_network(sys.argv[1]), ipaddress.IPv4Network)
PY
# One-time migration from the original service name. Retain the old installation
# and its cache as a manual fallback; the updater replaces the temporary launcher
# with the renamed executable on its first successful release deployment.
if [[ ! -d "$app" && -x /opt/ollama-gateway/OllamaGateway ]]; then
  legacy=/opt/ollama-gateway
  old_service=ollama-gateway.service
  new_service=local-first-ai-gateway.service
  if systemctl is-active --quiet ollama-gateway-update.service; then
    echo 'Legacy updater is running; retry when it is finished.' >&2; exit 1
  fi
  if systemctl is-enabled --quiet ollama-gateway-update.timer; then
    echo 'Disable the legacy update timer before migrating.' >&2; exit 1
  fi
  curl -fsS --max-time 5 "${url%/}/health" | jq -e '.status == "ok"' >/dev/null
  curl -fsS --max-time 6 "${url%/}/gateway/status" | jq -e '.active == false and .queue == 0' >/dev/null
  if ! id local-first-ai-gateway >/dev/null 2>&1; then
    useradd --system --user-group --home-dir /var/lib/local-first-ai-gateway --shell /usr/sbin/nologin local-first-ai-gateway
  fi
  # Protect old executable files before copying; do not modify their contents.
  chown -R root:root "$legacy"
  chmod -R go-w "$legacy"
  # The old service must retain access to its own configuration for rollback.
  for file in appsettings.json appsettings.Production.json; do
    if [[ -f "$legacy/$file" ]]; then
      chown root:ollama-gateway "$legacy/$file"
      chmod 0640 "$legacy/$file"
    fi
  done
  migrate_failed() {
    local rc=$?
    trap - EXIT
    if (( rc != 0 )); then
      systemctl disable --now "$new_service" || true
      rm -rf -- "$app"
      rm -f /etc/systemd/system/local-first-ai-gateway.service
      systemctl daemon-reload || true
      systemctl enable --now "$old_service" || echo 'Restart old service manually.' >&2
    fi
    exit "$rc"
  }
  trap migrate_failed EXIT
  systemctl stop "$old_service"
  install -d -m 0755 "$app"
  cp -a "$legacy/." "$app/"
  rm -f "$app/.release-version"
  config="$legacy/appsettings.json"
  [[ ! -f "$legacy/appsettings.Production.json" ]] || config="$legacy/appsettings.Production.json"
  # Merge production overrides onto the legacy base and preserve all options.
  if [[ "$config" != "$legacy/appsettings.json" ]]; then
    jq -s '.[0] * .[1]' "$legacy/appsettings.json" "$config" > "$app/.merged-config"
  else
    cp "$config" "$app/.merged-config"
  fi
  cache=$(jq -er '.Gateway.CacheDirectory' "$app/.merged-config")
  if [[ "$cache" != /var/lib/ollama-gateway/cache && "$cache" != /var/lib/local-first-ai-gateway/cache ]]; then
    echo 'Custom legacy cache directory requires manual migration.' >&2; exit 1
  fi
  install -d -m 0700 -o local-first-ai-gateway -g local-first-ai-gateway /var/lib/local-first-ai-gateway/cache
  if [[ "$cache" != /var/lib/local-first-ai-gateway/cache && -d "$cache" ]]; then
    cp -a "$cache/." /var/lib/local-first-ai-gateway/cache/
    chown -R local-first-ai-gateway:local-first-ai-gateway /var/lib/local-first-ai-gateway/cache
  fi
  jq --arg network "$network" '.Gateway.CacheDirectory = "/var/lib/local-first-ai-gateway/cache" | .Gateway.AllowedNetworks = (if (.Gateway.AllowedNetworks // [] | length) > 0 then .Gateway.AllowedNetworks else [$network] end)' "$app/.merged-config" > "$app/.new-config"
  install -m 0640 -o root -g local-first-ai-gateway "$app/.new-config" "$app/appsettings.Production.json"
  rm -f "$app/.new-config" "$app/.merged-config"
  chown root:local-first-ai-gateway "$app/appsettings.json"
  chmod 0640 "$app/appsettings.json"
  cat > "$app/LocalFirstAiGateway" <<'LAUNCHER'
#!/bin/sh
# Temporary compatibility launcher for the original compiled application.
exec /opt/local-first-ai-gateway/OllamaGateway "$@"
LAUNCHER
  chmod 0755 "$app/LocalFirstAiGateway"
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
  systemctl start "$new_service"
  ready=false
  for i in {1..20}; do
    if systemctl is-active --quiet "$new_service" && curl -fsS --max-time 3 "${url%/}/health" | jq -e '.status == "ok"' >/dev/null; then
      ready=true; break
    fi
    sleep 1
  done
  [[ "$ready" == true ]]
  systemctl disable "$old_service"
  systemctl enable "$new_service"
  trap - EXIT
  echo 'Legacy installation migrated; original service and cache retained as fallback.'
fi
[[ -f "$app/appsettings.json" && -x "$app/LocalFirstAiGateway" ]]
id local-first-ai-gateway >/dev/null
# Protect the installation before adding a production override.
chown -R root:root "$app"
chmod -R go-w "$app"
chmod 0755 "$app"
chmod 0640 "$app/appsettings.json"
chown root:local-first-ai-gateway "$app/appsettings.json"
if [[ ! -f "$app/appsettings.Production.json" ]]; then
  tmp=$(mktemp "$app/.config.XXXXXX")
  trap 'rm -f -- "$tmp"' EXIT
  jq --arg network "$network" '.Gateway.AllowedNetworks = [$network]' "$app/appsettings.json" > "$tmp"
  install -m 0640 -o root -g local-first-ai-gateway "$tmp" "$app/appsettings.Production.json"
  rm -f -- "$tmp"
  trap - EXIT
fi
chown root:local-first-ai-gateway "$app/appsettings.Production.json"
chmod 0640 "$app/appsettings.Production.json"
# Verify current gateway is reachable via the address that the updater will use.
curl -fsS --max-time 5 "${url%/}/health" | jq -e '.status == "ok"' >/dev/null
curl -fsS --max-time 6 "${url%/}/gateway/status" | jq -e '(.active | type == "boolean") and (.queue | type == "number")' >/dev/null
install -d -m 0700 /var/lib/local-first-ai-gateway-updater
printf 'REPOSITORY=%s\nGATEWAY_URL=%s\n' "$repo" "${url%/}" > /etc/local-first-ai-gateway-updater.conf
chmod 0600 /etc/local-first-ai-gateway-updater.conf
install -m 0755 "$here/local-first-ai-gateway-update" /usr/local/sbin/local-first-ai-gateway-update
install -m 0644 "$here/local-first-ai-gateway-update.service" /etc/systemd/system/local-first-ai-gateway-update.service
install -m 0644 "$here/local-first-ai-gateway-update.timer" /etc/systemd/system/local-first-ai-gateway-update.timer
systemctl daemon-reload
if [[ -f /etc/local-first-ai-gateway-release.cer && -f /usr/local/lib/local-first-ai-gateway/verify-release.py ]]; then
  systemctl enable --now local-first-ai-gateway-update.timer
  systemctl list-timers local-first-ai-gateway-update.timer --no-pager
else
  systemctl disable --now local-first-ai-gateway-update.timer
  echo 'Updater configured but disabled: provision the independently verified certificate using enable-signed-updates.sh before enabling automatic updates.'
fi
