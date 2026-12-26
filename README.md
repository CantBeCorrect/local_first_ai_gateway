# Local First AI Gateway

**Priority scheduling, model routing, and voice processing for Home Assistant and Ollama.**

[📦 Releases](https://github.com/CantBeCorrect/local_first_ai_gateway/releases) · [Installation](#install-on-debian-x64) · [Home Assistant](#home-assistant) · [Assist entity API](#assist-entity-api) · [Query examples](#query-examples) · [Voice pipeline](#voice-pipeline) · [Windows agent](windows/README.md) · [MIT license](LICENSE)

Local First AI Gateway runs on an always-on Linux server and provides a shared [Ollama](https://ollama.com/) endpoint for Assist, Home Assistant AI Tasks, and custom applications. It serves cached model metadata while the GPU host sleeps, wakes it over Wake-on-LAN for local inference, and schedules competing requests by priority.

Windows desktops can run [standalone llama.cpp](windows/README.md#native-llamacpp) with no Ollama installation. The sidecar includes the native worker and supports direct public Hugging Face GGUF downloads, offline models, embeddings and compatible existing Ollama libraries. Dual installations can switch backends from Home Assistant and [share compatible GGUF downloads](windows/README.md#sharing-downloads-with-ollama) without a second copy of the weights.

The gateway supports native Ollama and OpenAI-compatible APIs for streaming chat, text generation, and embeddings. **Cloud routing is opt-in.** You can set a local wait time per routing profile and allow eligible requests to fall back to a cloud provider. Private profiles and embeddings stay local.

> [!TIP]
> **Home Assistant can manage nearly all runtime settings.** Open **AI Gateway → Configuration** to select models, tune routing and queue priorities, configure cloud providers and budgets, adjust voice detection, and set history retention. Keep connection details, network rules, and access tokens in the server configuration.

## Typical deployments

| Use case | How the gateway handles it |
| --- | --- |
| 🎙️ **Multi-room Assist** | When several satellites hear the same command, the integration selects one to handle it. Dynamic Home Control lets Assist act on exposed entities. |
| ⏱️ **Adaptive voice routing** | The gateway learns how long a loaded local model takes to return usable text or a tool call. When cloud fallback is enabled, it adjusts the wait within your configured limits. This can avoid unnecessary cloud calls, at the cost of a longer wait if the local model stalls. |
| ⚡ **Shared GPU** | Give Assist priority over queued summarization jobs. Defer background text requests and keep them across gateway restarts. |
| 🔒 **Private automations** | Route sensor event summaries or personal notifications through a private profile while allowing cloud fallback for general chat. |
| 💤 **On-demand inference** | Use the optional Windows agent to start desktop inference before login, prevent sleep during inference, and restore sleep when work finishes and user activity checks pass. |
| 📊 **Model management** | Download, load, or unload models from Home Assistant. Inspect request history and latency, then compare estimated cloud spend against daily and monthly budgets. |

## Install on Debian x64

Use an always-on Debian host with systemd. Enable Wake-on-LAN on the desktop if needed. For standalone Windows installations, follow the [desktop setup](windows/README.md#native-llamacpp). You can download the first model from Home Assistant after pairing.

1. Download `local-first-ai-gateway-linux-x64.tar.gz` and its `.sha256` file from the [same release](https://github.com/CantBeCorrect/local_first_ai_gateway/releases). Put them alongside [install.sh](install.sh) and [appsettings.Production.example.json](appsettings.Production.example.json) from that release's source tree. The archive includes the .NET runtime.

2. Verify the archive and create a private configuration file.

   ```bash
   sha256sum -c local-first-ai-gateway-linux-x64.tar.gz.sha256
   install -m 600 appsettings.Production.example.json appsettings.Production.json
   ```

3. Edit `appsettings.Production.json`. Set `Gateway.Upstream` to the desktop URL (`http://192.168.1.100:11437/` for standalone llama.cpp with a paired `PowerAgent.Token`, or port 11434 for Ollama), `Gateway.Mac` to the desktop's MAC address, and `Gateway.Broadcast` to its subnet's IPv4 broadcast address. Set `Gateway.AllowedNetworks` to the trusted client networks in CIDR notation.

   **Keep the gateway on a trusted network.** The example listens on all interfaces over HTTP. With `Inference.Token` empty, any allowed client can submit requests and wake the computer. To require authentication, set a random token of at least 32 characters without whitespace. Management stays disabled until you set a separate `Management.Token` of at least 32 characters.

4. Install and start the service. Run these checks on the gateway with the desktop awake so the first model list can be cached.

   ```bash
   sudo bash install.sh local-first-ai-gateway-linux-x64.tar.gz appsettings.Production.json
   curl -fsS http://127.0.0.1:11434/health
   curl -fsS http://127.0.0.1:11434/api/tags
   ```

   If you enabled inference authentication, add `-H "Authorization: Bearer $INFERENCE_TOKEN"` to the model list request after setting `INFERENCE_TOKEN` in your shell.

A healthy gateway returns `"status":"ok"`. Choose a model from the second response and point your client at `http://<gateway-ip>:11434` for Ollama or `http://<gateway-ip>:11434/v1` for OpenAI-compatible clients. Allow extra time for the first request while the Ollama host wakes up.

**Choosing a routing profile.** Once you configure a local model, the gateway advertises [routing profiles](Routing/HybridRouter.cs) as virtual models. Select `gateway-voice-private:latest` in the Ollama conversation agent for high-priority local inference. Choose `gateway-voice:latest` if you want to allow cloud fallback while the host wakes. This can reduce latency, but an eligible request may leave your network and incur provider charges. Both profiles use the same gateway URL.

## Home Assistant

> [!NOTE]
> **Home Assistant Voice Preview Edition** has been confirmed working on physical hardware with [beta firmware 26.12.0](https://github.com/esphome/home-assistant-voice-pe/releases/tag/26.12.0), the latest ESPHome prerelease as of December 24, 2026. The satellite handles voice input and playback. The conversation agent and its tools determine which requests it can fulfill.

The optional [Home Assistant integration](docs/home-assistant.md) requires `Management.Token`. Set it during installation. If the gateway is already installed, edit `/opt/local-first-ai-gateway/appsettings.Production.json` and run `sudo systemctl restart local-first-ai-gateway` after changing the token. The gateway address, Ollama address, network access rules, Wake-on-LAN addresses, and gateway access tokens stay in this file.

1. Install the integration through [HACS as a custom repository](docs/home-assistant.md) or copy `custom_components/local_first_ai_gateway` into Home Assistant's `/config/custom_components/` directory. Restart Home Assistant.
2. Go to **Settings → Devices & services → Add integration → Local First AI Gateway**. Enter the gateway's base URL (for example, `http://192.168.1.50:11434`) and management token.
3. Open **AI Gateway → Configuration** to adjust settings. For conversations and AI tasks, point Home Assistant's official Ollama integration at the gateway as well.

### Assist entity API

**Dynamic Home Control** gives the Ollama conversation agent tools to search, inspect, and control entities exposed to Assist. Home Assistant resolves names, aliases, areas, and floors and checks permissions before executing actions. Looking up entities on demand keeps the initial prompt small in large installations. A request may need an extra tool call to find its targets, so you can pin frequently used entities to the initial context.

To enable it, expose the relevant entities to Assist, turn on **Dynamic entity discovery** on the gateway device, then select **Local First AI Gateway — Dynamic Home Control** as the Ollama agent's control API. Use a model that supports tool calling.

| Dynamic tool schema | When to use it |
| --- | --- |
| `simple` | Try this if a local model struggles with complex arguments. Shorter tool definitions give it fewer options for state and history queries. |
| `standard` (default) | Start here for everyday control and queries such as “How many lights are on upstairs?” Home Assistant can count the matches and return the total. |
| `extended` (v2 preview) | Use this for follow-up commands, one-time schedules, snapshots, and undo of verified changes. It also supports labels for hidden, read-only, explicit-only, and confirmation-required entities. |

Review the [v2 tool reference and preview limitations](docs/dynamic-entity-api-v2/README.md) before relying on protection labels. The `simple` and `standard` schemas do not enforce those labels.

### Query examples

The comparison assumes **the same Voice Preview Edition satellite and tool-capable Ollama model** on both sides. “Native” means Home Assistant Core 2026.12.3 with its [built-in Assist API](https://github.com/home-assistant/core/blob/2026.12.3/homeassistant/components/homeassistant/llm.py), exposed entities, and no custom scripts or helper sensors. A dash means the gateway adds a capability the stock Assist tools lack. You can still build equivalent behavior with Home Assistant automations.

| Difficulty | Ask Assist | Native | Dynamic Home Control |
| --- | --- | --- | --- |
| Simple | “Turn off the kitchen lights.” | Yes | All schemas |
| Simple | “Is the garage door open?” | Yes | All schemas |
| Moderate | “Set the office lights to 30%.” | Yes | All schemas |
| Moderate | “How many lights are on upstairs?” | The model can count live results | `standard` or `extended` lets Home Assistant compute the count |
| Advanced | “How long was the office window open yesterday?” | — | `standard` or `extended` with history enabled |
| Advanced | “How many times did the garage door open yesterday compared with the day before?” | — | `standard` or `extended` with history and comparison windows |
| Very advanced | “The next time the office temperature rises above 25 °C and stays there for two minutes, close the blinds. Stop watching after eight hours.” | — | `extended` watches for the threshold crossing and runs once |
| Very advanced | “Save the living room lights as Movie.” → “Dim them to 10%.” → “Restore Movie.” | — | `extended` saves a named snapshot and asks for confirmation before restoring it |
| Very advanced | “Turn on the bedroom fan for an hour.” → “Undo that.” | Can control the fan, but has no linked undo | `extended` reverses the verified change and cancels the pending shutoff |

These are example requests. Results depend on the model, entity capabilities, permissions, and available history. For one-time conditions, Home Assistant monitors state changes locally after the agent submits the request. The model can unload while it waits. Use native automations for recurring rules.

### Performance in larger homes

Native Assist includes an overview of exposed entities in the initial prompt and supports filtered live lookups. Dynamic Home Control caps the initial entity context and fetches more detail on demand. This leaves more of a local model’s context window available for conversation, at the cost of an extra lookup when the target is missing from the prompt.

In the [synthetic scaling test](tests/ha/test_dynamic_index_ranking.py), a home with **1,000 entities** used **2,038 bytes** of initial context in hybrid mode with a 2,048-byte budget, compared with **97,185 bytes** for a simulated full Assist inventory. That’s **97.9% less initial entity context**. The test measures serialized bytes only. End-to-end voice latency also depends on tool calls, model warm-up, and transcription.

### Measuring an existing installation

Open **History → Performance** to compare gateway versions or configuration revisions. Filter by satellite, model, load state or Assist schema to check where a delay came from. For example, a local answer can still involve a cloud request, and a long pause can mean Smart Turn correctly waited for you to finish speaking.

By default, the gateway keeps individual voice runs for 14 days, requests for 30 days and daily performance summaries for 90 days from the original measurement. Adjust the limits in the Pipeline card under **Advanced → Voice & Assist**. [Adaptive voice routing](docs/v1.16-upgrade.md#what-routing-calibration-changes) learns from ordinary requests without sending extra prompts. It times spoken follow-ups separately from replies to Home Assistant tool results. The gateway keeps these recent timings in memory and starts learning again after a restart. The reporting archive is independent.

Rate individual replies to flag cutoffs, incorrect actions or the wrong satellite. The dashboard suggests trials with evidence and trade-offs. **You decide which settings to change.** See the [upgrade and performance guide](docs/v1.16-upgrade.md) for examples, storage limits and deletion behavior.

## Voice pipeline

The optional [audio pipeline](Audio/AudioPipelineCoordinator.cs) detects when an Assist command ends, isolates the intended speaker, and transcribes the audio.

### Speech and turn detection

[ONNX Runtime](https://onnxruntime.ai/) runs the speech detection and speaker models locally. For a command like “turn off … the kitchen lights,” the distinction between silence and a completed request matters.

- **[Silero VAD](Audio/SileroVadStage.cs)** runs on the gateway CPU. It detects speech and measures how long a pause lasts.
- **[Smart Turn v3.2](Audio/SmartTurnStage.cs)** evaluates the audio at a pause to estimate whether the speaker has finished. Waiting through an ambiguous pause reduces premature cutoffs but can delay the response. It runs on the gateway CPU or the Windows host when configured and available.

### Speaker isolation

**Prefer VoxLock when voices overlap.** Separating TV dialogue from a spoken command can improve transcription accuracy. Real-time extraction needs more CPU headroom, so the gateway runs VoxLock on the Windows host. For an always-on server with an Intel N100-class CPU, WeSpeaker is the lighter option. It can trim speech from someone who starts talking after you, but it cannot separate two voices speaking at once.

| Model | When it runs | What it does |
| --- | --- | --- |
| [VoxLock](windows/LocalFirstAiGateway.AudioTse/TseEngine.cs) | On the Windows CPU when target speaker extraction is active | Isolates the target voice from overlapping speech, such as a TV in the same room, before transcription. |
| [WeSpeaker](Audio/SpeakerGateStage.cs) | On the gateway CPU when speaker gating is enabled and VoxLock is inactive or fails | Compares incoming speech with the initial speaker or an enrolled voiceprint to detect a sustained change of speaker. |

The gateway skips WeSpeaker while VoxLock is active to avoid competing for CPU time on the gateway. Speaker matching helps clean up audio and should never authorize device actions.

### Speech to text

The gateway can stream audio to a [Wyoming speech-to-text server](Audio/WyomingSttClient.cs), so transcription remains available while the GPU host sleeps.

When [desktop transcription](windows/LocalFirstAiGateway.AudioTse/DesktopWhisperEngine.cs) is enabled and ready, **Whisper.net** runs Whisper on the Windows host. **Whisper.net.Runtime.Vulkan** provides GPU acceleration and **Whisper.net.Runtime** provides CPU execution. The gateway runs desktop and Wyoming transcription in parallel. When Wyoming returns usable text first, the gateway gives desktop Whisper up to 500 ms more to finish. A desktop error, empty reply or timeout releases the backup immediately. An empty Wyoming reply leaves the full desktop timeout available. Set **Desktop Whisper grace period** (`audioDesktopSttGraceMs`, 0–5000 ms) to zero for first-response selection. History details and debug exports record desktop readiness at turn start, whether it ran, elapsed request time up to completion or cancellation, and the selection reason. Running both uses compute on two hosts. Wyoming alone keeps the Windows host free for inference.

### Voice latency controls

Update the gateway, Home Assistant integration and Windows agent together for all controls. In **AI Gateway → Configuration → Voice & Assist** you can change the following settings between commands.

| Setting | Default | Behavior |
|---|---|---|
| VoxLock batch duration | 100 ms | Under Audio thresholds, choose 50–250 ms in steps of 10. Set 250 ms to restore the previous batching. Smaller batches increase CPU and network load. The separate processing timeout stays at 150 ms by default. |
| Early desktop Whisper | Off | On a compatible, awake desktop with GPU Whisper already loaded, try recognition while listening and at the first short pause. The normal final transcription still runs. This costs extra GPU work. |
| Reuse early Whisper results | Off | With early recognition enabled, allow a completed preview after end detection if the audio prefix still matches and the remaining samples are quiet. Corrections, stale previews and unavailable results use normal transcription. |
| Local voice acknowledgements | On | Under Voice Streaming & Turn Behavior, reply directly to a single verified on/off command for a named light or switch. Both English and German are supported for simple phrases. Requires a participating satellite, Dynamic Home Control and a voice profile. |

Dynamic Home Control listens for Home Assistant state changes while dispatching actions. A batch that still needs verification has a shared 750 ms deadline. Missing confirmation remains unverified. Required approvals before device control still apply.

Early recognition uses separate snapshots, keeps partial text on the desktop and never acts on a preview. The Windows audio service holds one preview in memory for up to five seconds plus cleanup time. Compare coverage and agreement in its log before trying reuse. Look for **desktop preview reused** in STT selection and **verified_acknowledgement** in gateway history. The integration sends the gateway a short-lived authenticated completion record for eligible replies. It contains the utterance, tool arguments and verified result. An unmatched or expired record falls back to the model.

Compare the same commands in **History → Performance** before and after each change. See the [implementation and measurement plan](docs/voice-latency-plan.md).
