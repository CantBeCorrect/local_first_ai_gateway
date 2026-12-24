"""Correlate gateway conversation history with Home Assistant debug data."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import fields as dataclass_fields, is_dataclass
from datetime import datetime, timedelta, timezone
from enum import Enum
import hashlib
from inspect import isawaitable
import json
import math
import re
from typing import Any

from .voice_sessions import satellite_key

_TAG_RE = re.compile(r"\n?\[lfag-v1:(?:[a-f0-9]{32}|-):(?:[a-f0-9]{64}|-)\]\r?\n?")
_SENSITIVE_KEY_RE = re.compile(
    r"(?:^|_)(?:api_?key|apikey|token|authorization|password|secret|bearer)(?:$|_)",
    re.IGNORECASE,
)


def gateway_conversation_hash(entry_id: str, ha_conversation_id: str) -> str:
    """Return the gateway conversationId produced by assist_tag + AssistContext."""
    digest = hashlib.sha256(f"{entry_id}:chat:{ha_conversation_id}".encode()).hexdigest()[:32]
    return f"ha-{digest}"


def _parse_utc(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(raw)
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _bound_str(value: str, max_str: int) -> str:
    if len(value) <= max_str:
        return value
    return value[:max_str] + " [truncated]"


def safe_serialize(
    value: Any,
    *,
    max_depth: int = 8,
    max_items: int = 200,
    max_str: int = 16384,
    _seen: set[int] | None = None,
) -> Any:
    """Convert HA runtime objects to bounded, JSON-safe primitives with secret key redaction."""
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, str):
        return _bound_str(value, max_str)
    if isinstance(value, bytes):
        return f"<bytes:{len(value)}>"
    if isinstance(value, datetime):
        dt = value if value.tzinfo is not None else value.replace(tzinfo=timezone.utc)
        return dt.isoformat()
    if isinstance(value, Enum):
        return safe_serialize(value.value, max_depth=max_depth, max_items=max_items, max_str=max_str, _seen=_seen)
    if max_depth <= 0:
        return _bound_str(str(value), max_str)

    obj_id = id(value)
    seen = set() if _seen is None else _seen
    if obj_id in seen:
        return "<circular>"
    seen.add(obj_id)
    try:
        if isinstance(value, Mapping):
            out: dict[str, Any] = {}
            for idx, (k, v) in enumerate(value.items()):
                if idx >= max_items:
                    out["__truncated_items__"] = len(value) - max_items
                    break
                key = str(k)
                if _SENSITIVE_KEY_RE.search(key):
                    out[key] = "[redacted]"
                else:
                    out[key] = safe_serialize(v, max_depth=max_depth - 1, max_items=max_items, max_str=max_str, _seen=seen)
            return out

        if isinstance(value, (list, tuple, set, frozenset)) or (
            isinstance(value, Sequence) and not isinstance(value, (str, bytes, bytearray))
        ):
            out_list = []
            for idx, item in enumerate(value):
                if idx >= max_items:
                    out_list.append(f"<{len(value) - max_items} more items truncated>")
                    break
                out_list.append(
                    safe_serialize(item, max_depth=max_depth - 1, max_items=max_items, max_str=max_str, _seen=seen)
                )
            return out_list

        if is_dataclass(value) and not isinstance(value, type):
            data = {}
            for f in dataclass_fields(value):
                if f.name.startswith("_"):
                    continue
                if _SENSITIVE_KEY_RE.search(f.name):
                    data[f.name] = "[redacted]"
                else:
                    data[f.name] = safe_serialize(
                        getattr(value, f.name, None),
                        max_depth=max_depth - 1,
                        max_items=max_items,
                        max_str=max_str,
                        _seen=seen,
                    )
            return data

        as_dict = getattr(value, "as_dict", None)
        if callable(as_dict):
            try:
                return safe_serialize(as_dict(), max_depth=max_depth - 1, max_items=max_items, max_str=max_str, _seen=seen)
            except Exception:
                pass

        raw_dict = getattr(value, "__dict__", None)
        if isinstance(raw_dict, dict):
            data = {}
            for idx, (k, v) in enumerate(raw_dict.items()):
                if k.startswith("_") or callable(v):
                    continue
                if idx >= max_items:
                    break
                if _SENSITIVE_KEY_RE.search(k):
                    data[k] = "[redacted]"
                else:
                    data[k] = safe_serialize(
                        v, max_depth=max_depth - 1, max_items=max_items, max_str=max_str, _seen=seen
                    )
            return data

        return _bound_str(str(value), max_str)
    finally:
        seen.discard(obj_id)


def _clean_prompt_text(text: str | None) -> str | None:
    if not isinstance(text, str):
        return None
    cleaned = _TAG_RE.sub("", text).strip()
    return cleaned or None


def _texts_compatible(a: str | None, b: str | None) -> bool:
    ca = _clean_prompt_text(a)
    cb = _clean_prompt_text(b)
    if not ca or not cb:
        return True
    na = " ".join(ca.casefold().split())
    nb = " ".join(cb.casefold().split())
    return na == nb or na in nb or nb in na


async def _load_pipelines_metadata(hass: Any) -> dict[str, dict[str, Any]]:
    """Best-effort read of configured Assist pipelines without failing on mocks or HA versions."""
    pipelines: dict[str, dict[str, Any]] = {}

    def _add(item: Any, fallback_id: str | None = None) -> None:
        if item is None:
            return
        if isinstance(item, Mapping):
            pid = str(item.get("id") or fallback_id or "")
            if not pid:
                return
            pipelines[pid] = {
                k: safe_serialize(item.get(k))
                for k in (
                    "id", "name", "language", "stt_engine", "stt_language",
                    "tts_engine", "tts_language", "tts_voice",
                    "conversation_engine", "conversation_language",
                    "wake_word_entity", "wake_word_id", "vad_engine",
                )
                if item.get(k) is not None
            }
            pipelines[pid].setdefault("id", pid)
            return
        pid = str(getattr(item, "id", None) or fallback_id or "")
        if not pid:
            return
        entry = {"id": pid}
        for k in (
            "name", "language", "stt_engine", "stt_language",
            "tts_engine", "tts_language", "tts_voice",
            "conversation_engine", "conversation_language",
            "wake_word_entity", "wake_word_id", "vad_engine",
        ):
            val = getattr(item, k, None)
            if val is not None:
                entry[k] = safe_serialize(val)
        pipelines[pid] = entry

    try:
        from homeassistant.components import assist_pipeline as ap_mod

        getter = getattr(ap_mod, "async_get_pipelines", None)
        if callable(getter):
            res = getter(hass)
            if isawaitable(res):
                res = await res
            if isinstance(res, Sequence):
                for p in res:
                    _add(p)
                return pipelines
    except Exception:
        pass

    ap_data = getattr(hass, "data", {}).get("assist_pipeline") if isinstance(getattr(hass, "data", None), dict) else None
    store = getattr(ap_data, "pipeline_store", None)
    store_data = getattr(store, "data", None)
    if isinstance(store_data, Mapping):
        for pid, item in store_data.items():
            _add(item, str(pid))
    return pipelines


def extract_assist_pipeline_runs(hass: Any) -> list[dict[str, Any]]:
    """Extract normalized Assist pipeline debug runs from hass.data['assist_pipeline']."""
    data = getattr(hass, "data", None)
    if not isinstance(data, dict):
        return []
    ap_data = data.get("assist_pipeline")
    debug = getattr(ap_data, "pipeline_debug", None)
    if not isinstance(debug, Mapping):
        return []

    runs: list[dict[str, Any]] = []
    for pipeline_id, pipeline_runs in debug.items():
        if not isinstance(pipeline_runs, Mapping):
            continue
        for pipeline_run_id, record in pipeline_runs.items():
            raw_events = getattr(record, "events", None) or ()
            events: list[dict[str, Any]] = []
            conv_ids: list[str] = []
            satellite_id: str | None = None
            input_text: str | None = None
            output_text: str | None = None
            run_start_utc: datetime | None = None
            run_end_utc: datetime | None = None
            intent_start_utc: datetime | None = None
            intent_end_utc: datetime | None = None

            for ev in raw_events:
                ev_type = getattr(ev, "type", None)
                ev_type_str = str(ev_type.value if isinstance(ev_type, Enum) else ev_type or "")
                ev_ts = getattr(ev, "timestamp", None)
                ev_ts_str = ev_ts.isoformat() if isinstance(ev_ts, datetime) else (str(ev_ts) if ev_ts is not None else None)
                ev_dt = _parse_utc(ev_ts)
                ev_data_raw = getattr(ev, "data", None)
                ev_data = safe_serialize(ev_data_raw) if ev_data_raw is not None else None
                events.append({"type": ev_type_str, "timestamp": ev_ts_str, "data": ev_data})

                if ev_dt is not None:
                    if ev_type_str == "run-start" or run_start_utc is None:
                        run_start_utc = run_start_utc or ev_dt
                    run_end_utc = ev_dt
                    if ev_type_str == "intent-start" and intent_start_utc is None:
                        intent_start_utc = ev_dt
                    elif ev_type_str == "intent-end":
                        intent_end_utc = ev_dt

                if isinstance(ev_data, Mapping):
                    sat = ev_data.get("satellite_id")
                    if isinstance(sat, str) and sat and satellite_id is None:
                        satellite_id = sat
                    cid = ev_data.get("conversation_id")
                    if isinstance(cid, str) and cid and cid not in conv_ids:
                        conv_ids.append(cid)
                    if ev_type_str == "intent-start" and isinstance(ev_data.get("intent_input"), str):
                        input_text = ev_data["intent_input"]
                    elif ev_type_str == "stt-end" and input_text is None:
                        stt_out = ev_data.get("stt_output")
                        if isinstance(stt_out, Mapping) and isinstance(stt_out.get("text"), str):
                            input_text = stt_out["text"]
                    elif ev_type_str == "intent-end":
                        intent_out = ev_data.get("intent_output")
                        if isinstance(intent_out, Mapping):
                            out_cid = intent_out.get("conversation_id")
                            if isinstance(out_cid, str) and out_cid and out_cid not in conv_ids:
                                conv_ids.append(out_cid)
                            speech = (
                                intent_out.get("response", {})
                                if isinstance(intent_out.get("response"), Mapping)
                                else {}
                            )
                            plain = speech.get("speech", {}).get("plain", {}) if isinstance(speech.get("speech"), Mapping) else {}
                            if isinstance(plain, Mapping) and isinstance(plain.get("speech"), str):
                                output_text = plain["speech"]

            run_ts = getattr(record, "timestamp", None)
            if isinstance(run_ts, datetime):
                run_ts = (run_ts if run_ts.tzinfo is not None else run_ts.replace(tzinfo=timezone.utc)).isoformat()
            elif run_ts is None and events:
                run_ts = events[0]["timestamp"]

            runs.append({
                "pipelineId": str(pipeline_id),
                "pipelineRunId": str(pipeline_run_id),
                "haConversationIds": conv_ids,
                "satelliteId": satellite_id,
                "timestamp": run_ts,
                "events": events,
                "_meta": {
                    "run_start": run_start_utc,
                    "run_end": run_end_utc,
                    "intent_start": intent_start_utc,
                    "intent_end": intent_end_utc,
                    "input_text": input_text,
                    "output_text": output_text,
                },
            })

    runs.sort(key=lambda r: r.get("timestamp") or "")
    return runs


def _request_window(req: Mapping[str, Any]) -> tuple[datetime | None, datetime | None]:
    start = _parse_utc(req.get("startedAt")) or _parse_utc(req.get("submittedAt"))
    end = _parse_utc(req.get("completedAt")) or start
    if start is not None and end is not None and end < start:
        start, end = end, start
    return start, end


def correlate_pipeline_runs(
    all_runs: list[dict[str, Any]],
    requests: list[dict[str, Any]],
    *,
    entry_id: str,
    gateway_conv_ids: set[str],
    pipeline_links: Sequence[Mapping[str, Any]] = (),
    pipelines_meta: Mapping[str, Mapping[str, Any]] = (),
) -> tuple[list[dict[str, Any]], set[str]]:
    """Match HA Assist pipeline debug runs to a gateway conversation and return (matched_runs, discovered_ha_conv_ids)."""
    voice_run_keys = {r["voiceRunKey"] for r in requests if isinstance(r.get("voiceRunKey"), str)}
    links_by_key: dict[str, tuple[str, str]] = {}
    for link in pipeline_links:
        pid = link.get("pipeline_id")
        prid = link.get("pipeline_run_id")
        if not pid or not prid:
            continue
        if isinstance(link.get("run_id"), str) and link["run_id"]:
            links_by_key[f"run:{link['run_id']}"] = (str(pid), str(prid))
        if isinstance(link.get("satellite"), str) and isinstance(link.get("session_id"), str):
            links_by_key[f"sess:{link['satellite']}:{link['session_id']}"] = (str(pid), str(prid))

    linked_pairs = {links_by_key[k] for k in voice_run_keys if k in links_by_key}

    matched: dict[tuple[str, str], dict[str, Any]] = {}
    discovered_ha_conv_ids: set[str] = set()

    def _record_match(
        run: dict[str, Any],
        *,
        method: str,
        confidence: str,
        req_ids: list[str] | None = None,
        run_keys: list[str] | None = None,
        discover_conv: bool = True,
    ) -> None:
        key = (run["pipelineId"], run["pipelineRunId"])
        if key in matched:
            corr = matched[key]["correlation"]
            for rid in req_ids or ():
                if rid not in corr["matchedGatewayRequestIds"]:
                    corr["matchedGatewayRequestIds"].append(rid)
            for rk in run_keys or ():
                if rk not in corr["matchedVoiceRunKeys"]:
                    corr["matchedVoiceRunKeys"].append(rk)
            return

        if discover_conv:
            for cid in run["haConversationIds"]:
                discovered_ha_conv_ids.add(cid)

        pmeta = pipelines_meta.get(run["pipelineId"], {})
        matched[key] = {
            "pipelineId": run["pipelineId"],
            "pipelineName": pmeta.get("name"),
            "pipelineRunId": run["pipelineRunId"],
            "haConversationId": run["haConversationIds"][0] if run["haConversationIds"] else None,
            "haConversationIds": list(run["haConversationIds"]),
            "satelliteId": run["satelliteId"],
            "timestamp": run["timestamp"],
            "correlation": {
                "method": method,
                "confidence": confidence,
                "matchedGatewayRequestIds": list(req_ids or ()),
                "matchedVoiceRunKeys": list(run_keys or ()),
            },
            "events": run["events"],
        }

    # Pass 1: exact hashes, voice_run_key, VoiceSessionBridge pipeline links, and satellite+time+text.
    for run in all_runs:
        pid, prid = run["pipelineId"], run["pipelineRunId"]
        pair = (pid, prid)
        run_key_exact = f"run:{prid}"

        hash_hits = [
            cid for cid in run["haConversationIds"]
            if gateway_conversation_hash(entry_id, cid) in gateway_conv_ids
        ]
        if hash_hits:
            matching_reqs = [
                r["id"] for r in requests
                if r.get("conversationId") in {gateway_conversation_hash(entry_id, cid) for cid in hash_hits}
            ]
            _record_match(run, method="conversation_id_hash", confidence="exact", req_ids=matching_reqs)
            continue

        if run_key_exact in voice_run_keys:
            matching_reqs = [r["id"] for r in requests if r.get("voiceRunKey") == run_key_exact]
            _record_match(
                run,
                method="voice_run_key",
                confidence="exact",
                req_ids=matching_reqs,
                run_keys=[run_key_exact],
            )
            continue

        if pair in linked_pairs:
            matching_rks = [k for k in voice_run_keys if links_by_key.get(k) == pair]
            matching_reqs = [r["id"] for r in requests if r.get("voiceRunKey") in matching_rks]
            _record_match(
                run,
                method="voice_session_pipeline_link",
                confidence="exact",
                req_ids=matching_reqs,
                run_keys=matching_rks,
            )
            continue

        meta = run["_meta"]
        win_start = meta["intent_start"] or meta["run_start"]
        win_end = meta["intent_end"] or meta["run_end"] or win_start
        if win_start is None or win_end is None:
            continue
        tol = timedelta(seconds=10 if meta["intent_start"] is not None else 20)

        for req in requests:
            req_sat_entity = req.get("satelliteEntityId")
            req_sat_key = req.get("satelliteKey")
            run_sat = run["satelliteId"]
            if req_sat_entity or req_sat_key:
                if not run_sat:
                    continue
                sat_match = (
                    (req_sat_entity and run_sat == req_sat_entity)
                    or (req_sat_key and satellite_key(entry_id, run_sat) == req_sat_key)
                )
                if not sat_match:
                    continue
            elif run_sat is not None:
                continue

            req_start, req_end = _request_window(req)
            if req_start is None or req_end is None:
                continue
            if win_start > req_end + tol or win_end < req_start - tol:
                continue

            content = req.get("content") if isinstance(req.get("content"), Mapping) else {}
            req_prompt = content.get("promptText")
            if not _texts_compatible(req_prompt, meta["input_text"]):
                continue

            text_confirmed = bool(_clean_prompt_text(req_prompt) and _clean_prompt_text(meta["input_text"]))
            method = "time_and_text_match" if text_confirmed else "satellite_and_time_window"
            _record_match(
                run,
                method=method,
                confidence="high" if text_confirmed else "inferred",
                req_ids=[req["id"]],
                run_keys=[req["voiceRunKey"]] if req.get("voiceRunKey") else [],
                discover_conv=text_confirmed or bool(req_sat_entity or req_sat_key),
            )

    # Pass 2: pick up sibling runs (e.g., native_fast_path or earlier/later turns) sharing discovered HA conv IDs.
    if discovered_ha_conv_ids:
        for run in all_runs:
            if (run["pipelineId"], run["pipelineRunId"]) in matched:
                continue
            if any(cid in discovered_ha_conv_ids for cid in run["haConversationIds"]):
                _record_match(run, method="ha_conversation_id_sibling", confidence="exact", discover_conv=False)

    result = list(matched.values())
    result.sort(key=lambda r: r.get("timestamp") or "")
    return result, discovered_ha_conv_ids


def _serialize_chat_log(conv_id: str, log_obj: Any) -> dict[str, Any]:
    llm_api = getattr(log_obj, "llm_api", None)
    llm_summary = None
    if llm_api is not None:
        api_obj = getattr(llm_api, "api", None)
        tools = getattr(llm_api, "tools", None) or ()
        llm_summary = {
            "id": safe_serialize(getattr(api_obj, "id", None) if api_obj is not None else getattr(llm_api, "id", None)),
            "name": safe_serialize(getattr(api_obj, "name", None) if api_obj is not None else getattr(llm_api, "name", None)),
            "toolNames": [str(getattr(t, "name", t)) for t in list(tools)[:128]],
        }
    return {
        "conversationId": conv_id,
        "created": safe_serialize(getattr(log_obj, "created", None)),
        "turnActive": safe_serialize(getattr(log_obj, "turn_active", None)),
        "extraSystemPrompt": safe_serialize(getattr(log_obj, "extra_system_prompt", None)),
        "llmApi": llm_summary,
        "content": safe_serialize(list(getattr(log_obj, "content", None) or ())),
    }


def extract_chat_logs(
    hass: Any,
    *,
    entry_id: str,
    gateway_conv_ids: set[str],
    discovered_ha_conv_ids: set[str],
) -> list[dict[str, Any]]:
    """Extract matching HA conversation ChatLog objects if still present in memory."""
    data = getattr(hass, "data", None)
    if not isinstance(data, dict):
        return []

    candidate_keys = ["conversation_chat_logs", "chat_logs"]
    try:
        from homeassistant.components.conversation import chat_log as ha_chat_log

        key = getattr(ha_chat_log, "DATA_CHAT_LOGS", None)
        if key is not None and key not in candidate_keys:
            candidate_keys.insert(0, key)
    except Exception:
        pass

    logs_map: Mapping[str, Any] | None = None
    for key in candidate_keys:
        maybe = data.get(key)
        if isinstance(maybe, Mapping):
            logs_map = maybe
            break
    if not logs_map:
        return []

    matched: list[dict[str, Any]] = []
    seen_cids: set[str] = set()
    for cid, log_obj in logs_map.items():
        if not isinstance(cid, str) or cid in seen_cids:
            continue
        if cid in discovered_ha_conv_ids or gateway_conversation_hash(entry_id, cid) in gateway_conv_ids:
            seen_cids.add(cid)
            matched.append(_serialize_chat_log(cid, log_obj))
    return matched


def extract_satellite_snapshots(hass: Any, entities: set[str]) -> dict[str, dict[str, Any]]:
    """Return safe state & registry metadata for satellites involved in this conversation."""
    if not entities:
        return {}
    ent_reg = None
    try:
        from homeassistant.helpers import entity_registry as er

        ent_reg = er.async_get(hass)
    except Exception:
        ent_reg = None

    states = getattr(hass, "states", None)
    out: dict[str, dict[str, Any]] = {}
    for entity_id in sorted(entities):
        entry: dict[str, Any] = {}
        st = states.get(entity_id) if states is not None and callable(getattr(states, "get", None)) else None
        if st is not None:
            entry["state"] = safe_serialize(getattr(st, "state", None))
            entry["attributes"] = safe_serialize(getattr(st, "attributes", None))
            entry["lastChanged"] = safe_serialize(getattr(st, "last_changed", None))
            entry["lastUpdated"] = safe_serialize(getattr(st, "last_updated", None))
        if ent_reg is not None and callable(getattr(ent_reg, "async_get", None)):
            try:
                reg = ent_reg.async_get(entity_id)
                if reg is not None:
                    entry["deviceId"] = safe_serialize(getattr(reg, "device_id", None))
                    entry["areaId"] = safe_serialize(getattr(reg, "area_id", None))
                    entry["platform"] = safe_serialize(getattr(reg, "platform", None))
            except Exception:
                pass
        if entry:
            out[entity_id] = entry
    return out


def extract_system_log_entries(
    hass: Any,
    earliest: datetime | None,
    latest: datetime | None,
) -> list[dict[str, Any]]:
    """Return recent HA system_log entries for voice/gateway components near the conversation window."""
    data = getattr(hass, "data", None)
    if not isinstance(data, dict):
        return []
    log_queue = data.get("system_log")
    if log_queue is None:
        return []

    records = getattr(log_queue, "records", None)
    if records is None:
        records = log_queue
    try:
        items = list(records.values() if isinstance(records, Mapping) else records)
    except Exception:
        return []

    prefixes = ("homeassistant.components.assist_pipeline", "homeassistant.components.conversation", "homeassistant.components.ollama", "homeassistant.components.assist_satellite", "custom_components.local_first_ai_gateway")
    win_start = earliest - timedelta(seconds=30) if earliest else None
    win_end = latest + timedelta(seconds=30) if latest else None
    out: list[dict[str, Any]] = []
    for item in items:
        name = str(getattr(item, "name", None) or (item.get("name") if isinstance(item, Mapping) else "") or "")
        if not any(name.startswith(p) or "local_first_ai_gateway" in name for p in prefixes):
            continue
        ts_raw = getattr(item, "timestamp", None) if not isinstance(item, Mapping) else item.get("timestamp")
        ts_dt: datetime | None = None
        if isinstance(ts_raw, (int, float)) and math.isfinite(ts_raw):
            ts_dt = datetime.fromtimestamp(ts_raw, tz=timezone.utc)
        elif ts_raw is not None:
            ts_dt = _parse_utc(ts_raw)
        if win_start is not None and win_end is not None and ts_dt is not None:
            if ts_dt < win_start or ts_dt > win_end:
                continue
        out.append(safe_serialize({
            "name": name,
            "level": getattr(item, "level", None) if not isinstance(item, Mapping) else item.get("level"),
            "timestamp": ts_dt.isoformat() if ts_dt else ts_raw,
            "message": getattr(item, "message", None) if not isinstance(item, Mapping) else item.get("message"),
            "exception": getattr(item, "exception", None) if not isinstance(item, Mapping) else item.get("exception"),
            "count": getattr(item, "count", None) if not isinstance(item, Mapping) else item.get("count"),
        }))
        if len(out) >= 50:
            break
    return out


def _in_window(ts_value: Any, earliest: datetime | None, latest: datetime | None, pad_seconds: int = 30) -> bool:
    if earliest is None or latest is None:
        return True
    dt = _parse_utc(ts_value)
    if dt is None:
        return True
    pad = timedelta(seconds=pad_seconds)
    return (earliest - pad) <= dt <= (latest + pad)


def extract_integration_diagnostics(
    runtime: Any,
    *,
    satellite_keys: set[str],
    satellite_entities: set[str],
    run_ids: set[str],
    ha_conv_ids: set[str],
    earliest: datetime | None,
    latest: datetime | None,
    hass: Any = None,
) -> dict[str, Any]:
    """Collect correlated diagnostics from integration runtime components."""
    diag: dict[str, Any] = {}

    vs = getattr(runtime, "voice_sessions", None)
    if vs is not None:
        lifecycle = [
            safe_serialize(ev) for ev in getattr(vs, "lifecycle_events", ())
            if (
                (ev.get("run_id") in run_ids if ev.get("run_id") else False)
                or (ev.get("satellite") in satellite_keys if satellite_keys else True)
            )
            and _in_window(ev.get("utc"), earliest, latest)
        ]
        timings = [
            safe_serialize(t) for t in getattr(vs, "listening_timings", ())
            if (
                (t.get("run_id") in run_ids if t.get("run_id") else False)
                or (t.get("satellite") in satellite_keys if satellite_keys else True)
            )
            and _in_window(t.get("listening_utc"), earliest, latest)
        ]
        links = [
            safe_serialize(lnk) for lnk in getattr(vs, "recent_pipeline_links", ())
            if (
                lnk.get("run_id") in run_ids
                or lnk.get("pipeline_run_id") in run_ids
                or (lnk.get("satellite") in satellite_keys if satellite_keys else True)
            )
            and _in_window(lnk.get("listening_utc"), earliest, latest)
        ]
        diag["voiceSessions"] = {
            "extendedEvents": bool(getattr(vs, "extended_events", False)),
            "legacyFallback": bool(getattr(vs, "_legacy_fallback", False)),
            "counters": safe_serialize(getattr(vs, "counters", {})),
            "lifecycleEvents": lifecycle,
            "listeningTimings": timings,
            "pipelineLinks": links,
        }

    arb = getattr(runtime, "arbitration", None)
    if arb is not None:
        snap = arb.diagnostics_snapshot() if callable(getattr(arb, "diagnostics_snapshot", None)) else {}
        adapter = getattr(arb, "_adapter", None)
        raw_actions = list(getattr(adapter, "actions", None) or getattr(adapter, "observations", None) or ())
        filtered_actions = [
            safe_serialize(a) for a in raw_actions
            if not isinstance(a, Mapping)
            or not (run_ids or satellite_keys or satellite_entities)
            or a.get("run_id") in run_ids
            or a.get("winner_run_id") in run_ids
            or a.get("satellite_key") in satellite_keys
            or a.get("satellite_key") in satellite_entities
        ]
        recent_decisions = []
        for d in snap.get("recent_decisions") or ():
            if not isinstance(d, Mapping):
                continue
            if (
                not (run_ids or satellite_keys or satellite_entities or ha_conv_ids)
                or d.get("winner_run_id") in run_ids
                or d.get("winner_satellite") in satellite_keys
                or d.get("winner_satellite") in satellite_entities
                or d.get("conversation_id") in ha_conv_ids
            ):
                recent_decisions.append(d)
        diag["arbitration"] = {
            "enabled": snap.get("enabled"),
            "dryRun": snap.get("dry_run"),
            "activeEnforcementEnabled": snap.get("active_enforcement_enabled"),
            "capabilities": snap.get("adapter_capabilities"),
            "counters": snap.get("counters"),
            "recentDecisions": recent_decisions,
            "recentAdapterActions": filtered_actions,
        }

    cue = getattr(runtime, "progress_cue", None)
    if cue is not None:
        cue_snap = cue.diagnostics_snapshot() if callable(getattr(cue, "diagnostics_snapshot", None)) else {}
        events = [
            ev for ev in (cue_snap.get("recent_events") or ())
            if not isinstance(ev, Mapping)
            or (
                (not satellite_entities or ev.get("entity_id") in satellite_entities)
                and _in_window(ev.get("utc"), earliest, latest)
            )
        ]
        diag["progressCue"] = {
            "thresholdMs": cue_snap.get("threshold_ms"),
            "sound": cue_snap.get("sound"),
            "recentEvents": events,
        }

    dyn = getattr(runtime, "dynamic_entities", None)
    if dyn is not None:
        dyn_snap = dyn.diagnostics_snapshot() if callable(getattr(dyn, "diagnostics_snapshot", None)) else {}
        taint_tracker = getattr(dyn, "taint_tracker", None)
        policy_gen = getattr(getattr(dyn, "config", None), "policy_generation", 0)
        tainted_map = {}
        if taint_tracker is not None and callable(getattr(taint_tracker, "is_tainted", None)):
            for cid in sorted(ha_conv_ids):
                tainted_map[cid] = bool(taint_tracker.is_tainted(cid, policy_gen))
        diag["dynamicEntities"] = {
            "diagnostics": safe_serialize(dyn_snap),
            "conversationTainted": tainted_map,
        }

    status_data = getattr(getattr(runtime, "status", None), "data", None) or {}
    settings_doc = (getattr(getattr(runtime, "settings", None), "data", None) or {}).get("settings") or {}
    diag["gatewayConfigSummary"] = safe_serialize({
        "assistContextV1": status_data.get("assistContextV1"),
        "installedVersion": status_data.get("installedVersion"),
        "ollamaReachable": status_data.get("ollamaReachable"),
        "localModelReady": status_data.get("localModelReady"),
        "warmupStage": status_data.get("warmupStage"),
        "historyContentEnabled": settings_doc.get("historyContentEnabled"),
        "historyInferConversations": settings_doc.get("historyInferConversations"),
        "voiceRoutingMode": settings_doc.get("voiceRoutingMode"),
        "conversationAffinityEnabled": settings_doc.get("conversationAffinityEnabled"),
        "speculativeHandoverEnabled": settings_doc.get("speculativeHandoverEnabled"),
        "voiceFirstContentMilliseconds": settings_doc.get("voiceFirstContentMilliseconds"),
        "voiceActiveProgressMaxMilliseconds": settings_doc.get("voiceActiveProgressMaxMilliseconds"),
        "voiceDuplicateUtteranceWindowMilliseconds": settings_doc.get("voiceDuplicateUtteranceWindowMilliseconds"),
        "audioPipelineEnabled": settings_doc.get("audioPipelineEnabled"),
        "audioSileroVadEnabled": settings_doc.get("audioSileroVadEnabled"),
        "audioSmartTurnEnabled": settings_doc.get("audioSmartTurnEnabled"),
        "audioSpeakerGateEnabled": settings_doc.get("audioSpeakerGateEnabled"),
        "audioVoxLockEnabled": settings_doc.get("audioGpuTseEnabled"),
        "audioSpeakerAnchorMode": settings_doc.get("audioSpeakerAnchorMode"),
        "audioUpstreamSttEndpoint": settings_doc.get("audioUpstreamSttEndpoint"),
        "audioClipRetentionEnabled": settings_doc.get("audioClipRetentionEnabled"),
        "audioClipRetentionDays": settings_doc.get("audioClipRetentionDays"),
        "audioClipMaxCount": settings_doc.get("audioClipMaxCount"),
        "audioClipMaxSeconds": settings_doc.get("audioClipMaxSeconds"),
    })
    audio_status = status_data.get("audio")
    smart_stt_attrs = None
    if hass is not None and getattr(hass, "states", None) is not None:
        try:
            st = hass.states.get("stt.local_first_ai_gateway_smart_stt")
            if st is not None and isinstance(getattr(st, "attributes", None), Mapping):
                smart_stt_attrs = dict(st.attributes)
        except Exception:
            pass
    if audio_status is not None or smart_stt_attrs is not None:
        diag["audioPipeline"] = safe_serialize({
            "status": audio_status,
            "smartSttLastTurn": smart_stt_attrs,
        })
    return diag


def correlate_voice_runs(
    voice_runs: Sequence[Mapping[str, Any]],
    requests: list[dict[str, Any]],
    *,
    matched_pipeline_run_ids: set[str],
    satellite_keys: set[str],
    earliest: datetime | None,
    latest: datetime | None,
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """Match gateway VoiceRunRecords to requests and return (by_request_id, unlinked_runs)."""
    by_run_key: dict[str, dict[str, Any]] = {}
    by_req_id: dict[str, dict[str, Any]] = {}
    for vr in voice_runs:
        if isinstance(vr.get("runKey"), str):
            by_run_key[vr["runKey"]] = dict(vr)
        if isinstance(vr.get("gatewayRequestId"), str):
            by_req_id[vr["gatewayRequestId"]] = dict(vr)

    request_voice_runs: dict[str, dict[str, Any]] = {}
    matched_keys: set[str] = set()
    for req in requests:
        rid = req["id"]
        vr = by_req_id.get(rid) or (by_run_key.get(req["voiceRunKey"]) if isinstance(req.get("voiceRunKey"), str) else None)
        if vr is not None:
            request_voice_runs[rid] = vr
            if isinstance(vr.get("runKey"), str):
                matched_keys.add(vr["runKey"])

    unlinked: list[dict[str, Any]] = []
    for vr in voice_runs:
        rk = vr.get("runKey")
        if isinstance(rk, str) and rk in matched_keys:
            continue
        if vr.get("runId") in matched_pipeline_run_ids:
            unlinked.append(dict(vr))
            continue
        if vr.get("gatewayRequestId"):
            continue
        if vr.get("satelliteKey") in satellite_keys and earliest is not None and latest is not None:
            created = _parse_utc(vr.get("createdAt")) or _parse_utc(vr.get("updatedAt"))
            if created is not None and (earliest - timedelta(seconds=60)) <= created <= (latest + timedelta(seconds=60)):
                unlinked.append(dict(vr))

    return request_voice_runs, unlinked


async def build_conversation_debug_bundle(
    hass: Any,
    entry: Any,
    runtime: Any,
    *,
    requests: list[dict[str, Any]],
    contents_by_id: Mapping[str, Mapping[str, Any]],
    voice_runs: Sequence[Mapping[str, Any]],
    include_ha_debug: bool = True,
    gateway_conversation_id: str | None = None,
    integration_version: str | None = None,
) -> dict[str, Any]:
    """Build the combined gateway + Home Assistant investigation bundle for a conversation."""
    ordered_requests = sorted(
        requests,
        key=lambda r: (r.get("submittedAt") or r.get("startedAt") or r.get("completedAt") or "", r.get("id") or ""),
    )
    windows = [_request_window(r) for r in ordered_requests]
    starts = [s for s, _ in windows if s is not None]
    ends = [e for _, e in windows if e is not None]
    earliest = min(starts) if starts else None
    latest = max(ends) if ends else None

    gateway_conv_ids = {
        r["conversationId"] for r in ordered_requests if isinstance(r.get("conversationId"), str) and r["conversationId"]
    }
    if gateway_conversation_id:
        gateway_conv_ids.add(gateway_conversation_id)

    satellite_keys = {
        r["satelliteKey"] for r in ordered_requests if isinstance(r.get("satelliteKey"), str) and r["satelliteKey"]
    }
    satellite_entities = {
        r["satelliteEntityId"] for r in ordered_requests if isinstance(r.get("satelliteEntityId"), str) and r["satelliteEntityId"]
    }

    enriched_requests_for_match: list[dict[str, Any]] = []
    for req in ordered_requests:
        copy_req = dict(req)
        if req["id"] in contents_by_id:
            copy_req["content"] = dict(contents_by_id[req["id"]])
        enriched_requests_for_match.append(copy_req)

    vs = getattr(runtime, "voice_sessions", None)
    pipeline_links = list(getattr(vs, "recent_pipeline_links", ())) if vs is not None else []
    if vs is not None:
        for ent, run in (getattr(vs, "runs", None) or {}).items():
            if isinstance(run, Mapping) and isinstance(run.get("pipeline_key"), tuple):
                pipeline_links.append({
                    "run_id": run.get("run_id"),
                    "session_id": run.get("session"),
                    "entity_id": ent,
                    "satellite": satellite_key(entry.entry_id, ent),
                    "pipeline_id": run["pipeline_key"][0],
                    "pipeline_run_id": run["pipeline_key"][1],
                })

    pipelines_meta: dict[str, dict[str, Any]] = {}
    matched_pipeline_runs: list[dict[str, Any]] = []
    discovered_ha_conv_ids: set[str] = set()
    chat_logs: list[dict[str, Any]] = []
    satellites_snapshot: dict[str, dict[str, Any]] = {}
    system_logs: list[dict[str, Any]] = []
    ap_available = False

    if include_ha_debug:
        ap_data = getattr(hass, "data", {}).get("assist_pipeline") if isinstance(getattr(hass, "data", None), dict) else None
        ap_available = isinstance(getattr(ap_data, "pipeline_debug", None), Mapping)
        pipelines_meta = await _load_pipelines_metadata(hass)
        all_ap_runs = extract_assist_pipeline_runs(hass)
        matched_pipeline_runs, discovered_ha_conv_ids = correlate_pipeline_runs(
            all_ap_runs,
            enriched_requests_for_match,
            entry_id=entry.entry_id,
            gateway_conv_ids=gateway_conv_ids,
            pipeline_links=pipeline_links,
            pipelines_meta=pipelines_meta,
        )
        chat_logs = extract_chat_logs(
            hass,
            entry_id=entry.entry_id,
            gateway_conv_ids=gateway_conv_ids,
            discovered_ha_conv_ids=discovered_ha_conv_ids,
        )
        for cl in chat_logs:
            if isinstance(cl.get("conversationId"), str):
                discovered_ha_conv_ids.add(cl["conversationId"])
        for mr in matched_pipeline_runs:
            if isinstance(mr.get("satelliteId"), str) and mr["satelliteId"]:
                satellite_entities.add(mr["satelliteId"])
                satellite_keys.add(satellite_key(entry.entry_id, mr["satelliteId"]))
        satellites_snapshot = extract_satellite_snapshots(hass, satellite_entities)
        system_logs = extract_system_log_entries(hass, earliest, latest)

    matched_ap_run_ids = {mr["pipelineRunId"] for mr in matched_pipeline_runs}
    run_ids = set(matched_ap_run_ids)
    for req in ordered_requests:
        vk = req.get("voiceRunKey")
        if isinstance(vk, str) and vk.startswith("run:"):
            run_ids.add(vk[4:])

    request_voice_runs, unlinked_voice_runs = correlate_voice_runs(
        voice_runs,
        ordered_requests,
        matched_pipeline_run_ids=matched_ap_run_ids,
        satellite_keys=satellite_keys,
        earliest=earliest,
        latest=latest,
    )
    for vr in [*request_voice_runs.values(), *unlinked_voice_runs]:
        if isinstance(vr.get("runId"), str) and vr["runId"]:
            run_ids.add(vr["runId"])

    gateway_requests_out: list[dict[str, Any]] = []
    for req in ordered_requests:
        item = dict(req)
        if req["id"] in contents_by_id:
            item["content"] = dict(contents_by_id[req["id"]])
        if req["id"] in request_voice_runs:
            item["voiceRun"] = request_voice_runs[req["id"]]
        gateway_requests_out.append(item)

    first = ordered_requests[0] if ordered_requests else {}
    used_pipeline_ids = {mr["pipelineId"] for mr in matched_pipeline_runs}
    relevant_pipelines = {
        pid: pmeta for pid, pmeta in pipelines_meta.items() if not used_pipeline_ids or pid in used_pipeline_ids
    }

    ha_conv_id = next(iter(sorted(discovered_ha_conv_ids)), None)
    conv_obj: dict[str, Any] = {
        "gatewayConversationId": gateway_conversation_id or first.get("conversationId"),
        "conversationAttribution": first.get("conversationAttribution"),
        "source": first.get("source"),
        "haConversationId": ha_conv_id,
        "haConversationIds": sorted(discovered_ha_conv_ids),
        "satellites": sorted(satellite_entities),
        "timeRange": {
            "earliestUtc": earliest.isoformat() if earliest else None,
            "latestUtc": latest.isoformat() if latest else None,
        },
        "gateway": {
            "requests": gateway_requests_out,
            "unlinkedVoiceRuns": unlinked_voice_runs,
        },
    }

    if include_ha_debug:
        conv_obj["homeAssistant"] = {
            "assistPipelineDebug": {
                "available": ap_available,
                "matchedRuns": matched_pipeline_runs,
                "pipelines": relevant_pipelines,
                "note": "Home Assistant retains only recent Assist pipeline debug runs in memory; older turns may have been evicted.",
            },
            "chatLog": chat_logs[0] if len(chat_logs) == 1 else (chat_logs or None),
            "chatLogs": chat_logs,
            "satellites": satellites_snapshot,
            "systemLogEntries": system_logs,
        }
        conv_obj["integrationDiagnostics"] = extract_integration_diagnostics(
            runtime,
            satellite_keys=satellite_keys,
            satellite_entities=satellite_entities,
            run_ids=run_ids,
            ha_conv_ids=discovered_ha_conv_ids,
            earliest=earliest,
            latest=latest,
            hass=hass,
        )

    return {
        "schemaVersion": 1,
        "exportedAt": datetime.now(timezone.utc).isoformat(),
        "gatewayIntegrationVersion": integration_version,
        "conversations": [conv_obj],
    }


async def build_debug_snapshot(
    hass: Any,
    entry: Any,
    runtime: Any,
    *,
    since_seconds: int = 3600,
    max_runs: int = 20,
    satellite_entities: Sequence[str] = (),
    integration_version: str | None = None,
) -> dict[str, Any]:
    """Return a standalone Home Assistant debug snapshot independent of a specific gateway request."""
    now = datetime.now(timezone.utc)
    clamped_since = max(60, min(86400, int(since_seconds)))
    clamped_runs = max(1, min(50, int(max_runs)))
    earliest = now - timedelta(seconds=clamped_since)

    ap_data = getattr(hass, "data", {}).get("assist_pipeline") if isinstance(getattr(hass, "data", None), dict) else None
    ap_available = isinstance(getattr(ap_data, "pipeline_debug", None), Mapping)
    pipelines_meta = await _load_pipelines_metadata(hass)
    all_ap_runs = extract_assist_pipeline_runs(hass)

    recent_runs: list[dict[str, Any]] = []
    for run in all_ap_runs:
        ts = _parse_utc(run.get("timestamp"))
        if ts is not None and ts < earliest:
            continue
        recent_runs.append(run)
    recent_runs.sort(key=lambda r: r.get("timestamp") or "", reverse=True)
    recent_runs = recent_runs[:clamped_runs]

    sat_entities = {s for s in satellite_entities if isinstance(s, str) and s}
    for run in recent_runs:
        sat = run.get("satelliteId")
        if isinstance(sat, str) and sat:
            sat_entities.add(sat)
    sat_keys = {satellite_key(entry.entry_id, s) for s in sat_entities}
    run_ids = {r["pipelineRunId"] for r in recent_runs if isinstance(r.get("pipelineRunId"), str) and r["pipelineRunId"]}

    system_logs = extract_system_log_entries(hass, earliest, now)
    satellites_snapshot = extract_satellite_snapshots(hass, sat_entities)
    integration_diag = extract_integration_diagnostics(
        runtime,
        satellite_keys=sat_keys,
        satellite_entities=sat_entities,
        run_ids=run_ids,
        ha_conv_ids=set(),
        earliest=earliest,
        latest=now,
        hass=hass,
    )

    return {
        "schemaVersion": 1,
        "exportedAt": now.isoformat(),
        "sinceSeconds": clamped_since,
        "gatewayIntegrationVersion": integration_version,
        "gatewayReachable": getattr(getattr(runtime, "status", None), "last_update_success", None),
        "homeAssistant": {
            "assistPipelineDebug": {
                "available": ap_available,
                "recentRuns": recent_runs,
                "pipelines": pipelines_meta,
            },
            "satellites": satellites_snapshot,
            "systemLogEntries": system_logs,
        },
        "integrationDiagnostics": integration_diag,
    }
