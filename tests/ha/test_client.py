"""Standalone aiohttp contract regression tests; no HA installation required."""
import asyncio
import copy
import importlib
import pathlib
import sys
import types
import unittest
import uuid
from aiohttp import web, ClientSession

ROOT = pathlib.Path(__file__).resolve().parents[2]
# Import pure modules without executing the integration __init__ (requires HA).
pkg = types.ModuleType("gateway_test")
pkg.__path__ = [str(ROOT / "custom_components/local_first_ai_gateway")]
sys.modules[pkg.__name__] = pkg
api_module = importlib.import_module("gateway_test.api")
ops = importlib.import_module("gateway_test.settings_ops")
GatewayApi, GatewayError = api_module.GatewayApi, api_module.GatewayError


def example():
    return {"revision": 0, "settings": {"queueLimit": 16, "providers": [
        {"id": "p", "endpoint": "https://example.invalid/v1/chat/completions", "apiKey": "mock-private-key", "enabled": True,
         "concurrency": 2, "models": [{"id": "a", "model": "model-a", "enabled": True}, {"id": "b", "model": "model-b", "enabled": True}]}],
        "profiles": {"instant": {"priority": "interactive", "allowCloud": True, "modelOrder": ["p/a"]},
                     "private": {"priority": "background", "allowCloud": False, "modelOrder": []}}}, "configuredKeys": ["p"]}


class CloudEditorTests(unittest.TestCase):
    def setUp(self):
        self.editor = importlib.import_module("gateway_test.cloud_editor")
        self.doc = example()
        self.settings = self.doc["settings"]
        self.p = self.settings["providers"][0]

    def apply(self, operation, provider="p", model_id=None, **fields):
        data = {"operation": operation, "provider_id": provider, "fields": fields}
        if model_id is not None:
            data["model_id"] = model_id
        self.editor.edit_cloud_target(self.settings, data, self.doc["configuredKeys"])

    def test_create_update_remove_and_preserve_unedited_fields(self):
        self.apply("add_provider", "new", endpoint="https://example.invalid/chat", daily_budget_cents=500)
        created = self.settings["providers"][1]
        self.assertFalse(created["enabled"])
        self.assertIsNone(created["apiKey"])
        self.apply("edit_provider", "new", concurrency=8, monthly_budget_cents=900)
        self.assertEqual(created["dailyBudgetCents"], 500)
        self.apply("add_model", "new", "one", **{
            "model": "one:v2", "supports_tools": True, "supports_json": False, "supports_stream_usage": False,
            "reasoning_effort": "high", "max_completion_tokens": 400, "temperature": 0.1,
            "input_usd_per_million": 0, "output_usd_per_million": 0.25,
        })
        model = created["models"][0]
        self.assertFalse(model["supportsStreamUsage"])
        self.assertEqual(model["maxCompletionTokens"], 400)
        self.assertEqual(model["inputUsdPerMillion"], 0)
        self.apply("edit_model", "new", "one", temperature=None, supports_tools=False)
        self.assertIsNone(model["temperature"])
        self.assertEqual(model["outputUsdPerMillion"], 0.25)
        self.apply("remove_model", "new", "one")
        self.assertFalse(created["models"])
        self.apply("remove_provider", "new")
        self.assertEqual(self.settings["providers"], [self.p])
        self.apply("edit_provider", enabled=False)
        self.assertEqual(self.p["apiKey"], "mock-private-key")
        self.assertEqual(len(self.p["models"]), 2)

    def test_reject_unsafe_edits_and_references(self):
        original = copy.deepcopy(self.settings)
        for op, args in (
            ("add_provider", {"endpoint": "https://example.invalid"}),
            ("remove_provider", {}),
            ("remove_model", {"model_id": "a"}),
            ("edit_provider", {"endpoint": "https://another.invalid"}),
            ("edit_provider", {"apiKey": "replacement"}),
            ("edit_provider", {"concurrency": True}),
            ("edit_model", {"model_id": "a", "supports_streaming": "true"}),
            ("edit_model", {"model_id": "a", "temperature": float("nan")}),
            ("edit_model", {"model_id": "a", "max_completion_tokens": 0}),
            ("edit_model", {"model_id": "a", "input_usd_per_million": -1}),
            ("edit_model", {"model_id": "a", "id": "renamed"}),
            ("edit_model", {"model_id": "a", "daily_budget_cents": 10_000_001}),
        ):
            with self.subTest(op=op, args=args), self.assertRaises(api_module.GatewayError):
                self.apply(op, **args)
            self.assertEqual(self.settings, original)

    def test_redact_and_reject_credentials_in_endpoint(self):
        for endpoint in ("https://user:pass@host.test", "https://host.test/?api_key=secret",
                         "http://host.test", "https://host.test/#secret", "https://host.test:bad"):
            with self.assertRaises(api_module.GatewayError):
                self.apply("add_provider", "new", endpoint=endpoint)
            self.p["endpoint"] = endpoint
            public = {"providers": [{"models": [{}, {}]}]}
            result = self.editor.editor_configuration(self.doc, public)
            self.assertIsNone(result["providers"][0]["endpoint"])
            self.assertNotIn("apiKey", str(result))
            self.assertNotIn("mock-private-key", str(result))


