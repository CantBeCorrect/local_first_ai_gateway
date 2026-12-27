#!/usr/bin/env python3
"""Cross-component debug log, telemetry, utterance, and eval CLI for Local First AI Gateway.

Standard library only. Connects over HTTP to the Linux Gateway and Home Assistant
using credentials from environment variables or a gitignored .env.debug file.
"""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any
import urllib.error
import urllib.parse
import urllib.request

_TAG_RE = re.compile(r"\n?\[lfag-v1:(?:[a-f0-9]{32}|-):(?:[a-f0-9]{64}|-)\]\r?\n?")
_HA_LOG_LINE_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}\s+\d{2}:\d{2}:\d{2}(?:\.\d+)?)\s+(DEBUG|INFO|WARNING|ERROR|CRITICAL)\s+\([^)]+\)\s+\[([^\]]+)\]\s*(.*)$"
)
_DEFAULT_HA_LOG_FILTER = re.compile(
    r"local_first_ai_gateway|assist_pipeline|conversation|ollama",
    re.IGNORECASE,
)
_LEVEL_RANK = {"debug": 0, "info": 1, "warning": 2, "error": 3}


_OLLAMA_PROBE_RE = re.compile(r'\[GIN\].*\|\s*200\s*\|.*GET\s+"/(?:api/ps|api/version)"')


def _repo_root() -> Path:
    return Path(__file__).resolve().parent.parent


def load_env_file(path: Path | None) -> dict[str, str]:
    values: dict[str, str] = {}
    if path is None or not path.is_file():
        return values
    for raw in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, val = line.split("=", 1)
        key = key.strip()
        val = val.strip()
        if len(val) >= 2 and val[0] == val[-1] and val[0] in ("'", '"'):
            val = val[1:-1]
        if key:
            values[key] = val
    return values


def resolve_config(env_file: str | None) -> dict[str, str]:
    default_path = Path(env_file) if env_file else (_repo_root() / ".env.debug")
    file_vals = load_env_file(default_path)
    keys = (
        "GATEWAY_URL",
        "GATEWAY_MANAGE_TOKEN",
        "HA_URL",
        "HA_TOKEN",
        "HA_CONVERSATION_AGENT",
        "GATEWAY_SSH",
    )
    out: dict[str, str] = {}
    for k in keys:
        env_v = os.environ.get(k)
        out[k] = (env_v if env_v is not None and env_v != "" else file_vals.get(k, "")).strip()
    out["GATEWAY_URL"] = out["GATEWAY_URL"].rstrip("/")
    out["HA_URL"] = out["HA_URL"].rstrip("/")
    return out


def parse_duration_or_iso(raw: str | None, now: datetime | None = None) -> datetime | None:
    if not raw or not raw.strip():
        return None
    s = raw.strip()
    now_utc = now or datetime.now(timezone.utc)
    m = re.fullmatch(r"(\d+(?:\.\d+)?)([smhdSMHD])", s)
    if m:
        amt = float(m.group(1))
        unit = m.group(2).lower()
        delta = {
            "s": timedelta(seconds=amt),
            "m": timedelta(minutes=amt),
            "h": timedelta(hours=amt),
            "d": timedelta(days=amt),
        }[unit]
        return now_utc - delta
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    dt = datetime.fromisoformat(s)
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def parse_utc(value: Any) -> datetime | None:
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


def normalize_level(level: str | None) -> str:
    v = (level or "info").strip().lower()
    if v in ("trace", "debug", "dbg"):
        return "debug"
    if v in ("warn", "warning", "wrn"):
        return "warning"
    if v in ("err", "error", "crit", "critical", "fatal", "ftl"):
        return "error"
    return "info"


def percentile(values: list[float], pct: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(round((pct / 100.0) * (len(ordered) - 1)))))
    return round(ordered[idx], 3)


def clean_prompt(text: str | None) -> str:
    if not isinstance(text, str):
        return ""
    return _TAG_RE.sub("", text).strip()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


class HttpClient:
    def __init__(self, base_url: str, token: str = "", timeout: float = 20.0):
        self.base_url = base_url.rstrip("/")
        self.token = token
        self.timeout = timeout
        self._opener = urllib.request.build_opener(_NoRedirect())

    @property
    def configured(self) -> bool:
        return bool(self.base_url)

    def request(
        self,
        method: str,
        path: str,
        *,
        body: Any = None,
        params: dict[str, Any] | None = None,
        timeout: float | None = None,
        expect_json: bool = True,
    ) -> tuple[int, Any, str | None]:
        if not self.base_url:
            return 0, None, "not_configured"
        url = self.base_url + path
        if params:
            q = {k: str(v) for k, v in params.items() if v is not None and v != ""}
            if q:
                url += ("&" if "?" in url else "?") + urllib.parse.urlencode(q)
        headers: dict[str, str] = {}
        if self.token:
            headers["Authorization"] = f"Bearer {self.token}"
        data: bytes | None = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        req = urllib.request.Request(url, data=data, headers=headers, method=method)
        try:
            with self._opener.open(req, timeout=timeout or self.timeout) as resp:
                raw = resp.read(16 * 1024 * 1024)
                text = raw.decode("utf-8", errors="replace")
                if not expect_json:
                    return resp.status, text, None
                return resp.status, (json.loads(text) if text.strip() else {}), None
        except urllib.error.HTTPError as exc:
            err_body = ""
            try:
                err_body = exc.read(4096).decode("utf-8", errors="replace")
            except Exception:
                pass
            return exc.code, None, f"HTTP {exc.code}: {err_body[:200]}"
        except Exception as exc:
            return 0, None, f"{type(exc).__name__}: {exc}"


class GatewayClient:
    def __init__(self, cfg: dict[str, str]):
        self.http = HttpClient(cfg["GATEWAY_URL"], cfg["GATEWAY_MANAGE_TOKEN"])
        self.ssh_target = cfg.get("GATEWAY_SSH", "")

    def status(self) -> tuple[int, Any, str | None]:
        return self.http.request("GET", "/gateway/status")

    def queue(self) -> tuple[int, Any, str | None]:
        return self.http.request("GET", "/gateway/queue")

    def statistics(self) -> tuple[int, Any, str | None]:
        return self.http.request("GET", "/gateway/statistics")

    def profiles(self) -> tuple[int, Any, str | None]:
        return self.http.request("GET", "/gateway/profiles")

    def settings(self) -> tuple[int, Any, str | None]:
        return self.http.request("GET", "/gateway/manage/settings")

    def models(self) -> tuple[int, Any, str | None]:
        return self.http.request("GET", "/gateway/manage/models")

    def history(
        self,
        *,
        limit: int = 50,
        offset: int = 0,
        conversation: str | None = None,
        source: str | None = None,
        route: str | None = None,
        outcome: str | None = None,
    ) -> tuple[int, Any, str | None]:
        return self.http.request(
            "GET",
            "/gateway/manage/history",
            params={
                "limit": limit,
                "offset": offset,
                "conversation": conversation,
                "source": source,
                "route": route,
                "outcome": outcome,
            },
        )

    def history_content(self, request_id: str) -> tuple[int, Any, str | None]:
        return self.http.request("GET", f"/gateway/manage/history/{request_id}/content")

    def voice_runs(self, *, limit: int = 100, offset: int = 0, profile: str | None = None) -> tuple[int, Any, str | None]:
        return self.http.request("GET", "/gateway/manage/voice/runs", params={"limit": limit, "offset": offset, "profile": profile})

    def logs(
        self,
        *,
        source: str | None = None,
        level: str | None = None,
        since: str | None = None,
        until: str | None = None,
        contains: str | None = None,
        category: str | None = None,
        limit: int = 200,
    ) -> tuple[int, Any, str | None]:
        return self.http.request(
            "GET",
            "/gateway/manage/logs",
            params={
                "source": source,
                "level": level,
                "since": since,
                "until": until,
                "contains": contains,
                "category": category,
                "limit": limit,
            },
        )

    def ssh_journal(self, *, since_dt: datetime | None = None, limit: int = 200) -> tuple[list[dict[str, Any]], str | None]:
        if not self.ssh_target:
            return [], "GATEWAY_SSH not configured"
        cmd = [
            "ssh",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=5",
            self.ssh_target,
            "journalctl",
            "-u",
            "local-first-ai-gateway",
            "--no-pager",
            "-n",
            str(min(1000, max(1, limit))),
            "-o",
            "short-iso",
        ]
        if since_dt is not None:
            cmd.extend(["--since", since_dt.strftime("%Y-%m-%d %H:%M:%S UTC")])
        try:
            proc = subprocess.run(cmd, capture_output=True, text=True, timeout=15)
        except Exception as exc:
            return [], f"ssh failed: {exc}"
        if proc.returncode != 0:
            return [], f"ssh journalctl exited {proc.returncode}: {proc.stderr.strip()[:200]}"
        entries: list[dict[str, Any]] = []
        for line in proc.stdout.splitlines():
            line = line.strip()
            if not line or line.startswith("-- "):
                continue
            parts = line.split(" ", 3)
            ts_iso = parts[0] if len(parts) >= 2 else datetime.now(timezone.utc).isoformat()
            msg = parts[3] if len(parts) == 4 else line
            low = msg.lower()
            lvl = "error" if ("fail" in low or "error" in low) else ("warning" if "warn" in low else "info")
            entries.append(
                {
                    "timestampUtc": ts_iso,
                    "source": "gateway_journal",
                    "level": lvl,
                    "category": "systemd",
                    "message": msg,
                }
            )
        return entries, None


