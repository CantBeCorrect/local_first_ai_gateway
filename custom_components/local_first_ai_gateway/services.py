"""Explicit deferred jobs. Never store prompt or result in entity state."""
import asyncio
import voluptuous as vol
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import SupportsResponse
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from .api import DESKTOP_POWER_OPERATIONS, GatewayError
from .const import (
    DOMAIN,
    CONF_ARBITRATION_PREFERRED_SATELLITES,
    CONF_DYNAMIC_PINNED_ENTITIES,
    CONF_DYNAMIC_PRIVATE_ENTITIES,
    CONF_DYNAMIC_PRESENCE_ENTITY,
    CONF_DYNAMIC_PRIVATE_LABEL,
    CONF_DYNAMIC_PINNED_LABEL,
)
from .dynamic_entities.scope import ENTITY_ID_RE, DynamicEntitiesConfig
from .entities import SETTINGS
from .entity_lists import LIST_KEYS, SATELLITES, SUBSETS, edit_list, entity_ids, members, update_lists
from .cloud_editor import MODEL_FIELDS, OPERATIONS, PROVIDER_FIELDS, edit_cloud_target, editor_configuration
from .health import dashboard_checks
from .coordinator import ERROR_TEXT
from .conversation_debug import build_conversation_debug_bundle, build_debug_snapshot, gateway_conversation_hash
from .frontend import get_version
from .settings_ops import apply_pipeline_changes, provider_by_id, model_by_id, set_model_order
from .sensor import provider_attributes
from .voice_sessions import label_satellites


def _dynamic_lists_snapshot(entry, runtime):
    cfg = DynamicEntitiesConfig.from_options(entry.options)
    labeled_private = []
    labeled_pinned = []
    dyn = getattr(runtime, "dynamic_entities", None)
    snap = dyn.index.snapshot if dyn is not None else None
    if snap is not None:
        priv_needle = cfg.private_label.casefold() if cfg.private_label else ""
        pin_needle = cfg.pinned_label.casefold() if cfg.pinned_label else ""
        for rec in snap.sorted_records:
            if priv_needle and any(lb.casefold() == priv_needle for lb in rec.labels):
                labeled_private.append(rec.entity_id)
            if pin_needle and any(lb.casefold() == pin_needle for lb in rec.labels):
                labeled_pinned.append(rec.entity_id)
    return {
        "private_entities": [ref.entity_id for ref in cfg.private_entities],
        "pinned_entities": list(cfg.pinned_entities),
        "presence_entity": cfg.presence_entity,
        **{key: members(entry.options, key) for key in (SATELLITES, *SUBSETS)},
        "private_label": cfg.private_label,
        "pinned_label": cfg.pinned_label,
        "labeled_private_entities": labeled_private,
        "labeled_pinned_entities": labeled_pinned,
        "entity_storage_error": bool(getattr(dyn, "v2", None) and dyn.entry_id == entry.entry_id and dyn.v2.journal.failed),
        "entity_jobs": dyn.v2.dashboard() if getattr(dyn, "v2", None) and dyn.entry_id == entry.entry_id else None,
    }


