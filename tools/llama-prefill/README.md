# Voice prompt reuse and native prefill

The gateway keeps sending a single complete chat request after transcription. This directory contains isolated CPU experiments. The gateway build and live voice pipeline do not load these tools or send speculative requests.

## What changed in the gateway

[Home Assistant can reuse its system text and tools between turns](https://github.com/home-assistant/core/blob/2026.12.3/homeassistant/components/conversation/chat_log.py#L801-L815). The gateway already moves the clock line out of the system text to let different conversations share a static prefix. Previously the clock moved again to each new user message. That rewrote the first user message even when HA sent exactly the same clock, invalidating the cache for the history that followed it.

[ConversationTracker](../../Statistics/ConversationTracker.cs) now remembers a keyed fingerprint of the original leading system text and the message index that received the clock. It commits that metadata with the accepted answer in the existing bounded in-memory index. It keeps no copy of the text. [PromptCacheNormalizer](../../Routing/PromptCacheNormalizer.cs) reuses the position only for a unique matched continuation with unchanged leading system text. History capture, privacy checks, and deduplication still see the original user text. The feature works without saving conversations or enabling cloud affinity.

A changed clock, different instructions, missing match, or multiple system messages use the previous latest-user placement. The gateway forwards HA's supplied time and never manufactures a fresher one. The backend still controls cache residency, tokenization and truncation. Tool changes, history trimming, runner restarts and other sessions can reduce reuse. For real deployments, compare cached prompt tokens and prompt evaluation time on spoken follow-ups separately from tool results. Check speech-end to first audio as well.

## What the experiments found

Tested with the [llama.cpp b13368 Linux x64 build](https://github.com/ggml-org/llama.cpp/releases/tag/b13368), a two-layer synthetic decoder, one CPU thread and synthetic text. The fixture has a small character-oriented vocabulary. The token counts test cache mechanics and do not estimate speed on a trained model.

| Experiment | Observation |
| --- | --- |
| Move the same clock to the latest user on a 245-token follow-up | 89 tokens reused, 156 evaluated |
| Keep the clock on the original user in that follow-up | 176 tokens reused, 69 evaluated |
| Request HTTP completion with `n_predict=0` | One token returned. The following request reused 210 tokens |
| Native split evaluation with matching prefix | 161 tokens prepared, 36 evaluated later. Same highest-scoring next token as evaluating all 197 together. Maximum absolute logit difference below 0.000001 |
| Native split evaluation with a different prompt | No reuse. All 71 final tokens evaluated, identical scores |

The [HTTP documentation](https://github.com/ggml-org/llama.cpp/blob/b13368/tools/server/README.md#L544) says zero suppresses generation. In this build the [generation limit check](https://github.com/ggml-org/llama.cpp/blob/b13368/tools/server/server-context.cpp#L2206) requires at least one generated token. The results above come from a standalone llama-server, not an installed Ollama version.

The [native probe](probe.cpp) uses `llama_process` with output logits disabled for the prefix. It holds the same context open without sampling. Once the final text is available, it tokenizes the whole prompt again and compares token IDs. Even appending text can change the last token at the boundary. Any mismatch clears the context and evaluates the authoritative prompt from scratch. It compares final logits against a full evaluation and fails on a different top token. Floating-point results may vary with batch shape.

## Reproduce locally

Use a fresh scratch directory, Python with NumPy and `gguf==0.19.0`, a C++17 compiler, matching b13368 source headers and the extracted Ubuntu x64 release libraries. Set `PROBE` to this directory, `SRC` to the llama.cpp source root and `BIN` to the directory containing `llama-server` and the shared libraries. The commands create a small untrained GGUF and a probe executable next to the libraries.

```sh
python3 "$PROBE/make_fixture.py"
g++ -std=c++17 -O2 -I"$SRC/include" -I"$SRC/ggml/include" "$PROBE/probe.cpp" \
    -L"$BIN" -Wl,-rpath,'$ORIGIN' -lllama -lggml -o "$BIN/llama-prefill-probe"
"$BIN/llama-prefill-probe" toy.gguf
"$BIN/llama-server" -m toy.gguf --host 127.0.0.1 --port 18763 --no-webui \
    --offline --cache-ram 0 -np 1 -c 4096 -t 1 -ngl 0
```

In a second terminal run `python3 "$PROBE/check_server.py"`. It uses slot zero on the dedicated loopback server and overwrites that slot's prompt cache. Stop the test server afterward.

## Decision for live voice

A separate native context cannot seed Ollama's cache. The same runner must handle both phases. A production trial would need a native local backend or explicit prefill support inside the existing runner. The probe does not implement tool rendering, chat parsing, streaming or authorization.

Before taking on a new backend, measure expensive cold prompt misses and the interval from model readiness to chat arrival on the actual voice host. If there is enough overlap, test a fixed, authorized static prefix using the real chat template. Keep the final HA request authoritative, bind cached state to its model, context, template and permission scope, and discard mismatches. Avoid replaying an earlier household prompt. Check cancellation, concurrent speech recognition, cloud dispatch rate and p95 speech-end to first audio before enabling live traffic.