class HaClient:
    def __init__(self, cfg: dict[str, str]):
        self.http = HttpClient(cfg["HA_URL"], cfg["HA_TOKEN"], timeout=30.0)
        self.default_agent = cfg.get("HA_CONVERSATION_AGENT", "")

    def error_log(self) -> tuple[int, str | None, str | None]:
        code, data, err = self.http.request("GET", "/api/error_log", expect_json=False)
        return code, data if isinstance(data, str) else None, err

    def states(self) -> tuple[int, Any, str | None]:
        return self.http.request("GET", "/api/states")

    def call_service(
        self,
        domain: str,
        service: str,
        payload: dict[str, Any],
        *,
        return_response: bool = True,
        timeout: float = 60.0,
    ) -> tuple[int, Any, str | None]:
        suffix = "?return_response=true" if return_response else ""
        code, data, err = self.http.request(
            "POST",
            f"/api/services/{domain}/{service}{suffix}",
            body=payload,
            timeout=timeout,
        )
        if code == 200 and isinstance(data, dict) and "service_response" in data:
            return code, data["service_response"], None
        return code, data, err

    def debug_snapshot(self, *, since_seconds: int = 3600, max_runs: int = 20) -> tuple[int, Any, str | None]:
        return self.call_service(
            "local_first_ai_gateway",
            "get_debug_snapshot",
            {"since_seconds": since_seconds, "max_runs": max_runs, "confirm": True},
        )

    def export_conversation_debug(
        self,
        *,
        conversation_id: str | None = None,
        request_ids: list[str] | None = None,
        include_content: bool = True,
        include_ha_debug: bool = True,
    ) -> tuple[int, Any, str | None]:
        payload: dict[str, Any] = {
            "include_content": include_content,
            "include_ha_debug": include_ha_debug,
            "confirm": True,
        }
        if conversation_id:
            payload["conversation_id"] = conversation_id
        if request_ids:
            payload["request_ids"] = request_ids
        return self.call_service("local_first_ai_gateway", "export_conversation_debug", payload)

    def conversation_process(
        self,
        text: str,
        *,
        agent_id: str | None = None,
        conversation_id: str | None = None,
        language: str | None = None,
        timeout: float = 120.0,
    ) -> tuple[int, Any, str | None]:
        payload: dict[str, Any] = {"text": text}
        eff_agent = agent_id or self.default_agent
        if eff_agent:
            payload["agent_id"] = eff_agent
        if conversation_id:
            payload["conversation_id"] = conversation_id
        if language:
            payload["language"] = language
        return self.call_service("conversation", "process", payload, return_response=True, timeout=timeout)


def parse_ha_error_log(
    raw_text: str,
    *,
    since_dt: datetime | None = None,
    until_dt: datetime | None = None,
    min_level: str = "debug",
    contains: str | None = None,
    ha_filter: re.Pattern[str] | None = _DEFAULT_HA_LOG_FILTER,
) -> list[dict[str, Any]]:
    min_rank = _LEVEL_RANK.get(normalize_level(min_level), 0)
    needle = contains.lower() if contains else None
    out: list[dict[str, Any]] = []
    for line in raw_text.splitlines():
        m = _HA_LOG_LINE_RE.match(line)
        if not m:
            continue
        ts_raw, lvl_raw, logger_name, msg = m.groups()
        if ha_filter is not None and not (ha_filter.search(logger_name) or ha_filter.search(msg)):
            continue
        lvl = normalize_level(lvl_raw)
        if _LEVEL_RANK[lvl] < min_rank:
            continue
        ts_dt = parse_utc(ts_raw.replace(" ", "T"))
        if since_dt is not None and ts_dt is not None and ts_dt < since_dt:
            continue
        if until_dt is not None and ts_dt is not None and ts_dt > until_dt:
            continue
        if needle and needle not in msg.lower() and needle not in logger_name.lower():
            continue
        out.append(
            {
                "timestampUtc": ts_dt.isoformat() if ts_dt else ts_raw,
                "source": "ha",
                "level": lvl,
                "category": logger_name,
                "message": msg[:2048],
            }
        )
    return out


def fetch_recent_history(gw: GatewayClient, *, since_dt: datetime | None, max_rows: int = 400) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    offset = 0
    while len(rows) < max_rows:
        page_size = min(200, max_rows - len(rows))
        code, doc, _ = gw.history(limit=page_size, offset=offset)
        if code != 200 or not isinstance(doc, dict):
            break
        batch = doc.get("requests") or []
        if not batch:
            break
        stop = False
        for row in batch:
            ts = parse_utc(row.get("submittedAt") or row.get("startedAt") or row.get("completedAt"))
            if since_dt is not None and ts is not None and ts < since_dt:
                stop = True
                break
            rows.append(row)
        if stop:
            break
        next_off = doc.get("nextOffset")
        if next_off is None or next_off <= offset:
            break
        offset = next_off
    return rows


