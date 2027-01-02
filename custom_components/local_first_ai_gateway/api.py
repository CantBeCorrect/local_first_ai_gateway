"""Small async HTTP client. Never log headers, bodies, or server error messages."""
from copy import deepcopy
from urllib.parse import urlsplit
import asyncio
import uuid
import aiohttp

_VOICE_INTERVALS = (
    "lastSpeechToPlaybackStartMs",
    "lastSpeechToFirstAudioMs",
    "lastSpeechToDeviceActionMs",
    "listeningToProcessingMs", "listeningToSpeechEndMs", "endOfUtteranceDetectionMs",
    "speechEndToSttFinalMs", "processingToRespondingMs", "speechEndToRespondingMs",
    "listeningToRespondingMs", "endToEndSpeechEndToAudioMs",
)
_VOICE_TIMINGS = (
    *_VOICE_INTERVALS, "vadSilenceTargetMs", "listeningToSpeechStartMs", "speechDurationMs",
    "sttFinalToIntentStartMs", "intentFirstProgressMs", "intentDurationMs",
)
DESKTOP_POWER_OPERATIONS = ("wake", "sleep", "shutdown", "manual_sleep", "manual_shutdown")


def _stt_selection(row):
    selection = row.get("audioSttSelection")
    if not isinstance(selection, dict):
        return {}
    fields = ("desktopReady", "desktopAttempted", "desktopElapsedMs", "reason", "graceMs", "wyomingElapsedMs", "backupHeldMs")
    return {"audioSttSelection": {k: selection[k] for k in fields
                                  if isinstance(selection.get(k), (str, bool, int, float))}}


def voice_timing_summary(data):
    """Allow only numeric aggregate timings and missing-event counts in diagnostics."""
    if not isinstance(data, dict):
        return {}

    def numbers(row, keys):
        return {key: row[key] for key in keys if type(row.get(key)) in (int, float) or
                (key in row and row[key] is None)}

    timing = {}
    missing = data.get("missingStageCounts")
    if isinstance(missing, dict):
        timing["missingStageCounts"] = numbers(missing, (
            "lastSpeech", "deviceAction", "vadSpeechEnd", "sttFinal", "firstAudio", "playbackStart", "gatewayCorrelation",
        ))
    stats = data.get("percentiles")
    if isinstance(stats, dict):
        keys = (*_VOICE_INTERVALS, "gatewayTotalMs", "gatewayFirstByteMs", "gatewayFirstContentMs", "gatewayLoadMs")
        timing["percentiles"] = {key: numbers(stats[key], ("count", "p50", "p90", "p95"))
                                 for key in keys if isinstance(stats.get(key), dict)}
    return timing


class GatewayError(Exception):
    """Safe error code, not an upstream body or credential."""
    def __init__(self, code: str):
        super().__init__(code)
        self.code = code


def normalize_url(value: str) -> str:
    try:
        url = urlsplit(value.strip())
        if (url.scheme not in ("http", "https") or not url.hostname
                or url.username is not None or url.password is not None
                or url.query or url.fragment or url.path not in ("", "/")
                or any(c.isspace() for c in value) or url.port == 0):
            raise ValueError
        return url.geturl().rstrip("/")
    except (ValueError, AttributeError):
        raise GatewayError("invalid_url") from None


def public_document(doc):
    """Fail closed if a broker returns the wrong contract; never retain provider keys."""
    if not isinstance(doc, dict) or type(doc.get("revision")) is not int:
        raise GatewayError("invalid_response")
    settings = doc.get("settings")
    if not isinstance(settings, dict) or not isinstance(settings.get("providers"), list) or not isinstance(settings.get("profiles"), dict):
        raise GatewayError("invalid_response")
    safe = deepcopy(settings)
    for provider in safe["providers"]:
        if not isinstance(provider, dict) or not isinstance(provider.get("models"), list):
            raise GatewayError("invalid_response")
        provider["apiKey"] = None
    keys = doc.get("configuredKeys", [])
    if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
        raise GatewayError("invalid_response")
    return {"revision": doc["revision"], "settings": safe, "configuredKeys": keys.copy()}


