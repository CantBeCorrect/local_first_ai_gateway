"""Opt-in per-satellite playback leases and optional bounded run telemetry; never inspect or transmit speech content."""
import asyncio
from collections import deque
from datetime import datetime, timezone
import hashlib
import math
import re
import time
import uuid
from urllib.parse import urlsplit

ACTIVE = {"wake_detected", "listening", "processing", "responding"}
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
VALID_QUALITY = {"measured", "estimated", "unavailable"}
VALID_ARBITRATION = {"accepted", "rejected", "expired", "unknown", "disabled", "unsupported"}
VALID_PIPELINE_PATH = {"native_fast_path", "llm", "unknown"}


# Assist records these events in its bounded in-memory pipeline debug history.
# Event data can contain private text and audio URLs. Read only the satellite
# on run-start, event times and numeric VAD positions. Conversation IDs and
# TTS URLs are compared locally for attribution, never copied into telemetry.
_PIPELINE_MARKS = {
    "stt-vad-start": "vadSpeechStartMonotonic",
    "stt-vad-end": "vadSpeechEndMonotonic",
    "stt-end": "sttFinalMonotonic",
    "intent-start": "intentStartMonotonic",
    "intent-progress": "intentFirstProgressMonotonic",
    "intent-end": "intentEndMonotonic",
    "tts-start": "ttsStartMonotonic",
    "tts-end": "firstAudioMonotonic",
}
# Older gateways strictly reject unknown keys. Send additions only after
# capability negotiation, including on the next phase of the first turn.
_ENDPOINT_FIELDS = {"listeningMonotonic", "respondingMonotonic", "lastSpeechMonotonic", "vadSilenceTargetMs"}


def _listening_run(hass, entity):
    """Fail closed if HA cannot identify one live STT run with its own caller."""
    data = hass.data.get("assist_pipeline")
    pipelines = getattr(getattr(data, "pipeline_runs", None), "_pipeline_runs", {})
    match = None
    for pipeline, runs in pipelines.items():
        for key, run in runs.items():
            if run.satellite_id != entity or not run._started or run._ended:
                continue
            if match is not None or run.context is None or run.end_stage not in ("intent", "tts"):
                return None
            record = data.pipeline_debug.get(pipeline, {}).get(key)
            if not record or not record.events or record.events[0].type != "run-start":
                return None
            start = record.events[0].data or {}
            stages = {event.type for event in record.events}
            if (start.get("satellite_id") != entity or not start.get("conversation_id")
                    or start["conversation_id"] in hass.data.get("conversation_chat_logs", {})
                    or "stt-start" not in stages or stages & {"stt-end", "intent-start", "run-end", "error"}):
                return None
            match = run
    return match


def _assist_pipeline_marks(hass, entity, run):
    """Match one STT start to the listening transition, then pin that run locally."""
    debug = getattr(getattr(hass, "data", {}).get("assist_pipeline"), "pipeline_debug", None)
    if not debug or "listening_utc" not in run:
        return
    if "pipeline_key" not in run:
        match = None
        for pipeline, runs in debug.items():
            for key, record in runs.items():
                events = record.events
                if not events or events[0].type != "run-start" or (events[0].data or {}).get("satellite_id") != entity:
                    continue
                # A pipeline may have been waiting for a wake word for hours.
                start = next((e for e in events[:8] if e.type == "stt-start"), None)
                if start is None:
                    continue
                utc = datetime.fromisoformat(start.timestamp)
                if not 0 <= (run["listening_utc"] - utc).total_seconds() <= 0.25:
                    continue
                if events[-1].type == "run-end" and datetime.fromisoformat(events[-1].timestamp) < run["listening_utc"]:
                    continue
                if match is not None:
                    return  # ambiguous, don't borrow another turn's events
                match = (pipeline, key)
        if match is None:
            return
        run["pipeline_key"] = match

    pipeline, key = run["pipeline_key"]
    record = debug.get(pipeline, {}).get(key)
    if record is None:
        return
    # Anchor HA event offsets once to the listening transition. Reject wall
    # clock jumps and never combine HA timestamps with gateway timestamps.
    marks = run["marks"]
    anchor = marks["listeningMonotonic"]
    elapsed = time.monotonic() - anchor
    if abs((datetime.now(timezone.utc) - run["listening_utc"]).total_seconds() - elapsed) > 0.25:
        return
    for index in range(run.get("pipeline_cursor", 0), len(record.events)):
        event = record.events[index]
        run["pipeline_cursor"] = index + 1
        mark = _PIPELINE_MARKS.get(event.type)
        if mark is None or mark in marks:
            continue
        offset = (datetime.fromisoformat(event.timestamp) - run["listening_utc"]).total_seconds()
        if 0 <= offset <= min(600, elapsed + 0.001):
            marks[mark] = anchor + offset
            if event.type in ("stt-vad-start", "stt-vad-end") and isinstance(getattr(event, "data", None), dict):
                # Positions share an audio clock (including buffered wake audio).
                # They are neither HA event times nor the last voiced frame.
                position = event.data.get("timestamp")
                if type(position) is int and 0 <= position <= 600_000:
                    run.setdefault("vad_positions", {})[event.type] = position