def collect_unified_logs(
    gw: GatewayClient,
    ha: HaClient,
    *,
    sources: set[str],
    since_dt: datetime | None,
    until_dt: datetime | None,
    min_level: str,
    contains: str | None,
    category: str | None,
    limit: int,
    ha_filter: re.Pattern[str] | None = _DEFAULT_HA_LOG_FILTER,
    ssh_journal: bool = False,
    include_probes: bool = False,
) -> tuple[list[dict[str, Any]], list[str]]:
    entries: list[dict[str, Any]] = []
    notes: list[str] = []

    gw_sources = sorted(sources & {"gateway", "agent", "audio_tse", "ollama_service", "ollama_stdout", "ollama_stderr"})
    if gw_sources and gw.http.configured:
        fetch_limit = min(1000, max(limit * 4, 400)) if not include_probes else limit
        code, doc, err = gw.logs(
            source=",".join(gw_sources),
            level=min_level,
            since=since_dt.isoformat() if since_dt else None,
            until=until_dt.isoformat() if until_dt else None,
            contains=contains,
            category=category,
            limit=fetch_limit,
        )
        if code == 200 and isinstance(doc, dict):
            for e in doc.get("entries") or []:
                if not include_probes and e.get("source") == "ollama_stdout" and _OLLAMA_PROBE_RE.search(str(e.get("message") or "")):
                    continue
                entries.append(e)
        elif code == 404:
            notes.append("Gateway /gateway/manage/logs not available yet (upgrade Linux gateway for HTTP log ring buffer).")
            if "gateway" in gw_sources and gw.ssh_target:
                j_entries, j_err = gw.ssh_journal(since_dt=since_dt, limit=limit)
                if j_err:
                    notes.append(f"SSH journalctl fallback failed: {j_err}")
                else:
                    entries.extend(j_entries)
        elif err:
            notes.append(f"Gateway logs unavailable: {err}")

    if ssh_journal and "gateway" in sources:
        j_entries, j_err = gw.ssh_journal(since_dt=since_dt, limit=limit)
        if j_err:
            notes.append(f"SSH journalctl failed: {j_err}")
        else:
            entries.extend(j_entries)

    if "ha" in sources and ha.http.configured:
        code, raw_log, err = ha.error_log()
        if code == 200 and isinstance(raw_log, str):
            entries.extend(
                parse_ha_error_log(
                    raw_log,
                    since_dt=since_dt,
                    until_dt=until_dt,
                    min_level=min_level,
                    contains=contains,
                    ha_filter=ha_filter,
                )
            )
        else:
            # Modern HA versions removed /api/error_log; pull system_log entries from get_debug_snapshot.
            since_sec = int((datetime.now(timezone.utc) - since_dt).total_seconds()) if since_dt else 3600
            scode, sdoc, serr = ha.debug_snapshot(since_seconds=max(60, min(86400, since_sec)), max_runs=5)
            if scode == 200 and isinstance(sdoc, dict):
                min_rank = _LEVEL_RANK.get(normalize_level(min_level), 0)
                needle = contains.lower() if contains else None
                for sl in ((sdoc.get("homeAssistant") or {}).get("systemLogEntries") or []):
                    if not isinstance(sl, dict):
                        continue
                    lvl = normalize_level(sl.get("level"))
                    if _LEVEL_RANK[lvl] < min_rank:
                        continue
                    msg = str(sl.get("message") or "")
                    cat = str(sl.get("name") or sl.get("source") or "system_log")
                    if needle and needle not in msg.lower() and needle not in cat.lower():
                        continue
                    entries.append(
                        {
                            "timestampUtc": sl.get("timestamp") or datetime.now(timezone.utc).isoformat(),
                            "source": "ha",
                            "level": lvl,
                            "category": cat,
                            "message": msg[:2048],
                        }
                    )
            elif err and code != 404:
                notes.append(f"HA logs unavailable: {err}")
            elif serr:
                notes.append(f"HA debug snapshot unavailable: {serr}")

    entries.sort(key=lambda e: str(e.get("timestampUtc") or ""))
    if len(entries) > limit:
        entries = entries[-limit:]
    return entries, notes


def expand_sources(raw: str) -> set[str]:
    if not raw or raw.strip().lower() == "all":
        return {"gateway", "agent", "audio_tse", "ollama_service", "ollama_stdout", "ollama_stderr", "ha"}
    out: set[str] = set()
    for part in raw.split(","):
        p = part.strip().lower()
        if p == "ollama":
            out.update({"ollama_service", "ollama_stdout", "ollama_stderr"})
        elif p in ("gateway", "agent", "audio_tse", "ollama_service", "ollama_stdout", "ollama_stderr", "ha"):
            out.add(p)
    return out


def analyze_utterance_turn(
    req: dict[str, Any],
    content: dict[str, Any] | None,
    ha_conv: dict[str, Any] | None = None,
) -> dict[str, Any]:
    utterance = ""
    response_text = ""
    tool_calls: list[dict[str, Any]] = []

    if isinstance(content, dict):
        # Gateway history content schema: promptText, responseText, toolCalls, toolResults (plus generic prompt/response/messages).
        prompt_text = content.get("promptText") or content.get("prompt")
        if isinstance(prompt_text, str) and prompt_text.strip():
            utterance = clean_prompt(prompt_text)
        if isinstance(content.get("toolCalls"), list):
            for tc in content["toolCalls"]:
                if isinstance(tc, dict):
                    fn = tc.get("function") if isinstance(tc.get("function"), dict) else tc
                    tool_calls.append(
                        {
                            "name": fn.get("name"),
                            "arguments": fn.get("arguments"),
                            "resultSummary": None,
                            "hasError": False,
                        }
                    )
        if isinstance(content.get("toolResults"), list):
            for tr in content["toolResults"]:
                if not isinstance(tr, dict):
                    continue
                res_str = str(tr.get("content") or "")
                has_err = '"error":true' in res_str.lower() or any(
                    k in res_str.lower() for k in ('"error":"', "validation_error", "not found", "ambiguous", "rejected")
                )
                matched_tc = next((c for c in tool_calls if c["name"] == tr.get("name") and c["resultSummary"] is None), None)
                if matched_tc is not None:
                    matched_tc["resultSummary"] = res_str[:240]
                    matched_tc["hasError"] = has_err
                else:
                    tool_calls.append(
                        {
                            "name": tr.get("name"),
                            "arguments": None,
                            "resultSummary": res_str[:240],
                            "hasError": has_err,
                        }
                    )
        messages = content.get("messages")
        if isinstance(messages, list):
            for msg in messages:
                if not isinstance(msg, dict):
                    continue
                role = str(msg.get("role") or "").lower()
                if role == "user":
                    txt = clean_prompt(msg.get("content"))
                    if txt:
                        utterance = txt
                elif role == "assistant" and isinstance(msg.get("tool_calls"), list):
                    for tc in msg["tool_calls"]:
                        if isinstance(tc, dict):
                            fn = tc.get("function") if isinstance(tc.get("function"), dict) else tc
                            tool_calls.append(
                                {
                                    "name": fn.get("name"),
                                    "arguments": fn.get("arguments"),
                                    "resultSummary": None,
                                    "hasError": False,
                                }
                            )
                elif role == "tool":
                    res_str = str(msg.get("content") or "")
                    has_err = any(k in res_str.lower() for k in ('"error"', "validation", "not found", "ambiguous", "rejected"))
                    if tool_calls and tool_calls[-1]["resultSummary"] is None:
                        tool_calls[-1]["resultSummary"] = res_str[:240]
                        tool_calls[-1]["hasError"] = has_err
        resp_text = content.get("responseText") or content.get("response") or content.get("answer")
        if isinstance(resp_text, str) and resp_text.strip():
            response_text = resp_text.strip()
        elif isinstance(content.get("assistant"), dict):
            ans = content["assistant"]
            if isinstance(ans.get("content"), str):
                response_text = ans["content"].strip()
            if isinstance(ans.get("tool_calls"), list):
                for tc in ans["tool_calls"]:
                    if isinstance(tc, dict):
                        fn = tc.get("function") if isinstance(tc.get("function"), dict) else tc
                        tool_calls.append(
                            {
                                "name": fn.get("name"),
                                "arguments": fn.get("arguments"),
                                "resultSummary": None,
                                "hasError": False,
                            }
                        )

    # Enrich from HA Assist pipeline debug / chatLogs if available.
    if isinstance(ha_conv, dict):
        ha_section = ha_conv.get("homeAssistant") or {}
        for run in (ha_section.get("assistPipelineDebug") or {}).get("matchedRuns") or []:
            if not utterance and isinstance(run.get("intentInput"), str):
                utterance = run["intentInput"].strip()
            if not response_text and isinstance(run.get("speech"), str):
                response_text = run["speech"].strip()

    flags: list[str] = []
    outcome = req.get("outcome") or req.get("terminalStatus")
    route = req.get("route") or req.get("commitRoute")
    total_s = req.get("totalSeconds") or req.get("durationSeconds")

    if outcome and outcome != "completed":
        flags.append("failed_or_cancelled")
    if route == "cloud":
        flags.append("cloud_fallback")
    if req.get("coldLoad") is True or (isinstance(req.get("reportedLoadSeconds"), (int, float)) and req["reportedLoadSeconds"] > 0.5):
        flags.append("cold_load")
    if isinstance(total_s, (int, float)) and total_s >= 5.0:
        flags.append("slow_turn")
    if req.get("unexecutedPromiseDetected") is True:
        flags.append("unexecuted_promise")
    if req.get("preambleSuppressed") is True:
        flags.append("preamble_suppressed")
    if req.get("readOnlyNudgeAttempted") is True:
        flags.append("read_only_nudge")
    if any(tc.get("hasError") for tc in tool_calls):
        flags.append("tool_error")

    return {
        "requestId": req.get("id"),
        "conversationId": req.get("conversationId"),
        "submittedAt": req.get("submittedAt"),
        "profile": req.get("profile"),
        "route": route,
        "actualModel": req.get("actualModel"),
        "outcome": outcome,
        "reason": req.get("reason") or req.get("commitReason"),
        "totalSeconds": total_s,
        "promptEvalSeconds": req.get("reportedPromptEvalSeconds"),
        "evalSeconds": req.get("reportedEvalSeconds"),
        "cachedTokens": req.get("promptEvalCachedCount"),
        "utterance": utterance,
        "response": response_text,
        "toolCalls": tool_calls,
        "flags": flags,
    }


