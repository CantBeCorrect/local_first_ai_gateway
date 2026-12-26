# Voice latency implementation plan

**Scope** · Four independently testable changes for Local First AI Gateway 1.17.0, based on revision `374b94e`. This document records the design and validation targets. The original implementation used 250 ms VoxLock batches. See the [current settings](../README.md#voice-latency-controls) for shipped behavior.

**Goal** · Make routine controls feel as quick as the same commands on the household Echo. Measure the time from the last spoken word to the device acting, then separately to the first useful spoken response. An early listening tone counts toward neither measure.

| Order | Change | Expected effect | Rollback |
|---|---|---|---|
| 1 | Expose VoxLock batch duration in Home Assistant, default 100 ms | Earlier access to cleaned speech and silence | Set 250 ms |
| 2 | Verify devices on Home Assistant state events | Confirm as soon as the expected state arrives | Revert the shared verification change |
| 3 | Answer verified actions without another model generation | Shorter wait after a successful control | Disable local acknowledgements |
| 4 | Start desktop transcription during speech | Move part of recognition into listening time | Disable early transcription |

Steps 1 and 2 can proceed independently. Step 3 uses the verified outcomes from step 2. Prototype step 4 alongside the others and measure it with step 1 enabled. Keep the existing silence threshold, Whisper grace period, model and routing settings constant while testing each change.

## 1. Make VoxLock batch duration adjustable

**Current behavior.** [AudioTypes.cs](../Audio/AudioTypes.cs) fixes the batch at 250 ms. [AudioPipelineCoordinator.cs](../Audio/AudioPipelineCoordinator.cs) waits for that much audio before sending the next batch to the Windows sidecar. Home Assistant exposes a separate 150 ms processing timeout. Changing that timeout cannot shorten the batch.

- Add `AudioVoxLockChunkMs` to [RuntimeSettings.cs](../Management/RuntimeSettings.cs), serialized as `audioVoxLockChunkMs`. Default to **100 ms** on new installs and when the setting is absent. Propose 50–250 ms in 10 ms increments, including the old 250 ms behavior. Validate on the gateway and in Home Assistant.
- Read the value once per turn. Derive the batch size from the PCM format. At 16 kHz, mono, 16 bits, 100 ms is 3,200 bytes. Use that size for allocation, extraction and removal. Preserve the enrollment window, the final partial batch and the raw-audio fallback. Keep the timeout independent.
- Add **VoxLock batch duration** under **Voice & Assist → Audio thresholds**, with entity `number.local_first_ai_gateway_audio_voxlock_chunk_ms`. Update [entities.py](../custom_components/local_first_ai_gateway/entities.py), [pipeline-card.js](../custom_components/local_first_ai_gateway/frontend/pipeline-card.js), snapshots, dashboard inventory, translations and help. Hide or disable the control for gateways lacking the field.
- Verify that saving a setting affects the next turn without a restart. Confirm older settings and snapshots restore correctly and explicit values survive upgrades.

**Release check.** Extend AudioPipelineTests with 50, 100 and 250 ms, irregular reads, a short final batch and a timed-out chunk. Keep tests that assume 250 ms explicit. Check clean-to-raw fallback and audio continuity. Test on Windows with background speech. The change raises the nominal request rate from 4 to 10 per second per active speaker. Check CPU usage, missed deadlines and isolation quality.

An earlier simulation using 250 ms of minimum silence measured median post-speech audio consumption of 384 ms with 250 ms batches and 304 ms with 100 ms batches. The simulated sidecar had no inference or network cost. Verify the net benefit on hardware.

## 2. Verify device state as soon as it changes

The loops in [actions.py](../custom_components/local_first_ai_gateway/dynamic_entities/actions.py) and [plans.py](../custom_components/local_first_ai_gateway/dynamic_entities/plans.py) recheck pending results after cumulative waits of 50, 150, 350 and 750 ms. A change at 360 ms can therefore wait another 390 ms for recognition. This affects spoken confirmation after service dispatch.

1. Add one shared verifier for both tool versions. Keep Home Assistant event subscriptions in [ha_adapter.py](../custom_components/local_first_ai_gateway/dynamic_entities/ha_adapter.py). Inject the listener and clock so tests can control them.
2. Subscribe to relevant entities through `async_track_state_change_event` before dispatch. Preserve the existing pre-action snapshot for relative actions. Issue each service call once. Re-read state immediately after service acceptance to catch changes during dispatch.
3. For each pending entity, use events to trigger the existing expected-state check, including attributes such as brightness. Recheck visibility, permissions and entity identity. An unrelated change cannot establish success. Record each verified result promptly.
4. Keep one shared 750 ms deadline after dispatch for the whole batch. Finish immediately when all pending outcomes resolve. At timeout do one final read, then retain `accepted_unverified` for unresolved results. Preserve partial failures, undo history, scheduled and running statuses. Always remove listeners on completion, error, cancellation or unload.

**Release check.** Replace polling-dependent mocks with event-driven tests in [test_dynamic_tools_actions_history.py](../tests/ha/test_dynamic_tools_actions_history.py) and [test_dynamic_v2.py](../tests/ha/test_dynamic_v2.py). Cover fast changes, a report at 360 ms, missing reports, attribute-only changes, permission loss, out-of-order group updates and cancellation. Assert one dispatch per intended action, no leaked listeners and no per-device multiplication of the deadline.

## 3. Skip model calls that only say “Done”

**Boundary.** Keep every required user approval before an action. This optimization concerns the spoken acknowledgement after a verified action. Native Assist commands that already answer directly need no change.

The [Home Assistant 2026.12.3 Ollama loop](https://github.com/home-assistant/core/blob/2026.12.3/homeassistant/components/ollama/entity.py#L263-L313) sends a follow-up chat request with tool results. Its [ToolResult](https://github.com/home-assistant/core/blob/2026.12.3/homeassistant/helpers/llm.py#L186-L190) carries data and an error flag. With the stock agent, the gateway can answer the follow-up itself, saving a model generation while preserving the conversation history.

- Start with a single, unambiguous, immediate light or switch command in a supported language. Require the entire request to match a supported action and target. For example, “turn on the desk lamp” can qualify. “Turn it on and tell me how much power it uses” must continue normally.
- In the integration, check the complete structured outcome of v1 `control_entities` or v2 `control`. Require every intended target to be accepted and verified, with no pending work, missing results, truncation or disclosure. The top-level `ok` field alone can include unverified operations.
- Have the integration register eligible completion over the authenticated management channel. Bind a short-lived, single-use receipt to the active turn, exact tool call and result. Test how the installed Ollama serializer preserves that binding. Never trust a diagnostic conversation label, a model-generated success claim or arbitrary text in a tool result. If correlation is unavailable or ambiguous, retain normal processing.
- In [Program.cs](../Program.cs), after access, privacy and duplicate checks and before scheduling inference or waking a host, match the final tool-result request for `voice` or `voice-private`. Return one localized reply through the usual Ollama JSON or streaming NDJSON format. Let Assist handle speech and playback. Record zero model calls and a distinct local acknowledgement outcome.
- Keep ordinary handling for questions, multiple tasks, partial results, failures, unverified states, pending confirmations, schedules, scripts, scenes, undo and unsupported languages. Never resubmit the service call to obtain an acknowledgement.

**Release check.** Exercise the real HA serializer in [ha_smoke.py](../tests/ha/ha_smoke.py) and both response formats in the voice HTTP regressions. Confirm one action, one audible response, zero upstream confirmation calls and a working next conversational turn. Test expired, replayed and mismatched receipts, concurrent satellites and protected entities. Measure the registration overhead against the generation saved.

## 4. Start desktop Whisper before the speaker finishes

Wyoming already receives audio during speech. Desktop Whisper currently begins at finalization. Calling the existing session-based `/stt/finish` early would remove the active VoxLock session in [TseEngine.cs](../windows/LocalFirstAiGateway.AudioTse/TseEngine.cs). Keep that operation exclusive to finalization.

### First milestone — measure early recognition without changing commands

1. Add a capability advertised by the Windows agent and an opt-in gateway setting. Only attempt early work on an already available desktop with capacity. Older agents, sleeping hosts and busy systems keep the current path.
2. While speech is still active, start a low-priority decode after roughly one second of usable speech. As initial tuning values, allow another attempt after at least 500 ms of new audio, plus one near the first short pause. Limit to one running job and keep only the newest pending snapshot per turn. Never block capture, VoxLock, Smart Turn or Wyoming on a preview.
3. Add a read-only preview operation through [DesktopAudioClient.cs](../Audio/DesktopAudioClient.cs), [AudioTseManager.cs](../windows/LocalFirstAiGateway.Agent/AudioTseManager.cs) and the [Windows audio service](../windows/LocalFirstAiGateway.AudioTse/Program.cs). Snapshot cleaned session audio without flushing it. For turns without VoxLock, use eligible PCM from the gateway. Exclude audio still held for speaker-change trimming.
4. Tag each result with turn, audio source revision, sample range, language and model. Cancel stale work on resumed speech, speaker changes, fallback, cancellation or a lost satellite election. Give final recognition priority over previews at the shared Whisper lock. Skip speculative work if it cannot yield promptly.
5. In this phase always deliver the normal final transcript. Compare candidate coverage, final-word agreement, device names, numbers, job contention and time saved using aggregate counters. Keep speculative text out of Assist, tools, persistent history and logs.

### Second milestone — safely reuse completed work

- At the confirmed endpoint, reuse a preview only when it covers all finalized speech with the same audio source and preprocessing. Validate remaining audio, including any VoxLock flush and trimmed tail. A last-moment correction such as “kitchen … actually bedroom” invalidates the earlier candidate.
- If a preview covers only a prefix, run the standard full final decode. Benchmark a rolling decoder with overlapping audio and a stable prefix separately if full-coverage hits are rare. Repeated whole-utterance previews alone can increase latency. Do not concatenate guesses.
- Preserve the existing Wyoming race, desktop preference window and fallback on empty, stale or failed results. Only one finalized transcript may reach Assist. Release the session on every exit path.
- Test short commands, long dictation, speech after pauses, noise, two speakers, two satellites, desktop sleep, timeout and interruption. Enable reuse only after replay and hardware trials show lower finalization time without more cutoffs, incorrect targets or stale actions.

## Measurement and rollout

Collect a baseline with **Extended run events** and **History → Performance**. Start with at least 30 comparable turns per configuration and expand the sample for tail latency. Use the same room, satellite and phrases. Separate native intents, model-driven controls and open questions, then split warm and cold runs. Use simulated devices for automation tests.

Compare median and 95th percentile for end detection, transcription finalization, service dispatch to verification, confirmation model calls and first useful audio. Track cutoffs, wrong targets, duplicate execution and unverified outcomes. Use a phone recording of the speaker and lamp for the Echo comparison because Home Assistant may report speech end late or lack a playback timestamp.

Roll out one change at a time. Stop rollout for a false success, lost required approval, stale transcript driving an action or duplicate dispatch. Keep each improvement only if the corresponding end-to-end timing improves without increased command errors.
