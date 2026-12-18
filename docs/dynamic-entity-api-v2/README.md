# Dynamic Entity API v2.0.0

**Technical specification · Opt-in preview · Baseline v1.7.21 at `2c9ea1c`**

The assistant interprets the request. The Home Assistant (HA) integration resolves authorized devices, calculates answers, executes commands and reports what it observed. A typical room command takes one tool call. A follow-up can refer to the actual devices selected earlier. A delayed command survives an HA restart without asking a model to interpret it again.

Follow the [setup guide](../home-assistant.md) to enable the preview. V1 remains the default until the [release gates](acceptance.md) pass. This specification describes the intended release behavior.

**Preview limits.** The journal records a dispatch claim for a whole operation. After an interrupted dispatch it reports uncertainty for the operation and does not retry individual devices. Interrupted fades are not resumed automatically. Undo of a running effect stops the effect, with restoration limited to verified changes. Temperature holds follow the existing automatic power-off mapping. Do not rely on them to restore a thermostat setpoint. Model evaluation on the deployed Qwen and GPT configurations and real-device recovery testing remain outstanding.

- [Request schema](../../custom_components/local_first_ai_gateway/dynamic_entities/requests.schema.json) defines the seven core calls in JSON Schema Draft 2020-12.
- [Execution and persistence](execution.md) defines dispatch, scheduling, recovery, undo and stored data.
- [Delivery and acceptance](acceptance.md) maps the changes to the codebase, migration plan and release tests.

**Reading the requirements.** “Must” denotes a release requirement. Items marked **proposed default** are engineering choices for initial implementation and evaluation. Unless marked as proposed, v2 defaults below reflect the design review. The agreed product decisions include normal access for unlabeled exposed devices, all eligible lights for an unqualified room light command, batch control, persistent one-time jobs, automatic undo, and optional observations after execution.

## 1. Surface and compatibility

Keep one HA LLM registration, `local_first_ai_gateway_dynamic`, with the existing display name and opt-in setting. Ollama remains the conversation agent. No new public HTTP endpoint is required. Each example wraps a tool name and its arguments for testing. HA passes those separately. The adapter exposes only the argument schema for each available tool. It must translate the schema into the supported HA schema library and enforce the complete contract again in Python.

| Core tool | Replaces or extends | Available when |
|---|---|---|
| `find_entities` | `search_entities` and `get_area_entities` | API enabled and caller verified |
| `get_states` | Live readings in `get_entity_states` | Same |
| `summarize_states` | Aggregations in `get_entity_states` and a home overview | Same |
| `get_history` | `get_entity_history` | History enabled for an applicable scope, checked again at call time |
| `control` | `control_entities`, including one-time conditions and batches | At least one visible controllable target |
| `manage_schedules` | Inspect, move or cancel a job | Scheduler enabled and authorized |
| `undo` | Revert actions and manage snapshots | Recovery store enabled and authorized |

Retain `get_weather_forecast`, `get_calendar_events`, `get_todo_items` and `search_web` under their existing availability and privacy rules. Maximum advertised tool count is eleven. A private-only device must never influence public tool registration, hints or counts. For a verified local caller the registration view may include private entities. Gate tools again at invocation because permissions or conversation privacy can change mid-turn.

**Outside v2** are permanent automation creation, recurrence, background model reasoning, learned aliases, manual relationship configuration and device-specific tool families. Use native HA automations for “every weekday at sunset”. Native HA aliases, labels and device metadata remain useful.

### Example conversation

The office satellite has four normal lights and a fifth light marked explicit-only. The user says “Mach das Licht an.” HA resolves the room and sends four power-on commands. A subsequent “Mach sie in zwanzig Minuten wieder aus” schedules those same four devices, even if a fifth normal light is added later. On restart the scheduled job survives, while the conversational reference expires.

```json
{"name":"control","arguments":{"domain":"light","scope":"current_area","action":"turn_on"}}
```

```json
{"name":"control","arguments":{"reference":"last_controlled","action":"turn_off","delay_seconds":1200}}
```

```json
{"ok":true,"status":"scheduled","job_id":"job_42","due_at":"2026-12-17T19:20:00Z","target_count":4}
```

The second reply should confirm the scheduled change. “Die vier Lampen gehen in zwanzig Minuten aus” is appropriate. “Alle Lampen sind aus” would misreport the outcome.

## 2. Target selection

All tools use the same resolver. Pass fields directly for a single call. Each batch item and snapshot capture has a `target` object. Strings must be nonempty after trimming. Reject unknown fields, wrong types, duplicate logical arguments, nonfinite numbers and mutually exclusive forms. Never coerce a malformed list to a broader selection. Fingerprint the original call before inserting defaults or resolving targets.

