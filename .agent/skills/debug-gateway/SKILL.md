---
name: debug-gateway
description: Query live correlated logs, telemetry, real utterances, and automated utterance benchmarks across the Linux Gateway, Windows Agent, Ollama, and Home Assistant integration. Use when debugging issues or optimizing toward goals like "make it respond faster, keep accuracy, prefer local".
---

# Debugging & Optimizing Local First AI Gateway

Use `python tools/debug_query.py` to inspect live runtime telemetry, unified logs, real utterance transcripts, and automated utterance evals across all four components (**Linux Gateway**, **Windows Agent**, **Ollama**, and **Home Assistant**) without asking the user to copy-paste logs.

Credentials are loaded automatically from `.env.debug` (gitignored; see `.env.debug.example`) or environment variables (`GATEWAY_URL`, `GATEWAY_MANAGE_TOKEN`, `HA_URL`, `HA_TOKEN`, `HA_CONVERSATION_AGENT`, optional `GATEWAY_SSH`).

## Closed-Loop Workflow (for Goals like "Faster, Accurate, Prefer Local")

1. **Triage & Measure (Read-Only)**:
   - `python tools/debug_query.py summary --since 2h` — overall health, local %, latency p50/p95, anomaly flags, recent warnings/errors.
   - `python tools/debug_query.py perf --since 24h` — stage-by-stage latency breakdown (HA STT/local intent/context/schema, queue wait, warmup, Ollama load/prompt-eval/eval, KV cache hit %, TTS) and quality signals.
   - `python tools/debug_query.py utterances --latest 20 --only-issues` — inspect real utterances that fell back to cloud, had tool errors, unexecuted promises, cold loads, or slow turns.
   - `python tools/debug_query.py logs --source all --since 30m --level warning` — unified timeline across `gateway`, `agent`, `ollama_service`, `ollama_stdout`, `ollama_stderr`, and `ha`.
   - `python tools/debug_query.py trace --latest 3 --with-content` — full correlated turn trace + logs inside the turn window.
2. **Establish Quantitative Baseline (Safe Read-Only Utterances)**:
   - Run `python tools/debug_query.py eval --suite tools/eval_utterances.example.json --execute --save-baseline <scratch>/before.json` (or a user-provided suite).
   - For targeted repros: `python tools/debug_query.py say "Which lights are on?" --execute`.
   - **Safety Rules**:
     - **Never** send state-changing / device-control utterances (e.g., turning lights/locks/switches on or off) via `say` or `eval` unless the user explicitly approves them or specifies a dedicated safe test entity.
     - Do **not** pass `--allow-wake` unless the user explicitly wants to wake a sleeping desktop PC.
3. **Diagnose & Change**:
   Use the playbook below to map observed bottlenecks to the exact codebase locations.
4. **Verify Improvement**:
   - Run automated unit/regression tests for modified components.
   - Re-run `python tools/debug_query.py eval --suite <suite.json> --execute --compare <scratch>/before.json` to confirm latency improved, accuracy/pass rate held or improved, and local routing stayed high.

## Symptom-to-Codebase Diagnostic Playbook

| Observed Signal | Likely Cause | Where to Inspect |
|---|---|---|
| High `reportedPromptEvalSeconds` or low `kvCacheHitPctP50` | Dynamic prompt prefix busting Ollama KV cache or oversized entity context | `Routing/PromptCacheNormalizer.cs`, `custom_components/local_first_ai_gateway/dynamic_entities/context.py`, `tools.py` |
| High `reportedLoadSeconds` / frequent `cold_load` | Model unloaded between turns, `keepAliveSeconds` too short, or VRAM eviction | `Routing/BackgroundPreparation.cs`, `windows/LocalFirstAiGateway.Agent/OllamaService.cs`, gateway `keepAliveSeconds` |
| High `cloud_fallback` rate | Tight `localWaitSeconds`, speculative handover committing cloud early, or `desktopProtection` external GPU busy | `Routing/HybridRouter.cs`, `Routing/SpeculativeHandover.cs`, `Power/DesktopProtection.cs`, `config` profile settings |
| `tool_error` / `validation_retry` / `ambiguous_or_no_match` | Dynamic entity v2 schema/validation hints or ranking mismatch | `custom_components/local_first_ai_gateway/dynamic_entities/v2.py`, `ranking.py`, `resolver.py`, `requests.schema.json` |
| `unexecuted_promise` / `preamble_suppressed` / `read_only_nudge` | Model narrating instead of invoking tool or emitting filler | `Routing/VoiceNarrationClassifier.cs`, `Routing/VoiceResponsePolicy.cs`, `Routing/VoiceDeliveryPolicy.cs` |
| High `haIndexRebuildMs` / `haContextBuildMs` / `haToolSchemaMs` | Cache misses in HA dynamic entity index/schema | `custom_components/local_first_ai_gateway/dynamic_entities/index.py`, `metrics.py` |
| Agent offline / unexpected sleep / Ollama crashes | Power lease, WTS session lock, or Ollama process exit | `logs --source agent,ollama`, `windows/LocalFirstAiGateway.Agent/Program.cs`, `OllamaService.cs` |
