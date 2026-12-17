"""Opt-in per-satellite playback leases and optional bounded run telemetry; never inspect or transmit speech content."""
import asyncio
from datetime import datetime, timezone
import hashlib
import re
import time
import uuid

ACTIVE = {"wake_detected", "listening", "processing", "responding"}
SAFE_ID_RE = re.compile(r"^[A-Za-z0-9._-]{1,128}$")
VALID_QUALITY = {"measured", "estimated", "unavailable"}
VALID_ARBITRATION = {"accepted", "rejected", "expired", "unknown", "disabled", "unsupported"}
VALID_PIPELINE_PATH = {"native_fast_path", "llm", "unknown"}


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


def label_satellites(rows, entry_id, entities):
    labels = {satellite_key(entry_id, entity): entity for entity in entities}
    for row in rows:
        key = row.get("satelliteKey")
        if key in labels:
            row["satelliteEntityId"] = labels[key]


class VoiceSessionBridge:
    def __init__(self, hass, entry, api, entities, estimate_only=(), extended_events=False, profile=None, group_map=None):
        self.hass, self.entry, self.api = hass, entry, api
        self.entities = set(entities)
        self.estimate_only = set(estimate_only)
        self.extended_events = bool(extended_events)
        self.default_profile = profile
        self.group_map = dict(group_map or {})
        self.sessions = {}
        self.runs = {}
        self.locks = {entity: asyncio.Lock() for entity in self.entities}
        self.closed = False
        self.unsubscribe = None
        self.task = None
        self._legacy_fallback = False
        self.gateway_capabilities = None

    def start(self):
        from homeassistant.helpers.event import async_track_state_change_event
        from homeassistant.core import callback

        @callback
        def changed(event):
            if self.closed:
                return
            state = event.data.get("new_state")
            if state is not None:
                self._observe(state.entity_id, state.state, getattr(state, "attributes", None))

        self.unsubscribe = async_track_state_change_event(self.hass, list(self.entities), changed)
        for entity in self.entities:
            state = self.hass.states.get(entity)
            if state is not None:
                self._observe(entity, state.state, getattr(state, "attributes", None))
        self.task = self.hass.async_create_background_task(self._loop(), "gateway voice lease heartbeat")
        self.entry.async_on_unload(self.close)

    @staticmethod
    def _safe_id(value):
        return value if isinstance(value, str) and SAFE_ID_RE.match(value) else None

    def _observe(self, entity, phase, attributes=None):
        if self.closed or entity not in self.entities:
            return
        previous = self.sessions.get(entity)
        if phase in ACTIVE:
            # A new listening turn after responding/idle is a new bounded session.
            new = previous is None or previous[1] in ("idle", "idle_estimated", "rejected", "expired", "cancelled", "error") or (phase in ("listening", "wake_detected") and previous[1] == "responding")
            current = (uuid.uuid4().hex if new else previous[0], phase)
        elif phase == "idle" and previous and previous[1] in ACTIVE:
            current = (previous[0], "idle")
        else:
            return  # unavailable/unknown: let the bounded gateway lease expire
        self.sessions[entity] = current
        if self.extended_events:
            self._update_run_state(entity, current, phase, attributes)
        self.hass.async_create_task(self._send(entity, current))

    def _update_run_state(self, entity, current, phase, attributes=None, extra=None):
        now_mono = time.monotonic()
        now_utc = datetime.now(timezone.utc).isoformat()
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
        run["observed_utc"] = now_utc
        run["monotonic_time"] = now_mono
        if phase == "wake_detected" and "wakeDetectedMonotonic" not in run["marks"]:
            run["marks"]["wakeDetectedMonotonic"] = now_mono
        elif phase == "listening" and "listening" not in run["marks"]:
            run["marks"]["listening"] = now_mono
        elif phase == "processing" and "intentStartMonotonic" not in run["marks"]:
            run["marks"]["intentStartMonotonic"] = now_mono
        elif phase == "responding" and "ttsStartMonotonic" not in run["marks"]:
            run["marks"]["ttsStartMonotonic"] = now_mono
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
        if phase in ACTIVE:
            new = previous is None or previous[1] in ("idle", "idle_estimated", "rejected", "expired", "cancelled", "error") or (phase in ("listening", "wake_detected") and previous[1] == "responding")
            current = (uuid.uuid4().hex if new else previous[0], phase)
        elif previous is not None:
            current = (previous[0], phase)
        else:
            current = (uuid.uuid4().hex, phase)
        self.sessions[entity] = current
        extra = {
            "quality": quality if quality in VALID_QUALITY else None,
            "profile": profile if isinstance(profile, str) and len(profile) <= 64 else None,
            "arbitrationOutcome": arbitration_outcome if arbitration_outcome in VALID_ARBITRATION else None,
            "groupKey": self._safe_id(group_key),
            "reason": reason if isinstance(reason, str) and len(reason) <= 64 else None,
            "pipelinePath": pipeline_path if pipeline_path in VALID_PIPELINE_PATH else None,
            "gatewayRequestId": gateway_request_id if isinstance(gateway_request_id, str) and len(gateway_request_id) <= 64 else None,
            "isAnnouncement": is_announcement if isinstance(is_announcement, bool) else None,
            "continuousListening": continuous_listening if isinstance(continuous_listening, bool) else None,
            "isWakeWordStartup": is_wake_word_startup if isinstance(is_wake_word_startup, bool) else None,
            "errorStage": error_stage if isinstance(error_stage, str) and len(error_stage) <= 64 else None,
        }
        allowed_marks = {"wakeDetectedMonotonic", "vadSpeechStartMonotonic", "vadSpeechEndMonotonic",
                         "sttFinalMonotonic", "intentStartMonotonic", "intentFirstProgressMonotonic",
                         "intentEndMonotonic", "ttsStartMonotonic", "firstAudioMonotonic",
                         "playbackStartMonotonic", "playbackFinishMonotonic"}
        for k, v in stage_marks.items():
            if k in allowed_marks and isinstance(v, (int, float)) and v >= 0:
                extra[k] = float(v)
        if self._safe_id(run_id):
            existing = self.runs.get(entity)
            if existing is None or existing["session"] != current[0]:
                self.runs[entity] = {"session": current[0], "run_id": run_id, "sequence": 0, "marks": {}, "meta": {}}
            else:
                existing["run_id"] = run_id
        self._update_run_state(entity, current, phase, extra=extra)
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
        for key in ("arbitrationOutcome", "reason", "pipelinePath", "gatewayRequestId", "isAnnouncement", "continuousListening", "isWakeWordStartup", "errorStage"):
            if key in run["meta"] and run["meta"][key] is not None:
                payload[key] = run["meta"][key]
        for key, val in run["marks"].items():
            if key != "listening":
                payload[key] = val
        return payload

    async def _send(self, entity, expected, *, is_heartbeat=False, force_extended=False):
        async with self.locks[entity]:
            if self.closed or self.sessions.get(entity) != expected:
                return
            payload = self._build_payload(entity, expected, is_heartbeat=is_heartbeat, force_extended=force_extended)
            try:
                reply = await self.api.request("/gateway/manage/voice/session", method="POST", timeout=3, data=payload)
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
        if self.unsubscribe:
            self.unsubscribe()
        if self.task:
            self.task.cancel()