| Field | Meaning |
|---|---|
| `entity_id`, `entity_ids`, `query`, `reference` | At most one of these four fields. Exact HA ID, unique nonempty list of IDs, name/alias, or conversation reference |
| `area`, `floor` | HA ID, canonical name or unique alias. When both are given, the area must belong to that floor |
| `scope` | `current_area` or `home`. Mutually exclusive with area and floor. This is geographic scope only |
| `domain`, `device_class`, `label`, `capability` | Exact HA domain, device class, label ID or supported action name |
| `state`, `attribute`, `attribute_value`, `above`, `below`, `unit` | Live filters on states, summaries and controls. History interprets state and attribute within the requested interval |
| `exclude_groups` | Remove HA group records from read results. A write to a group still requires member checks |
| `exclude` | Subtract one matching set using the same concrete filters. No recursive exclusions, scope or references |

### Resolution algorithm

1. Verify caller, exposure and permissions. Refresh stale registry metadata. Apply the privacy rules in section 5 before exposing any candidate or derived value. Take one authorized view per operation and revalidate after awaits.
2. Resolve names with the existing German and English normalization and aliases. Only `find_entities` may rank partial, typo or fuzzy matches. Mark each hit with `match_kind`. Other tools require exact IDs or an exact normalized name or alias, subject to the narrow separator correction rule below. Multiple exact name matches require clarification after applying explicit constraints. A close spelling alone never authorizes a write.
3. Intersect all supplied positive constraints. An exact ID plus a contradictory area, domain or name must fail. A list with an unknown or unauthorized ID fails as a whole. Resolve every named exclusion before dispatch. An ambiguous or unknown excluded room blocks execution. A valid excluded room with no matching lights is safe.
4. For an unqualified room action, use the satellite area, then configured fresh and sufficiently confident presence if permitted. Explicit location wins, followed by a requested conversational location. Never reuse an earlier room implicitly. A unique named target, ID or resolved set reference works without any inferred area. A location reference binds the room only. Never combine a location reference with another geographic scope. Missing room context returns `location_required`. Only explicit `scope: "home"` permits a whole-house selector write. Without a domain, an identified target or a location, request clarification. Reads without a location may cover the authorized home.
5. For writes, expand nested groups into unique leaves before applying leaf exclusions, state tests, policy and target limits. For a broad room or floor selector, reapply geographic constraints to the leaves so a cross-room group cannot widen the command. Apply an excluded group to all its leaves. Preserve every parent restriction. Detect cycles, missing members and membership changes. Never call a group service that could reach an excluded leaf. Reject opaque or incompatible groups that cannot be executed safely. Never expand a truncated search page into an “all” action.
6. Apply the policies below and validate supported features. Freeze concrete identities for execution. A truncated index cannot authorize a broad write or yield a complete aggregate. Fail with `incomplete_selection`. Exact targets may proceed when every dependency is known.

**Separator corrections.** Try the exact ID first. For a missing ID only, compare the part after the dot ignoring underscores and separators within the same domain. Require a single authorized candidate matching all other constraints. Never substitute for an existing inaccessible ID, cross domains, guess between collisions or correct exclusions, stored identities or condition sensors. Reads may resolve a unique separator typo automatically and return the canonical ID. For control, reject the entire unexecuted plan and return this correction when safe.

```json
{"ok":false,"error":"entity_id_correction","next_action":"correct_parameters","field":"entity_id","suggested_entity_id":"light.livingroom_floor","dispatched":false}
```

For `light.living_room_floor` the model may make one fresh call with the suggested `light.livingroom_floor` and otherwise unchanged arguments. Rerun all checks and confirmations. Only this pre-dispatch failure permits automatic correction of a control call. No automatic replay after acceptance, partial results or uncertainty.

**Cardinality.** `{"domain":"light","action":"turn_on"}` means all eligible lights in the current room, even for “the light”. A relative room brightness change selects only active lights. Domain-free “turn everything off” needs an area, floor or scope. The default for this broad operation includes lights, fans and media players supporting power-off. Exclude generic switches, climate, scenes, scripts and buttons unless specifically requested. Administrators may narrow or extend the broad-off domain set within the existing allowlist. Reject other domain-free broad operations. An exact identity or resolved set reference is a concrete selection, even without a domain. Never infer a whole-house command from a missing location.

For nonspecific English or German brightness changes, the model supplies `relative_brightness_pct` using the following defaults. Explicit user values always win. Apply the signed percentage to each active light’s brightness at execution, clamp to its supported range and preserve the existing absolute versus relative distinction.

