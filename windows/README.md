# Windows desktop agent (v1.1.1)

Existing installations: use `upgrade-agent.ps1` from the verified v1.1 Windows release after draining work and disabling automatic restoration. See [the upgrade guide](../docs/v1.1-upgrade.md). The older v0.6 instructions below are historical; do not rerun the fresh installer.

The Windows release contains `agent/LocalFirstAiGateway.Agent.exe` and its self-contained .NET runtime, `install-agent.ps1`, `upgrade-agent.ps1`, `uninstall-agent.ps1` and this document. It does **not** contain Ollama binaries or models. Windows x64 only. No desktop login or auto-login is required for the services to start. GPU inference in Windows session 0 must be verified with the actual GPU driver and Ollama version; service startup alone is not proof that the GPU is usable.

## Native llama.cpp

Use the current Windows x64 release with the matching gateway and Home Assistant integration. Fresh installs, manual upgrades and the signed automatic updater copy the native worker and its CPU and Vulkan backends into the protected `agent/native` directory. The agent sets up the connection at startup. No separate llama.cpp installation, compiler or model conversion is needed on the desktop.

Keep the gateway upstream pointed at the paired desktop's Ollama listener. In the pipeline card, open **Desktop & GPU Protection**. The following settings apply through the gateway's usual idle settings update.

| Home Assistant control | Default | Effect |
| --- | --- | --- |
| Use native llama.cpp | Off | Off uses Ollama. On routes local text generation, warmups and residency checks to the native service. |
| Native llama GPU layers | −1 | Automatic placement. Set 0 for CPU only, or 1–1024 for a requested layer count. GPU acceleration needs a Vulkan-capable driver available to the Windows service. |
| Native llama CPU threads | 0 | Automatic thread selection, or 1–256 threads. |
| Native llama context tokens | 8192 | Fallback context, 128–2097152. An explicit request size takes precedence, followed by a nonzero **Warmup context tokens** setting. Size the context to fit available memory. |

The restricted Ollama service starts one native worker on the first load. It keeps the model and its KV cache for the existing keep-alive period. A model, context, GPU layer or thread change can cause a reload. Switching off requests immediate native unload. Switching on leaves existing Ollama loads alone, so their memory may still be occupied until their keep-alive expires. Avoid overlapping large loads on small GPUs. Native warmup loads weights. Repeated prompts can reuse matching token prefixes once HA sends the chat request. The gateway does not guess the next user's prompt or replay a prior conversation during transcription.

**Compatibility.** Use a local registry.ollama.ai model tag with one GGUF weight blob and an appropriate embedded chat template. Ollama remains installed for model inventory, downloads, metadata and embeddings. The worker uses llama.cpp's chat rendering and sampling defaults. Ollama-specific template and parameter layers do not transfer. Models with adapter, custom system or message layers are rejected. Verify tool calling for the selected template before using it with automations. The supported text endpoints are `/api/chat`, `/api/generate`, `/v1/chat/completions` and `/v1/completions`. Images, legacy generation context arrays and `/v1/responses` are unsupported in native mode. Native errors do not silently retry through Ollama. Existing profile cloud permissions still apply.

**Connectivity.** The power agent derives a separate credential from the paired token. The restricted service reads only its verifier. The agent creates the `LocalFirstAiGatewayNative` Windows firewall rule for TCP 11437, scoped to the same single gateway IPv4 address as the managed Ollama rule. Use a trusted isolated network. The desktop hop is HTTP and carries prompts and a bearer credential. Do not publish this port. If the managed rule lacks a single peer, check the agent log and repair the rule. The native worker itself communicates over private standard streams and has no HTTP listener.

**Verification.** Use a private profile to send two short chats with the same system instructions. Check the gateway's running model list and request history for the expected context and cached prompt tokens. Check actual GPU utilization separately. To roll back, turn off the switch. No model files are modified by the worker.

## v1.1.1 upgrade and safety changes

See [v1.1.1 acceptance](../docs/v1.1.1-upgrade.md). Existing installations use `upgrade-agent.ps1`; no model migration is needed. The v2 heartbeat adds raw safety state and activity revision. Resume uncertainty is bounded to 30 seconds; actual unlock, logon, remote connection, unlocked session or user-present resume remains a sticky veto. Explicit manual sleep/shutdown requires administrator confirmation, no gateway work and a fresh v2 heartbeat; it is deliberately independent of automatic restoration ownership and policy. Save work first; shutdown does not use `/f`. Only broker-observed inference is protected. The new `agent.log` starts at service startup and rotates at 256 KiB, retaining one previous file. Logs do not include tokens or prompt content. Earlier sections are historical.