def cmd_summary(args: argparse.Namespace, gw: GatewayClient, ha: HaClient) -> int:
    since_dt = parse_duration_or_iso(args.since)
    st_code, st_doc, st_err = gw.status()
    q_code, q_doc, _ = gw.queue()
    hist_rows = fetch_recent_history(gw, since_dt=since_dt, max_rows=200) if gw.http.configured else []

    ha_snap_code, ha_snap, ha_snap_err = (0, None, "not_configured")
    if ha.http.configured:
        since_sec = int((datetime.now(timezone.utc) - since_dt).total_seconds()) if since_dt else 7200
        ha_snap_code, ha_snap, ha_snap_err = ha.debug_snapshot(since_seconds=max(60, min(86400, since_sec)), max_runs=10)

    logs, log_notes = collect_unified_logs(
        gw,
        ha,
        sources=expand_sources("all"),
        since_dt=since_dt,
        until_dt=None,
        min_level="warning",
        contains=None,
        category=None,
        limit=50,
    )

    local_cnt = sum(1 for r in hist_rows if (r.get("route") or r.get("commitRoute")) == "local")
    cloud_cnt = sum(1 for r in hist_rows if (r.get("route") or r.get("commitRoute")) == "cloud")
    fail_cnt = sum(1 for r in hist_rows if (r.get("outcome") or r.get("terminalStatus")) not in (None, "completed"))
    totals = [float(r["totalSeconds"]) for r in hist_rows if isinstance(r.get("totalSeconds"), (int, float))]

    anomalies: list[str] = []
    if st_code != 200:
        anomalies.append(f"Gateway unreachable ({st_err})")
    elif isinstance(st_doc, dict):
        if not st_doc.get("ollamaReachable"):
            anomalies.append("Ollama is currently unreachable (desktop may be asleep)")
        if (st_doc.get("desktopProtection") or {}).get("state") == "external_busy":
            anomalies.append("Desktop protection active: external GPU activity blocking local inference")
    if (local_cnt + cloud_cnt) > 0 and cloud_cnt / (local_cnt + cloud_cnt) >= 0.25:
        anomalies.append(f"High cloud share: {cloud_cnt}/{local_cnt + cloud_cnt} requests routed to cloud")
    if fail_cnt > 0:
        anomalies.append(f"{fail_cnt} failed/cancelled/disconnected requests in window")
    err_logs = [e for e in logs if e.get("level") == "error"]
    if err_logs:
        anomalies.append(f"{len(err_logs)} error log entries across components in window")

    result = {
        "since": args.since,
        "gateway": {
            "reachable": st_code == 200,
            "ollamaReachable": st_doc.get("ollamaReachable") if isinstance(st_doc, dict) else None,
            "localModelReady": st_doc.get("localModelReady") if isinstance(st_doc, dict) else None,
            "warmupStage": st_doc.get("warmupStage") if isinstance(st_doc, dict) else None,
            "queue": q_doc.get("queue") if isinstance(q_doc, dict) else None,
            "power": st_doc.get("power") if isinstance(st_doc, dict) else None,
            "desktopProtection": st_doc.get("desktopProtection") if isinstance(st_doc, dict) else None,
        },
        "requests": {
            "count": len(hist_rows),
            "local": local_cnt,
            "cloud": cloud_cnt,
            "localPct": round(100.0 * local_cnt / (local_cnt + cloud_cnt), 1) if (local_cnt + cloud_cnt) else None,
            "nonCompleted": fail_cnt,
            "totalSecondsP50": percentile(totals, 50),
            "totalSecondsP95": percentile(totals, 95),
        },
        "homeAssistant": {
            "snapshotAvailable": ha_snap_code == 200,
            "dynamicEntities": (
                ((ha_snap or {}).get("integrationDiagnostics") or {}).get("dynamicEntities")
                or ((ha_snap or {}).get("integrationDiagnostics") or {}).get("dynamic_entities")
            ) if ha_snap_code == 200 else None,
            "error": None if ha_snap_code == 200 else ha_snap_err,
        },
        "recentWarningsAndErrors": logs[-15:],
        "anomalies": anomalies,
        "notes": log_notes,
    }

    if args.json:
        print(json.dumps(result, indent=2))
        return 0

    print(f"=== Local First AI Gateway Summary (since {args.since}) ===")
    g = result["gateway"]
    print(f"Gateway: reachable={g['reachable']} ollama={g['ollamaReachable']} localReady={g['localModelReady']} warmup={g['warmupStage']} queue={g['queue']}")
    req_s = result["requests"]
    print(f"Requests: total={req_s['count']} local={req_s['local']} cloud={req_s['cloud']} ({req_s['localPct']}%) nonCompleted={req_s['nonCompleted']} p50={req_s['totalSecondsP50']}s p95={req_s['totalSecondsP95']}s")
    if anomalies:
        print("Anomalies:")
        for a in anomalies:
            print(f"  - {a}")
    else:
        print("Anomalies: none detected")
    if log_notes:
        print("Notes:")
        for n in log_notes:
            print(f"  - {n}")
    if result["recentWarningsAndErrors"]:
        print(f"Recent warnings/errors ({len(result['recentWarningsAndErrors'])}):")
        for e in result["recentWarningsAndErrors"]:
            print(f"  [{e.get('timestampUtc')}] [{e.get('source')}] [{e.get('level')}] {e.get('message')}")
    return 0


def cmd_logs(args: argparse.Namespace, gw: GatewayClient, ha: HaClient) -> int:
    since_dt = parse_duration_or_iso(args.since)
    until_dt = parse_duration_or_iso(args.until)
    ha_filter = None if args.ha_filter == "*" else (re.compile(args.ha_filter, re.IGNORECASE) if args.ha_filter else _DEFAULT_HA_LOG_FILTER)
    entries, notes = collect_unified_logs(
        gw,
        ha,
        sources=expand_sources(args.source),
        since_dt=since_dt,
        until_dt=until_dt,
        min_level=args.level,
        contains=args.contains,
        category=args.category,
        limit=args.limit,
        ha_filter=ha_filter,
        ssh_journal=args.ssh_journal,
        include_probes=args.include_probes,
    )
    if args.json:
        print(json.dumps({"entries": entries, "count": len(entries), "notes": notes}, indent=2))
        return 0
    for n in notes:
        print(f"NOTE: {n}", file=sys.stderr)
    for e in entries:
        cat = f" ({e['category']})" if e.get("category") else ""
        print(f"[{e.get('timestampUtc')}] [{e.get('source')}] [{e.get('level')}]{cat} {e.get('message')}")
    return 0


