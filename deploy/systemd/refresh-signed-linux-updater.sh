#!/bin/bash
# Reviewed local source only. Preserve the existing, independently pinned verifier and certificate.
set -euo pipefail
umask 077
[[ $EUID -eq 0 && $# -eq 1 && "$1" =~ ^[A-Fa-f0-9]{64}$ ]] || { echo 'Usage: refresh-signed-linux-updater.sh EXISTING_CERT_SHA256' >&2; exit 2; }
here=$(cd -- "$(dirname -- "$0")" && pwd)
cert=/etc/local-first-ai-gateway-release.cer
[[ -f "$cert" && ! -L "$cert" && $(sha256sum "$cert" | cut -d' ' -f1) == "${1,,}" ]] || { echo 'Pinned certificate mismatch; refusing refresh.' >&2; exit 1; }
[[ -f /usr/local/lib/local-first-ai-gateway/verify-release.py && ! -L /usr/local/lib/local-first-ai-gateway/verify-release.py ]]
bash -n "$here/local-first-ai-gateway-update"
systemctl stop local-first-ai-gateway-update.timer
# Never interrupt an in-progress update; if busy, leave timer stopped and retry.
exec 9>/var/lib/local-first-ai-gateway-updater/lock
flock -n 9 || { echo 'Updater busy; wait for its current run, then repeat. Timer stopped.' >&2; exit 1; }
[[ ! -e /var/lib/local-first-ai-gateway-updater/pending ]] || { echo 'Recover pending deployment before refresh.' >&2; exit 1; }
stage=$(mktemp /usr/local/sbin/.gateway-updater.XXXXXX)
trap 'rm -f -- "$stage"' EXIT
install -o root -g root -m 0755 "$here/local-first-ai-gateway-update" "$stage"
mv -f -- "$stage" /usr/local/sbin/local-first-ai-gateway-update
flock -u 9
systemctl enable --now local-first-ai-gateway-update.timer
printf 'Signed updater refreshed without replacing certificate or verifier.\n'
