# Ollama Gateway

A lightweight .NET 10 gateway for a remote Ollama server on a computer that can be started using Wake-on-LAN. It forwards supported Ollama and OpenAI-compatible requests, queues inference, and caches model metadata without waking the computer for discovery. No external NuGet dependencies.

## Configuration

Copy `appsettings.Production.example.json` to `appsettings.Production.json` and replace the example values with your own settings. The latter file is intentionally ignored by Git and excluded from publish output.

- `Urls`: gateway listener; bind to a LAN address or all interfaces only if needed.
- `Gateway:Upstream`: the Ollama server URL, with a trailing slash.
- `Gateway:Mac`: target computer MAC address.
- `Gateway:Broadcast`: the appropriate Wake-on-LAN broadcast address.
- `Gateway:AllowedNetworks`: trusted IPv4 CIDR ranges. Loopback is always allowed.
- `Gateway:WakeTimeoutSeconds`, `Gateway:QueueLimit` and `Gateway:CacheDirectory`: optional overrides of defaults in `appsettings.json`.

The committed base configuration listens on loopback only, allows no remote clients, and requires the upstream, MAC and broadcast to be configured before startup.

## Build and installation

Publish on Windows from this directory:

```powershell
dotnet publish .\OllamaGateway.csproj -c Release -r linux-x64 --self-contained true -o .\publish
tar.exe -czf ollama-gateway-linux-x64.tar.gz -C publish .
```

Copy the tarball, `install.sh` and your private production configuration to the Debian 13 host or Proxmox container (using `pct push` with your own container ID if applicable). Then run as root:

```bash
bash /tmp/install.sh /tmp/ollama-gateway-linux-x64.tar.gz /tmp/appsettings.Production.json
```

The installer installs native .NET dependencies and starts a restricted systemd service. It stores the private configuration at `/opt/ollama-gateway/appsettings.Production.json` with restricted permissions. For subsequent upgrades, omit the second argument to preserve that configuration. After verifying the installation, remove the temporary configuration copy.

For an existing stage-1 deployment, first copy the existing deployed `appsettings.json` to a separate private configuration file and add `Gateway:AllowedNetworks` for your trusted LAN. Supply that file as the second installer argument.

## API and behavior

GET /health is gateway-only; GET /gateway/status probes Ollama without waking it. GET /api/tags, /api/version, /v1/models, /v1/models/{id}, POST /api/show cache successful metadata responses for 60 seconds; stale entries are served when the upstream is unreachable. /api/show keys include the exact request body. First metadata requests require a running desktop; unseeded requests return 503 when offline. Cached model info can be stale and should be refreshed after model changes. GET /api/ps never wakes the desktop.

Inference endpoints: POST /api/chat, /api/generate, /api/embed, /api/embeddings, /v1/chat/completions, /v1/completions, /v1/embeddings, /v1/responses. Whether they work depends on Ollama and its models. All inference requests pass through a bounded FIFO queue (one permit, sixteen waiting); clients may time out while waiting or booting. Streaming is forwarded as received, with cancellation on client disconnect. No automatic replay of inference POSTs. Administrative endpoints are deliberately blocked. Original request body passes through unchanged, so reasoning and keep_alive are controlled by clients/Ollama. Direct desktop requests bypass this queue.

No TLS or authentication: intended only for explicitly configured trusted IPv4 networks. Every permitted client can submit inference and trigger Wake-on-LAN. Do not expose to the internet; use appropriate network isolation. Windows service, awake inhibition and power-state restoration are intentionally not implemented in this stage. Ollama must already start after wake or boot; a full boot without login may fail until the Windows agent is implemented. The repository sanitization changes have not been compiled or integration-tested.

## Operations

Logs: `journalctl -u ollama-gateway -f`. Stop: `systemctl disable --now ollama-gateway`. Cached metadata stored in `/var/lib/ollama-gateway/cache`; remove those files when the service is stopped if you need to force rediscovery.