def cmd_perf(args: argparse.Namespace, gw: GatewayClient, ha: HaClient) -> int:
    since_dt = parse_duration_or_iso(args.since)
    rows = fetch_recent_history(gw, since_dt=since_dt, max_rows=500)
    if args.profile:
        rows = [r for r in rows if r.get("profile") == args.profile]

    _, vr_doc, _ = gw.voice_runs(limit=200, profile=args.profile)
    vr_list = (vr_doc.get("runs") if isinstance(vr_doc, dict) else []) or []
    if since_dt is not None:
        vr_list = [v for v in vr_list if (parse_utc(v.get("createdAt")) or datetime.now(timezone.utc)) >= since_dt]

    ha_snap_code, ha_snap, _ = (0, None, None)
    if ha.http.configured:
        since_sec = int((datetime.now(timezone.utc) - since_dt).total_seconds()) if since_dt else 86400
        ha_snap_code, ha_snap, _ = ha.debug_snapshot(since_seconds=max(60, min(86400, since_sec)), max_runs=20)

    def metric_summary(items: list[dict[str, Any]], key: str) -> dict[str, Any]:
        vals = [float(x[key]) for x in items if isinstance(x.get(key), (int, float))]
        return {"n": len(vals), "p50": percentile(vals, 50), "p95": percentile(vals, 95)}

    route_counts = Counter((r.get("route") or r.get("commitRoute") or "unknown") for r in rows)
    outcome_counts = Counter((r.get("outcome") or r.get("terminalStatus") or "unknown") for r in rows)
    reason_counts = Counter((r.get("reason") or r.get("commitReason") or "none") for r in rows if (r.get("route") or r.get("commitRoute")) == "cloud")
    cold_loads = sum(1 for r in rows if r.get("coldLoad") is True or (isinstance(r.get("reportedLoadSeconds"), (int, float)) and r["reportedLoadSeconds"] > 0.5))

    prompt_tokens = [r.get("inputTokens") or r.get("promptEvalCount") for r in rows]
    cached_tokens = [r.get("promptEvalCachedCount") for r in rows]
    cache_ratios = [
        100.0 * float(c) / float(p)
        for p, c in zip(prompt_tokens, cached_tokens)
        if isinstance(p, (int, float)) and p > 0 and isinstance(c, (int, float)) and c >= 0
    ]

    report = {
        "since": args.since,
        "profile": args.profile,
        "requestCount": len(rows),
        "routing": {
            "routes": dict(route_counts),
            "outcomes": dict(outcome_counts),
            "cloudReasons": dict(reason_counts),
            "coldLoads": cold_loads,
            "coldLoadPct": round(100.0 * cold_loads / len(rows), 1) if rows else None,
            "kvCacheHitPctP50": percentile(cache_ratios, 50),
        },
        "gatewayLatencySeconds": {
            k: metric_summary(rows, k)
            for k in (
                "totalSeconds",
                "queueWaitSeconds",
                "localReadyWaitSeconds",
                "upstreamWaitSeconds",
                "firstByteSeconds",
                "reportedLoadSeconds",
                "reportedPromptEvalSeconds",
                "reportedEvalSeconds",
                "firstVisibleUpstreamTextSeconds",
                "firstDownstreamTextSeconds",
                "firstUsableToolOfferSeconds",
                "arbitrationWaitSeconds",
            )
        },
        "voiceStageMs": {
            k: metric_summary(vr_list, k)
            for k in (
                "speechEndToSttFinalMs",
                "haLocalIntentMs",
                "haIndexRebuildMs",
                "haContextBuildMs",
                "haToolSchemaMs",
                "intentFirstProgressMs",
                "intentDurationMs",
                "ttsToFirstAudioMs",
                "lastSpeechToDeviceActionMs",
                "lastSpeechToFirstAudioMs",
                "lastSpeechToPlaybackStartMs",
                "endToEndSpeechEndToAudioMs",
            )
        },
        "audioPipeline": {
            "stageMs": {
                k: metric_summary(vr_list, k)
                for k in (
                    "audioListenMs",
                    "audioEndpointLatencyMs",
                    "audioSmartTurnMs",
                    "audioSpeakerGateMs",
                    "audioUpstreamSttMs",
                )
            },
            "endpointReasons": dict(Counter(v["audioEndpointReason"] for v in vr_list if v.get("audioEndpointReason"))),
            "voxLockUsed": sum(1 for v in vr_list if v.get("audioGpuTseUsed") is True),
            "voxLockSkipped": dict(Counter(v["audioGpuTseSkipReason"] for v in vr_list if v.get("audioGpuTseUsed") is False and v.get("audioGpuTseSkipReason"))),
        },
        "qualitySignals": {
            "unexecutedPromiseDetected": sum(1 for r in rows if r.get("unexecutedPromiseDetected") is True),
            "preambleSuppressed": sum(1 for r in rows if r.get("preambleSuppressed") is True),
            "readOnlyNudgeAttempted": sum(1 for r in rows if r.get("readOnlyNudgeAttempted") is True),
            "readOnlyNudgeRecovered": sum(1 for r in rows if r.get("readOnlyNudgeRecovered") is True),
            "dynamicEntities": (
                ((ha_snap or {}).get("integrationDiagnostics") or {}).get("dynamicEntities")
                or ((ha_snap or {}).get("integrationDiagnostics") or {}).get("dynamic_entities")
            ) if ha_snap_code == 200 else None,
        },
    }

    if args.json:
        print(json.dumps(report, indent=2))
        return 0

    print(f"=== Performance & Routing Report (since {args.since}, n={len(rows)}) ===")
    print(f"Routes: {report['routing']['routes']} | Outcomes: {report['routing']['outcomes']}")
    print(f"Cold loads: {cold_loads} ({report['routing']['coldLoadPct']}%) | KV cache hit p50: {report['routing']['kvCacheHitPctP50']}%")
    if report["routing"]["cloudReasons"]:
        print(f"Cloud fallback reasons: {report['routing']['cloudReasons']}")
    print("Gateway latency (seconds):")
    for k, v in report["gatewayLatencySeconds"].items():
        if v["n"] > 0:
            print(f"  {k}: p50={v['p50']}s p95={v['p95']}s (n={v['n']})")
    print("Voice pipeline stages (ms):")
    for k, v in report["voiceStageMs"].items():
        if v["n"] > 0:
            print(f"  {k}: p50={v['p50']}ms p95={v['p95']}ms (n={v['n']})")
    ap = report["audioPipeline"]
    if ap["endpointReasons"] or any(v["n"] > 0 for v in ap["stageMs"].values()):
        print(f"Audio pipeline: reasons={ap['endpointReasons']} voxLockUsed={ap['voxLockUsed']} voxLockSkipped={ap['voxLockSkipped']}")
        for k, v in ap["stageMs"].items():
            if v["n"] > 0:
                print(f"  {k}: p50={v['p50']}ms p95={v['p95']}ms (n={v['n']})")
    q = report["qualitySignals"]
    print(
        f"Quality signals: unexecutedPromise={q['unexecutedPromiseDetected']} "
        f"preambleSuppressed={q['preambleSuppressed']} "
        f"readOnlyNudge={q['readOnlyNudgeAttempted']}/{q['readOnlyNudgeRecovered']}"
    )
    return 0