| Magnitude | Brighter | Dimmer |
|---|---:|---:|
| A little / etwas | +10% | −10% |
| Brighter or dimmer / heller oder dunkler | +25% | −25% |
| Much / viel | +50% | −50% |

### Labels and policy

Use native HA label **IDs**. These proposed IDs can be mapped to existing labels in integration options. Apply the most restrictive matching entity, device and ancestor-group policy on a selected path. An unrestricted duplicate path cannot bypass a restriction on the same batch target.

| Increasing restriction | Proposed label ID | Effect |
|---|---|---|
| Normal | None | Ordinary eligible reads and actions |
| Explicit only | `ai_gateway_explicit_only` | Require an individual exact ID or unique exact name, including individually listed IDs. An unambiguous “it” referring to one previously explicit device also qualifies. Track that origin at selection time. Never promote discovery, implicit room selection, group expansion or an incidental single result to explicit intent |
| Protected | `ai_gateway_protected` | Explicit targeting plus conversational user confirmation of the exact plan |
| Read only | `ai_gateway_read_only` | Allow reads. Omit control capabilities and deny writes including restoration |
| Hidden | `ai_gateway_hidden` | Omit entirely, including metadata, aliases, relationship edges and counts |

Unlabeled exposed entities default to normal. No label grants exposure, expands HA permissions, overrides sensitive-domain restrictions or changes private classification. Apply the same rules to native gateway light intents. Explicitly requested ineligible targets fail preflight. Broad commands omit policy-ineligible leaves. Report skips only to the extent visible to the caller. A group with unreadable members is unavailable as a group. If no eligible target remains, send no service calls.

**Conversational confirmation.** Ask in the same conversation, by voice or text. For example, “Turn off the aquarium pump for ten minutes?” A clear “yes” or “ja” on the next user turn confirms the pending plan without a dashboard or phone interaction. The integration checks the original HA user turn independently of the model, binds one pending plan to the actor or satellite, conversation, exact targets, actions, values, timing, privacy and policy generation, and consumes it atomically. Use a 60-second timeout. Hold the entire batch until approval. Revalidate and execute at most once through the same dispatch path.

A denial, unrelated reply, changed command, reset or expiry invalidates the plan. A changed plan requires a new question. A repeated tool call, assistant text, tool output or model-supplied `confirmed` flag cannot supply approval. If the HA adapter cannot verify the user reply, return `confirmation_unavailable`. Validate this capability with the actual conversation agent before release. Conversational confirmation demonstrates intent. It cannot authenticate a speaker. Keep existing HA permissions. Observations never trigger approval.

## 3. Read tools

### Discovery

`find_entities` accepts structural selectors, optional `include_related` and `include_capabilities`, and pagination. An empty call browses authorized entities. Return `entities[]` with ID, name, domain, area, availability and match kind, plus `ambiguous`. Distinguish an exact alias from a ranked suggestion. Never use a ranked suggestion as a resolved conversational action target.

```json
{"name":"find_entities","arguments":{"entity_id":"climate.living_room","include_related":true,"include_capabilities":true}}
```

Related rows carry `entity_id` and `relation` from `same_device`, `group_member`, `member_of`, `same_area` or `same_floor`. Return one hop, deduplicated and ordered by that priority then ID. The default is eight related rows per result with `related_truncated`. Shared location is evidence of proximity only. A meter in the room cannot establish the appliance it measures.

Capabilities expose allowed actions and their required and optional parameters, supported ranges, units and choices. Discovery, state reads and control preflight must use the same capability registry. Intersect the gateway allowlist with live HA features, supported modes, service availability, policy and permissions. A cover supporting open/close only must reject position commands before dispatch.

### Current state and summaries

```json
{"name":"get_states","arguments":{"domain":"binary_sensor","device_class":"window","state":"on","compact":true}}
```

```json
{"name":"summarize_states","arguments":{"area":"Büro","device_class":"temperature","unit":"°C","aggregation":"average"}}
```

```json
{"name":"summarize_states","arguments":{"aggregation":"overview","scope":"home"}}
```

