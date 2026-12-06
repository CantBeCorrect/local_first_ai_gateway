# Stable release deployment for an existing Linux x64 gateway

The GitHub workflow builds and smoke-tests main and stable version tags. Tags matching `vMAJOR.MINOR.PATCH` publish a self-contained Linux x64 archive and SHA-256 checksum. The updater runs as root inside the existing LXC, while inference continues to run as the existing unprivileged `local-first-ai-gateway` service account.

## First release

Copy the files in this bundle into the repository root, preserving paths (including `.github`). Review and commit them, then push main. After the build succeeds, create and push a stable tag, e.g. `v0.1.0`. Wait for the release workflow to finish. Both release assets must be present.

## Existing installation bootstrap

Run `bash deploy/systemd/bootstrap-updater.sh http://GATEWAY_IP:11434 LAN_CIDR owner/repo` as root **inside the existing LXC**, with all four systemd deployment files in the same directory. The script installs dependencies, protects the old installation, migrates the legacy appsettings.json to appsettings.Production.json if it does not exist, and enables the timer. Existing production overrides are preserved unchanged; ensure they contain the proper listener, upstream, MAC, broadcast and AllowedNetworks values before enabling. For an already renamed installation the script does not restart inference. For the original legacy installation it checks that the queue is idle, creates the new service and account, copies the configuration and cache, and switches services with a brief interruption. It retains the old service (disabled) and its files. If migration fails during the switch it attempts to restore the original service. The first release replaces the temporary compatibility launcher with the renamed binary. Disable any previously installed legacy updater before migration. The health URL must be reachable inside the container (use the actual bound address, not necessarily localhost).

The timer polls the GitHub latest release endpoint after boot and approximately every minute after each check. Only increasing stable vX.Y.Z releases are eligible. No GitHub token or SDK is needed for a public repository. If the gateway is busy or unreachable, the updater defers. The existing gateway has no atomic drain API, so there is a small race between the idle check and service stop. A brief service interruption occurs during updates. Future scheduler work should add a maintenance/drain protocol.

The updater verifies checksums, rejects unsafe archive members, stages a clean directory, copies private production config into it, retains one previous installation, restarts the existing service and checks `/health`. Failed deployments roll back; a failed version is suppressed until a new version appears or the operator clears its failure marker. The pending marker allows conservative recovery after an interrupted deployment. Configuration and service cache are not changed by the updater except for migrating the private config on initial bootstrap. Future database migrations will need their own backup/rollback strategy. The health check tests only gateway HTTP liveness, not GPU inference. SHA-256 detects corrupt transfers, not compromise of the trusted GitHub release publisher. The updater itself is not automatically replaced by application releases.

## Operation (inside the LXC)

```sh
systemctl start local-first-ai-gateway-update.service
journalctl -u local-first-ai-gateway-update.service -n 100 --no-pager
systemctl list-timers local-first-ai-gateway-update.timer --no-pager
cat /opt/local-first-ai-gateway/.release-version
```

To pause automatic deployment: `systemctl disable --now local-first-ai-gateway-update.timer` (an already running update is not cancelled). To retry the same failed tag after investigating: `rm -f /var/lib/local-first-ai-gateway-updater/failed-version` and start the update service again. The previous installation, when available, lives at `/opt/local-first-ai-gateway.previous`. Take an LXC backup before first installation. Do not delete the previous installation while an update is in progress. Do not commit the production configuration or updater state.

The workflow currently provides smoke tests, not comprehensive inference regression tests. Run the GitHub build and verify deployment on your own LXC before relying on automatic upgrades. For new installations, use `install.sh` with a production configuration first, then bootstrap the updater. For migration, take a container backup and do not run the fresh installer against an active legacy service.