def build_trace(
    gw: GatewayClient,
    ha: HaClient,
    *,
    request_ids: list[str] | None = None,
    conversation_id: str | None = None,
    latest: int = 1,
    with_content: bool = True,
    window_pad: int = 15,
) -> dict[str, Any]:
    target_reqs: list[dict[str, Any]] = []
    if conversation_id:
        code, doc, _ = gw.history(limit=50, conversation=conversation_id)
        if code == 200 and isinstance(doc, dict):
            target_reqs = doc.get("requests") or []
    elif request_ids:
        code, doc, _ = gw.history(limit=200)
        if code == 200 and isinstance(doc, dict):
            wanted = set(request_ids)
            target_reqs = [r for r in (doc.get("requests") or []) if r.get("id") in wanted]
    else:
        code, doc, _ = gw.history(limit=max(1, latest))
        if code == 200 and isinstance(doc, dict):
            target_reqs = doc.get("requests") or []

    ha_bundle = None
    ha_note = None
    if ha.http.configured and target_reqs:
        ids = [r["id"] for r in target_reqs if r.get("id")]
        hcode, hdoc, herr = ha.export_conversation_debug(
            conversation_id=conversation_id,
            request_ids=ids if not conversation_id else None,
            include_content=with_content,
            include_ha_debug=True,
        )
        if hcode == 200 and isinstance(hdoc, dict):
            ha_bundle = hdoc
        else:
            ha_note = f"HA export_conversation_debug unavailable: {herr}"

    contents: dict[str, Any] = {}
    if with_content and ha_bundle is None:
        for r in target_reqs:
            if r.get("hasContent") is True and r.get("id"):
                ccode, cdoc, _ = gw.history_content(r["id"])
                if ccode == 200 and isinstance(cdoc, dict):
                    contents[r["id"]] = cdoc

    times = [parse_utc(r.get("submittedAt") or r.get("startedAt") or r.get("completedAt")) for r in target_reqs]
    valid_times = [t for t in times if t is not None]
    logs: list[dict[str, Any]] = []
    log_notes: list[str] = []
    if valid_times:
        since_dt = min(valid_times) - timedelta(seconds=window_pad)
        until_dt = max(valid_times) + timedelta(seconds=window_pad + 30)
        logs, log_notes = collect_unified_logs(
            gw,
            ha,
            sources=expand_sources("all"),
            since_dt=since_dt,
            until_dt=until_dt,
            min_level="debug",
            contains=None,
            category=None,
            limit=200,
        )
    if ha_note:
        log_notes.append(ha_note)

    audio_runs: list[dict[str, Any]] = []
    if gw.http.configured:
        vcode, vdoc, _ = gw.voice_runs(limit=50)
        if vcode == 200 and isinstance(vdoc, dict):
            req_id_set = {r.get("id") for r in target_reqs if r.get("id")}
            for vr in vdoc.get("runs") or []:
                if not isinstance(vr, dict) or not vr.get("audioEndpointReason"):
                    continue
                if vr.get("gatewayRequestId") in req_id_set:
                    audio_runs.append(vr)
                elif valid_times:
                    vr_ts = parse_utc(vr.get("updatedAt") or vr.get("createdAt"))
                    if vr_ts is not None and (min(valid_times) - timedelta(seconds=window_pad)) <= vr_ts <= (max(valid_times) + timedelta(seconds=window_pad)):
                        audio_runs.append(vr)

    return {
        "requests": target_reqs,
        "contents": contents,
        "audioRuns": audio_runs,
        "haDebugBundle": ha_bundle,
        "logs": logs,
        "notes": log_notes,
    }


def cmd_trace(args: argparse.Namespace, gw: GatewayClient, ha: HaClient) -> int:
    bundle = build_trace(
        gw,
        ha,
        request_ids=[args.request] if args.request else None,
        conversation_id=args.conversation,
        latest=args.latest,
        with_content=args.with_content,
        window_pad=args.window_pad,
    )
    if args.json:
        print(json.dumps(bundle, indent=2))
        return 0
    print(f"=== Trace ({len(bundle['requests'])} requests, {len(bundle['logs'])} correlated log lines) ===")
    for r in bundle["requests"]:
        print(
            f"- {r.get('submittedAt')} id={r.get('id')} profile={r.get('profile')} "
            f"route={r.get('route') or r.get('commitRoute')} model={r.get('actualModel')} "
            f"outcome={r.get('outcome') or r.get('terminalStatus')} total={r.get('totalSeconds')}s "
            f"load={r.get('reportedLoadSeconds')}s prompt={r.get('reportedPromptEvalSeconds')}s "
            f"cached={r.get('promptEvalCachedCount')} eval={r.get('reportedEvalSeconds')}s"
        )
    if bundle.get("audioRuns"):
        print("Audio endpointing stages:")
        for ar in bundle["audioRuns"]:
            print(
                f"  - run={ar.get('runKey')} reason={ar.get('audioEndpointReason')} "
                f"listen={ar.get('audioListenMs')}ms endpointLatency={ar.get('audioEndpointLatencyMs')}ms "
                f"smartTurn={ar.get('audioSmartTurnMs')}ms "
                f"smartTurnBackend={ar.get('audioSmartTurnBackend')} "
                f"smartTurnProb={ar.get('audioSmartTurnProbability')} "
                f"smartTurnCalls={ar.get('audioSmartTurnEvaluations')} "
                f"speakerGate={ar.get('audioSpeakerGateMs')}ms "
                f"voxLock={ar.get('audioGpuTseUsed')} skip={ar.get('audioGpuTseSkipReason')} "
                f"stt={ar.get('audioUpstreamSttMs')}ms"
            )
    if bundle["logs"]:
        print("Correlated logs:")
        for e in bundle["logs"]:
            print(f"  [{e.get('timestampUtc')}] [{e.get('source')}] [{e.get('level')}] {e.get('message')}")
    for n in bundle["notes"]:
        print(f"NOTE: {n}", file=sys.stderr)
    return 0


def cmd_utterances(args: argparse.Namespace, gw: GatewayClient, ha: HaClient) -> int:
    since_dt = parse_duration_or_iso(args.since) if args.since else None
    rows = fetch_recent_history(gw, since_dt=since_dt, max_rows=args.latest)
    rows = rows[: args.latest]

    turns: list[dict[str, Any]] = []
    for r in rows:
        content = None
        if r.get("hasContent") is True and r.get("id"):
            ccode, cdoc, _ = gw.history_content(r["id"])
            if ccode == 200 and isinstance(cdoc, dict):
                content = cdoc
        turn = analyze_utterance_turn(r, content)
        if args.only_issues and not turn["flags"]:
            continue
        turns.append(turn)

    if args.json:
        print(json.dumps({"turns": turns, "count": len(turns)}, indent=2))
        return 0

    print(f"=== Utterance Analysis ({len(turns)} turns) ===")
    for t in turns:
        flag_str = f" FLAGS={','.join(t['flags'])}" if t["flags"] else ""
        print(
            f"[{t['submittedAt']}] route={t['route']} model={t['actualModel']} "
            f"total={t['totalSeconds']}s outcome={t['outcome']}{flag_str}"
        )
        print(f"  User: {t['utterance'] or '<no captured text>'}")
        for tc in t["toolCalls"]:
            err_tag = " [ERR]" if tc["hasError"] else ""
            print(f"  Tool: {tc['name']}({tc['arguments']}){err_tag} -> {tc['resultSummary'] or ''}")
        print(f"  HA/AI: {t['response'] or '<no captured response>'}")
    return 0


def _check_wake_guard(gw: GatewayClient, allow_wake: bool) -> tuple[bool, str | None]:
    if allow_wake or not gw.http.configured:
        return True, None
    code, doc, err = gw.status()
    if code != 200 or not isinstance(doc, dict):
        return True, None
    if doc.get("ollamaReachable") is False:
        return False, "Desktop/Ollama appears asleep (ollamaReachable=false). Pass --allow-wake to wake it."
    return True, None


