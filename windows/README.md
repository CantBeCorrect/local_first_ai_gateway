# Windows desktop agent

## Native llama.cpp

Version 1.17 adds a standalone Windows desktop service. **Ollama is optional.** The Windows x64 package includes the runtime, native worker, and CPU and Vulkan backends. You supply compatible model weights and a working graphics driver for GPU use. The gateway still exposes Ollama-compatible APIs for Home Assistant.

### Fresh installation

1. Use matching Windows, gateway and Home Assistant builds. Extract the verified Windows package on the desktop. Use the existing Linux installation process with the following gateway configuration. Replace the example addresses, MAC address and both tokens. Generate two different random secrets of at least 32 characters each.

   ```json
   {
     "Urls": "http://0.0.0.0:11434",
     "Gateway": {
       "Upstream": "http://192.168.1.100:11437/",
       "Mac": "02:00:00:00:00:01",
       "Broadcast": "192.168.1.255",
       "AllowedNetworks": ["192.168.1.0/24"]
     },
     "Management": {"Token": "REPLACE_WITH_RANDOM_MANAGEMENT_SECRET"},
     "PowerAgent": {"Token": "REPLACE_WITH_DIFFERENT_RANDOM_AGENT_SECRET"}
   }
   ```

2. From the extracted Windows directory, run the following command in an elevated PowerShell. This example uses `192.168.1.10` for the Linux gateway and `192.168.1.100` for the desktop. Enter the pairing secret from `PowerAgent.Token` at the secure prompt.

   ```powershell
   .\install-agent.ps1 -GatewayUrl http://192.168.1.10:11434/ -GatewayIp 192.168.1.10 -ListenAddress 192.168.1.100
   ```

   The installer creates a protected model directory and validates an empty inventory. The restricted service retains the historical Windows service ID `LocalFirstAiGatewayOllama` for compatibility with the updater. In standalone mode it never starts or probes an Ollama executable. The inbound firewall rule allows TCP 11437 from the gateway IP. This hop uses authenticated HTTP. Use a trusted isolated network and keep this port private.

3. Connect the Home Assistant management integration to the **gateway** on port 11434 using the management secret. The **Use native llama.cpp** switch is on by default for a fresh gateway configured with desktop port 11437. Leave it on for standalone operation.
4. Open **Models → Search Hugging Face → GGUF variants**. Choose a public, single-file, text GGUF from a publisher you trust. Check the estimated memory use and license. Use **Download GGUF** to install weights or **Select / install** to make a model active. The exact tag format is `owner/repository:filename.gguf`. The gateway needs access to the Hub to search. The desktop needs HTTPS access to Hugging Face and its download CDN for downloads.
5. Check **Details** for context and tool support, then run a tool benchmark before enabling home control. Point the Home Assistant Ollama integration at the gateway URL for Assist and select a gateway routing alias. This client integration works without the Ollama desktop application.

### Offline models and downloads

Place a trusted file such as `my-model.gguf` directly in the model directory and select `my-model:latest`. The default directory is `%ProgramData%\LocalFirstAiGatewayOllama\models`. Use a simple filename with letters, digits, underscores, dots or hyphens. To import a model directory at installation, add `-ModelsDirectory 'D:\Models'`. Add `-CopyModelsToServiceStorage` to leave the original directory and permissions unchanged. Only use a dedicated directory for in-place storage because the service needs write access.

Managed Hub downloads are stored separately under `native-gguf`. Downloads pin the repository revision, check free disk space, verify the published file size and SHA-256, and inspect GGUF metadata before publishing the entry. Cancel an active download from the Models card. Retry the same download to resume a matching partial file if the server supports ranges. Gated, private, split and nested GGUFs are outside the current downloader's scope. Only managed downloads can be deleted from the card. Local files and compatible imported Ollama manifests remain read-only through this API.

### Existing installations

Back up gateway settings, stop inference, disable automatic restoration and pause the scheduled updater before a manual upgrade. Use the existing model tag for validation. A saved Ollama switch is overridden in memory when the configured upstream uses port 11437.