class GatewayApi:
    def __init__(self, session, url, token):
        self.session = session
        self.url = normalize_url(url)
        self._token = token
        self.telemetry_headers = {}

    async def request(self, path, *, method="GET", data=None, timeout=10):
        headers = {"Accept": "application/json"}
        if path.startswith("/gateway/manage/"):
            headers["Authorization"] = f"Bearer {self._token}"
            headers.update(self.telemetry_headers)
        try:
            async with self.session.request(method, self.url + path, headers=headers,
                                            json=data, timeout=aiohttp.ClientTimeout(total=timeout),
                                            allow_redirects=False) as response:
                if response.status == 409 and path.startswith("/gateway/manage/power/"):
                    # Only allowlisted machine codes from a bounded response, never arbitrary error text.
                    import json
                    try:
                        raw = bytearray()
                        async for chunk in response.content.iter_chunked(1024):
                            raw.extend(chunk)
                            if len(raw) > 4096:
                                break
                        reason = json.loads(raw).get("reason") if len(raw) <= 4096 else None
                    except (ValueError, AttributeError, UnicodeError):
                        reason = None
                    allowed = {"agent_not_configured", "power_management_disabled", "transition_pending", "agent_offline", "gateway_busy_or_maintenance", "agent_upgrade_required", "waiting_for_windows_update", "resume_settling", "session_state_unknown", "policy_disallows_restore", "no_claimed_wake", "wake_claim_expired", "waiting_for_new_transition", "wake_packet_intent", "transition_predates_wake", "unknown_transition", "transition_changed", "manual_wake", "resume_grace_expired", "action_authorized", "requested_action_not_eligible", "agent_user_resume_event", "agent_critical_resume_event", "agent_session_sessionunlock", "agent_session_sessionlogon", "agent_session_remoteconnect", "agent_unlocked_session", "agent_user_session_present", "agent_session_query_failed", "agent_suspended", "agent_service_started", "agent_legacy_agent", "agent_none", "wake_disabled", "wake_send_failed", "agent_prior_session_query_failed"}
                    raise GatewayError(reason if isinstance(reason, str) and reason in allowed else "conflict")
                if response.status != 200:
                    raise GatewayError({400: "invalid_settings", 401: "invalid_auth",
                                        403: "forbidden", 404: "unsupported_version",
                                        409: "conflict", 413: "invalid_settings",
                                        503: "unavailable"}.get(response.status, "http_error"))
                # Queue and settings payloads can grow; bound memory use even for chunked replies.
                import json
                payload = bytearray()
                async for chunk in response.content.iter_chunked(65536):
                    if len(payload) + len(chunk) > 4 * 1024 * 1024:
                        raise GatewayError("invalid_response")
                    payload.extend(chunk)
                try:
                    return json.loads(payload)
                except (ValueError, UnicodeError):
                    raise GatewayError("invalid_response") from None
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise GatewayError("cannot_connect") from None

    async def settings(self):
        return public_document(await self.request("/gateway/manage/settings"))

    async def replace(self, revision, settings):
        return public_document(await self.request("/gateway/manage/settings", method="PUT",
                                                  data={"revision": revision, "settings": settings}))

    async def push_electricity_telemetry(self, payload):
        return await self.request("/gateway/manage/electricity/telemetry", method="POST", data=payload)

    async def manage_action(self, action):
        paths = {"refresh_prices": "pricing/refresh", "maintenance_start": "maintenance/start",
                 "maintenance_stop": "maintenance/stop", "check_update": "deployment/check", "check_windows_update": "windows-update/check", "clear_queue": "queue/clear", "revalidate_metadata": "metadata/revalidate", "audio_download_models": "audio/models/download"}
        if action not in paths:
            raise GatewayError("invalid_value")
        timeout = 600 if action == "audio_download_models" else (50 if action == "refresh_prices" else 10)
        return await self.request("/gateway/manage/" + paths[action], method="POST", timeout=timeout)

    async def stream_audio_stt(
        self,
        pcm_stream,
        *,
        language=None,
        sample_rate=16000,
        satellite_entity=None,
        conversation_id=None,
        voice_run_id=None,
        voice_session_id=None,
        upstream_stt_endpoint=None,
        timeout=30,
    ):
        """Stream raw 16 kHz PCM chunks to Linux Gateway's 4-stage smart STT endpoint."""
        headers = {
            "Accept": "application/json",
            "Content-Type": "application/octet-stream",
            "Authorization": f"Bearer {self._token}",
            "X-Audio-Sample-Rate": str(int(sample_rate)),
        }
        if language:
            headers["X-Audio-Language"] = str(language)
        if satellite_entity:
            headers["X-Satellite-Entity"] = str(satellite_entity)
        if conversation_id:
            headers["X-Conversation-Id"] = str(conversation_id)
        if voice_run_id:
            headers["X-Voice-Run-Id"] = str(voice_run_id)
        if voice_session_id:
            headers["X-Voice-Session-Id"] = str(voice_session_id)
        if upstream_stt_endpoint:
            headers["X-Audio-Upstream-Stt"] = str(upstream_stt_endpoint)

        async def _iter_chunks():
            async for chunk in pcm_stream:
                if chunk:
                    yield bytes(chunk)

        try:
            async with self.session.post(
                self.url + "/gateway/audio/stt/stream",
                headers=headers,
                data=_iter_chunks(),
                timeout=aiohttp.ClientTimeout(total=timeout),
                allow_redirects=False,
            ) as response:
                if response.status != 200:
                    raise GatewayError({400: "invalid_settings", 401: "invalid_auth",
                                        403: "forbidden", 404: "unsupported_version",
                                        503: "unavailable"}.get(response.status, "http_error"))
                import json
                payload = await response.read()
                if len(payload) > 1024 * 1024:
                    raise GatewayError("invalid_response")
                try:
                    doc = json.loads(payload)
                except (ValueError, UnicodeError):
                    raise GatewayError("invalid_response") from None
                if not isinstance(doc, dict) or not isinstance(doc.get("text"), str):
                    raise GatewayError("invalid_response")
                return doc
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise GatewayError("cannot_connect") from None

    async def report_external_stt(
        self,
        *,
        stt_backend: str,
        endpoint_reason: str = "ha_cloud_fallback",
        listen_ms: float = 0.0,
        upstream_stt_ms: float = 0.0,
        gpu_tse_skip_reason: str | None = "pc_asleep",
        satellite_entity: str | None = None,
        voice_run_id: str | None = None,
        voice_session_id: str | None = None,
    ):
        payload = {
            "sttBackend": stt_backend,
            "endpointReason": endpoint_reason,
            "listenMs": round(max(0.0, float(listen_ms)), 2),
            "upstreamSttMs": round(max(0.0, float(upstream_stt_ms)), 2),
            "gpuTseSkipReason": gpu_tse_skip_reason,
            "satellite": satellite_entity,
            "voiceRunId": voice_run_id,
            "voiceSessionId": voice_session_id,
        }
        return await self.request(
            "/gateway/manage/audio/external-stt",
            method="POST",
            data=payload,
            timeout=3,
        )

    async def queue_action(self, request_id, operation):
        try:
            request_id = str(uuid.UUID(request_id))
        except (ValueError, TypeError, AttributeError):
            raise GatewayError("invalid_value") from None
        if operation not in ("cancel", "background", "normal", "interactive"):
            raise GatewayError("invalid_value")
        path = "cancel" if operation == "cancel" else "priority/" + operation
        return await self.request(f"/gateway/manage/queue/{request_id}/{path}", method="POST")

    async def history(self, limit=50, offset=0, **filters):
        from urllib.parse import urlencode
        if type(limit) is not int or not 1 <= limit <= 200 or type(offset) is not int or not 0 <= offset <= 100000:
            raise GatewayError("invalid_value")
        query = {"limit": limit, "offset": offset}
        for key, value in filters.items():
            if key not in ("conversation", "source", "route", "outcome") or not isinstance(value, str) or len(value) > 128:
                raise GatewayError("invalid_value")
            query[key] = value
        result = await self.request("/gateway/manage/history?" + urlencode(query))
        if not isinstance(result, dict) or not isinstance(result.get("requests"), list):
            raise GatewayError("invalid_response")
        fields = ("id", "queueStartSeconds", "readinessStartSeconds", "submittedAt", "startedAt", "completedAt", "endpoint", "conversationId", "source",
                  "requestedModel", "profile", "priority", "cloudAllowed", "route", "provider", "actualModel", "reason",
                  "preDispatchSeconds", "executionSeconds", "totalSeconds", "inputTokens", "outputTokens", "estimatedApiCostUsd",
                  "attempts", "httpStatus", "outcome", "conversationAttribution", "queueWaitSeconds", "localReadyWaitSeconds", "upstreamWaitSeconds", "firstByteSeconds", "reportedLoadSeconds", "reportedPromptEvalSeconds", "reportedEvalSeconds", "promptEvalCachedCount", "promptCacheHitPercent", "uncachedPromptTokensPerSecond", "cloudFirstContentSeconds", "cloudOutputWindowSeconds", "cloudReasoningTokens", "hasContent", "failureDetail", "upstreamStatus",
                  "deliveryMode", "commitRoute", "commitReason", "firstVisibleUpstreamTextSeconds", "firstDownstreamTextSeconds", "firstUsableToolOfferSeconds", "arbitrationWaitSeconds", "bufferedDelaySeconds", "terminalStatus", "postCommitFailureReason", "cloudDispatchCount",
                  "preambleSuppressed", "unexecutedPromiseDetected", "readOnlyNudgeAttempted", "readOnlyNudgeRecovered",
                  "modelDigest", "effectiveContext", "contextSource", "residencyEpoch", "voiceRunKey", "voiceCorrelationQuality",
                  "satelliteKey", "duplicateOf", "duplicateDelayMs", "toolRounds", "continued")
        stage_keys = ("listening", "endOfUtteranceDetection", "sttFinalization", "speechRecognition", "haLocalIntent", "entityIndexRebuild", "initialContextBuild",
                      "toolSchemaPrep", "ttsStreaming", "phononFirstAudio", "satellitePlayback")
        def safe_row(row):
            value = {k: row[k] for k in fields if k in row and isinstance(row[k], (str, bool, int, float, type(None)))}
            feedback = row.get("feedback")
            if isinstance(feedback, dict) and isinstance(feedback.get("rating"), str):
                value["rating"] = feedback["rating"][:32]
                key = feedback.get("intendedKey")
                if isinstance(key, str) and len(key)==64 and all(c in "0123456789abcdef" for c in key):
                    value["intendedKey"] = key
            playback = row.get("playback")
            if isinstance(playback, dict):
                safe_playback = {k: playback[k] for k in (
                    "phase", "quality", "arbitrationOutcome", "reason", "errorStage",
                    "respondingObserved", "ttsObserved", "firstAudioObserved", "playbackStartObserved", "playbackFinishObserved",
                    "ttsToFirstAudioMs", "firstAudioToPlaybackStartMs", "playbackDurationMs",
                    "haLocalIntentMs", "haIndexRebuildMs", "haContextBuildMs", "haToolSchemaMs",
                    "audioEndpointReason", "audioListenMs", "audioEndpointLatencyMs",
                    "audioSmartTurnMs", "audioSpeakerGateMs", "audioGpuTseUsed",
                    "audioGpuTseSkipReason", "audioUpstreamSttMs",
                    "audioHasUnprocessedClip", "audioHasProcessedClip",
                    "audioSttBackend", "audioSmartTurnBackend",
                    "audioSmartTurnProbability", "audioSmartTurnEvaluations",
                    "audioPreviewStartOffsetMs", "audioPreviewElapsedMs", "audioPreviewAttempts",
                    "audioPreviewReused", "audioPreviewReason",
                ) if isinstance(playback.get(k), (str, bool, int, float))}
                safe_playback.update({k: playback[k] for k in _VOICE_TIMINGS if type(playback.get(k)) in (float, int)})
                safe_playback.update(_stt_selection(playback))
                pauses = playback.get("pauses")
                if isinstance(pauses, dict):
                    safe_playback["pauses"] = {k: pauses[k] for k in ("holds", "resumes", "timeouts", "desktopMisses")
                                               if type(pauses.get(k)) is int and pauses[k] >= 0}
                avail = playback.get("stageAvailability")
                if isinstance(avail, dict):
                    safe_avail = {k: avail[k] for k in stage_keys if avail.get(k) in ("measured", "unavailable")}
                    if safe_avail:
                        safe_playback["stageAvailability"] = safe_avail
                value["playback"] = safe_playback
            trace = row.get("sharedWarmup")
            if isinstance(trace, dict):
                value["sharedWarmup"] = {k: trace[k] for k in ("id", "stage", "gateWaitSeconds", "upstreamWaitSeconds", "loadSeconds", "elapsedSeconds", "finished")
                                         if k in trace and isinstance(trace[k], (str, bool, int, float, type(None)))}
            elec = row.get("localElectricityCost")
            if isinstance(elec, dict):
                value["localElectricityCost"] = {k: elec[k] for k in ("activeKwh", "wakeCooldownKwh", "totalKwh", "activeCost", "wakeCooldownCost", "totalCost", "currency", "attributionMode", "pendingAmortization")
                                                 if k in elec and isinstance(elec[k], (str, bool, int, float, type(None)))}
            handover = row.get("handover")
            if isinstance(handover, dict):
                value["handover"] = {k: handover[k] for k in ("mode", "localSeconds", "cloudSeconds", "cloudPenaltyPercent", "localAffinityBefore", "localAffinityAfter", "localAttempted", "cloudAttempted", "cloudCostUsd", "cloudOutcome", "localBackgroundWarmup", "localOutcome", "fallbackTrigger", "affinityDecision", "consecutiveLocalFailures", "localFirstProgressSeconds", "localPromptSeconds", "localGenerationSeconds", "localOutputTokens", "cloudFirstProgressSeconds", "localQueueSeconds", "localLoadSeconds", "localFirstByteSeconds", "localHttpStatus", "cloudFirstByteSeconds", "cloudOutputTokens", "cloudFirstContentSeconds", "cloudOutputWindowSeconds", "cloudReasoningTokens", "winnerSelectionBasis", "localFailureDetail", "localCancellationReason", "localPreparedBefore", "localPreparedAfter", "localCachedPromptTokens", "localInputTokens", "firstContentBudgetMilliseconds", "firstContentSampleCount", "selectedAtSeconds")
                                     if k in handover and isinstance(handover[k], (str, bool, int, float, type(None)))}
                for lane in ("localTimeline", "cloudTimeline"):
                    trace = handover.get(lane)
                    if isinstance(trace, dict):
                        value["handover"][lane] = {
                            k: trace[k] for k in ("start", "dispatch", "offer", "cancel", "end",
                                                  "queueStart", "queueEnd", "downstream")
                            if type(trace.get(k)) in (int, float) and trace[k] >= 0
                        }
            return value
        return {"requests": [safe_row(row) for row in result["requests"] if isinstance(row, dict)],
                "nextOffset": result.get("nextOffset") if type(result.get("nextOffset")) is int else None} | {
                    k: result[k] for k in ("displayCurrency", "usdToDisplay", "exchangeRateDate")
                    if k in result and isinstance(result[k], (str, int, float, type(None)))}

    async def history_content(self, request_id):
        doc = await self.request("/gateway/manage/history/" + self.deferred_id(request_id) + "/content")
        if not isinstance(doc, dict) or type(doc.get("hasContent")) is not bool:
            raise GatewayError("invalid_response")
        def bounded_text(value, limit):
            if value is not None and (not isinstance(value, str) or len(value) > limit):
                raise GatewayError("invalid_response")
            return value

        content = {"id": doc.get("id"), "hasContent": doc["hasContent"]}
        for key in ("promptText", "responseText"):
            content[key] = bounded_text(doc.get(key), 8250)
        for key, value_key in (("toolCalls", "arguments"), ("toolResults", "content")):
            entries = doc.get(key)
            if entries is None:
                continue
            if not isinstance(entries, list) or len(entries) > 16 or not all(isinstance(entry, dict) for entry in entries):
                raise GatewayError("invalid_response")
            content[key] = [
                {"name": bounded_text(entry.get("name"), 270),
                 "id": bounded_text(entry.get("id"), 270),
                 value_key: bounded_text(entry.get(value_key), 2062)}
                for entry in entries
            ]
        return content

    async def history_audio(self, request_id, variant):
        if variant not in ("unprocessed", "processed"):
            raise GatewayError("invalid_value")
        rid = self.deferred_id(request_id)
        headers = {"Authorization": f"Bearer {self._token}", "Accept": "audio/flac, audio/wav"}
        try:
            async with self.session.get(
                f"{self.url}/gateway/manage/history/{rid}/audio/{variant}",
                headers=headers,
                timeout=aiohttp.ClientTimeout(total=15),
                allow_redirects=False,
            ) as response:
                if response.status != 200:
                    raise GatewayError({400: "invalid_value", 401: "invalid_auth",
                                        403: "forbidden", 404: "not_found",
                                        503: "unavailable"}.get(response.status, "http_error"))
                ctype = (response.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
                if ctype not in ("audio/flac", "audio/wav"):
                    raise GatewayError("invalid_response")
                payload = await response.read()
                valid_magic = (ctype == "audio/flac" and payload[:4] == b"fLaC") or (ctype == "audio/wav" and payload[:4] == b"RIFF")
                if not 42 <= len(payload) <= 6 * 1024 * 1024 or not valid_magic:
                    raise GatewayError("invalid_response")
                import base64
                return {
                    "id": rid,
                    "variant": variant,
                    "contentType": ctype,
                    "bytes": len(payload),
                    "audioBase64": base64.b64encode(payload).decode("ascii"),
                }
        except (aiohttp.ClientError, asyncio.TimeoutError):
            raise GatewayError("cannot_connect") from None

    async def power_action(self, action, confirm=False):
        if not confirm or action not in DESKTOP_POWER_OPERATIONS:
            raise GatewayError("invalid_value")
        path = "wake" if action == "wake" else "manual/" + action.removeprefix("manual_") if action.startswith("manual_") else "restore/" + action
        return await self.request("/gateway/manage/power/" + path + "?confirm=true", method="POST")

    async def load_model(self, model, *, context=None, keep_alive_seconds=None, wake=False, unload_others=False, confirm=True):
        if not confirm or not isinstance(model, str) or not 1 <= len(model.strip()) <= 200:
            raise GatewayError("invalid_value")
        if context is not None and (type(context) is not int or not 128 <= context <= 65536):
            raise GatewayError("invalid_value")
        if keep_alive_seconds is not None and (type(keep_alive_seconds) is not int or not 1 <= keep_alive_seconds <= 86400):
            raise GatewayError("invalid_value")
        if type(wake) is not bool or type(unload_others) is not bool:
            raise GatewayError("invalid_value")
        data = {"model": model.strip(), "confirm": True, "wake": wake, "unloadOthers": unload_others}
        if context is not None:
            data["context"] = context
        if keep_alive_seconds is not None:
            data["keepAliveSeconds"] = keep_alive_seconds
        return await self.request("/gateway/manage/models/load", method="POST", data=data, timeout=120)

    async def unload_model(self, model=None, *, confirm=True):
        if not confirm:
            raise GatewayError("invalid_value")
        if model is not None:
            if not isinstance(model, str) or not 1 <= len(model.strip()) <= 200:
                raise GatewayError("invalid_value")
            model = model.strip()
        return await self.request("/gateway/manage/models/unload", method="POST", data={"model": model, "confirm": True}, timeout=35)

    async def delete_history(self, request_id=None, confirm=False):
        if not confirm:
            raise GatewayError("invalid_value")
        path = "/gateway/manage/history?confirm=true" if request_id is None else "/gateway/manage/history/" + self.deferred_id(request_id)
        return await self.request(path, method="DELETE")

    async def voice_runs(self, limit=50, offset=0, **filters):
        from urllib.parse import urlencode
        if type(limit) is not int or not 1 <= limit <= 200 or type(offset) is not int or not 0 <= offset <= 100000:
            raise GatewayError("invalid_value")
        query = {"limit": limit, "offset": offset}
        for key, value in filters.items():
            if key not in ("route", "outcome", "profile", "model") or not isinstance(value, str) or len(value) > 128:
                raise GatewayError("invalid_value")
            query[key] = value
        result = await self.request("/gateway/manage/voice/runs?" + urlencode(query))
        if not isinstance(result, dict) or not isinstance(result.get("runs"), list):
            raise GatewayError("invalid_response")
        run_fields = ("runKey", "satelliteKey", "sessionId", "runId", "groupKey", "phase", "quality", "profile",
                      "arbitrationOutcome", "reason", "errorStage", "pipelinePath", "language", "createdAt", "updatedAt",
                      "correlationQuality", "gatewayRequestId", "route", "actualModel", "modelDigest", "effectiveContext",
                      "contextSource", "coldLoad", "isContinuation", "hasTools", "toolRoundCount", "toolDurationSeconds",
                      "preparationOutcome", "wakeToListeningMs", *_VOICE_TIMINGS,
                      "intentEndToTtsStartMs", "ttsToFirstAudioMs", "firstAudioToPlaybackStartMs", "playbackDurationMs",
                      "haLocalIntentMs", "haIndexRebuildMs", "haContextBuildMs", "haToolSchemaMs",
                      "gatewayPreDispatchMs", "gatewayQueueWaitMs", "gatewayReadyWaitMs",
                      "gatewayLoadMs", "gatewayPromptEvalMs", "gatewayEvalMs", "gatewayFirstByteMs",
                      "gatewayFirstContentMs", "gatewayTotalMs", "inputTokens", "outputTokens", "promptCachedTokens",
                      "estimatedApiCostUsd", "gatewayOutcome",
                      "audioEndpointReason", "audioListenMs", "audioEndpointLatencyMs", "audioSmartTurnMs",
                      "audioSpeakerGateMs", "audioGpuTseUsed", "audioGpuTseSkipReason", "audioUpstreamSttMs",
                      "audioHasUnprocessedClip", "audioHasProcessedClip",
                      "audioSttBackend", "audioSmartTurnBackend",
                      "audioSmartTurnProbability", "audioSmartTurnEvaluations",
                      "audioPreviewStartOffsetMs", "audioPreviewElapsedMs", "audioPreviewAttempts",
                      "audioPreviewReused", "audioPreviewReason")
        safe_runs = [{k: row[k] for k in run_fields if k in row and isinstance(row[k], (str, bool, int, float, type(None)))}
                     | _stt_selection(row) for row in result["runs"] if isinstance(row, dict)]
        summary = result.get("summary") if isinstance(result.get("summary"), dict) else {}
        return {"runs": safe_runs,
                "nextOffset": result.get("nextOffset") if type(result.get("nextOffset")) is int else None,
                "summary": summary}

    async def delete_voice_runs(self, run_key=None, confirm=False):
        if not confirm and run_key is None:
            raise GatewayError("invalid_value")
        if run_key is not None:
            if not isinstance(run_key, str) or not 1 <= len(run_key) <= 256 or any(ord(c) < 32 for c in run_key):
                raise GatewayError("invalid_value")
            from urllib.parse import quote
            return await self.request("/gateway/manage/voice/runs/" + quote(run_key, safe=""), method="DELETE")
        return await self.request("/gateway/manage/voice/runs?confirm=true", method="DELETE")

    @staticmethod
    def deferred_metadata(value):
        if not isinstance(value, dict):
            raise GatewayError("invalid_response")
        keys = ("id", "model", "state", "createdAt", "notBefore", "deadline", "expiresAt", "startedAt", "finishedAt", "error", "privacy", "policy", "cloudEligibleAt", "cloudRetryAt", "winner", "cloudProfile", "finishReason")
        safe = {k: value[k] for k in keys if k in value and isinstance(value[k], (str, type(None)))}
        safe.update({k: value[k] for k in ("wakeAtDeadline", "localActive", "cloudActive", "localDone", "cloudDone") if type(value.get(k)) is bool})
        if type(value.get("preemptions")) is int:
            safe["preemptions"] = value["preemptions"]
        return safe

    @classmethod
    def deferred_summary(cls, value):
        if not isinstance(value, dict):
            return {}
        keys = ("healthy", "enabled", "capacity", "waiting", "running", "completed", "terminal")
        safe = {k: value[k] for k in keys if k in value and isinstance(value[k], (bool, int))}
        safe["jobs"] = [cls.deferred_metadata(v) for v in value.get("jobs", []) if isinstance(v, dict)] if isinstance(value.get("jobs"), list) else []
        return safe

    @staticmethod
    def deferred_id(value):
        try:
            return str(uuid.UUID(value))
        except (ValueError, TypeError, AttributeError):
            raise GatewayError("invalid_value") from None

    async def deferred_submit(self, prompt, system=None, wait_seconds=None, delay_seconds=0, job_id=None, *, policy=None, allow_cloud=False, wake_at_deadline=None, local_grace_seconds=None, hard_wait_seconds=None):
        data = {"prompt": prompt, "system": system, "waitSeconds": wait_seconds, "delaySeconds": delay_seconds,
                "id": self.deferred_id(job_id) if job_id is not None else str(uuid.uuid4())}
        if policy is not None or allow_cloud or wake_at_deadline is not None or local_grace_seconds is not None or hard_wait_seconds is not None:
            if policy not in ("eventually", "legacy") or type(allow_cloud) is not bool or (wake_at_deadline is not None and type(wake_at_deadline) is not bool) or (policy == "legacy" and (allow_cloud or wake_at_deadline is not None or local_grace_seconds is not None or hard_wait_seconds is not None)):
                raise GatewayError("invalid_value")
            data.update({"policy": policy, "allowCloud": allow_cloud, "wakeAtDeadline": wake_at_deadline,
                         "localGraceSeconds": local_grace_seconds, "hardWaitSeconds": hard_wait_seconds})
        return self.deferred_metadata(await self.request("/gateway/manage/deferred", method="POST", data=data))

    async def deferred_list(self):
        return self.deferred_summary(await self.request("/gateway/manage/deferred"))

    async def deferred_result(self, job_id):
        doc = await self.request("/gateway/manage/deferred/" + self.deferred_id(job_id))
        if not isinstance(doc, dict) or not isinstance(doc.get("job"), dict) or not isinstance(doc.get("result"), (str, type(None))):
            raise GatewayError("invalid_response")
        return {"job": self.deferred_metadata(doc["job"]), "result": doc.get("result")}

    async def deferred_mutate(self, job_id, action):
        path = "/gateway/manage/deferred/" + self.deferred_id(job_id)
        if action == "cancel":
            result = await self.request(path + "/cancel", method="POST")
            key = "cancelled"
        elif action == "delete":
            result = await self.request(path, method="DELETE")
            key = "deleted"
        else:
            raise GatewayError("invalid_value")
        if not isinstance(result, dict) or result.get(key) is not True:
            raise GatewayError("invalid_response")
        return {key: True}

    async def queue(self):
        doc = await self.request("/gateway/queue")
        if not isinstance(doc, dict) or type(doc.get("queue")) is not int or not isinstance(doc.get("waiting"), list):
            raise GatewayError("invalid_response")
        # Allowlist metadata fields, rather than storing arbitrary request objects in HA.
        fields = ("id", "endpoint", "priority", "effectivePriority", "stage", "enqueuedAt", "startedAt",
                  "waitSeconds", "profile", "allowCloud", "remainingLocalWaitSeconds", "privacy", "reason", "provider", "model")
        def entry(value):
            return {k: value[k] for k in fields if k in value and isinstance(value[k], (str, int, float, bool, type(None)))} if isinstance(value, dict) else None
        return {k: doc.get(k) for k in ("queue", "active", "queueLimit", "instantQueueReserve", "instantDisplacements", "instantRejections", "readyQueue", "displacedQueue", "instantRestorations", "durableQueue", "voiceHoldRemainingSeconds", "voiceSessionCount", "desktopWorkActive", "cloudActive", "localModelReady", "warmupStage")} | {
            "voicePreparation": {k: doc["voicePreparation"][k] for k in ("mode", "profile", "targetModel", "active", "lastOutcome", "lastReason", "lastAttemptUtc", "startedCount", "coalescedCount", "cancelledCount", "blockedCount") if k in doc["voicePreparation"] and isinstance(doc["voicePreparation"][k], (str, bool, int, type(None)))} if isinstance(doc.get("voicePreparation"), dict) else {},
            "sampledAt": doc.get("sampledAt") if isinstance(doc.get("sampledAt"), str) and
                (doc.get("activeRequest") or doc.get("cloudRequests")) else None,
            "activeRequest": entry(doc.get("activeRequest")),
            "waiting": [entry(v) for v in doc["waiting"] if isinstance(v, dict)],
            "cloudRequests": [entry(v) for v in (doc.get("cloudRequests") or []) if isinstance(v, dict)]}

    async def status(self):
        doc = await self.request("/gateway/status", timeout=70)
        if not isinstance(doc, dict) or type(doc.get("ollamaReachable")) is not bool:
            raise GatewayError("invalid_response")
        power = doc.get("power")
        fields = ("agentConfigured", "agentOnline", "agentLastSeenSeconds", "previousState", "wakeClaimed",
                  "safeToRestore", "inhibitionActive", "agentOllamaReachable", "transitionPending", "lastAction", "idleSeconds", "restoreBlockReason", "restoreEligibleAction", "restoreCountdownSeconds", "manualRestoreRequested", "manualPowerBlockReason", "ownershipState", "ownershipReason", "wakeId", "transitionId", "agentSafetyState", "agentSafetyReason", "agentRawSafeToRestore", "agentProtocolVersion", "agentVersion", "agentProtocolCompatibility")
        safe_power = {k: power[k] for k in fields if k in power and isinstance(power[k], (str, int, float, bool, type(None)))} if isinstance(power, dict) else {}
        # Only known aggregate fields; never retain arbitrary response bodies.
        usage = doc.get("usage")
        safe_usage = {}
        if isinstance(usage, dict):
            for k in ("healthy", "currency", "displayCurrency", "budgetCurrency", "utcDate", "utcMonth", "dailyBudgetReached", "monthlyBudgetReached"):
                if isinstance(usage.get(k), (str, bool)):
                    safe_usage[k] = usage[k]
            totals = ("attempts", "successes", "failures", "unknownCost", "inputTokens", "outputTokens", "knownCostUsd", "knownCostEur", "averageLatencySeconds",
                      "localActiveKwh", "localWakeCooldownKwh", "localTotalKwh", "localActiveCost", "localWakeCooldownCost", "localBasePriceShare", "localTotalCost", "localCostCurrency")
            def safe_total(value):
                return {k: value[k] for k in totals if k in value and isinstance(value[k], (str, int, float, type(None)))} if isinstance(value, dict) else {}
            for period in ("today", "month"):
                value = usage.get(period)
                if not isinstance(value, dict):
                    continue
                models = value.get("models", [])
                safe_usage[period] = {"local": safe_total(value.get("local")), "cloud": safe_total(value.get("cloud")),
                    "models": [{"provider": m["provider"], "model": m["model"], "usage": safe_total(m.get("usage"))}
                        for m in models if isinstance(m, dict) and isinstance(m.get("provider"), str) and isinstance(m.get("model"), str)] if isinstance(models, list) else [],
                    "fallbackReasons": {k: v for k, v in value.get("fallbackReasons", {}).items() if isinstance(v, int)} if isinstance(value.get("fallbackReasons"), dict) else {}}
        def fields(value, names):
            return {k: value[k] for k in names if k in value and isinstance(value[k], (str, int, float, bool, type(None)))} if isinstance(value, dict) else {}
        pricing = doc.get("pricing")
        safe_pricing = {}
        if isinstance(pricing, dict):
            safe_pricing = fields(pricing, ("enabled",))
            safe_pricing["sources"] = [fields(v, ("source", "lastSuccess", "lastAttempt", "error")) for v in pricing.get("sources", []) if isinstance(v, dict)] if isinstance(pricing.get("sources"), list) else []
            safe_pricing["models"] = [fields(v, ("provider", "model")) | {"quote": fields(v.get("quote"), ("input", "output", "source", "fetchedAt", "stale")), "displayQuote": fields(v.get("displayQuote"), ("input", "output", "currency"))} for v in pricing.get("models", []) if isinstance(v, dict)] if isinstance(pricing.get("models"), list) else []
        deployment = fields(doc.get("deployment"), ("maintenanceActive", "maintenanceRemainingSeconds", "deploymentActive", "deploymentRemainingSeconds", "installedVersion", "availableVersion", "failedVersion", "updateState", "lastCheckUtc", "checkRequested", "windowsUpdateActive", "windowsInstalledVersion", "windowsTargetVersion", "windowsUpdateState", "windowsLastCheckUtc", "windowsCheckRequested", "windowsLastVerifiedVersion", "windowsCertificateFingerprint", "windowsCertificateExpiry", "linuxLastVerifiedVersion", "linuxCertificateFingerprint", "linuxCertificateExpiry", "windowsUpdaterRuntimeVersion", "windowsFailureStage"))
        raw_events = doc.get("deployment", {}).get("updateEvents", []) if isinstance(doc.get("deployment"), dict) else []
        deployment["updateEvents"] = [fields(v, ("timestamp", "component", "state", "version")) for v in raw_events[:100] if isinstance(v, dict)] if isinstance(raw_events, list) else []
        runner_ctx = fields(doc.get("runnerContext"), ("requestedContext", "effectiveContext", "contextSource", "contextVerified", "loadedContext", "learnedContext", "warmingContext", "warmingModel", "contextChanges", "preparationLoads", "lastLoadReason", "compatible", "preparationActive", "sharedPreparationJoins", "incompatiblePreparationWaits", "lastPreparationDecision"))
        raw_models = doc.get("runnerContext", {}).get("models", []) if isinstance(doc.get("runnerContext"), dict) else []
        if isinstance(raw_models, list):
            runner_ctx["models"] = [fields(m, ("model", "ready", "loadedContext", "loadedDigest", "learnedContext", "warming", "warmupStage", "lastLoadReason", "residencyEpoch", "confirmedUnloaded")) for m in raw_models[:32] if isinstance(m, dict)]
        model_health = fields(doc.get("modelHealth"), ("activeModelMissing", "jobFailed", "inventoryFresh"))
        if isinstance(doc.get("modelHealth"), dict) and isinstance(doc["modelHealth"].get("missingOverrideModels"), list):
            model_health["missingOverrideModels"] = [m for m in doc["modelHealth"]["missingOverrideModels"][:32] if isinstance(m, str)]
        raw_local_models = doc.get("localModels")
        local_models = [fields(m, ("id", "running", "vramBytes", "loadedContext")) for m in raw_local_models[:64] if isinstance(m, dict) and isinstance(m.get("id"), str)] if isinstance(raw_local_models, list) else []
        voice_prep = fields(doc.get("voicePreparation"), ("mode", "profile", "targetModel", "active", "lastOutcome", "lastReason", "lastAttemptUtc", "startedCount", "coalescedCount", "cancelledCount", "blockedCount"))
        if isinstance(doc.get("voicePrefill"), dict):
            voice_prep["prefill"] = fields(doc["voicePrefill"], ("outcome", "tokens", "active"))
        raw_vt = doc.get("voiceTelemetry")
        voice_telemetry = fields(raw_vt, ("totalRuns", "warmRuns", "coldRuns", "unknownWarmthRuns", "localRuns", "cloudRuns", "nativeFastPathRuns", "suppressedOrRejectedRuns", "failedRuns", "totalEstimatedCostUsd")) if isinstance(raw_vt, dict) else {}
        voice_telemetry.update(voice_timing_summary(raw_vt))
        audio = fields(doc.get("audio"), ("pipelineEnabled", "gpuTseActive", "gpuTseSkipReason", "lastEndpointReason", "lastEndpointLatencyMs", "lastTurnUtc", "modelsReady", "modelsTotal", "desktopSttReady", "lastSttBackend", "lastSmartTurnBackend", "desktopSmartTurnReady", "desktopSttModel", "desktopSttGpuLoaded"))
        raw_dp = doc.get("desktopProtection")
        desktop_protection = fields(raw_dp, ("state", "blockLocal", "externalPercent", "managedOllamaPercent", "unidentifiedPercent", "protectedPercent", "attributionVersion", "ageSeconds", "reason", "vramTotalBytes", "vramUsedBytes", "ramTotalBytes", "ramUsedBytes"))
        if isinstance(raw_dp, dict) and isinstance(raw_dp.get("memoryBreakdown"), dict):
            desktop_protection["memoryBreakdown"] = fields(raw_dp["memoryBreakdown"], ("llmRamBytes", "llmVramBytes", "audioRamBytes", "audioVramBytes", "agentRamBytes", "agentVramBytes"))
        return {k: doc.get(k) for k in ("ollamaReachable", "assistContextV1", "voiceLocalAcknowledgements", "cloudEnabled", "inferenceAuthRequired", "desktopWorkActive", "voiceSessionCount", "voiceHoldRemainingSeconds")} | {"cancellationEvidence": fields(doc.get("cancellationEvidence"), ("state", "elapsedSeconds", "idleSamples")), "exchangeRate": fields(doc.get("exchangeRate"), ("displayCurrency", "usdToDisplay", "usdToEur", "source", "fixingDate", "fetchedAt", "stale")), "electricity": fields(doc.get("electricity"), ("configured", "pricePerKwh", "basePriceMonthly", "desktopPowerWatts", "desktopEnergyKwh", "houseDailyEnergyKwh", "currency", "psuEfficiencyPercent", "gpuPowerWatts", "idleGpuBaselineWatts", "activeWakeSession", "activeWakeTurns", "updatedAt")), "runnerContext": runner_ctx, "gamingEviction": fields(doc.get("gamingEviction"), ("state", "evictedCount", "model", "reason")), "power": safe_power, "usage": safe_usage, "pricing": safe_pricing, "deployment": deployment, "deferred": self.deferred_summary(doc.get("deferred")), "modelHealth": model_health, "localModels": local_models, "voicePreparation": voice_prep, "voiceTelemetry": voice_telemetry, "audio": audio, "desktopProtection": desktop_protection}