def run_single_utterance(
    gw: GatewayClient,
    ha: HaClient,
    text: str,
    *,
    agent_id: str | None = None,
    conversation_id: str | None = None,
    language: str | None = None,
    timeout: float = 120.0,
    fetch_trace: bool = True,
) -> dict[str, Any]:
    started = time.monotonic()
    started_utc = datetime.now(timezone.utc)
    code, doc, err = ha.conversation_process(
        text,
        agent_id=agent_id,
        conversation_id=conversation_id,
        language=language,
        timeout=timeout,
    )
    elapsed_ms = round((time.monotonic() - started) * 1000.0, 1)
    speech = ""
    response_type = None
    conv_id = conversation_id
    if code == 200 and isinstance(doc, dict):
        conv_id = doc.get("conversation_id") or conv_id
        resp = doc.get("response") or {}
        response_type = resp.get("response_type")
        speech = (((resp.get("speech") or {}).get("plain") or {}).get("speech") or "").strip()

    trace_data = None
    analyzed = None
    if fetch_trace and gw.http.configured:
        time.sleep(0.4)
        hcode, hdoc, _ = gw.history(limit=5)
        recent = (hdoc.get("requests") if hcode == 200 and isinstance(hdoc, dict) else []) or []
        matched = [
            r
            for r in recent
            if (parse_utc(r.get("submittedAt")) or datetime.min.replace(tzinfo=timezone.utc))
            >= (started_utc - timedelta(seconds=5))
        ]
        if matched:
            top = matched[0]
            trace_data = build_trace(gw, ha, request_ids=[top["id"]], with_content=True, window_pad=10)
            content = (trace_data.get("contents") or {}).get(top["id"])
            ha_conv = None
            ha_bundle = trace_data.get("haDebugBundle")
            if isinstance(ha_bundle, dict):
                convs = ha_bundle.get("conversations") or []
                if convs and isinstance(convs[0], dict):
                    ha_conv = convs[0]
                    for greq in (ha_conv.get("gateway") or {}).get("requests") or []:
                        if isinstance(greq, dict) and greq.get("id") == top["id"] and isinstance(greq.get("content"), dict):
                            content = greq["content"]
                            break
            if content is None and top.get("hasContent") is True:
                ccode, cdoc, _ = gw.history_content(top["id"])
                if ccode == 200 and isinstance(cdoc, dict):
                    content = cdoc
            analyzed = analyze_utterance_turn(top, content, ha_conv)

    return {
        "utterance": text,
        "httpStatus": code,
        "error": err,
        "elapsedMs": elapsed_ms,
        "conversationId": conv_id,
        "responseType": response_type,
        "speech": speech,
        "analyzed": analyzed,
        "trace": trace_data,
    }


def cmd_say(args: argparse.Namespace, gw: GatewayClient, ha: HaClient) -> int:
    if not args.execute:
        print("Refusing to send live utterance without --execute (safety guard).", file=sys.stderr)
        return 2
    if not ha.http.configured:
        print("HA_URL / HA_TOKEN not configured in environment or .env.debug.", file=sys.stderr)
        return 2
    ok, msg = _check_wake_guard(gw, args.allow_wake)
    if not ok:
        print(msg, file=sys.stderr)
        return 2

    res = run_single_utterance(
        gw,
        ha,
        args.utterance,
        agent_id=args.agent,
        conversation_id=args.conversation_id,
        language=args.language,
        timeout=args.timeout,
        fetch_trace=not args.no_trace,
    )
    if args.json:
        print(json.dumps(res, indent=2))
        return 0 if res["httpStatus"] == 200 else 1

    print(f"Utterance: {res['utterance']}")
    print(f"Response ({res['elapsedMs']}ms, type={res['responseType']}, conv={res['conversationId']}): {res['speech']}")
    if res["error"]:
        print(f"Error: {res['error']}", file=sys.stderr)
    if res["analyzed"]:
        a = res["analyzed"]
        print(
            f"Gateway: route={a['route']} model={a['actualModel']} total={a['totalSeconds']}s "
            f"promptEval={a['promptEvalSeconds']}s cached={a['cachedTokens']} flags={a['flags']}"
        )
        for tc in a["toolCalls"]:
            print(f"  Tool: {tc['name']}({tc['arguments']}) -> {tc['resultSummary'] or ''}")
    return 0 if res["httpStatus"] == 200 else 1


def evaluate_assertions(case: dict[str, Any], result: dict[str, Any]) -> list[str]:
    failures: list[str] = []
    if result["httpStatus"] != 200:
        failures.append(f"HTTP {result['httpStatus']}: {result['error']}")
        return failures
    analyzed = result.get("analyzed") or {}
    route = analyzed.get("route")
    if case.get("expect_route") and route != case["expect_route"]:
        failures.append(f"expected route={case['expect_route']}, got {route}")
    if case.get("max_latency_ms") and result["elapsedMs"] > case["max_latency_ms"]:
        failures.append(f"latency {result['elapsedMs']}ms > max {case['max_latency_ms']}ms")
    speech_low = (result.get("speech") or "").lower()
    for sub in case.get("expect_contains") or []:
        if sub.lower() not in speech_low:
            failures.append(f"response missing expected text '{sub}'")
    for sub in case.get("forbid_contains") or []:
        if sub.lower() in speech_low:
            failures.append(f"response contained forbidden text '{sub}'")
    tool_names = {tc.get("name") for tc in (analyzed.get("toolCalls") or []) if tc.get("name")}
    for t in case.get("expect_tools") or []:
        if t not in tool_names:
            failures.append(f"expected tool '{t}' not called (called: {sorted(tool_names)})")
    for t in case.get("forbid_tools") or []:
        if t in tool_names:
            failures.append(f"forbidden tool '{t}' was called")
    if case.get("expect_no_tool_errors") and any(tc.get("hasError") for tc in (analyzed.get("toolCalls") or [])):
        failures.append("tool error detected")
    return failures