class SnapshotTests(unittest.IsolatedAsyncioTestCase):
    async def test_retention_and_restore(self):
        from entity_inventory import setting_specs
        from unittest.mock import AsyncMock
        # A previous HA build saved this key before the VoxLock labels changed.
        module = importlib.import_module("gateway_test.snapshots")
        from types import SimpleNamespace
        audio = {"audioGpuTseTimeoutMs": 150, "performanceRetentionDays": 90}
        controls = [SimpleNamespace(key="audio_voxlock_timeout_ms", path=("audioGpuTseTimeoutMs",), kind="number", minimum=30, maximum=1000),
                    SimpleNamespace(key="performance_retention_days", path=("performanceRetentionDays",), kind="number", minimum=0, maximum=730)]
        module.restore(audio, controls, {"values": {"audio_gpu_tse_timeout_ms": 240}, "orders": {}})
        self.assertEqual(audio["audioGpuTseTimeoutMs"], 240)
        ops.apply_pipeline_changes(audio, controls, {"performance_retention_days": 0})
        self.assertEqual(audio["performanceRetentionDays"], 0)
        with self.assertRaises(ops.GatewayError):
            ops.apply_pipeline_changes(audio, controls, {"performance_retention_days": 731})
        specs = setting_specs()
        state = {}

        async def write(data):
            state.update(copy.deepcopy(data))

        store = types.SimpleNamespace(async_load=AsyncMock(side_effect=lambda: copy.deepcopy(state)),
                                      async_save=AsyncMock(side_effect=write))
        snapshots = module.Snapshots(store, specs)
        doc = example()
        settings = doc["settings"]
        settings["historyContentEnabled"] = True
        await snapshots.save(doc, "Gaming")
        with self.assertRaisesRegex(GatewayError, "duplicate_name"):
            await snapshots.save(doc, " gaming ")
        for revision in range(25):
            doc["revision"] = revision
            await snapshots.save(doc)
        await snapshots.save(doc)
        records = await snapshots.records()
        self.assertEqual(len(records), 21)
        self.assertEqual(records[0]["revision"], 24)
        self.assertEqual(records[-1]["name"], "Gaming")
        self.assertNotIn("mock-private-key", str(records))
        self.assertNotIn("example.invalid", str(records))
        self.assertNotIn("history_content_enabled", str(records))
        settings["historyContentEnabled"] = False
        settings["queueLimit"] = 5
        settings["providers"][0]["apiKey"] = "replacement"
        ops.update_field(settings, ("profiles", "instant", "allowCloud"), False)
        module.restore(settings, specs, records[-1]["data"])
        self.assertEqual(settings["queueLimit"], 16)
        self.assertEqual(settings["profiles"]["instant"]["modelOrder"], ["p/a"])
        self.assertFalse(settings["historyContentEnabled"])
        self.assertEqual(settings["providers"][0]["apiKey"], "replacement")
        settings["profiles"]["instant"]["modelOrder"] = []
        settings["providers"] = []
        with self.assertRaisesRegex(GatewayError, "invalid_order"):
            module.restore(settings, specs, records[-1]["data"])
        for i in range(9):
            await snapshots.save(doc, str(i))
        with self.assertRaisesRegex(GatewayError, "snapshot_limit"):
            await snapshots.save(doc, "Overflow")


class PipelineTests(unittest.TestCase):
    def test_typed_settings_only(self):
        from entity_inventory import setting_specs
        specs = setting_specs()
        settings = {"cloudTimeoutSeconds": 90, "profiles": {"voice": {"allowCloud": True, "modelOrder": ["p/model"]}}}
        ops.apply_pipeline_changes(settings, specs, {"cloud_timeout_seconds": 100, "voice_allow_cloud": False})
        self.assertEqual(settings["cloudTimeoutSeconds"], 100)
        self.assertEqual(settings["profiles"]["voice"], {"allowCloud": False, "modelOrder": []})
        settings.update(historyRetentionDays=30, historyMaxRows=20000)
        ops.apply_pipeline_changes(settings, specs, {"history_retention_days": 45, "history_max_rows": 30000})
        self.assertEqual((settings["historyRetentionDays"], settings["historyMaxRows"]), (45, 30000))
        for patch in ({"providers": "bad"}, {"history_content_enabled": True}, {"cloud_timeout_seconds": True},
                      {"cloud_timeout_seconds": 0}, {"voice_allow_cloud": "false"}, {"voice_priority": "normal"}):
            with self.assertRaises(GatewayError):
                ops.apply_pipeline_changes(settings, specs, patch)