def _vad_intervals(run):
    positions = run.get("vad_positions", {})
    start, end = positions.get("stt-vad-start"), positions.get("stt-vad-end")
    if start is None or end is None or end < start:
        return None
    marks = run["marks"]
    elapsed = marks["vadSpeechEndMonotonic"] - marks["vadSpeechStartMonotonic"]
    if elapsed < 0:
        return None
    return {
        "vadAudioSpanMs": end - start,
        "vadEventSpanMs": round(elapsed * 1000, 3),
        "vadEventMinusAudioMs": round(elapsed * 1000 - (end - start), 3),
    }


def satellite_key(entry_id, entity):
    return hashlib.sha256(f"{entry_id}:{entity}".encode()).hexdigest()


def assist_tag(entry_id, conversation_id, device_id, entities, registry):
    """Opaque history labels. Keep names and raw device/chat IDs inside HA."""
    matches = [
        entity for entity in entities
        if device_id and (record := registry.async_get(entity)) and record.device_id == device_id
    ]
    satellite = satellite_key(entry_id, matches[0]) if len(matches) == 1 else "-"
    conversation = "-"
    if conversation_id:
        conversation = hashlib.sha256(f"{entry_id}:chat:{conversation_id}".encode()).hexdigest()[:32]
    if satellite == conversation == "-":
        return ""
    return f"\n[lfag-v1:{conversation}:{satellite}]\n"


def label_satellites(rows, entry_id, entities, listening_timings=()):
    intervals = {(item["satellite"], "run:" + item["run_id"]): item["intervals"] for item in listening_timings}
    labels = {satellite_key(entry_id, entity): entity for entity in entities}
    for row in rows:
        key = row.get("satelliteKey")
        if key in labels:
            row["satelliteEntityId"] = labels[key]
            timing = intervals.get((key, row.get("voiceRunKey")))
            if timing and isinstance(row.get("playback"), dict):
                row["playback"].update(timing)