## Design and safety

Two services are installed:

- `LocalFirstAiGatewayAgent` (LocalSystem): outbound authenticated heartbeats, Windows power/session events, expiring idle-sleep inhibition on a dedicated thread, and final authorization of an optional sleep/shutdown. No inbound listener; the agent credential cannot change gateway configuration.
- `LocalFirstAiGatewayOllama` (virtual service account `NT SERVICE\LocalFirstAiGatewayOllama`): supervises a trusted, copied Ollama installation, starting `ollama serve` before login. It can read its binaries/config and write its own logs and the explicitly selected model directory. It cannot read the agent token. It never kills an unrelated Ollama process. `OLLAMA_NO_CLOUD=1` is set for the managed Ollama process; use an Ollama version supporting this documented option. The gateway still uses its separately configured cloud providers for permitted profiles.

The broker issues a short-lived wake intent when the agent appears offline and it actually attempts Wake-on-LAN. The agent reports an observed resume or clean-shutdown/boot transition. A wake intent is not proof that the gateway caused the wake; timing correlation is best-effort. The first heartbeat consumes an intent; an unknown or older transition cannot claim it. Gateway restart clears wake ownership. Windows session lock/unlock/logon/connect events are used conservatively: logged-in sessions not known to be locked prevent auto-sleep; any logged-in session prevents auto-shutdown. A user interaction or uncertain session query revokes restoration for that transition. Manual/unknown starts stay on under normal Windows power settings. Clean-shutdown markers may not distinguish all restart/hibernate/Fast Startup cases; missing events, unknown states and service restarts can prevent automatic restoration. No forced shutdown (`/f`) or forced logoff. OS policy, hardware and drivers may refuse sleep/shutdown. Explicit user power actions can override sleep inhibition. Inhibition is best-effort, renewed by heartbeat during inference and independent warm-up; if communication fails it expires. No automatic power action without fresh authenticated broker authorization and a final local safety check. A brief transition guard blocks local dispatch, while eligible instant requests can use cloud and start a shared warm-up after the guard. This is not a guarantee against a user interacting at the exact moment Windows accepts a power action. **Automatic restoration defaults to `never`.** Enable sleep restoration first, test locked and unlocked cases, then opt into shutdown restoration only if desired.

All clients needing inference during automatic restoration must use the gateway. Direct requests bypass its queue, so the broker cannot know they are active. Restrict access to the Ollama port to the gateway and avoid direct inference if restoration is enabled. The installer adds a narrow inbound Windows Firewall allow rule for the gateway's IP and copied `ollama.exe`, but does not remove existing broader rules. Review those rules; do not expose Ollama or the management/agent endpoints to the public internet. Use trusted isolated LAN/HTTPS for agent authentication.

## Enable the broker endpoint (existing Proxmox installation)

Install the v0.6.0 gateway first. In the LXC as root, while the gateway is idle:

```bash
(
  set -euo pipefail
  umask 077
  cfg=/opt/local-first-ai-gateway/appsettings.Production.json
  if jq -e '(.PowerAgent.Token // "") | length >= 32' "$cfg" >/dev/null; then
    echo 'Agent token already configured.'; exit 0
  fi
  cp "$cfg" "/root/gateway-config-before-agent-$(date +%Y%m%d-%H%M%S).json"
  tmp=$(mktemp "${cfg}.XXXXXX")
  trap 'rm -f "$tmp"' EXIT
  python3 -c 'import secrets,sys; sys.stdout.write(secrets.token_hex(32))' |
    jq --rawfile token /dev/stdin '.PowerAgent = ((.PowerAgent // {}) + {Token: $token})' "$cfg" > "$tmp"
  chown root:local-first-ai-gateway "$tmp"; chmod 640 "$tmp"; mv "$tmp" "$cfg"
  systemctl restart local-first-ai-gateway
)
```

Retrieve the agent token locally (do not share it in chat or commit it):

```bash
jq -r '.PowerAgent.Token' /opt/local-first-ai-gateway/appsettings.Production.json
```

The token is separate from the Home Assistant management token. Configure it only on the Windows agent. No other change to the running provider registry is required. Runtime settings state is preserved; new fields get safe defaults. Once new settings have been persisted, downgrading to a pre-v0.6 version with strict JSON parsing requires restoring its pre-upgrade runtime-settings backup or removing only the newly added power settings offline. Back up the entire gateway state directory before upgrading. Keep secrets in restricted files, not Git.