def cmd_eval(args: argparse.Namespace, gw: GatewayClient, ha: HaClient) -> int:
    if not args.execute:
        print("Refusing to run live utterance suite without --execute (safety guard).", file=sys.stderr)
        return 2
    if not ha.http.configured:
        print("HA_URL / HA_TOKEN not configured in environment or .env.debug.", file=sys.stderr)
        return 2
    ok, msg = _check_wake_guard(gw, args.allow_wake)
    if not ok:
        print(msg, file=sys.stderr)
        return 2

    suite = json.loads(Path(args.suite).read_text(encoding="utf-8"))
    results: list[dict[str, Any]] = []
    for case in suite.get("cases") or []:
        case_id = case.get("id") or "case"
        turns = case.get("turns") or [case]
        conv_id = case.get("conversation_id")
        for idx, turn in enumerate(turns):
            res = run_single_utterance(
                gw,
                ha,
                turn["utterance"],
                agent_id=args.agent or case.get("agent_id"),
                conversation_id=conv_id,
                language=turn.get("language") or case.get("language"),
                fetch_trace=True,
            )
            conv_id = res.get("conversationId") or conv_id
            failures = evaluate_assertions(turn, res)
            analyzed = res.get("analyzed") or {}
            results.append(
                {
                    "id": f"{case_id}[{idx}]" if len(turns) > 1 else case_id,
                    "utterance": turn["utterance"],
                    "passed": len(failures) == 0,
                    "failures": failures,
                    "elapsedMs": res["elapsedMs"],
                    "route": analyzed.get("route"),
                    "actualModel": analyzed.get("actualModel"),
                    "toolErrors": sum(1 for tc in (analyzed.get("toolCalls") or []) if tc.get("hasError")),
                    "speech": res["speech"],
                }
            )

    latencies = [r["elapsedMs"] for r in results]
    passed = sum(1 for r in results if r["passed"])
    local_n = sum(1 for r in results if r["route"] == "local")
    routed_n = sum(1 for r in results if r["route"] in ("local", "cloud"))
    summary = {
        "ranAt": datetime.now(timezone.utc).isoformat(),
        "total": len(results),
        "passed": passed,
        "passRatePct": round(100.0 * passed / len(results), 1) if results else 0.0,
        "localRatePct": round(100.0 * local_n / routed_n, 1) if routed_n else None,
        "latencyMsP50": percentile(latencies, 50),
        "latencyMsP95": percentile(latencies, 95),
        "toolErrors": sum(r["toolErrors"] for r in results),
        "results": results,
    }

    if args.save_baseline:
        Path(args.save_baseline).write_text(json.dumps(summary, indent=2), encoding="utf-8")

    comparison = None
    if args.compare:
        base = json.loads(Path(args.compare).read_text(encoding="utf-8"))
        comparison = {
            "passRateDeltaPct": round(summary["passRatePct"] - float(base.get("passRatePct", 0.0)), 1),
            "localRateDeltaPct": (
                round((summary["localRatePct"] or 0.0) - float(base["localRatePct"]), 1)
                if summary["localRatePct"] is not None and base.get("localRatePct") is not None
                else None
            ),
            "p50DeltaMs": (
                round((summary["latencyMsP50"] or 0.0) - float(base["latencyMsP50"]), 1)
                if summary["latencyMsP50"] is not None and base.get("latencyMsP50") is not None
                else None
            ),
            "p95DeltaMs": (
                round((summary["latencyMsP95"] or 0.0) - float(base["latencyMsP95"]), 1)
                if summary["latencyMsP95"] is not None and base.get("latencyMsP95") is not None
                else None
            ),
            "toolErrorsDelta": summary["toolErrors"] - int(base.get("toolErrors", 0)),
        }
        summary["comparison"] = comparison

    if args.json:
        print(json.dumps(summary, indent=2))
        return 0 if passed == len(results) else 1

    print(
        f"=== Eval Summary: {passed}/{len(results)} passed ({summary['passRatePct']}%) | "
        f"local={summary['localRatePct']}% | p50={summary['latencyMsP50']}ms p95={summary['latencyMsP95']}ms | "
        f"toolErrors={summary['toolErrors']} ==="
    )
    for r in results:
        status = "PASS" if r["passed"] else "FAIL"
        print(f"  [{status}] {r['id']} ({r['elapsedMs']}ms, route={r['route']}): {r['utterance']}")
        for f in r["failures"]:
            print(f"         -> {f}")
    if comparison:
        print(
            f"Delta vs baseline: pass={comparison['passRateDeltaPct']:+.1f}% "
            f"local={comparison['localRateDeltaPct']} "
            f"p50={comparison['p50DeltaMs']}ms p95={comparison['p95DeltaMs']}ms "
            f"toolErrors={comparison['toolErrorsDelta']:+d}"
        )
    return 0 if passed == len(results) else 1


def cmd_config(args: argparse.Namespace, gw: GatewayClient, ha: HaClient) -> int:
    _, settings_doc, settings_err = gw.settings()
    _, models_doc, models_err = gw.models()
    _, profiles_doc, _ = gw.profiles()
    ha_states = []
    if ha.http.configured:
        scode, sdoc, _ = ha.states()
        if scode == 200 and isinstance(sdoc, list):
            ha_states = [
                {"entity_id": s.get("entity_id"), "state": s.get("state")}
                for s in sdoc
                if isinstance(s, dict)
                and (
                    str(s.get("entity_id", "")).startswith("assist_satellite.")
                    or "local_first_ai_gateway" in str(s.get("entity_id", ""))
                    or "ai_gateway" in str(s.get("entity_id", ""))
                )
            ]

    out = {
        "gatewaySettings": settings_doc,
        "gatewaySettingsError": settings_err,
        "models": models_doc,
        "modelsError": models_err,
        "profiles": profiles_doc,
        "haEntities": ha_states,
    }
    print(json.dumps(out, indent=2))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--env-file", help="Path to .env.debug file (default: repo root .env.debug)")
    sub = p.add_subparsers(dest="command", required=True)

    s_sum = sub.add_parser("summary", help="Unified health, routing, latency, and anomaly summary")
    s_sum.add_argument("--since", default="2h")
    s_sum.add_argument("--json", action="store_true")

    s_log = sub.add_parser("logs", help="Unified chronologically merged logs across components")
    s_log.add_argument("--source", default="all", help="all or comma-separated: gateway,agent,audio_tse,ollama,ollama_service,ollama_stdout,ollama_stderr,ha")
    s_log.add_argument("--since", default="30m")
    s_log.add_argument("--until")
    s_log.add_argument("--level", default="info", choices=["debug", "info", "warning", "error"])
    s_log.add_argument("--contains")
    s_log.add_argument("--category")
    s_log.add_argument("--limit", type=int, default=200)
    s_log.add_argument("--ha-filter", help="Regex filter for HA home-assistant.log (use '*' for unfiltered)")
    s_log.add_argument("--ssh-journal", action="store_true", help="Also query Linux gateway journalctl over GATEWAY_SSH")
    s_log.add_argument("--include-probes", action="store_true", help="Include noisy Ollama /api/ps and /api/version 200 probe lines")
    s_log.add_argument("--json", action="store_true")

    s_tr = sub.add_parser("trace", help="End-to-end correlated conversation/request trace with logs")
    s_tr.add_argument("--latest", type=int, default=1)
    s_tr.add_argument("--conversation")
    s_tr.add_argument("--request")
    s_tr.add_argument("--with-content", action="store_true", default=False)
    s_tr.add_argument("--window-pad", type=int, default=15)
    s_tr.add_argument("--json", action="store_true")

    s_perf = sub.add_parser("perf", help="Stage-by-stage latency, local-routing, and quality report")
    s_perf.add_argument("--since", default="24h")
    s_perf.add_argument("--profile")
    s_perf.add_argument("--json", action="store_true")

    s_utt = sub.add_parser("utterances", help="Analyze real recent utterances vs. HA actions and responses")
    s_utt.add_argument("--latest", type=int, default=10)
    s_utt.add_argument("--since")
    s_utt.add_argument("--only-issues", action="store_true")
    s_utt.add_argument("--json", action="store_true")

    s_say = sub.add_parser("say", help="Send a live utterance through HA conversation.process and trace it")
    s_say.add_argument("utterance")
    s_say.add_argument("--execute", action="store_true", help="Required safety confirmation to invoke live HA conversation")
    s_say.add_argument("--agent", help="HA conversation entity_id (defaults to HA_CONVERSATION_AGENT)")
    s_say.add_argument("--conversation-id")
    s_say.add_argument("--language")
    s_say.add_argument("--allow-wake", action="store_true", help="Allow waking a sleeping desktop PC")
    s_say.add_argument("--no-trace", action="store_true")
    s_say.add_argument("--timeout", type=float, default=120.0)
    s_say.add_argument("--json", action="store_true")

    s_ev = sub.add_parser("eval", help="Run a JSON utterance benchmark suite and optionally compare to a baseline")
    s_ev.add_argument("--suite", required=True)
    s_ev.add_argument("--execute", action="store_true", help="Required safety confirmation to run live HA utterances")
    s_ev.add_argument("--agent")
    s_ev.add_argument("--allow-wake", action="store_true")
    s_ev.add_argument("--save-baseline")
    s_ev.add_argument("--compare")
    s_ev.add_argument("--json", action="store_true")

    s_cfg = sub.add_parser("config", help="Dump redacted gateway settings, models, and HA entities")
    s_cfg.add_argument("--json", action="store_true", default=True)

    return p


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    cfg = resolve_config(args.env_file)
    gw = GatewayClient(cfg)
    ha = HaClient(cfg)
    dispatch = {
        "summary": cmd_summary,
        "logs": cmd_logs,
        "trace": cmd_trace,
        "perf": cmd_perf,
        "utterances": cmd_utterances,
        "say": cmd_say,
        "eval": cmd_eval,
        "config": cmd_config,
    }
    return dispatch[args.command](args, gw, ha)


if __name__ == "__main__":
    sys.exit(main())