- To keep both engines, use the normal `upgrade-agent.ps1 -LocalModel 'your-model:latest' -ConfirmIdle` command and keep the gateway upstream on desktop port 11434. In the pipeline card, turn on **Use native llama.cpp** to switch model management and inference to the native service on port 11437. For a fresh dual installation, pass `-OllamaDirectory` and your model directory to the installer.
- To convert a managed installation, first verify the active tag in native mode. Run `.\upgrade-agent.ps1 -LocalModel 'your-model:latest' -ConfirmIdle -Standalone` from the extracted Windows directory. The upgrade retains the existing library and disables launching Ollama. Keep the native switch on, set the gateway upstream to desktop port 11437 and restart the gateway. Confirm the model, heartbeat and a private chat before restoring automatic updates. Do not remove the old model store while using imported tags.
- The service reads both legacy and current Windows Ollama tags (`manifests` and `manifests-v2`). An imported model needs a single compatible GGUF model layer. Custom system, message and adapter layers are rejected. The native worker uses the GGUF's embedded template and llama.cpp sampling defaults. Ollama-specific template and parameter layers do not transfer.

### Home Assistant settings

Find these controls under **Desktop & GPU Protection** in the pipeline card. Apply settings while the gateway is idle.

| Control | Default | Effect |
| --- | --- | --- |
| Use native llama.cpp | On for fresh standalone, off for dual | Selects the desktop backend. Standalone installations require native mode. |
| Native llama GPU layers | −1 | Automatic placement. Set 0 for CPU only, or 1–1024 for a requested layer count. Verify actual GPU use under the Windows service account. |
| Native llama CPU threads | 0 | Automatic selection, or 1–256 threads. |
| Native llama context tokens | 8192 | Fallback context, 128–2097152. An explicit request takes precedence, followed by a nonzero warmup context. |
| Native llama MoE cache mode | `auto` | Dynamic VRAM LRU cache for overflowing Mixture-of-Experts GGUFs (`auto`, `cuda_only`, `manual`, `off`). No-op for dense or VRAM-fitting models, with automatic fallback to static offload on load error. |
| Native llama MoE cache MiB | 0 | Explicit VRAM budget in MiB for cached MoE experts (0 auto-sizes from free VRAM above the reserve). |
| Native llama MoE VRAM reserve MiB | 0 | VRAM safety margin for Windows WDDM, desktop apps and concurrent Whisper (0 inherits `Local pool headroom MiB`, floored at 1536 MiB). |
| Native llama MoE CPU layers | −1 | Number of MoE layers whose routed experts stay in host RAM (−1 = auto / all overflowing MoE layers, 0 = keep experts on GPU, 1–1024 = explicit layer count). |
| Native llama MoE CPU share percent | 0 | Percentage (0–100%) of MoE cache misses computed concurrently on CPU instead of waiting for PCIe upload. |
| Native llama MoE cache warmup | On | Pre-populates the MoE expert cache during model load for smoother first-turn latency; turn off for faster Wake-on-LAN cold loads. |
| Native llama MoE direct IO | `auto` | Controls Windows unbuffered overlapped Direct I/O for host experts larger than available RAM (`auto`, `on`, `off`). |

### Sharing downloads with Ollama

On a dual installation, the sidecar automatically registers compatible native Hugging Face downloads with the Ollama process it manages. It uses the same tag, creates a hard link to the verified GGUF in the Ollama blob directory, and asks Ollama to create the model using that local digest. This needs a filesystem with hard links such as NTFS. It does not download the weights again or fall back to making a second copy. Manually supplied files remain local to llama.cpp. Standalone installations do not contact Ollama.

- **Existing downloads** are checked after the managed Ollama listener starts. The sidecar verifies older files against their recorded SHA-256 before linking. It retries pending registrations when switching to Ollama. On a large migration let verification finish before retrying a busy switch.
- **Models** shows sharing status in native mode. An existing tag with different weights is left alone. Tags with a dotted owner or a component longer than 80 characters cannot be shared under the same name. The native download remains usable if Ollama rejects it, is unavailable or the filesystem does not support hard links. Avoid changing Ollama tags directly during registration.
- **Deletion** affects the selected library. Deleting the native entry leaves the Ollama entry accessible as a read-only import. Deleting the Ollama entry leaves the verified native file and the sidecar remembers the removal. To reclaim the space, remove both entries after selecting another model. Other tags that reference the same bytes can also keep them on disk.

