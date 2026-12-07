#!/bin/bash
# Run only from independently reviewed local source; do not download and execute from a release.
set -euo pipefail
umask 077
[[ $EUID -eq 0 && $# -eq 2 ]] || { echo 'Usage: enable-signed-updates.sh public.cer EXPECTED_SHA256' >&2; exit 2; }
cert=$1
fingerprint=${2,,}
[[ "$fingerprint" =~ ^[0-9a-f]{64}$ && -f "$cert" ]]
[[ $(sha256sum "$cert" | cut -d' ' -f1) == "$fingerprint" ]] || { echo 'Certificate fingerprint mismatch' >&2; exit 1; }
here=$(cd -- "$(dirname -- "$0")" && pwd)
# Stop future checks, but never interrupt a deployment in progress.
systemctl disable --now local-first-ai-gateway-update.timer
install -d -m 0700 /var/lib/local-first-ai-gateway-updater
exec 9>/var/lib/local-first-ai-gateway-updater/lock
flock -n 9 || { echo 'Updater still running; retry when finished. Timer remains disabled.' >&2; exit 1; }
[[ ! -e /var/lib/local-first-ai-gateway-updater/pending ]] || { echo 'Recover pending deployment first' >&2; exit 1; }
apt-get update
apt-get install -y openssl python3
openssl x509 -inform DER -in "$cert" -noout
install -d -o root -g root -m 0755 /usr/local/lib/local-first-ai-gateway
install -o root -g root -m 0644 "$cert" /etc/local-first-ai-gateway-release.cer
install -o root -g root -m 0644 "$here/verify-release.py" /usr/local/lib/local-first-ai-gateway/verify-release.py
install -o root -g root -m 0755 "$here/local-first-ai-gateway-update" /usr/local/sbin/local-first-ai-gateway-update
# Release lock before allowing the timer to run.
flock -u 9
systemctl enable --now local-first-ai-gateway-update.timer
printf 'Signed-only Linux updates enabled; certificate SHA256=%s\n' "$fingerprint"