## Install on the desktop

1. Download the Windows release ZIP and its `.sha256` from GitHub Releases. Verify SHA-256 using `Get-FileHash -Algorithm SHA256 <zip>`; compare with the published checksum. Extract to a temporary directory. The Linux updater still pulls only Linux assets; Windows service updates are manual.
2. Exit the Ollama tray app and disable its Windows Startup entry (Task Manager → Startup apps). Stop any old scheduled task or service starting Ollama; ensure port 11434 is free. Do not remove existing models. Verify your existing Ollama executable and model directory before proceeding. A default Ollama Windows install is commonly under `$env:LOCALAPPDATA\Programs\Ollama` and models under `$env:USERPROFILE\.ollama\models`; if custom, use the actual paths. The selected model directory is reused, not duplicated. The installer grants the Ollama service account modify access to that directory, without changing your user's existing permissions. It copies trusted Ollama binaries to an administrator-owned location. Do not use a directory containing untrusted executables or reparse points.
3. Run elevated PowerShell from the extracted Windows release directory. Replace the example addresses with your actual gateway and desktop addresses:

```powershell
.\install-agent.ps1 `
  -GatewayUrl 'http://192.168.1.10:11434' `
  -GatewayIp '192.168.1.10' `
  -ListenAddress '192.168.1.100' `
  -OllamaDirectory "$env:LOCALAPPDATA\Programs\Ollama" `
  -ModelsDirectory "$env:USERPROFILE\.ollama\models"
```

If PowerShell blocks the script, inspect it and unblock that specific file after verifying the release. Enter the agent token at the secure prompt. No credentials in the command line. If installation fails, do not manually start the Ollama service until `Get-CimInstance Win32_Service` verifies the virtual account. Check the Windows service logs. This is a first-install script; it refuses to overwrite an existing installation. `uninstall-agent.ps1` stops/deletes the two services and their firewall allow rule, but deliberately retains the installed files, secrets, existing models and model-directory ACL. For a future binary upgrade, stop both services, verify the new release, replace only the protected `agent` binaries under Program Files, and restart both; retain the configuration. Ollama binaries are independent and require their own manual upgrades.

## Verify before enabling restoration

```powershell
Get-Service LocalFirstAiGatewayAgent,LocalFirstAiGatewayOllama
Get-CimInstance Win32_Service -Filter "Name='LocalFirstAiGatewayOllama'" | Select-Object Name,StartName,State
Get-Content "$env:ProgramData\LocalFirstAiGatewayAgent\agent.log" -Tail 30 -ErrorAction SilentlyContinue
Get-Content "$env:ProgramData\LocalFirstAiGatewayOllama\logs\service.log" -Tail 30 -ErrorAction SilentlyContinue
```

From the gateway, verify `/gateway/status` → `power.agentOnline`, `power.agentOllamaReachable`. Run a private inference via the gateway while the PC is locked; verify `ollama /api/ps` or `nvidia-smi` shows actual VRAM/GPU use. Then test a full shutdown/boot initiated by the gateway without unlocking Windows. Do not enable automatic restoration until headless inference and agent heartbeats are verified. Test that manually starting or unlocking the PC cancels automatic restoration. Test an automatically resumed, locked session with `restore_sleep_only`, then optionally `restore_previous`. If no ownership is claimed, inspect transition status and Windows power/session events; do not relax safety checks merely to force shutdown. Some Windows systems do not reliably support Wake-on-LAN from S5 or Modern Standby; the existing gateway fallback remains available.

## Home Assistant controls (runtime)

| Setting | Default | Range |
|---|---|---|
| `powerManagementEnabled` | true | bool (agent token still required) |
| `powerRestorePolicy` | never | never / restore_sleep_only / restore_previous |
| `powerIdleSeconds` | 300 | 10–7200 |
| `powerMinimumAwakeSeconds` | 60 | 0–7200 |
| `powerAgentPollSeconds` | 2 | 1–10 |
| `powerLeaseSeconds` | 30 | 15–300; >= 3 * polling seconds + 5 |
| `powerWakeClaimSeconds` | 300 | 30–1800 |
| `powerTransitionSeconds` | 30 | 10–120 |

The last-action field records broker authorization, not independently verified hardware completion. Offline is not equivalent to asleep or shut down. Local binary paths, bind address, service accounts and agent credential are protected installation parameters, not ordinary HA entities.

## v1.1 development: service-owned model storage and diagnostic logs

For a new install with models under your user profile, pass `-CopyModelsToServiceStorage` along with the source `-ModelsDirectory`. The installer copies the existing files into `ProgramData/LocalFirstAiGatewayOllama/models`, leaves the source untouched, checks free space first, and validates `/api/tags` and `/api/show` before enabling automatic service startup. It does not grant access to the personal profile. A dedicated non-profile model directory can also be reused; accessibility is checked after startup. On failed validation services are disabled; the installer does not delete models, configuration or protected binaries. Do not rerun it over an existing installation. Inspect and remediate first.

Existing installations that have already migrated their model directory only need a Windows agent binary upgrade after the final v1.1 release. Retain all configuration and model files. The service now saves `ollama.stdout.log`, `ollama.stderr.log` and `service.log` in its existing restricted logs directory; each rotates at approximately 1 MiB and retains one previous file. Upstream logs can contain filesystem paths or other sensitive diagnostics; do not share them unredacted. Desktop GUI compatibility and direct-inference power safety still require testing. Do not run two GPU servers or enable restoration when clients bypass the gateway.


### Checkpoint 3 power controls and desktop client caution

The existing agent heartbeat/restore protocol is unchanged. The broker supports confirmed manual WOL (no automatic ownership claim) and expedited, owned, policy-permitted sleep/shutdown. See `docs/v1.1-development.md` for exact restrictions. Do not force shutdown of a manually booted or active Windows session. Automatic restoration is only safe for broker-observed workloads. For manual command-line inference, use the gateway as the Ollama server where the client supports its authentication configuration; for an unauthenticated trusted-LAN gateway, `OLLAMA_HOST` can be set for a single shell session, e.g. `$env:OLLAMA_HOST='http://192.168.1.10:11434'; ollama run gateway-private-interactive:latest`. This does not start another GPU server. GUI support for a non-default server address remains unverified. Keep the desktop app's background server disabled until we validate that it shares the service/gateway correctly; never run two servers against the same model store. For an existing installation, use the final binary upgrade procedure rather than the first-install script.

## v1.1 existing-service upgrade

Verify the published Windows ZIP checksum, extract outside the repository, keep restoration policy `never`, drain and confirm idle. Both existing services must be healthy. From elevated PowerShell in the extracted ZIP directory (replace model name if different):

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass -Force; .\upgrade-agent.ps1 -LocalModel 'qwen4:latest' -ConfirmIdle
```