### Voice GPU scheduling

The paired audio agent reserves the GPU for gateway model loads and can release Whisper without unloading CPU audio models. Native speculative prefill requires the matching bundled worker. Its pinned server build stops before sampling on internal zero-generation requests. When changing the llama.cpp pin, review the server patch in `native/target.cmake` and run the native cache reuse tests. See [HA controls and prerequisites](../docs/home-assistant.md#whisper-gpu-arbitration-and-speculative-prefill).

## Comparing backends

For Assist workloads, the [voice benchmark](../docs/home-assistant.md#voice-benchmark) compares model-only warmup with early prompt processing using a Home Assistant agent's prompt and tools. It also works on standalone llama.cpp.

On a paired dual installation, update the gateway, sidecar and Home Assistant integration together. Unload the models on both engines, then open **Models → Compare backends** for a shared chat model. Keep other Ollama clients idle during the test. The gateway checks that both engines refer to the same GGUF and uses the warmup context, falling back to the native context. The comparison needs at least 1024 tokens.

The job runs one engine at a time, starting with the inactive one. It leaves the backend switch, model selection and profiles unchanged. It attempts to unload the test model even on cancellation and stops if it cannot verify cleanup. Check **Jobs** for results or an error. Incoming gateway work and desktop protection can interrupt the test.

- **Cold first token** includes loading the model. The operating system may still have the file in memory. All first-token times include any reasoning output.
- **Warm** and **repeated** timings are medians from three prompts, each repeated immediately. Prompt time and generation speed use the engine's own counters. The cache percentage requires explicit cached-token counts.
- **Resident VRAM increase** measures the change in sampled desktop GPU memory from idle. Other applications can affect the reading. A dash means a measurement was unavailable.
- **Valid tool calls** counts how often the model returned exactly one requested function with the correct argument in three synthetic trials. No tool runs or controls a device. Job history stores aggregate measurements without prompt or response text.

### Switching on dual installations

Use **Use native llama.cpp** in Home Assistant while the desktop is awake and idle. Both services must be reachable. Finish pending model and deferred jobs first. The gateway checks the destination catalog, unloads the previous backend and saves the switch only after release succeeds. A failed switch leaves the previous selection in place. A partially unloaded model may reload on its next request.

- The switch covers local inference, embeddings, warmup, inventory, downloads and health checks. The Windows agent follows the selection on its next heartbeat. Both listeners remain available for switching. Other software calling Ollama directly can load models independently.
- Leaving Ollama unloads the configured default, overrides and pool models. If other models are loaded, the switch stops before unloading anything. Unload those models separately or enable **Exclusive Ollama model management** on a dedicated desktop to allow all runners to be unloaded.
- The gateway remembers the default model, profile overrides, pools and cold-load plans separately for each backend. On first use it reuses compatible installed tags. If no compatible default exists, select or download a model in the model library. Cloud routing requires a local default, so select a shared tag or disable cloud routing before that first switch. Missing overrides and incomplete pools are cleared on the destination.
- For manual upgrades on a dual desktop running native mode, pass `-ValidateNative` to `upgrade-agent.ps1` to validate the native model. Automatic updates use the selected backend.

One worker stays resident for the configured keep-alive period. Changing models, switching between embeddings and generation, or changing context or hardware settings can reload it. Warmup loads weights. Repeated chat requests can reuse matching token prefixes. Prompt prefill during transcription is a separate feature.

The service supports text chat and generation, model discovery, and text embeddings via `/api/embed`, `/api/embeddings` and `/v1/embeddings`. Use a dedicated embedding model for retrieval. Images, legacy generation context arrays and `/v1/responses` are unsupported. Existing cloud permissions still apply. Use a private profile to verify purely local execution.

## Historical setup notes

The sections below describe older dual-service releases. Follow the standalone instructions above for new installs.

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