class VoiceSessionBridge:
    def __init__(self, hass, entry, api, entities, estimate_only=(), extended_events=False, profile=None, group_map=None, active_tool_check=None):
        self.hass, self.entry, self.api = hass, entry, api
        self.entities = set(entities)
        self.estimate_only = set(estimate_only)
        self.extended_events = bool(extended_events)
        self.default_profile = profile
        self.group_map = dict(group_map or {})
        self._active_tool_check = active_tool_check
        self.sessions = {}
        self.runs = {}
        self.arbitration_refs = {}
        self.arb_run_map = {}
        self.locks = {entity: asyncio.Lock() for entity in self.entities}
        self.closed = False
        self.prefill_tasks = set()
        self.unsubscribe = None
        self.task = None
        self._legacy_fallback = False
        self.gateway_capabilities = None
        self.lifecycle_events = deque(maxlen=256)
        self.listening_timings = deque(maxlen=64)
        self.recent_pipeline_links = deque(maxlen=128)
        self.counters = {
            "pipeline_timing_errors": 0,
            "transitions": 0,
            "followup_starts": 0,
            "overlapping_runs": 0,
            "interrupted_processing_runs": 0,
            "incomplete_tool_batches": 0,
            "cancellations": 0,
            "arbitration_decisions": 0,
            "tool_starts": 0,
            "tool_completions": 0,
            "tool_cancellations": 0,
        }

    def start(self):
        from homeassistant.helpers.event import async_track_state_change_event
        from homeassistant.core import callback

        players = {}
        if self.extended_events:
            from .voice_progress_cue import _resolve_sibling_media_player
            for entity in self.entities:
                if player := _resolve_sibling_media_player(self.hass, entity):
                    players[player] = entity if player not in players else None

        @callback
        def state_changed(event):
            new = event.data.get("new_state")
            if self.closed or new is None:
                return
            player = new.entity_id
            if player not in players:
                self._observe(new.entity_id, new.state, getattr(new, "attributes", None))
                return
            old = event.data.get("old_state")
            if players[player] and old and old.state != "playing" and new.state == "playing":
                try:
                    self._observe_playback(players[player], new.attributes.get("media_content_id"))
                except Exception:
                    self.counters["pipeline_timing_errors"] += 1

        self.unsubscribe = async_track_state_change_event(self.hass, [*self.entities, *players], state_changed)
        for entity in self.entities:
            state = self.hass.states.get(entity)
            if state is not None:
                self._observe(entity, state.state, getattr(state, "attributes", None))
        self.task = self.hass.async_create_background_task(self._loop(), "gateway voice lease heartbeat")
        self.entry.async_on_unload(self.close)

    def _active_pipeline(self, entity):
        run = self.runs.get(entity)
        current = self.sessions.get(entity)
        if (not self.extended_events or not run or not current or run["session"] != current[0]
                or current[1] not in ("processing", "responding")
                or run["meta"].get("arbitrationOutcome") in ("rejected", "expired")):
            return None
        _assist_pipeline_marks(self.hass, entity, run)
        if "pipeline_key" not in run:
            return None
        pipeline, key = run["pipeline_key"]
        record = self.hass.data["assist_pipeline"].pipeline_debug.get(pipeline, {}).get(key)
        return record.events if record else None

    def action_marks(self, device_id, conversation_id, registry):
        """Return marks for exactly one active satellite and conversation."""
        if not device_id or not conversation_id or self.closed:
            return None
        matches = [entity for entity in self.entities
                   if (row := registry.async_get(entity)) and row.device_id == device_id]
        if len(matches) != 1:
            return None
        entity = matches[0]
        events = self._active_pipeline(entity)
        if events and (events[0].data or {}).get("conversation_id") == conversation_id:
            return self.runs[entity]["marks"]
        return None

    def _observe_playback(self, entity, content_id):
        # Cues and unrelated media must never count as reply playback.
        if not isinstance(content_id, str) or not content_id:
            return
        started = time.monotonic()
        for event in reversed(self._active_pipeline(entity) or ()):
            if event.type not in ("tts-end", "run-start"):
                continue
            output = (event.data or {}).get("tts_output") or {}
            # Streaming playback can start before the TTS stage ends.
            if event.type == "run-start" and not output.get("stream_response"):
                return
            url = output.get("url")
            path = urlsplit(content_id).path
            if (content_id == output.get("media_id") or content_id == url
                    or (url and path.startswith("/api/tts_proxy/") and path == urlsplit(url).path)):
                self.runs[entity]["marks"].setdefault("playbackStartMonotonic", started)
            return

    @staticmethod
    def _safe_id(value):
        return value if isinstance(value, str) and SAFE_ID_RE.match(value) else None

    def _has_active_tool(self, entity):
        if not callable(self._active_tool_check):
            return False
        try:
            return bool(self._active_tool_check(entity))
        except Exception:
            return False

    def record_lifecycle_event(self, entity, event_type, *, session_id=None, run_id=None, previous_phase=None, phase=None, reason=None, arbitration_outcome=None, overlap=False, followup=False, incomplete_tool_batch=False):
        """Record content-free voice lifecycle diagnostics (never stores speech or prompts)."""
        entry = {
            "utc": datetime.now(timezone.utc).isoformat(),
            "monotonic": round(time.monotonic(), 4),
            "satellite": satellite_key(self.entry.entry_id, entity) if entity else None,
            "event": event_type,
            "session_id": session_id,
            "run_id": run_id,
            "previous_phase": previous_phase,
            "phase": phase,
            "reason": reason,
            "arbitration_outcome": arbitration_outcome,
            "overlap": bool(overlap),
            "followup": bool(followup),
            "incomplete_tool_batch": bool(incomplete_tool_batch),
        }
        self.lifecycle_events.append(entry)

    def record_tool_lifecycle(self, entity_or_device, stage, *, tool_name=None, reason=None):
        """Record content-free tool execution start/completion/cancellation."""
        if stage == "start":
            self.counters["tool_starts"] += 1
        elif stage == "complete":
            self.counters["tool_completions"] += 1
        elif stage == "cancelled":
            self.counters["tool_cancellations"] += 1
            self.counters["incomplete_tool_batches"] += 1
        run = self.runs.get(entity_or_device)
        sess = self.sessions.get(entity_or_device)
        self.record_lifecycle_event(
            entity_or_device if entity_or_device in self.entities else None,
            f"tool_{stage}",
            session_id=sess[0] if sess else None,
            run_id=run["run_id"] if run else None,
            phase=sess[1] if sess else None,
            reason=reason or tool_name,
            incomplete_tool_batch=(stage == "cancelled"),
        )

    def diagnostics_snapshot(self):
        """Return bounded content-free voice lifecycle diagnostics."""
        return {
            "extended_events": self.extended_events,
            "legacy_fallback": self._legacy_fallback,
            "tracked_satellites": len(self.entities),
            "active_sessions": {
                satellite_key(self.entry.entry_id, entity): {
                    "session_id": sess[0],
                    "phase": sess[1],
                    "run_id": (self.runs.get(entity) or {}).get("run_id"),
                }
                for entity, sess in self.sessions.items()
            },
            "counters": dict(self.counters),
            "recent_lifecycle_events": list(self.lifecycle_events),
            "recent_listening_timings": list(self.listening_timings),
        }

    def bind_arbitration_run(self, entity, arb_run_id):
        """Map an HA-local arbitration run ID to the live satellite, session and run ID."""
        if self.closed or not entity or not arb_run_id:
            return None
        sess = self.sessions.get(entity)
        run = self.runs.get(entity)
        session_id = sess[0] if sess else None
        live_run_id = run["run_id"] if isinstance(run, dict) and run.get("session") == session_id else None
        if len(self.arb_run_map) >= 256:
            self.arb_run_map.pop(next(iter(self.arb_run_map)), None)
        self.arb_run_map[arb_run_id] = (entity, session_id, live_run_id)
        return (entity, session_id, live_run_id)

    def supports_arbitration_refs(self):
        """True only after gateway capability negotiation confirms arbitration decision support."""
        if isinstance(self.gateway_capabilities, dict) and self.gateway_capabilities.get("arbitrationDecisions") is True:
            return True
        runtime = getattr(self.entry, "runtime_data", None)
        status_data = getattr(getattr(runtime, "status", None), "data", None)
        return isinstance(status_data, dict) and status_data.get("voiceArbitrationRefV1") is True

    def expire_arbitration_ref(self, entity):
        """Expire any locally buffered one-use arbitration reference for a satellite."""
        self.arbitration_refs.pop(entity, None)

    async def async_register_arbitration_decision(
        self,
        entity,
        *,
        wake_id,
        decision,
        arb_run_id=None,
        winner_entity=None,
        winner_run_id=None,
        ttl_seconds=15.0,
    ):
        """Negotiate support and register a confirmed wake decision via authenticated management."""
        if self.closed or entity not in self.entities or not self.supports_arbitration_refs():
            return None
        if decision not in ("winner", "loser", "conflict", "independent") or not self._safe_id(wake_id):
            return None
        sess = self.sessions.get(entity)
        if not sess:
            return None
        session_id = sess[0]
        run = self.runs.get(entity)
        live_run_id = run["run_id"] if isinstance(run, dict) and run.get("session") == session_id else None
        if arb_run_id:
            self.bind_arbitration_run(entity, arb_run_id)
        ref = uuid.uuid4().hex
        sat_key = satellite_key(self.entry.entry_id, entity)
        winner_sat_key = satellite_key(self.entry.entry_id, winner_entity) if winner_entity else None
        ttl_int = max(1, min(30, int(round(float(ttl_seconds)))))
        payload = {
            "reference": ref,
            "wakeId": wake_id,
            "satellite": sat_key,
            "session": session_id,
            "decision": decision,
            "ttlSeconds": ttl_int,
        }
        if live_run_id:
            payload["runId"] = live_run_id
        if winner_sat_key:
            payload["winnerSatellite"] = winner_sat_key
        if winner_run_id and self._safe_id(winner_run_id):
            payload["winnerRunId"] = winner_run_id
        # Replace any previous local ref for this satellite before registering the new one.
        self.arbitration_refs.pop(entity, None)
        try:
            resp = await self.api.request("/gateway/manage/voice/arbitration", method="POST", timeout=1.5, data=payload)
        except Exception:
            return None
        if not isinstance(resp, dict) or not resp.get("registered"):
            return None
        self.arbitration_refs[entity] = {
            "reference": ref,
            "wake_id": wake_id,
            "decision": decision,
            "session_id": session_id,
            "run_id": live_run_id,
            "arb_run_id": arb_run_id,
            "expires_at": time.monotonic() + float(ttl_int),
        }
        return ref

    def consume_arbitration_ref(self, device_id, registry):
        """Consume a one-use arbitration reference tag for a unique live satellite run."""
        if self.closed or not device_id or not self.supports_arbitration_refs():
            return ""
        matches = [
            entity for entity in self.entities
            if (row := registry.async_get(entity)) and row.device_id == device_id
        ]
        if len(matches) != 1:
            return ""
        entity = matches[0]
        item = self.arbitration_refs.pop(entity, None)
        if not item:
            return ""
        if time.monotonic() >= item["expires_at"]:
            return ""
        sess = self.sessions.get(entity)
        if not sess or sess[0] != item["session_id"]:
            return ""
        run = self.runs.get(entity)
        live_run_id = run["run_id"] if isinstance(run, dict) and run.get("session") == sess[0] else None
        if item["run_id"] is not None and live_run_id != item["run_id"]:
            return ""
        return f"\n[lfag-arb-v1:{item['reference']}]\n"

    def _observe(self, entity, phase, attributes=None):
        if self.closed or entity not in self.entities:
            return
        previous = self.sessions.get(entity)
        prev_phase = previous[1] if previous else None
        overlap = False
        followup = False
        incomplete_tool = False
        if phase in ACTIVE:
            # A new listening/wake turn after processing, responding, or terminal state starts a new bounded session.
            overlap = phase in ("listening", "wake_detected") and prev_phase == "processing"
            followup = phase in ("listening", "wake_detected") and prev_phase == "responding"
            new = (
                previous is None
                or prev_phase in ("idle", "idle_estimated", "rejected", "expired", "cancelled", "error")
                or overlap
                or followup
            )
            current = (uuid.uuid4().hex if new else previous[0], phase)
            if new:
                self.arbitration_refs.pop(entity, None)
        elif phase == "idle" and previous and prev_phase in ACTIVE:
            current = (previous[0], "idle")
            self.arbitration_refs.pop(entity, None)
        else:
            return  # unavailable/unknown: let the bounded gateway lease expire
        if overlap:
            self.counters["overlapping_runs"] += 1
            self.counters["interrupted_processing_runs"] += 1
            if self._has_active_tool(entity):
                incomplete_tool = True
                self.counters["incomplete_tool_batches"] += 1
        if followup:
            self.counters["followup_starts"] += 1
        self.counters["transitions"] += 1
        self.sessions[entity] = current
        if self.extended_events:
            self._update_run_state(entity, current, phase, attributes)
        run = self.runs.get(entity)
        self.record_lifecycle_event(
            entity,
            "phase_transition",
            session_id=current[0],
            run_id=run["run_id"] if run else None,
            previous_phase=prev_phase,
            phase=phase,
            reason="interrupted_processing" if overlap else ("followup_listening" if followup else None),
            overlap=overlap,
            followup=followup,
            incomplete_tool_batch=incomplete_tool,
        )
        self.hass.async_create_task(self._send(entity, current))

    def _update_run_state(self, entity, current, phase, attributes=None, extra=None):
        now_mono = time.monotonic()
        now_utc = datetime.now(timezone.utc)
        session_id = current[0]
        run = self.runs.get(entity)
        if run is None or run["session"] != session_id:
            attr_run = None
            if isinstance(attributes, dict):
                attr_run = self._safe_id(attributes.get("run_id") or attributes.get("pipeline_run_id"))
            run = {
                "session": session_id,
                "run_id": attr_run or uuid.uuid4().hex,
                "sequence": 0,
                "marks": {},
                "meta": {},
            }
            self.runs[entity] = run
        run["sequence"] += 1
        run["observed_utc"] = now_utc.isoformat()
        run["monotonic_time"] = now_mono
        if phase == "wake_detected" and "wakeDetectedMonotonic" not in run["marks"]:
            run["marks"]["wakeDetectedMonotonic"] = now_mono
        elif phase == "listening" and "listeningMonotonic" not in run["marks"]:
            run["marks"]["listeningMonotonic"] = now_mono
            run["listening_utc"] = now_utc
            if self.extended_events:
                try:
                    components = getattr(self.hass, "data", {}).get("entity_components", {})
                    component = components.get("assist_satellite")
                    satellite = component.get_entity(entity) if component else None
                    resolve = getattr(satellite, "_resolve_vad_sensitivity", None)
                    seconds = resolve() if callable(resolve) else None
                    if type(seconds) in (float, int) and 0 < seconds <= 60:
                        run["meta"]["vadSilenceTargetMs"] = round(seconds * 1000, 3)
                except Exception:
                    self.counters["pipeline_timing_errors"] += 1
        elif phase == "processing":
            run.setdefault("processing", now_mono)
        elif phase == "responding":
            run["marks"].setdefault("respondingMonotonic", now_mono)
        elif phase == "idle" and entity not in self.estimate_only and "playbackFinishMonotonic" not in run["marks"] and "playbackStartMonotonic" in run["marks"]:
            run["marks"]["playbackFinishMonotonic"] = now_mono
        if isinstance(extra, dict):
            for k, v in extra.items():
                if v is not None:
                    if k.endswith("Monotonic"):
                        run["marks"][k] = v
                    else:
                        run["meta"][k] = v

    def report_run_event(self, entity, phase, *, run_id=None, quality=None, profile=None,
                         arbitration_outcome=None, group_key=None, reason=None,
                         pipeline_path=None, gateway_request_id=None,
                         is_announcement=None, continuous_listening=None,
                         is_wake_word_startup=None, error_stage=None, **stage_marks):
        """Explicit VoiceRunEvent hook for pipeline/arbitration adapters without transcripts."""
        if self.closed or entity not in self.entities:
            return False
        if phase not in ("wake_detected", "listening", "processing", "responding", "idle", "idle_estimated", "release", "rejected", "expired", "cancelled", "error"):
            return False
        previous = self.sessions.get(entity)
        prev_phase = previous[1] if previous else None
        overlap = phase in ("listening", "wake_detected") and prev_phase == "processing"
        followup = phase in ("listening", "wake_detected") and prev_phase == "responding"
        if phase in ACTIVE:
            new = (
                previous is None
                or prev_phase in ("idle", "idle_estimated", "rejected", "expired", "cancelled", "error")
                or overlap
                or followup
            )
            current = (uuid.uuid4().hex if new else previous[0], phase)
            if new:
                self.arbitration_refs.pop(entity, None)
        elif previous is not None:
            current = (previous[0], phase)
            self.arbitration_refs.pop(entity, None)
        else:
            current = (uuid.uuid4().hex, phase)
            self.arbitration_refs.pop(entity, None)
        self.sessions[entity] = current
        if arbitration_outcome in VALID_ARBITRATION:
            self.counters["arbitration_decisions"] += 1
        if phase in ("cancelled", "rejected", "expired"):
            self.counters["cancellations"] += 1
        incomplete_tool = False
        if overlap:
            self.counters["overlapping_runs"] += 1
            self.counters["interrupted_processing_runs"] += 1
            if self._has_active_tool(entity):
                incomplete_tool = True
                self.counters["incomplete_tool_batches"] += 1
        if followup:
            self.counters["followup_starts"] += 1
        self.counters["transitions"] += 1
        extra = {
            "quality": quality if quality in VALID_QUALITY else None,
            "profile": profile if isinstance(profile, str) and len(profile) <= 64 else None,
            "arbitrationOutcome": arbitration_outcome if arbitration_outcome in VALID_ARBITRATION else None,
            "groupKey": self._safe_id(group_key),
            "reason": reason if self._safe_id(reason) and len(reason) <= 64 else None,
            "pipelinePath": pipeline_path if pipeline_path in VALID_PIPELINE_PATH else None,
            "gatewayRequestId": gateway_request_id if isinstance(gateway_request_id, str) and len(gateway_request_id) <= 64 else None,
            "isAnnouncement": is_announcement if isinstance(is_announcement, bool) else None,
            "continuousListening": continuous_listening if isinstance(continuous_listening, bool) else None,
            "isWakeWordStartup": is_wake_word_startup if isinstance(is_wake_word_startup, bool) else None,
            "errorStage": error_stage if isinstance(error_stage, str) and len(error_stage) <= 64 else None,
        }
        allowed_marks = {"listeningMonotonic", "respondingMonotonic", "lastSpeechMonotonic",
                         "wakeDetectedMonotonic", "vadSpeechStartMonotonic", "vadSpeechEndMonotonic",
                         "sttFinalMonotonic", "intentStartMonotonic", "intentFirstProgressMonotonic",
                         "intentEndMonotonic", "ttsStartMonotonic", "firstAudioMonotonic", "deviceActionMonotonic",
                         "playbackStartMonotonic", "playbackFinishMonotonic"}
        allowed_durations = {"haIndexRebuildMs", "haContextBuildMs", "haToolSchemaMs", "haLocalIntentMs"}
        for k, v in stage_marks.items():
            if type(v) not in (int, float) or not 0 <= v < math.inf:
                continue
            if k in allowed_marks:
                extra[k] = float(v)
            elif k in allowed_durations:
                extra[k] = round(float(v), 3)
        if self._safe_id(run_id):
            existing = self.runs.get(entity)
            if existing is None or existing["session"] != current[0]:
                self.runs[entity] = {"session": current[0], "run_id": run_id, "sequence": 0, "marks": {}, "meta": {}}
            else:
                existing["run_id"] = run_id
        self._update_run_state(entity, current, phase, extra=extra)
        run = self.runs.get(entity)
        self.record_lifecycle_event(
            entity,
            "run_event",
            session_id=current[0],
            run_id=run["run_id"] if run else run_id,
            previous_phase=prev_phase,
            phase=phase,
            reason=reason,
            arbitration_outcome=arbitration_outcome,
            overlap=overlap,
            followup=followup,
            incomplete_tool_batch=incomplete_tool,
        )
        self.hass.async_create_task(self._send(entity, current, force_extended=True))
        return True

    def _build_payload(self, entity, expected, *, is_heartbeat=False, force_extended=False):
        satellite = satellite_key(self.entry.entry_id, entity)
        wire_phase = "idle_estimated" if expected[1] == "idle" and entity in self.estimate_only else expected[1]
        payload = {"satellite": satellite, "session": expected[0], "phase": wire_phase}
        if not (self.extended_events or force_extended) or self._legacy_fallback:
            return payload
        run = self.runs.get(entity)
        if run is None or run["session"] != expected[0]:
            return payload
        if is_heartbeat:
            run["sequence"] += 1
            run["monotonic_time"] = time.monotonic()
            run["observed_utc"] = datetime.now(timezone.utc).isoformat()
        quality = run["meta"].get("quality") or ("estimated" if is_heartbeat or wire_phase == "idle_estimated" else "measured")
        payload.update({
            "eventVersion": 1,
            "runId": run["run_id"],
            "sequence": run["sequence"],
            "monotonicTime": run["monotonic_time"],
            "observedUtc": run["observed_utc"],
            "quality": quality,
        })
        profile = run["meta"].get("profile") or self.default_profile
        if profile:
            payload["profile"] = profile
        group_key = run["meta"].get("groupKey") or self._safe_id(self.group_map.get(entity))
        if group_key:
            payload["groupKey"] = group_key
        for key in ("arbitrationOutcome", "reason", "pipelinePath", "gatewayRequestId", "isAnnouncement", "continuousListening", "isWakeWordStartup", "errorStage", "haIndexRebuildMs", "haContextBuildMs", "haToolSchemaMs", "haLocalIntentMs"):
            if key in run["meta"] and run["meta"][key] is not None:
                payload[key] = run["meta"][key]
        if self.extended_events and (wire_phase != "listening" or is_heartbeat):
            try:
                _assist_pipeline_marks(self.hass, entity, run)
                if not run.get("pipeline_link_recorded") and isinstance(run.get("pipeline_key"), tuple):
                    pipeline_id, pipeline_run_id = run["pipeline_key"]
                    self.recent_pipeline_links.append({
                        "run_id": run["run_id"],
                        "session_id": run["session"],
                        "entity_id": entity,
                        "satellite": satellite,
                        "pipeline_id": pipeline_id,
                        "pipeline_run_id": pipeline_run_id,
                        "listening_utc": run["listening_utc"].isoformat() if "listening_utc" in run else None,
                    })
                    run["pipeline_link_recorded"] = True
                # Keep the comparison local. No new fields on the strict gateway protocol.
                if not run.get("vad_recorded") and (intervals := _vad_intervals(run)):
                    self.listening_timings.append({
                        "satellite": satellite, "run_id": run["run_id"],
                        "listening_utc": run["listening_utc"].isoformat(), "intervals": intervals,
                    })
                    run["vad_recorded"] = True
            except Exception:
                # The internal debug format is optional and may vary by HA version.
                self.counters["pipeline_timing_errors"] += 1
        if (
            wire_phase == "idle"
            and entity not in self.estimate_only
            and "playbackFinishMonotonic" not in run["marks"]
            and "playbackStartMonotonic" not in run["marks"]
            and "respondingMonotonic" in run["marks"]
            and ("ttsStartMonotonic" in run["marks"] or "firstAudioMonotonic" in run["marks"])
        ):
            # Assist satellites that stream TTS directly (e.g. Voice PE / ESPHome) do not emit
            # media_player media_content_id updates; fall back to firstAudio/responding start.
            start_mark = run["marks"].get("firstAudioMonotonic") or run["marks"]["respondingMonotonic"]
            run["marks"]["playbackStartMonotonic"] = max(run["marks"]["respondingMonotonic"], start_mark)
            run["marks"]["playbackFinishMonotonic"] = run.get("monotonic_time", time.monotonic())
        endpoint_timing = (self.gateway_capabilities or {}).get("endpointTiming")
        if endpoint_timing and "vadSilenceTargetMs" in run["meta"]:
            payload["vadSilenceTargetMs"] = run["meta"]["vadSilenceTargetMs"]
        for key, val in run["marks"].items():
            if key == "deviceActionMonotonic" and not (self.gateway_capabilities or {}).get("deviceActionTiming"):
                continue
            if endpoint_timing or key not in _ENDPOINT_FIELDS:
                payload[key] = val
        if "processing" in run:
            payload.setdefault("intentStartMonotonic", run["processing"])
        return payload

    async def _prefill(self, entity, expected, satellite, ticket):
        # Never delay a phase report, send history or retry a private prompt.
        try:
            from .voice_benchmark import _prepare

            run = _listening_run(self.hass, entity)
            if run is None or self.closed or self.sessions.get(entity) != expected:
                return
            data = await _prepare(self.hass, None, run.pipeline.conversation_engine,
                                  None, 0, self.api.url, run=run)
            if self.closed or self.sessions.get(entity) != expected or _listening_run(self.hass, entity) is not run:
                return
            await self.api.request(
                "/gateway/manage/voice/prefill", method="POST", timeout=32,
                data={**data, "satellite": satellite, "session": expected[0], "ticket": ticket},
            )
        except Exception:
            return  # Optional optimization. Never log prompt or engine exceptions.

    async def _send(self, entity, expected, *, is_heartbeat=False, force_extended=False):
        async with self.locks[entity]:
            if self.closed or self.sessions.get(entity) != expected:
                return
            payload = self._build_payload(entity, expected, is_heartbeat=is_heartbeat, force_extended=force_extended)
            try:
                reply = await self.api.request("/gateway/manage/voice/session", method="POST", timeout=3, data=payload)
                if (not is_heartbeat and expected[1] == "listening" and isinstance(reply, dict)
                        and (ticket := reply.get("prefillTicket")) and not self.closed):
                    task = self.hass.async_create_task(self._prefill(entity, expected, payload["satellite"], ticket))
                    self.prefill_tasks.add(task)
                    task.add_done_callback(self.prefill_tasks.discard)
                if isinstance(reply, dict) and isinstance(reply.get("capabilities"), dict):
                    self.gateway_capabilities = reply["capabilities"]
                    if not reply["capabilities"].get("runEvents"):
                        self._legacy_fallback = True
            except Exception as exc:
                if getattr(exc, "code", None) == "invalid_settings" and len(payload) > 3:
                    # Older gateway without extended VoiceRunEvent schema: fall back to legacy 3-key payload.
                    self._legacy_fallback = True
                    legacy = {"satellite": payload["satellite"], "session": payload["session"], "phase": payload["phase"]}
                    try:
                        await self.api.request("/gateway/manage/voice/session", method="POST", timeout=3, data=legacy)
                    except Exception:
                        return
                return

    async def _loop(self):
        while not self.closed:
            await asyncio.sleep(8)
            reports = []
            for entity, current in list(self.sessions.items()):
                state = self.hass.states.get(entity)
                if current[1] in ACTIVE and state is not None and state.state == current[1]:
                    reports.append(self._send(entity, current, is_heartbeat=True))
            await asyncio.gather(*reports)

    def close(self):
        self.closed = True
        had_refs = bool(self.arbitration_refs)
        self.arbitration_refs.clear()
        self.arb_run_map.clear()
        for task in self.prefill_tasks:
            task.cancel()
        if self.unsubscribe:
            self.unsubscribe()
        if self.task:
            self.task.cancel()
        if had_refs and self.api is not None and hasattr(self.hass, "async_create_task"):
            async def _clear_remote():
                try:
                    await self.api.request("/gateway/manage/voice/arbitration", method="DELETE", timeout=1.5)
                except Exception:
                    return
            try:
                self.hass.async_create_task(_clear_remote())
            except Exception:
                pass