The script does not copy/move model files or change credentials and service configuration; it stages only agent binaries in protected storage, validates the listening process owner, inventory and show, retains old binaries, and attempts rollback on failure. If rollback fails, inspect the reported directories before further changes. Actual GPU inference and GUI behavior still need live validation. Full procedure is in the [upgrade guide](../docs/v1.1-upgrade.md).

## v1.1.2 paired resume handling

Some Windows systems report `ResumeSuspend` immediately after `ResumeAutomatic` on a gateway-triggered WOL while still locked. The agent now treats this bounded paired sequence as advisory (within five seconds of the observed automatic resume), logs it and waits another five seconds before automatic restoration can become eligible. The actual session checks, sticky unlock/logon/remote-connect revocation, critical resume handling and gateway wake ownership remain mandatory. See [v1.1.2 upgrade and acceptance](../docs/v1.1.2-upgrade.md).

## Automatic agent updates (v1.2.0 and later)

For v1.3.0 or later, register the protected SYSTEM task only with the locally provisioned release public certificate and its independently recorded SHA-256: `./enable-auto-update.ps1 -PublicCertificate <path> -ExpectedSha256 <sha256>`. See [signed release migration](../docs/v1.3-signed-releases.md). It checks on startup, Power-Troubleshooter resume and every 15 minutes while already awake. See [v1.2 upgrade and acceptance](../docs/v1.2-upgrade.md) for reservation recovery, HA controls, limits and manual repair. Stop/disable the task and wait for its current run to finish before manual agent changes or refreshing updater scripts. Do not delete the pending reservation marker or force-stop a running updater.

## v1.3.1 protected runtime refresh

See [v1.3.1 upgrade guide](../docs/v1.3.1-upgrade.md). The v1.3.0 updater can install the new binaries but needs one verified bootstrap refresh to install the stable launcher and versioned runtime. Do not rerun the original installer or move model files. Subsequent signed releases may update the mutable worker/helper runtime; the local certificate, verification code, scheduler and launcher stay separately protected.