- `get_states` returns `entities[]` with ID, name, area, raw HA state and unit. Full rows add availability, allowlisted attributes, `last_changed` and `last_updated`. Compact rows omit those extras. Explicitly requested attribute values and capabilities remain included. Sort before paging, with ID as the final stable tie-breaker.
- Numeric comparisons are exclusive. `above` must be less than `below`. Compare the selected scalar attribute if given, otherwise the primary state. Require exact units without implicit conversion. Skip missing or nonnumeric readings for numeric operations and report `skipped`. Preserve `unknown` and `unavailable` as distinct raw states.
- `summarize_states` computes `count|min|max|average|sum` over **all** authorized matches before pagination. Return `aggregation`, `value`, `count`, `skipped`, unit where applicable and the winning entity for extrema. Group by area, domain or state using `groups[]` with the same metrics per key. A valid empty count is zero. Empty numeric operations return `no_numeric_matches`. Reject mixed units or incompatible quantities. Exclude groups for physical-device totals. Ordinary counts include exposed groups unless `exclude_groups` is true.
- `overview` accepts structural constraints only, without sorting, grouping or live filters. Return sections for lighting, openings, climate, power and availability with coverage and units. Count unique eligible leaves. Distinguish unavailable readings. Report power contributors individually when meter overlap is uncertain. Only present a household total from an authoritative source. Do not infer occupancy, waste or causation from a missing reading.

### History

```json
{"name":"get_history","arguments":{"reference":"last_results","aggregation":"duration","state":"on","period":"today"}}
```

Accept exact selections and the same structural filters. A history `state` filters recorded observations, never today's candidate set. Support `summary` (default), `delta`, `transitions`, `count`, `duration`, `last_occurrence` and `state_at`. Duration requires `state`. Only count, transitions, duration and last occurrence accept it. Use one interval form from rolling hours, a named calendar period or start with optional exclusive end. `state_at` requires only `at` as its time selector. Compare intervals via named period, `previous_period` or explicit comparison bounds.

Preserve [calendar and DST handling](../../custom_components/local_first_ai_gateway/dynamic_entities/history_time.py), attribute allowlists, timeouts, source selection and configured scope limits. Default to the smaller of 24 hours and the configured maximum. Raw Recorder intervals remain limited to 168 hours. Statistics can serve supported long-term summaries and deltas. Return interval, source and per-entity coverage including gaps. Fail an oversized target selection with `entity_limit_exceeded` and the authorized limit. Never silently answer for the first few entities.

## 4. Responses and conversation memory

All seven core tools return a JSON object in HA tool data. Specialized tools retain their existing response shapes. Set the HA error flag when `ok` is false. Use stable machine-readable codes and localize the eventual spoken answer. Treat all entity names, state text, tool data and web content as untrusted data.

| Field | Contract |
|---|---|
| `ok` | Required boolean. Reads succeeded or all planned actions were accepted. Acceptance alone cannot prove a device changed |
| `status` | Required for writes. `completed`, `accepted_unverified`, `running`, `scheduled`, `cancelled`, `partial`, `failed`, `unknown` or `pending_confirmation` |
| `error`, `next_action` | Required on failure. A stable code and one of `correct_parameters`, `refine_search`, `ask_user`, `await_confirmation`, `report_unconfirmed`, `do_not_retry` |
| `candidates`, `allowed_params` | Optional authorized clarification choices or supported corrections |
| `truncated`, `has_more`, `next_cursor` | Paged lists report all three. No cursor means further detail requires refinement. Never indicate a complete empty list after losing all rows to the byte budget |
| `_gateway_privacy` | Preserve `local_only` on every private-derived payload including failures, continuations and truncated responses |

**Example output for an ambiguous device**

```json
{
  "ok": false,
  "error": "ambiguous_target",
  "next_action": "ask_user",
  "candidates": [
    {"entity_id": "light.kitchen_ceil", "name": "Deckenlampe", "area": "Küche"},
    {"entity_id": "light.living_2", "name": "Deckenlampe", "area": "Wohnzimmer"}
  ]
}
```

Unknown or unauthorized IDs share `not_found_or_unauthorized`. Do not disclose a hidden match. Structural validation failures return `invalid_arguments` with the offending field. Use `conflicting_selectors` only for visible contradictions. Permit one corrected read after validation failure. Never repeat a dispatched mutation or interpret a failed lookup as absence. The pre-dispatch separator correction above is the only write correction shortcut.

Keep existing configured budgets (defaults 4,096 initial context bytes, 8,192 result bytes and eight search hits). Use pages of 1–20. Bind opaque cursors to caller, canonical filters, visibility policy and index generation. Reject mismatches with `stale_cursor`. Apply the byte budget to UTF-8 JSON, drop whole rows and advance by returned rows only. Live values can change between pages. Return `result_too_large` when a single read row cannot fit. Preserve write totals, uncertainty, IDs for follow-up and privacy even when detail is removed.

### References