class TerminalEventsTests(unittest.TestCase):
    def test_terminal_transition_and_privacy(self):
        tracker = importlib.import_module("gateway_test.deferred_events").DeferredTerminalEvents("entry-1")
        old, pending, unseen = (str(uuid.uuid4()) for _ in range(3))
        def snapshot(*jobs, healthy=True):
            return {"deferred": {"healthy": healthy, "jobs": list(jobs)}}
        def job(id, state):
            return {"id": id, "state": state, "finishedAt": "2026-12-08T15:00:00Z", "winner": "local", "prompt": "secret", "result": "secret"}
        self.assertEqual(tracker.observe(snapshot(job(old, "completed"), job(pending, "waiting"))), [])
        self.assertEqual(tracker.observe(snapshot(healthy=False)), [])
        completed = snapshot(job(old, "completed"), job(pending, "completed"), job(unseen, "expired"))
        events = tracker.observe(completed)
        self.assertEqual([e["job_id"] for e in events], [pending, unseen])
        self.assertEqual(set(events[0]), {"config_entry_id", "job_id", "state", "finished_at", "winner"})
        self.assertEqual(tracker.observe(completed), [])
        self.assertEqual(tracker.observe(snapshot(healthy=False)), [])
        self.assertEqual(tracker.observe(completed), [])


class ClientTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.doc = example()
        self.last = None
        self.busy = False
        self.redirect = False
        self.leaked = False
        self.actions = []
        self.app = web.Application()
        self.app.router.add_route("*", "/gateway/manage/settings", self.manage)
        self.app.router.add_get("/gateway/queue", self.queue)
        self.app.router.add_get("/gateway/status", self.status)
        self.app.router.add_get("/redirect", self.redirect_target)
        self.app.router.add_route("*", "/gateway/manage/history", self.history)
        self.app.router.add_route("*", "/gateway/manage/history/{request_id}", self.history)
        self.app.router.add_get("/gateway/manage/history/{request_id}/content", self.history_content)
        self.app.router.add_route("*", "/gateway/manage/deferred", self.deferred)
        self.app.router.add_route("*", "/gateway/manage/deferred/{job_id}", self.deferred)
        self.app.router.add_post("/gateway/manage/deferred/{job_id}/cancel", self.deferred)
        self.app.router.add_post("/gateway/manage/{action:.*}", self.action)
        self.runner = web.AppRunner(self.app)
        await self.runner.setup()
        self.site = web.TCPSite(self.runner, "127.0.0.1", 0)
        await self.site.start()
        self.session = ClientSession()
        self.client = GatewayApi(self.session, f"http://127.0.0.1:{self.runner.addresses[0][1]}", "test-token")

    async def asyncTearDown(self):
        await self.session.close()
        await self.runner.cleanup()

    async def manage(self, request):
        if self.redirect:
            raise web.HTTPFound("/redirect")
        if request.headers.get("Authorization") != "Bearer test-token":
            return web.json_response({"error": "do not disclose secret body"}, status=401)
        if request.method == "PUT":
            self.last = await request.json()
            if self.busy or self.last["revision"] != self.doc["revision"]:
                return web.json_response({"error": "busy or stale"}, status=409)
            if set(self.last) != {"revision", "settings"}:
                return web.json_response({}, status=400)
            self.doc["revision"] += 1
            self.doc["settings"] = self.last["settings"]
        return web.json_response(self.doc)

    async def history(self, request):
        self.assertEqual(request.headers.get("Authorization"), "Bearer test-token")
        self.last = dict(request.query)
        if request.method == "DELETE":
            return web.json_response({"deleted": 1})
        return web.json_response({"requests": [{"id": "test", "satelliteKey": "sat", "toolRounds": 2, "preambleSuppressed": True, "unexecutedPromiseDetected": True, "readOnlyNudgeAttempted": True, "readOnlyNudgeRecovered": True, "playback": {"phase": "idle", "pauses": {"holds": 1, "resumes": 1, "secret": "private", "timeouts": -1}, "secret": "private", "playbackDurationMs": 420, "listeningToProcessingMs": 2345, "speechEndToSttFinalMs": 0, "vadSilenceTargetMs": 700, "haIndexRebuildMs": 0.5, "haContextBuildMs": 1.2, "haToolSchemaMs": 0.3, "stageAvailability": {"endOfUtteranceDetection": "unavailable", "entityIndexRebuild": "measured", "haLocalIntent": "unavailable", "secretStage": "measured", "phononFirstAudio": "bad"}}, "route": "cloud", "estimatedApiCostUsd": 0.001, "prompt": "secret prompt", "toolResults": [{"content": "secret tool result"}], "conversationAttribution": "inferred", "queueWaitSeconds": 0.25, "handover": {"mode": "speculative", "localAffinityAfter": True, "cloudCostUsd": 0.001, "fallbackTrigger": "first_content_timeout", "affinityDecision": "retained_after_cloud_win", "localFirstProgressSeconds": 0.21, "firstContentBudgetMilliseconds": 6000, "firstContentSampleCount": 3, "localCachedPromptTokens": 80, "localInputTokens": 100, "localPreparedAfter": True, "localFailureDetail": "context_overflow", "localCancellationReason": "new_inference", "localTimeline": {"start": 0.1, "end": 0.6, "cancel": -3, "prompt": "sensitive"}, "selectedAtSeconds": 0.5, "secret": "do not retain"}, "sharedWarmup": {"id": "warm", "stage": "ready", "loadSeconds": 3.2, "private": "do not retain"}}], "nextOffset": 5, "displayCurrency": "EUR", "usdToDisplay": 0.8, "exchangeRateDate": "2026-12-08"})

    async def history_content(self, request):
        self.assertEqual(request.headers.get("Authorization"), "Bearer test-token")
        return web.json_response({"id": request.match_info["request_id"], "hasContent": True, "promptText": "retained prompt", "responseText": "retained response", "extra": "redacted",
                                  "toolCalls": [{"name": "read_test", "id": "test-call", "arguments": "{}", "extra": "redacted"}],
                                  "toolResults": [{"name": "read_test", "id": None, "content": "retained result"}]})

    async def deferred(self, request):
        self.assertEqual(request.headers.get("Authorization"), "Bearer test-token")
        job_id = request.match_info.get("job_id")
        if job_id is None and request.method == "POST":
            self.last = await request.json()
            return web.json_response({"id": self.last["id"], "state": "waiting", "privacy": "cloud-allowed" if self.last.get("allowCloud") else "local-only", "policy": self.last.get("policy", "eventually"), "cloudEligibleAt": "2026-12-08T15:00:00Z", "cloudActive": False, "preemptions": 1, "prompt": "never retain"})
        if job_id is None:
            return web.json_response({"waiting": 1, "jobs": [{"id": "test", "state": "waiting", "result": "secret result"}]})
        if request.method == "DELETE":
            return web.json_response({"deleted": True})
        if request.path.endswith("/cancel"):
            return web.json_response({"cancelled": True})
        return web.json_response({"job": {"id": job_id, "state": "completed", "prompt": "secret prompt"}, "result": "private answer"})

    async def action(self, request):
        self.assertEqual(request.headers.get("Authorization"), "Bearer test-token")
        if self.busy and request.match_info["action"].startswith("power/"):
            return web.json_response({"reason": "gateway_busy_or_maintenance", "error": "private details must not be exposed"}, status=409)
        self.actions.append(request.match_info["action"])
        self.last_power_query = request.query.get("confirm")
        return web.json_response({"ok": True})

    async def queue(self, request):
        self.assertNotIn("Authorization", request.headers)
        return web.json_response({"queue": 1, "queueLimit": 16, "active": True, "localModelReady": True,
                                  "warmupStage": "ready", "cloudActive": 0, "cloudRequests": [], "activeRequest": None,
                                  "instantQueueReserve": 3, "instantDisplacements": 4, "instantRejections": 1,
                                  "readyQueue": 0, "displacedQueue": 1, "instantRestorations": 3, "voiceHoldRemainingSeconds": 12.5,
                                  "waiting": [{"id": "test", "profile": "private", "allowCloud": False, "stage": "displaced_waiting", "prompt": "secret prompt"}]})

    async def status(self, request):
        self.assertNotIn("Authorization", request.headers)
        return web.json_response({"ollamaReachable": False, "cloudEnabled": True, "usage": {
            "healthy": True, "currency": "USD", "dailyBudgetReached": False, "today": {
                "local": {"attempts": 2}, "cloud": {"knownCostUsd": 0.02, "unknownCost": 1, "prompt": "secret prompt"},
                "models": [{"provider": "p", "model": "a", "usage": {"knownCostUsd": 0.02}, "apiKey": "hidden"}],
                "fallbackReasons": {"model_not_ready": 1}}, "month": {"cloud": {"knownCostUsd": 0.02}}},
            "pricing": {"enabled": True, "sources": [{"source": "litellm", "lastSuccess": "2026-12-01T00:00:00Z", "secret": "hidden"}],
                        "models": [{"provider": "p", "model": "a", "quote": {"input": 1, "output": 2, "source": "litellm", "stale": False, "secret": "hidden"}}]},
            "deployment": {"maintenanceActive": True, "installedVersion": "v0.8.0", "windowsInstalledVersion": "v1.2.0", "windowsTargetVersion": "v1.2.1", "windowsUpdateState": "installing", "windowsUpdateActive": True, "windowsLastCheckUtc": "2026-12-07T18:00:00Z", "windowsUpdaterRuntimeVersion": "v1.3.1", "updateEvents": [{"component": "windows", "state": "installed", "secret": "hidden"}], "reservationId": "hidden", "secret": "hidden"},
            "voiceTelemetry": {"percentiles": {"speechEndToSttFinalMs": {"count": 5, "p50": 0, "p95": 803, "secret": "hidden"}, "secret": {}},
                               "missingStageCounts": {"vadSpeechEnd": 2, "lastSpeech": 5, "secret": "hidden"}},
            "runnerContext": {"requestedContext": None, "effectiveContext": 16384, "contextSource": "learned", "contextVerified": True, "loadedContext": 16384, "sharedPreparationJoins": 2, "incompatiblePreparationWaits": 1, "lastPreparationDecision": "joined_compatible", "private": "hidden"},
            "desktopProtection": {"state": "gateway_busy", "blockLocal": False, "externalPercent": 5, "managedOllamaPercent": 95, "unidentifiedPercent": 2, "protectedPercent": 7, "attributionVersion": 2, "ageSeconds": 1.5, "vramTotalBytes": 16000, "vramUsedBytes": 10000, "ramTotalBytes": 68719476736, "ramUsedBytes": 34359738368, "memoryBreakdown": {"llmRamBytes": 12000000000, "llmVramBytes": 8000, "audioRamBytes": 2000000000, "audioVramBytes": 1000, "agentRamBytes": 150000000, "agentVramBytes": 0, "secretProcess": "private.exe"}, "processNames": ["private.exe"]},
            "deferred": {"waiting": 1, "healthy": True, "jobs": [{"id": "test", "state": "waiting", "prompt": "hidden", "result": "hidden"}]}})

    async def redirect_target(self, request):
        self.leaked = True
        return web.json_response(self.doc)

    async def test_redact_and_revision(self):
        doc = await self.client.settings()
        self.assertIsNone(doc["settings"]["providers"][0]["apiKey"])
        self.assertEqual(doc["configuredKeys"], ["p"])
        doc["settings"]["queueLimit"] = 24
        updated = await self.client.replace(doc["revision"], doc["settings"])
        self.assertEqual(updated["revision"], 1)
        self.assertEqual(updated["settings"]["queueLimit"], 24)
        self.assertIsNone(self.last["settings"]["providers"][0]["apiKey"])
        self.assertEqual(set(self.last), {"revision", "settings"})
        with self.assertRaisesRegex(GatewayError, "conflict"):
            await self.client.replace(0, doc["settings"])

    async def test_write_only_credential_replacement(self):
        doc = await self.client.settings()
        doc["settings"]["providers"][0]["apiKey"] = "replacement"
        updated = await self.client.replace(0, doc["settings"])
        self.assertEqual(self.last["settings"]["providers"][0]["apiKey"], "replacement")
        self.assertIsNone(updated["settings"]["providers"][0]["apiKey"])

    async def test_busy_and_auth(self):
        doc = await self.client.settings()
        self.busy = True
        with self.assertRaisesRegex(GatewayError, "conflict"):
            await self.client.replace(0, doc["settings"])
        client = GatewayApi(self.session, self.client.url, "invalid")
        with self.assertRaisesRegex(GatewayError, "invalid_auth"):
            await client.settings()

    async def test_queue_metadata(self):
        queue = await self.client.queue()
        self.assertNotIn("prompt", queue["waiting"][0])
        self.assertIs(queue["waiting"][0]["allowCloud"], False)
        self.assertEqual((queue["instantQueueReserve"], queue["instantDisplacements"], queue["instantRejections"]), (3, 4, 1))
        self.assertEqual((queue["readyQueue"], queue["displacedQueue"], queue["instantRestorations"]), (0, 1, 3))
        self.assertEqual(queue["waiting"][0]["stage"], "displaced_waiting")
        self.assertEqual(queue["voiceHoldRemainingSeconds"], 12.5)
        self.assertFalse((await self.client.status())["ollamaReachable"])

    async def test_usage_metadata(self):
        usage = (await self.client.status())["usage"]
        self.assertEqual(usage["today"]["cloud"]["knownCostUsd"], 0.02)
        self.assertEqual(usage["today"]["cloud"]["unknownCost"], 1)
        self.assertNotIn("prompt", usage["today"]["cloud"])
        self.assertNotIn("apiKey", usage["today"]["models"][0])
        self.assertFalse(usage["dailyBudgetReached"])

    async def test_management_actions(self):
        request_id = str(uuid.uuid4())
        await self.client.queue_action(request_id, "interactive")
        await self.client.queue_action(request_id, "cancel")
        await self.client.manage_action("clear_queue")
        await self.client.manage_action("refresh_prices")
        await self.client.manage_action("check_update")
        await self.client.manage_action("check_windows_update")
        self.assertEqual(self.actions, [f"queue/{request_id}/priority/interactive", f"queue/{request_id}/cancel", "queue/clear", "pricing/refresh", "deployment/check", "windows-update/check"])
        for call in (lambda: self.client.queue_action("../settings", "cancel"), lambda: self.client.queue_action(request_id, "local-only"), lambda: self.client.manage_action("../settings")):
            with self.assertRaisesRegex(GatewayError, "invalid_value"):
                await call()
        self.assertEqual(len(self.actions), 6)

    async def test_pricing_and_deployment_metadata(self):
        status = await self.client.status()
        self.assertEqual(status["voiceTelemetry"]["percentiles"], {"speechEndToSttFinalMs": {"count": 5, "p50": 0, "p95": 803}})
        self.assertEqual(status["voiceTelemetry"]["missingStageCounts"], {"vadSpeechEnd": 2, "lastSpeech": 5})
        self.assertEqual(status["pricing"]["models"][0]["quote"]["input"], 1)
        self.assertEqual(status["pricing"]["sources"][0]["source"], "litellm")
        self.assertTrue(status["deployment"]["maintenanceActive"])
        self.assertEqual(status["deployment"]["installedVersion"], "v0.8.0")
        self.assertEqual(status["deployment"]["windowsInstalledVersion"], "v1.2.0")
        self.assertTrue(status["deployment"]["windowsUpdateActive"])
        self.assertEqual(status["deployment"]["windowsUpdateState"], "installing")
        self.assertEqual(status["deployment"]["windowsUpdaterRuntimeVersion"], "v1.3.1")
        self.assertEqual(status["deployment"]["updateEvents"], [{"component":"windows","state":"installed"}])
        self.assertNotIn("reservationId", status["deployment"])
        self.assertNotIn("secret", repr(status))

    async def test_voice_diagnostics_export_only_numeric_timings(self):
        diagnostics = importlib.import_module("gateway_test.diagnostics")
        runtime = types.SimpleNamespace(
            status=types.SimpleNamespace(last_update_success=True, data={"voiceTelemetry": {
                "percentiles": {"speechEndToSttFinalMs": {"p50": 0, "p95": 504, "p90": "secret", "text": "secret"}},
                "missingStageCounts": {"firstAudio": 9, "secret": "secret"}, "runs": ["secret"],
            }}),
            voice_sessions=types.SimpleNamespace(diagnostics_snapshot=lambda: {}),
        )
        result = await diagnostics.async_get_config_entry_diagnostics(None, types.SimpleNamespace(runtime_data=runtime))
        self.assertEqual(result["voice_timing"], {
            "percentiles": {"speechEndToSttFinalMs": {"p50": 0, "p95": 504}},
            "missingStageCounts": {"firstAudio": 9},
        })
        self.assertNotIn("secret", repr(result))

    async def test_runner_context_provenance(self):
        runner = (await self.client.status())["runnerContext"]
        self.assertIsNone(runner["requestedContext"])
        self.assertEqual(runner["effectiveContext"], 16384)
        self.assertEqual(runner["contextSource"], "learned")
        self.assertTrue(runner["contextVerified"])
        self.assertEqual(runner["sharedPreparationJoins"], 2)
        self.assertEqual(runner["incompatiblePreparationWaits"], 1)
        self.assertEqual(runner["lastPreparationDecision"], "joined_compatible")
        self.assertNotIn("private", runner)

    async def test_gpu_attribution_metadata(self):
        protection = (await self.client.status())["desktopProtection"]
        self.assertEqual(protection["state"], "gateway_busy")
        self.assertEqual(protection["managedOllamaPercent"], 95)
        self.assertEqual((protection["unidentifiedPercent"], protection["protectedPercent"], protection["attributionVersion"]), (2, 7, 2))
        self.assertEqual(protection["vramTotalBytes"] - protection["vramUsedBytes"], 6000)
        self.assertEqual(protection["ramTotalBytes"] - protection["ramUsedBytes"], 34359738368)
        self.assertEqual(protection["memoryBreakdown"]["llmRamBytes"], 12000000000)
        self.assertEqual(protection["memoryBreakdown"]["audioVramBytes"], 1000)
        self.assertNotIn("secretProcess", protection["memoryBreakdown"])
        self.assertFalse(protection["blockLocal"])
        self.assertNotIn("processNames", protection)

    async def test_deferred_jobs(self):
        job_id = str(uuid.uuid4())
        submitted = await self.client.deferred_submit("private prompt", "system", 60, 3, job_id)
        self.assertEqual(submitted["id"], job_id)
        self.assertNotIn("prompt", submitted)
        self.assertEqual(self.last["waitSeconds"], 60)
        self.assertEqual(self.last["delaySeconds"], 3)
        self.assertNotIn("result", (await self.client.deferred_list())["jobs"][0])
        self.assertNotIn("prompt", (await self.client.status())["deferred"]["jobs"][0])
        doc = await self.client.deferred_result(job_id)
        self.assertEqual(doc["result"], "private answer")
        self.assertNotIn("prompt", doc["job"])
        self.assertEqual(await self.client.deferred_mutate(job_id, "cancel"), {"cancelled": True})
        self.assertEqual(await self.client.deferred_mutate(job_id, "delete"), {"deleted": True})
        with self.assertRaisesRegex(GatewayError, "invalid_value"):
            await self.client.deferred_result("../settings")

    async def test_eventually_submission_and_privacy(self):
        await self.client.deferred_submit("private", wait_seconds=60)
        self.assertNotIn("allowCloud", self.last)
        self.assertNotIn("policy", self.last)
        self.assertEqual((await self.client.deferred_submit("default"))["policy"], "eventually")
        self.assertEqual((await self.client.deferred_submit("old behavior", policy="legacy"))["policy"], "legacy")
        with self.assertRaisesRegex(GatewayError, "invalid_value"):
            await self.client.deferred_submit("legacy private", policy="legacy", allow_cloud=True)
        with self.assertRaisesRegex(GatewayError, "invalid_value"):
            await self.client.deferred_submit("private", allow_cloud=True)
        submitted = await self.client.deferred_submit("explicit consent", wait_seconds=60, policy="eventually", allow_cloud=True,
            wake_at_deadline=True, local_grace_seconds=30, hard_wait_seconds=120)
        self.assertEqual(self.last["policy"], "eventually")
        self.assertIs(self.last["allowCloud"], True)
        self.assertIs(self.last["wakeAtDeadline"], True)
        self.assertEqual(self.last["localGraceSeconds"], 30)
        self.assertEqual(self.last["hardWaitSeconds"], 120)
        self.assertEqual(submitted["privacy"], "cloud-allowed")
        self.assertIs(submitted["cloudActive"], False)
        self.assertEqual(submitted["preemptions"], 1)
        self.assertNotIn("prompt", submitted)

    async def test_history_metadata_and_deletion(self):
        doc = await self.client.history(5, 0, conversation="a/b & c")
        self.assertEqual(doc["nextOffset"], 5)
        self.assertEqual(doc["requests"][0]["satelliteKey"], "sat")
        self.assertEqual(doc["requests"][0]["toolRounds"], 2)
        self.assertTrue(doc["requests"][0]["preambleSuppressed"])
        self.assertTrue(doc["requests"][0]["readOnlyNudgeRecovered"])
        self.assertEqual(
            doc["requests"][0]["playback"],
            {
                "phase": "idle",
                "pauses": {"holds": 1, "resumes": 1},
                "playbackDurationMs": 420,
                "listeningToProcessingMs": 2345,
                "speechEndToSttFinalMs": 0,
                "vadSilenceTargetMs": 700,
                "haIndexRebuildMs": 0.5,
                "haContextBuildMs": 1.2,
                "haToolSchemaMs": 0.3,
                "stageAvailability": {
                    "endOfUtteranceDetection": "unavailable",
                    "entityIndexRebuild": "measured",
                    "haLocalIntent": "unavailable",
                },
            },
        )
        self.assertEqual((doc["displayCurrency"],doc["usdToDisplay"],doc["exchangeRateDate"]),("EUR",0.8,"2026-12-08"))
        self.assertEqual(self.last["conversation"], "a/b & c")
        self.assertNotIn("prompt", doc["requests"][0])
        self.assertNotIn("toolResults", doc["requests"][0])
        self.assertEqual(doc["requests"][0]["estimatedApiCostUsd"], 0.001)
        self.assertEqual(doc["requests"][0]["conversationAttribution"], "inferred")
        self.assertEqual(doc["requests"][0]["queueWaitSeconds"], 0.25)
        self.assertEqual(doc["requests"][0]["handover"], {"mode": "speculative", "localAffinityAfter": True, "cloudCostUsd": 0.001, "fallbackTrigger": "first_content_timeout", "affinityDecision": "retained_after_cloud_win", "localFirstProgressSeconds": 0.21, "firstContentBudgetMilliseconds": 6000, "firstContentSampleCount": 3, "localCachedPromptTokens": 80, "localInputTokens": 100, "localPreparedAfter": True, "localFailureDetail": "context_overflow", "localCancellationReason": "new_inference", "localTimeline": {"start": 0.1, "end": 0.6}, "selectedAtSeconds": 0.5})
        self.assertEqual(doc["requests"][0]["sharedWarmup"], {"id": "warm", "stage": "ready", "loadSeconds": 3.2})
        with self.assertRaises(GatewayError):
            await self.client.delete_history()
        self.assertEqual(await self.client.delete_history(confirm=True), {"deleted": 1})
        self.assertEqual(self.last["confirm"], "true")
        with self.assertRaises(GatewayError):
            await self.client.history(limit=1000)

    async def test_explicit_content_and_power_actions(self):
        request_id = str(uuid.uuid4())
        doc = await self.client.history_content(request_id)
        self.assertEqual(doc, {"id": request_id, "hasContent": True, "promptText": "retained prompt", "responseText": "retained response",
                               "toolCalls": [{"name": "read_test", "id": "test-call", "arguments": "{}"}],
                               "toolResults": [{"name": "read_test", "id": None, "content": "retained result"}]})
        with self.assertRaisesRegex(GatewayError, "invalid_value"):
            await self.client.history_content("../settings")
        for action in ("wake", "sleep", "shutdown", "manual_sleep", "manual_shutdown"):
            with self.assertRaisesRegex(GatewayError, "invalid_value"):
                await self.client.power_action(action)
            await self.client.power_action(action, True)
            self.assertEqual(self.last_power_query, "true")
        await self.client.manage_action("revalidate_metadata")
        self.assertEqual(self.actions, ["power/wake", "power/restore/sleep", "power/restore/shutdown", "power/manual/sleep", "power/manual/shutdown", "metadata/revalidate"])

    async def test_power_conflict_reason(self):
        self.busy = True
        with self.assertRaisesRegex(GatewayError, "gateway_busy_or_maintenance"):
            await self.client.power_action("manual_sleep", True)

    async def test_no_redirect(self):
        self.redirect = True
        with self.assertRaisesRegex(GatewayError, "http_error"):
            await self.client.settings()
        self.assertFalse(self.leaked)


