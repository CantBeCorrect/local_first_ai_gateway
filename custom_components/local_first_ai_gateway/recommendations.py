"""Pure, read-only interpretations of comparable gateway observations.

Never evaluate arbitrary expressions or accept setting names from the gateway.
"""
from __future__ import annotations


def recommendations(samples, settings, options, labels, dynamic=None):
    if not options.get("performance_advice_enabled", True):
        return []
    min_samples = options.get("performance_advice_min_samples", 10)
    min_matches = options.get("performance_advice_min_matches", 3)
    min_percent = options.get("performance_advice_min_percent", 20)
    moderate_samples = options.get("performance_moderate_min_samples", 30)
    moderate_matches = options.get("performance_moderate_min_matches", 8)
    suggestions = {}

    def add(key, title, observed, total, event, current, trial, benefit, cost, verify, unit=""):
        if (total < min_samples or observed < min_matches or observed > total
                or observed * 100 < min_percent * total
                or key in suggestions or current is None or current == trial):
            return
        suggestions[key] = {
            "setting": key, "title": title,
            "evidence": f"{observed} of {total} {event}",
            "scope": scope, "confidence": "Moderate" if total >= moderate_samples and observed >= moderate_matches else "Limited",
            "current": f"{current}{unit}", "trial": f"{trial}{unit}",
            "benefit": benefit, "tradeoff": cost, "verify": verify,
        }

    for sample in samples:
        w, c = sample["workload"], sample["counts"]
        scope = " · ".join(str(x) for x in (
            w.get("profile"), w.get("model"), labels.get(w.get("satellite"), w.get("satellite")),
            w.get("load"), w.get("stt")) if x and x != "unknown") or "Comparable requests"
        rated = c.get("rated", 0)
        if w.get("kind") == "voice":
            ms = settings.get("audioSileroMinSilenceMs", 350)
            if settings.get("audioSileroVadEnabled"):
                add("audio_silero_min_silence_ms", "Allow longer pauses", c.get("rating_cut_off", 0),
                    rated, "rated requests reported a cutoff.", ms, min(2000, ms+100),
                    "Give a speaker more time to continue.", "Completed commands may wait longer.",
                    "Compare cutoff reports and end detection time.", " ms")
            ms = settings.get("audioSmartTurnRecheckIntervalMs", 300)
            if (ms > 100 and not c.get("rating_cut_off") and not c.get("resumed")
                    and not c.get("turnTimeout") and settings.get("audioSmartTurnEnabled")):
                add("audio_smart_turn_recheck_interval_ms", "Recheck incomplete turns sooner",
                    c.get("heldRecheck", 0), c.get("pauseRuns", 0), "runs rechecked a pause without speech resuming.",
                    ms, ms-100, "An ambiguous pause may resolve earlier.", "More CPU work and possible cutoffs.",
                    "Compare end detection P95 and reported cutoffs.", " ms")
            ms = settings.get("audioSpeakerGateMismatchMs", 600)
            if settings.get("audioSpeakerGateEnabled"):
                add("audio_speaker_gate_mismatch_ms", "Check speaker changes", c.get("speakerChanges", 0),
                    c.get("speechTurns", 0), "audio runs ended on a speaker change.", ms, min(2000, ms+500),
                    "If these were false cutoffs, allow more time before trimming.",
                    "More background speech may reach transcription.", "Review the affected turns first.", " ms")
            if w.get("satellite") in labels and options.get("arbitration_timing") == "first_to_endpoint":
                ms = options.get("arbitration_endpoint_wait_ms", 1200)
                add("arbitration_endpoint_wait_ms", "Review competing satellites", c.get("rating_wrong_satellite", 0),
                    rated, "rated requests reported the wrong satellite.", ms, min(5000, ms+100),
                    "A late microphone may have time to report its signal level.",
                    "The winning satellite may respond later. This setting affects all rooms.",
                    "Check overlap timings before trying the new wait.", " ms")
            if w.get("stt") == "proxmox_n100" and not settings.get("audioDesktopSttEnabled", True):
                add("audio_desktop_stt_enabled", "Compare desktop transcription", c.get("slowStt", 0),
                    c.get("sttMeasured", 0), "transcriptions took at least one second.", "Off", "On",
                    "An available desktop can finish first.", "Parallel transcription uses extra resources.",
                    "Compare P95 and transcription feedback with the same model host awake.")
        if w.get("profile") == "voice" and settings.get("cloudEnabled"):
            override = settings.get("profiles", {}).get("voice", {}).get("localFallbackMilliseconds", -1)
            ms = settings.get("voiceFirstContentMilliseconds", 750) if override < 0 else override
            maximum = min(10000, settings.get("voiceAdaptiveFirstContentMaxMilliseconds", 2000))
            if 0 < ms < maximum:
                add("voice_first_content_milliseconds" if override < 0 else "voice_local_fallback_milliseconds",
                    "Test a longer local wait", c.get("nearMiss", 0), c.get("cloud", 0),
                    "cloud replies had a usable local candidate within 100 ms of dispatch.", ms, min(maximum, ms+100),
                    "Some local replies could arrive before cloud dispatch.", "Fallback may be delayed.",
                    "Compare cloud contacts and speech-to-audio P95.", " ms")
        seconds = settings.get("keepAliveSeconds", 60)
        add("keep_alive_seconds", "Reduce repeated loading", c.get("heavyLoad", 0), c.get("completed", 0),
            "replies spent at least one second and 30% of total time loading.", seconds, min(3600, seconds+60),
            "Reuse a model across nearby requests.", "More time occupying GPU memory.",
            "Compare cold-load share for the same model.", " s")
        if not settings.get("deferredEnabled"):
            add("deferred_enabled", "Move batch work out of peak hours", c.get("queued", 0), c.get("completed", 0),
                "replies spent at least 500 ms and 25% of total time queued.", "Off", "On",
                "Submit flexible work as deferred requests.", "Background work may finish later.",
                "Compare interactive queue P95 under similar load.")
        if w.get("schema") == "standard" and w.get("tools")=="True":
            add("dynamic_tool_schema", "Evaluate simpler tool definitions", c.get("rating_wrong_action", 0),
                rated, "rated tool requests reported an incorrect action.", "standard", "simple",
                "Fewer optional arguments may help small models.", "Fewer history and state query options.",
                "Try read-only queries before testing actions. Never disable protection labels.")
    if dynamic and samples:
        scope = "Dynamic Home Control · current integration session"
        size = options.get("dynamic_result_bytes", 8192)
        add("dynamic_result_bytes", "Review truncated tool results", dynamic.get("truncated_responses", 0),
            dynamic.get("tool_invocations", 0), "tool calls returned truncated results.", size, min(32768, size+1024),
            "Reduce follow-up queries for long lists.", "Larger results consume more context.",
            "Compare truncation and prompt processing times.", " B")
    return list(suggestions.values())