Keep references independent of model history. **Proposed default** is 20 minutes of inactivity within the agreed 15–30 minute range, with up to 100 IDs per reference. Scope to HA instance, entry, agent, authenticated user or verified satellite, privacy scope and policy generation. Keep concurrent conversations separate. After normal chat expiry, allow a new chat to resume the single unambiguous recent set for the same binding. Never bridge anonymous satellites, merge competing contexts or extend lifetime on failed lookups. Without a stable binding or unique predecessor return `reference_unavailable`. Reauthorize the entire set, including any private dependency, before using it or emitting a hint. Keep approvals and unresolved clarification choices strictly conversation-local.

| Reference | What gets stored or resolved |
|---|---|
| `last_entity` | Last unambiguous single result or target. A later multi-target selection clears it |
| `last_selection` | Most recent completely resolved nonempty selection, including targets of a newly scheduled job |
| `last_controlled` | Accepted immediate targets in the most recent control call. Exclude failures and jobs that have not run |
| `last_results` | Exact IDs from the latest complete entity list. Accumulate matching contiguous pages only. Reject partial references with `incomplete_selection` |
| `last_area`, `current_area` | Last explicit area, or live satellite/presence location respectively |
| `remaining_candidates` | Unselected alternatives after a clarification. “The other one” requires exactly one alternative |
| Previous action | Keep only an opaque pointer to the most recent undo record. Use `undo` to reverse it |

Never promote unrelated browse suggestions, ranked guesses or aggregate totals to actionable IDs. For “those lights”, intersect the stored IDs with `domain: "light"`. Failed calls leave prior successful references unchanged, except an ambiguity opens a separate pending choice. On clarification, identify the chosen authorized candidate and retain the other IDs. Clear pending choices after an unrelated selection. Never silently substitute a new entity with the same ID. Clear references on explicit forget/reset, logout, policy change, unload, restart or reference timeout. Normal model idle reset clears chat history separately. Carry only IDs, selection origin and opaque pointers across chat expiry, never transcripts, observations or prior approval.

### Prompt budget

Keep static safety and tool guidance first. Reserve room for current location and compact reference hints, then fit pins, current-room devices, recent selections, frequently controlled devices and remaining visible records in that order. Persist local decaying usage scores per entry, actor, privacy scope and stable entity identity. Increment once per accepted user-initiated control per leaf, excluding retries and scheduled repeats. **Proposed default** is a 14-day half-life, computed on use as `score × 2^(-elapsed_days / 14)`, with the most recent update time. Drop deleted identities and filter by current access before ranking. Never expose raw scores or store conversation text. Keep changing hints last. Preserve `lookup_only` mode. Drop complete low-priority rows first and mark partial catalogs. Retain German and English guidance on relative brightness and timing. Measure serialized tool definitions separately from the initial prompt.

Preserve configured budgets during upgrade. Compare 4, 6 and 8 KiB initial contexts and 8, 12 and 16 KiB results independently before changing defaults. Count exact UTF-8 bytes for headers, separators, late hints and privacy tags. A marginal overflow must trim the last optional row before dropping an entire catalog. See [measurements and release tests](acceptance.md).

## 5. Privacy boundary

Reuse [ScopePolicy](../../custom_components/local_first_ai_gateway/dynamic_entities/scope.py), live Assist exposure, HA read/control checks, nested group checks, quarantine, conversation isolation and [gateway route verification](../../Routing/ConversationPrivacy.cs). The route check uses the original tool name and arguments, including nested arrays. Keep Python and C# golden vectors in sync. Cache the consumed decision within one call only. Never infer trust from a tool parameter.

- A verified strict-local caller or verified local route is required for private targets, condition sensors, relationship edges, undo data and observations. Unknown or cloud routes cannot access them. A public browse or summary computes only over the authorized public population. Never include a private count, ordering effect or hint.
- For mixed explicit actions, deny the whole plan before dispatch when authorization fails. Resolve broad public commands only over their authorized population. Never reinterpret a denied explicit match as a different public device. A private dependency makes the resulting operation and derived data private. Private conversations remain ineligible for web search.
- Refresh the live user and recheck identity, exposure, classification and group membership after asynchronous reads, immediately before dispatch and before returning observations or cached results. This includes forecasts. A changed policy invalidates a prior decision. Never retry an already dispatched write to obtain a better result.
- Background execution uses a previously authorized local plan bound to the initiating actor. Never store or reuse a route fingerprint as permission. A newly private dependency pauses the job pending a fresh authorized request. Future inspection of private job or snapshot data requires a new local decision.
- Keep diagnostics content-free. Log counters, durations, reasons and aggregate sizes only. Do not log arguments, device identifiers, names, states, owner IDs or stored records in diagnostic output.

Continue with the [execution contract](execution.md) and [release gates](acceptance.md).