class OperationsTests(unittest.TestCase):
    def setUp(self):
        self.settings = example()["settings"]

    def test_orders_and_reference_protection(self):
        for op in (lambda: ops.remove_provider(self.settings, "p"), lambda: ops.remove_model(self.settings, "p", "a")):
            with self.assertRaisesRegex(GatewayError, "model_referenced"):
                op()
        with self.assertRaisesRegex(GatewayError, "invalid_order"):
            ops.set_model_order(self.settings, "instant", ["p/missing"])
        with self.assertRaisesRegex(GatewayError, "invalid_order"):
            ops.set_model_order(self.settings, "instant", ["p/a", "p/a"])
        with self.assertRaisesRegex(GatewayError, "private_profile"):
            ops.set_model_order(self.settings, "private", ["p/b"])
        ops.set_model_order(self.settings, "instant", ["p/b", "p/a"])
        self.assertEqual(self.settings["profiles"]["instant"]["modelOrder"], ["p/b", "p/a"])
        ops.update_field(self.settings, ("profiles", "instant", "allowCloud"), False)
        self.assertEqual(self.settings["profiles"]["instant"]["modelOrder"], [])
        ops.remove_model(self.settings, "p", "a")
        ops.remove_provider(self.settings, "p")
        self.assertEqual(self.settings["providers"], [])

    def test_profile_order_migration(self):
        profiles = self.settings["profiles"]
        profiles["interactive"] = {"allowCloud": True, "modelOrder": ["p/a"]}
        profiles["eventually"] = {"allowCloud": True, "modelOrder": []}
        ops.set_model_order(self.settings, "balanced", ["p/b"])
        self.assertEqual(profiles["interactive"]["modelOrder"], ["p/b"])
        self.assertNotIn("balanced", profiles)
        ops.set_model_order(self.settings, "eventually", ["p/a"])
        with self.assertRaisesRegex(GatewayError, "model_referenced"):
            ops.remove_model(self.settings, "p", "a")
        ops.update_field(self.settings, ("profiles", "eventually", "allowCloud"), False)
        self.assertEqual(profiles["eventually"]["modelOrder"], [])
        with self.assertRaisesRegex(GatewayError, "private_profile"):
            ops.set_model_order(self.settings, "eventually", ["p/a"])
        profiles["balanced"] = profiles.pop("interactive")
        ops.set_model_order(self.settings, "interactive", ["p/a"])
        self.assertEqual(profiles["balanced"]["modelOrder"], ["p/a"])

    def test_url_validation(self):
        self.assertEqual(api_module.normalize_url("https://example.invalid/"), "https://example.invalid")
        for url in ("http://user:pass@host", "file:///x", "http://host/path", "http://host?key=value", "http://host#abc", "http://host:99999"):
            with self.assertRaises(GatewayError):
                api_module.normalize_url(url)


if __name__ == "__main__":
    unittest.main(verbosity=2)