def register_services(hass):
    async def resolve_entry(call):
        # Management token authorizes all job contents. Restrict explicit user calls to admins;
        # trusted HA automations/scripts may run without a user_id.
        if call.context.user_id is not None:
            user = await hass.auth.async_get_user(call.context.user_id)
            if user is None or not user.is_admin:
                raise HomeAssistantError("Gateway management requires an administrator.")
        entries = [e for e in hass.config_entries.async_entries(DOMAIN) if e.state == ConfigEntryState.LOADED]
        if call.service == "manage_entity_list":
            from homeassistant.helpers import entity_registry as er
            record = er.async_get(hass).async_get(call.data["list_entity_id"])
            if record is None or record.platform != DOMAIN or record.disabled_by is not None:
                raise HomeAssistantError("Select an enabled gateway list entity.")
            entries = [e for e in entries if e.entry_id == record.config_entry_id]
        if (entry_id := call.data.get("config_entry_id")) is not None:
            entries = [e for e in entries if e.entry_id == entry_id]
        if len(entries) != 1:
            raise HomeAssistantError("Select exactly one loaded gateway configuration entry.")
        entry = entries[0]
        if call.service == "manage_entity_list":
            key = next((k for k in LIST_KEYS if record.unique_id == f"{entry.entry_id}_opt_{k}"), None)
            if not key:
                raise HomeAssistantError("Select a gateway list entity.")
            return entry, key
        return entry, None

    async def handler(call):
        entry, list_key = await resolve_entry(call)
        runtime = entry.runtime_data
        api = runtime.status.api
        try:
            if call.service == "pipeline_snapshots":
                if not call.context.user_id:
                    raise HomeAssistantError("Only signed-in administrators can manage snapshots.")
                if call.data["operation"] in ("restore", "delete") and not call.data.get("confirm"):
                    raise HomeAssistantError("Confirm the snapshot operation first.")
                if call.data["operation"] == "restore" and "revision" not in call.data:
                    raise HomeAssistantError("Review the current revision before restoring.")
                try:
                    return await runtime.settings.manage_snapshots(call.data)
                except GatewayError as exc:
                    raise HomeAssistantError(ERROR_TEXT.get(exc.code, "Could not manage snapshots.")) from None
            if call.service == "run_health_check":
                async def probe(read):
                    try:
                        return await read()
                    except GatewayError:
                        return None

                results = await asyncio.gather(probe(api.status), probe(api.queue), probe(runtime.settings.document))
                return dashboard_checks(*results)
            if call.service == "apply_pipeline_changes":
                if not call.context.user_id or not call.data["confirm"]:
                    raise HomeAssistantError("An administrator must confirm these changes.")
                try:
                    await runtime.settings.mutate(
                        lambda settings: apply_pipeline_changes(settings, SETTINGS, call.data["changes"]),
                        call.data["revision"],
                    )
                except GatewayError as exc:
                    raise HomeAssistantError(ERROR_TEXT.get(exc.code, "Could not apply changes.")) from None
                return {}
            if call.service == "manage_entity_list":
                try:
                    updated = edit_list(entry.options, list_key, call.data["operation"], call.data["members"])
                except ValueError as exc:
                    raise HomeAssistantError(str(exc)) from None
                hass.config_entries.async_update_entry(entry, options=updated)
                return {"count": len(members(updated, list_key))}
            if call.service == "get_dynamic_entity_lists":
                return _dynamic_lists_snapshot(entry, runtime)
            if call.service == "list_learned_sentences":
                if not call.context.user_id:
                    raise HomeAssistantError("Only signed-in administrators can view learned sentences.")
                learned = getattr(runtime, "learned_sentences", None)
                if learned is None:
                    raise HomeAssistantError("Learned sentences manager is unavailable.")
                dyn = getattr(runtime, "dynamic_entities", None)
                suite = getattr(dyn, "_public_suite", None)
                return learned.snapshot(suite)
            if call.service == "manage_learned_sentence":
                if not call.context.user_id:
                    raise HomeAssistantError("Only signed-in administrators can manage learned sentences.")
                learned = getattr(runtime, "learned_sentences", None)
                if learned is None:
                    raise HomeAssistantError("Learned sentences manager is unavailable.")
                dyn = getattr(runtime, "dynamic_entities", None)
                suite = getattr(dyn, "_public_suite", None)
                op = call.data["operation"]
                try:
                    if op == "approve":
                        if not call.data.get("id"):
                            raise ValueError("Provide a recommendation id to approve.")
                        return await learned.async_approve(
                            call.data["id"],
                            custom_sentences=call.data.get("sentences"),
                            suite=suite,
                        )
                    if op == "approve_alias":
                        if not call.data.get("id"):
                            raise ValueError("Provide an alias recommendation id to approve.")
                        return await learned.async_approve_alias(call.data["id"], suite=suite)
                    if op == "undo_alias":
                        if not call.data.get("id"):
                            raise ValueError("Provide an applied alias id to undo.")
                        return await learned.async_undo_alias(call.data["id"], suite=suite)
                    if op == "dismiss":
                        if not call.data.get("id"):
                            raise ValueError("Provide a recommendation id to dismiss.")
                        return await learned.async_dismiss(call.data["id"], permanent=False, suite=suite)
                    if op == "never_again":
                        if not call.data.get("id"):
                            raise ValueError("Provide a recommendation id to block permanently.")
                        return await learned.async_dismiss(call.data["id"], permanent=True, suite=suite)
                    if op == "restore":
                        if not call.data.get("id"):
                            raise ValueError("Provide a dismissed or blocked recommendation id to restore.")
                        return await learned.async_restore(call.data["id"], suite=suite)
                    if op == "run_advisor":
                        return await learned.async_run_advisor(api, suite=suite)
                    if op == "collect_advisor":
                        return await learned.async_collect_advisor_job(api, suite=suite)
                    if op in ("pause", "resume"):
                        if not call.data.get("id"):
                            raise ValueError("Provide a rule id.")
                        return await learned.async_set_rule_enabled(call.data["id"], op == "resume", suite=suite)
                    if op == "delete":
                        if not call.data.get("id"):
                            raise ValueError("Provide a rule id to delete.")
                        return await learned.async_delete_rule(call.data["id"], suite=suite)
                    if op == "test":
                        utterance = str(call.data.get("utterance") or "").strip()
                        if not utterance:
                            raise ValueError("Provide an utterance to test.")
                        lang = str(call.data.get("language") or getattr(hass.config, "language", "en"))
                        return learned.dry_run_test(utterance, lang, suite=suite)
                    if op == "sync":
                        sync_res = await learned.async_sync_yaml(reload_conversation=True)
                        snap = learned.snapshot(suite)
                        snap["sync"] = sync_res
                        return snap
                    if op == "preview_yaml":
                        lang = str(call.data.get("language") or getattr(hass.config, "language", "en"))
                        return learned.preview_managed_yaml(lang)
                    if op == "clear_observations":
                        return await learned.async_clear_observations(suite=suite)
                    raise ValueError("Unknown learned sentence operation.")
                except ValueError as exc:
                    raise HomeAssistantError(str(exc)) from None
            if call.service == "set_dynamic_entity_lists":
                if "cancel_entity_job" in call.data:
                    dyn = getattr(runtime, "dynamic_entities", None)
                    if (not call.context.user_id or not getattr(dyn, "v2", None)
                            or dyn.entry_id != entry.entry_id or not await dyn.v2.cancel(call.data["cancel_entity_job"])):
                        raise HomeAssistantError("Job unavailable or already executed.")
                    return _dynamic_lists_snapshot(entry, runtime)
                aliases = {"private_entities": CONF_DYNAMIC_PRIVATE_ENTITIES,
                           "pinned_entities": CONF_DYNAMIC_PINNED_ENTITIES,
                           **{key: key for key in (SATELLITES, *SUBSETS)}}
                try:
                    updated = update_lists(entry.options, {
                        key: call.data[field] for field, key in aliases.items() if field in call.data
                    })
                except ValueError as exc:
                    raise HomeAssistantError(str(exc)) from None
                if "presence_entity" in call.data:
                    pres = str(call.data["presence_entity"] or "").strip()
                    if pres and not ENTITY_ID_RE.match(pres):
                        raise HomeAssistantError("Invalid presence_entity ID.")
                    updated[CONF_DYNAMIC_PRESENCE_ENTITY] = pres
                if "private_label" in call.data:
                    updated[CONF_DYNAMIC_PRIVATE_LABEL] = str(call.data["private_label"] or "").strip()[:64]
                if "pinned_label" in call.data:
                    updated[CONF_DYNAMIC_PINNED_LABEL] = str(call.data["pinned_label"] or "").strip()[:64]
                hass.config_entries.async_update_entry(entry, options=updated)
                return _dynamic_lists_snapshot(entry, runtime)
            if call.service == "revalidate_metadata":
                return await api.manage_action("revalidate_metadata")
            if call.service == "load_model":
                if not call.data["confirm"]:
                    raise HomeAssistantError("Confirm the model load operation first.")
                result = await api.load_model(
                    call.data["model"],
                    context=call.data.get("context"),
                    keep_alive_seconds=call.data.get("keep_alive_seconds"),
                    wake=call.data.get("wake", False),
                    unload_others=call.data.get("unload_others", False),
                    confirm=True,
                )
                await runtime.status.async_request_refresh()
                return result
            if call.service == "unload_model":
                if not call.data["confirm"]:
                    raise HomeAssistantError("Confirm the model unload operation first.")
                result = await api.unload_model(call.data.get("model"), confirm=True)
                await runtime.status.async_request_refresh()
                return result
            if call.service == "get_history_content":
                # Explicit user retrieval only; do not allow background automations to leak conversation text.
                if call.context.user_id is None or not call.data["confirm"]:
                    raise HomeAssistantError("An administrator must explicitly request history content.")
                return await api.history_content(call.data["request_id"])
            if call.service == "get_history_audio":
                # Explicit administrator-only retrieval for retained voice turn WAV clips.
                if call.context.user_id is None or not call.data["confirm"]:
                    raise HomeAssistantError("An administrator must explicitly request history audio.")
                return await api.history_audio(call.data["request_id"], call.data["variant"])
            if call.service == "get_debug_snapshot":
                if call.context.user_id is None or not call.data["confirm"]:
                    raise HomeAssistantError("An administrator must explicitly confirm debug snapshot export.")
                satellites = [s for s in entity_ids(entry.options.get("voice_satellites"))
                              if s.startswith("assist_satellite.")]
                return await build_debug_snapshot(
                    hass,
                    entry,
                    runtime,
                    since_seconds=int(call.data.get("since_seconds", 3600)),
                    max_runs=int(call.data.get("max_runs", 20)),
                    satellite_entities=satellites,
                    integration_version=get_version(),
                )
            if call.service == "export_conversation_debug":
                # Explicit administrator-only retrieval; bundle includes prompts, responses, and HA Assist debug traces.
                if call.context.user_id is None or not call.data["confirm"]:
                    raise HomeAssistantError("An administrator must explicitly confirm debug export.")
                conv_filter = call.data.get("conversation_id")
                source_filter = call.data.get("source")
                req_ids = list(dict.fromkeys(call.data.get("request_ids") or ()))
                if not conv_filter and not req_ids:
                    raise HomeAssistantError("Provide conversation_id or request_ids.")

                async def _fetch_history_pages(conversation=None, source=None, target_ids=None, max_pages=20):
                    collected = {}
                    offset = 0
                    for _ in range(max_pages):
                        kwargs = {}
                        if conversation:
                            kwargs["conversation"] = conversation
                        if source:
                            kwargs["source"] = source
                        page = await api.history(200, offset, **kwargs)
                        for row in page.get("requests", ()):
                            rid = row.get("id")
                            if not rid:
                                continue
                            if target_ids is None or rid in target_ids:
                                collected[rid] = row
                        if target_ids is not None and len(collected) >= len(target_ids):
                            break
                        next_offset = page.get("nextOffset")
                        if next_offset is None or next_offset <= offset:
                            break
                        offset = next_offset
                    return collected

                target_set = set(req_ids) if req_ids else None
                matched_by_id = {}
                effective_conv = conv_filter
                if conv_filter:
                    matched_by_id = await _fetch_history_pages(
                        conversation=conv_filter,
                        source=source_filter,
                        target_ids=target_set,
                    )
                    if not matched_by_id and not req_ids and not conv_filter.startswith(("ha-", "inferred-")):
                        hashed = gateway_conversation_hash(entry.entry_id, conv_filter)
                        matched_by_id = await _fetch_history_pages(
                            conversation=hashed,
                            source=source_filter,
                            target_ids=None,
                        )
                        if matched_by_id:
                            effective_conv = hashed

                if target_set is not None and len(matched_by_id) < len(target_set):
                    missing = target_set - set(matched_by_id)
                    extra = await _fetch_history_pages(
                        source=source_filter,
                        target_ids=missing,
                        max_pages=10,
                    )
                    matched_by_id.update(extra)

                matched_rows = list(matched_by_id.values())
                satellites = [s for s in entity_ids(entry.options.get("voice_satellites"))
                              if s.startswith("assist_satellite.")]
                bridge = getattr(runtime, "voice_sessions", None)
                label_satellites(matched_rows, entry.entry_id, satellites, getattr(bridge, "listening_timings", ()))

                contents_by_id = {}
                if call.data.get("include_content", True):
                    for row in matched_rows:
                        if row.get("hasContent") is not True:
                            continue
                        try:
                            contents_by_id[row["id"]] = await api.history_content(row["id"])
                        except GatewayError as exc:
                            if exc.code in ("cannot_connect", "invalid_auth", "forbidden"):
                                raise
                            contents_by_id[row["id"]] = {"id": row["id"], "hasContent": False, "contentError": exc.code}

                voice_runs = []
                try:
                    vr_offset = 0
                    for _ in range(5):
                        vr_page = await api.voice_runs(200, vr_offset)
                        runs_batch = vr_page.get("runs") or ()
                        voice_runs.extend(runs_batch)
                        next_vr = vr_page.get("nextOffset")
                        if next_vr is None or next_vr <= vr_offset:
                            break
                        vr_offset = next_vr
                except GatewayError as exc:
                    if exc.code not in ("unsupported_version", "unavailable", "http_error"):
                        raise

                return await build_conversation_debug_bundle(
                    hass,
                    entry,
                    runtime,
                    requests=matched_rows,
                    contents_by_id=contents_by_id,
                    voice_runs=voice_runs,
                    include_ha_debug=bool(call.data.get("include_ha_debug", True)),
                    gateway_conversation_id=effective_conv,
                    integration_version=get_version(),
                )
            if call.service == "desktop_power":
                if call.context.user_id is None or not call.data["confirm"]:
                    raise HomeAssistantError("An administrator must explicitly confirm desktop power controls.")
                result = await api.power_action(call.data["operation"], True)
                await runtime.status.async_request_refresh()
                return result
            if call.service == "list_provider_configuration":
                doc = await runtime.settings.document()
                return editor_configuration(doc, provider_attributes(doc))
            if call.service == "manage_cloud_target":
                if not call.context.user_id or not call.data["confirm"]:
                    raise HomeAssistantError("An administrator must confirm this cloud configuration change.")
                # mutate refreshes the redacted document under the coordinator lock.
                def edit(settings):
                    edit_cloud_target(settings, call.data, runtime.settings.data["configuredKeys"])
                try:
                    await runtime.settings.mutate(edit, call.data["revision"])
                except GatewayError as exc:
                    raise HomeAssistantError(ERROR_TEXT.get(exc.code, "Cloud configuration rejected.")) from None
                return {"updated": True}
            if call.service == "set_cloud_target_enabled":
                if not call.data["confirm"]:
                    raise HomeAssistantError("Confirm the provider/model change.")
                def change(settings):
                    provider = call.data["provider_id"]
                    target = model_by_id(settings, provider, call.data["model_id"]) if "model_id" in call.data else provider_by_id(settings, provider)
                    target["enabled"] = call.data["enabled"]
                await runtime.settings.mutate(change, call.data["revision"])
                return {"updated": True}
            if call.service == "set_profile_model_order":
                if not call.data["confirm"]:
                    raise HomeAssistantError("Confirm the profile order change.")
                await runtime.settings.mutate(lambda s: set_model_order(s, call.data["profile"], call.data["model_order"]), call.data["revision"])
                return {"updated": True}
            if call.service in ("test_ai_task", "test_conversation"):
                if call.context.user_id is None or not call.data["confirm"]:
                    raise HomeAssistantError("An administrator must explicitly confirm this inference test.")
                from homeassistant.helpers import entity_registry as er
                registry = er.async_get(hass)
                entity_id = call.data["entity_id"]
                reg = registry.async_get(entity_id)
                domain = "ai_task" if call.service == "test_ai_task" else "conversation"
                if reg is None or reg.platform != "ollama" or not entity_id.startswith(domain + "."):
                    raise HomeAssistantError("Select an Ollama entity of the correct type.")
                entry = hass.config_entries.async_get_entry(reg.config_entry_id) if reg.config_entry_id else None
                if entry is None or str(entry.data.get("url", "")).rstrip("/") != api.url:
                    raise HomeAssistantError("Select an Ollama entity connected to this gateway.")
                if domain == "ai_task":
                    response = await hass.services.async_call("ai_task", "generate_data", {"entity_id": entity_id, "task_name": "gateway_connection_test", "instructions": "Return the text GATEWAY_OK in the status field. Do not include any other text.", "structure": {"status": {"description": "Expected synthetic success marker", "required": True, "selector": {"text": {}}}}}, blocking=True, return_response=True, context=call.context)
                    passed = isinstance(response, dict) and isinstance(response.get("data"), dict) and response["data"].get("status") == "GATEWAY_OK"
                else:
                    # No device-control tools in a diagnostic agent, even if the prompt is harmless.
                    subentry = entry.subentries.get(reg.config_subentry_id)
                    if subentry is None or subentry.data.get("llm_hass_api"):
                        raise HomeAssistantError("Use a dedicated Ollama diagnostic conversation agent with device tools disabled.")
                    response = await hass.services.async_call("conversation", "process", {"agent_id": entity_id, "text": "Reply with the text GATEWAY_OK. Do not use any tools or control any devices."}, blocking=True, return_response=True, context=call.context)
                    passed = isinstance(response, dict) and "GATEWAY_OK" in str(response.get("response", {}).get("speech", {}).get("plain", {}).get("speech", ""))
                return {"passed": passed, "entity_id": entity_id}
            if call.service == "rate_request":
                if not call.context.user_id:
                    raise HomeAssistantError("Only signed-in administrators can submit feedback.")
                from .voice_sessions import satellite_key
                rating = call.data["rating"]
                intended = call.data.get("intended")
                if intended and (rating not in ("wrong_satellite", "wrong_entity")
                                 or hass.states.get(intended) is None
                                 or (rating == "wrong_satellite" and not intended.startswith("assist_satellite."))):
                    raise HomeAssistantError("Select an existing Home Assistant target.")
                return await api.request("/gateway/manage/history/" + api.deferred_id(call.data["request_id"]) + "/feedback",
                                         method="PUT", data={"rating": None if rating=="clear" else rating,
                                         "intendedKey": satellite_key(entry.entry_id, intended) if intended else None})
            if call.service == "performance_report":
                if not call.context.user_id:
                    raise HomeAssistantError("Only signed-in administrators can view performance.")
                from .entities import OPTION_SETTINGS
                controls = {spec.key: entry.options.get(spec.option_key, spec.default)
                            for spec in OPTION_SETTINGS if spec.key.startswith("performance_")}
                query = {"days": controls["performance_report_days"], **call.data["query"]}
                result = await api.request("/gateway/manage/performance", method="POST",
                                           data=query, timeout=30)
                if not isinstance(result, dict) or not isinstance(result.get("options"), dict):
                    raise HomeAssistantError("Invalid performance report.")
                satellites = entity_ids(entry.options.get("voice_satellites"))
                from .voice_sessions import satellite_key
                result["labels"] = {satellite_key(entry.entry_id, s): s for s in satellites}
                from .recommendations import recommendations
                result["controls"] = controls
                evidence = result.pop("evidence", [])
                document = runtime.settings.data or {}
                active = result.get("active") or {}
                dyn = getattr(runtime, "dynamic_entities", None)
                arb = getattr(runtime, "arbitration", None)
                if arb:
                    result["pairs"] = arb.performance_snapshot()
                if dyn and entry.options.get("dynamic_entity_api_enabled"):
                    result["entities"] = dyn.metrics.snapshot()
                if runtime.settings.last_update_success and active.get("revision") == document.get("revision"):
                    result["retentionDays"] = document.get("settings", {}).get("performanceRetentionDays")
                    result["suggestions"] = recommendations(
                        evidence, document.get("settings", {}), entry.options, result["labels"],
                        result.get("entities", {}).get("counters"),
                    )
                return result
            if call.service == "list_history":
                page = await api.history(call.data["limit"], call.data["offset"], **{k: call.data[k] for k in ("conversation", "source", "route", "outcome") if k in call.data})
                satellites = [s for s in entity_ids(entry.options.get("voice_satellites"))
                              if s.startswith("assist_satellite.")]
                bridge = getattr(runtime, "voice_sessions", None)
                label_satellites(page["requests"], entry.entry_id, satellites, getattr(bridge, "listening_timings", ()))
                return page
            if call.service == "delete_history":
                return await api.delete_history(call.data.get("request_id"), call.data["confirm"])
            if call.service == "manage_waiting_request":
                if not call.data["confirm"]:
                    raise HomeAssistantError("Confirm the queue operation first.")
                result = await api.queue_action(call.data["request_id"], call.data["operation"])
                await runtime.queue.async_request_refresh()
                return result
            if call.service == "clear_waiting_queue":
                if not call.data["confirm"]:
                    raise HomeAssistantError("Confirm clearing waiting requests first.")
                result = await api.manage_action("clear_queue")
                await runtime.queue.async_request_refresh()
                return result
            if call.service == "submit_deferred":
                return await api.deferred_submit(call.data["prompt"], call.data.get("system"), call.data.get("wait_seconds"), call.data.get("delay_seconds", 0), call.data.get("job_id"),
                    policy=call.data.get("policy"), allow_cloud=call.data.get("allow_cloud", False),
                    wake_at_deadline=call.data.get("wake_at_deadline"), local_grace_seconds=call.data.get("local_grace_seconds"),
                    hard_wait_seconds=call.data.get("hard_wait_seconds"))
            if call.service == "list_deferred":
                return await api.deferred_list()
            if call.service == "get_deferred_result":
                return await api.deferred_result(call.data["job_id"])
            if call.service in ("cancel_deferred", "delete_deferred"):
                return await api.deferred_mutate(call.data["job_id"], "cancel" if call.service == "cancel_deferred" else "delete")
            raise HomeAssistantError("Unknown deferred job action.")
        except GatewayError as exc:
            raise HomeAssistantError("Gateway action failed: " + exc.code) from None

    base = {vol.Optional("config_entry_id"): cv.string}
    by_id = vol.Schema(base | {vol.Required("job_id"): cv.string})
    schemas = {
        "pipeline_snapshots": vol.Schema(base | {
            vol.Required("operation"): vol.In(("list", "save", "restore", "delete")),
            vol.Optional("name"): vol.All(cv.string, vol.Length(max=60)),
            vol.Optional("snapshot_id"): cv.string,
            vol.Optional("revision"): vol.All(int, vol.Range(min=0)),
            vol.Optional("confirm"): cv.boolean,
        }),
        "run_health_check": vol.Schema(base),
        "apply_pipeline_changes": vol.Schema(base | {
            vol.Required("revision"): vol.All(int, vol.Range(min=0)),
            vol.Required("confirm"): cv.boolean,
            vol.Required("changes"): {str: vol.Any(bool, int, str)},
        }),
        "revalidate_metadata": vol.Schema(base),
        "load_model": vol.Schema(base | {
            vol.Required("model"): cv.string,
            vol.Optional("context"): vol.All(vol.Coerce(int), vol.Range(min=128, max=65536)),
            vol.Optional("keep_alive_seconds"): vol.All(vol.Coerce(int), vol.Range(min=1, max=86400)),
            vol.Optional("wake", default=False): cv.boolean,
            vol.Optional("unload_others", default=False): cv.boolean,
            vol.Optional("confirm", default=True): cv.boolean,
        }),
        "unload_model": vol.Schema(base | {
            vol.Optional("model"): cv.string,
            vol.Optional("confirm", default=True): cv.boolean,
        }),
        "get_history_content": vol.Schema(base | {vol.Required("request_id"): cv.string, vol.Required("confirm"): cv.boolean}),
        "get_history_audio": vol.Schema(base | {
            vol.Required("request_id"): cv.string,
            vol.Required("variant"): vol.In(("unprocessed", "processed")),
            vol.Required("confirm"): cv.boolean,
        }),
        "get_debug_snapshot": vol.Schema(base | {
            vol.Optional("since_seconds", default=3600): vol.All(vol.Coerce(int), vol.Range(min=60, max=86400)),
            vol.Optional("max_runs", default=20): vol.All(vol.Coerce(int), vol.Range(min=1, max=50)),
            vol.Required("confirm"): cv.boolean,
        }),
        "export_conversation_debug": vol.Schema(base | {
            vol.Optional("conversation_id"): cv.string,
            vol.Optional("source"): cv.string,
            vol.Optional("request_ids"): vol.All([cv.string], vol.Length(min=1, max=200)),
            vol.Optional("include_content", default=True): cv.boolean,
            vol.Optional("include_ha_debug", default=True): cv.boolean,
            vol.Required("confirm"): cv.boolean,
        }),
        "desktop_power": vol.Schema(base | {vol.Required("operation"): vol.In(DESKTOP_POWER_OPERATIONS), vol.Required("confirm"): cv.boolean}),
        "list_provider_configuration": vol.Schema(base),
        "manage_cloud_target": vol.Schema(base | {
            vol.Required("operation"): vol.In(OPERATIONS),
            vol.Required("provider_id"): str,
            vol.Optional("model_id"): str,
            vol.Optional("fields"): {vol.In(PROVIDER_FIELDS.keys() | MODEL_FIELDS.keys()): vol.Any(str, bool, int, float, None)},
            vol.Required("revision"): vol.All(int, vol.Range(min=0)),
            vol.Required("confirm"): bool,
        }),
        "manage_entity_list": vol.Schema({
            vol.Required("list_entity_id"): cv.entity_domain("text"),
            vol.Required("operation"): vol.In(("add", "remove", "replace")),
            vol.Required("members"): [cv.entity_id],
        }),
        "set_cloud_target_enabled": vol.Schema(base | {vol.Required("provider_id"): cv.string, vol.Optional("model_id"): cv.string, vol.Required("enabled"): cv.boolean, vol.Required("revision"): vol.All(vol.Coerce(int), vol.Range(min=0)), vol.Required("confirm"): cv.boolean}),
        "set_profile_model_order": vol.Schema(base | {vol.Required("profile"): vol.In(["instant", "interactive", "balanced", "voice", "background", "eventually"]), vol.Required("model_order"): [cv.string], vol.Required("revision"): vol.All(vol.Coerce(int), vol.Range(min=0)), vol.Required("confirm"): cv.boolean}),
        "test_ai_task": vol.Schema(base | {vol.Required("entity_id"): cv.entity_id, vol.Required("confirm"): cv.boolean}),
        "test_conversation": vol.Schema(base | {vol.Required("entity_id"): cv.entity_id, vol.Required("confirm"): cv.boolean}),
        "rate_request": vol.Schema(base | {vol.Required("request_id"): cv.string,
            vol.Required("rating"): vol.In(("clear", "correct", "wrong_satellite", "cut_off", "transcription",
                                          "wrong_entity", "wrong_action", "wrong_answer", "slow", "duplicate", "other")),
            vol.Optional("intended"): cv.entity_id}),
        "performance_report": vol.Schema(base | {vol.Optional("query", default=dict): {
            vol.Optional("days"): vol.All(int, vol.Range(min=1, max=730)),
            vol.Optional("groupBy"): cv.string,
            vol.Optional("current"): cv.string,
            vol.Optional("previous"): cv.string,
            vol.Optional("filters"): {cv.string: cv.string},
        }}),
        "list_history": vol.Schema(base | {vol.Optional("limit", default=50): vol.All(vol.Coerce(int), vol.Range(min=1,max=200)),
            vol.Optional("offset", default=0): vol.All(vol.Coerce(int), vol.Range(min=0,max=100000)),
            **{vol.Optional(k): cv.string for k in ("conversation", "source", "route", "outcome")}}),
        "delete_history": vol.Schema(base | {vol.Optional("request_id"): cv.string, vol.Required("confirm"): cv.boolean}),
        "manage_waiting_request": vol.Schema(base | {vol.Required("request_id"): cv.string, vol.Required("operation"): vol.In(["cancel", "background", "normal", "interactive"]), vol.Required("confirm"): cv.boolean}),
        "clear_waiting_queue": vol.Schema(base | {vol.Required("confirm"): cv.boolean}),
        "submit_deferred": vol.Schema(base | {vol.Required("prompt"): cv.string, vol.Optional("system"): cv.string,
            vol.Optional("wait_seconds"): vol.All(vol.Coerce(int), vol.Range(min=1, max=604800)),
            vol.Optional("delay_seconds", default=0): vol.All(vol.Coerce(int), vol.Range(min=0, max=604799)),
            vol.Optional("job_id"): cv.string, vol.Optional("policy"): vol.In(["eventually", "legacy"]),
            vol.Optional("allow_cloud", default=False): cv.boolean, vol.Optional("wake_at_deadline"): cv.boolean,
            vol.Optional("local_grace_seconds"): vol.All(vol.Coerce(int), vol.Range(min=1,max=3600)),
            vol.Optional("hard_wait_seconds"): vol.All(vol.Coerce(int), vol.Range(min=2,max=612000))}),
        "list_deferred": vol.Schema(base), "get_deferred_result": by_id,
        "cancel_deferred": by_id, "delete_deferred": by_id,
        "get_dynamic_entity_lists": vol.Schema(base),
        "list_learned_sentences": vol.Schema(base),
        "manage_learned_sentence": vol.Schema(base | {
            vol.Required("operation"): vol.In((
                "approve", "approve_alias", "undo_alias",
                "dismiss", "never_again", "restore",
                "pause", "resume", "delete",
                "run_advisor", "collect_advisor",
                "test", "sync", "preview_yaml", "clear_observations",
            )),
            vol.Optional("id"): cv.string,
            vol.Optional("sentences"): [cv.string],
            vol.Optional("utterance"): cv.string,
            vol.Optional("language"): cv.string,
        }),
        "set_dynamic_entity_lists": vol.Schema(base | {
            vol.Optional("cancel_entity_job"): cv.string,
            vol.Optional("private_entities"): [cv.string],
            vol.Optional("pinned_entities"): [cv.string],
            vol.Optional("presence_entity"): cv.string,
            vol.Optional("voice_satellites"): [cv.string],
            vol.Optional("voice_estimate_only"): [cv.string],
            vol.Optional(CONF_ARBITRATION_PREFERRED_SATELLITES): [cv.string],
            vol.Optional("private_label"): cv.string,
            vol.Optional("pinned_label"): cv.string,
        }),
    }
    for name, schema in schemas.items():
        hass.services.async_register(DOMAIN, name, handler, schema=schema, supports_response=SupportsResponse.OPTIONAL if name in ("manage_cloud_target", "manage_entity_list", "manage_waiting_request", "clear_waiting_queue", "delete_history", "desktop_power", "set_cloud_target_enabled", "set_profile_model_order", "revalidate_metadata", "load_model", "unload_model", "set_dynamic_entity_lists", "manage_learned_sentence") else SupportsResponse.ONLY)
