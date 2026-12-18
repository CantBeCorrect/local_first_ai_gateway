# Control, persistent jobs and recovery

[API contract](README.md) · [Request schema](../../custom_components/local_first_ai_gateway/dynamic_entities/requests.schema.json) · [Release gates](acceptance.md)

## 1. Control

Single commands use flat selectors. Allowlisted action-specific values go in `params`. Common light parameters may be top-level as shown. Reject repeated fields across both locations. Timing belongs at the call level. An immediate action omits timing. The schema validates structure. Runtime validation must also enforce the [existing domain and parameter restrictions](../../custom_components/local_first_ai_gateway/dynamic_entities/actions.py), live capabilities, numeric ranges and conflicting colors, brightness and timing.

**“Turn on the light.”** Select all eligible lights in the current room.

```json
{"name":"control","arguments":{"domain":"light","action":"turn_on"}}
```

**“Make them 10% dimmer.”** A 60% brightness becomes 54%. Absolute `brightness_pct: 10` would set 10%.

```json
{"name":"control","arguments":{"reference":"last_controlled","domain":"light","state":"on","action":"turn_on","relative_brightness_pct":-10}}
```

**“Turn off every light except the bedroom.”**

```json
{"name":"control","arguments":{"scope":"home","domain":"light","exclude":{"area":"Bedroom"},"action":"turn_off"}}
```

**“Turn off the TV, close the blinds, dim the lights and set the thermostat.”**

```json
{
  "name": "control",
  "arguments": {
    "actions": [
      {"target":{"entity_id":"media_player.living_room_tv"},"action":"turn_off"},
      {"target":{"area":"Living Room","domain":"cover"},"action":"close_cover"},
      {"target":{"area":"Living Room","domain":"light"},"action":"turn_on","brightness_pct":20},
      {"target":{"entity_id":"climate.living_room"},"action":"set_temperature","params":{"temperature":21}}
    ]
  }
}
```

Allow 1–10 items and four concurrent independent HA service calls. The default and maximum are 100 unique leaf targets for a single action or an entire batch combined. Honor any deliberately configured lower limit. An item has one target and one action. No nested batches. All items share a start time or condition. Reject incompatible shared timing. Use separate calls for independent schedules.

### Plan and dispatch

1. **Identify the invocation.** Use a trusted HA invocation ID or a stable adapter ID bound to the conversation turn and tool ordinal. Persist an operation ID and digest of the canonical bound plan. Reject reuse with different arguments. A duplicate with the same arguments returns the authorized prior outcome or `invocation_in_progress`. Never deduplicate distinct intentional turns by matching text alone. If the adapter cannot identify a replay, do not claim replay protection. Require stable invocation identity for durable operations.
2. **Resolve once.** Use the [shared selection rules](README.md). Deduplicate identical leaf actions. Fail conflicting commands to the same entity with `conflicting_actions` before dispatch. Apply group enablement and target limits to unique leaves regardless of IDs, selectors, references or batch shape. Reject a multi-target operation when group actions are disabled. Keep zero-based source item indexes for output. If two batch items deduplicate to one dispatch, retain both indexes in its result.
3. **Preflight the whole plan.** Check authorization, policy, selected features, parameters and confirmation before the first side effect. Reject invalid or unsupported items together. Use hybrid validation. An authorized but temporarily unavailable device is skipped and reported, even if explicitly named in a batch. Continue with eligible devices. Distinguish temporary unavailability from a missing target, unverifiable permission, ambiguity, conflict or unsupported action. Those errors reject the entire plan. If nothing remains, return `no_eligible_targets`. Never silently narrow an invalid item to another action.
4. **Capture and execute.** Serialize conflicting writes by stable entity identity. Revalidate each leaf, capture reversible fields and persist a dispatch marker before sending a service call. Use native HA services with the initiating context. Parallelize independent targets only. Once dispatch begins, one failure does not roll back successful devices. Report per-target outcomes in input order. Never automatically roll back successful changes after a runtime failure. Scenes and scripts can have indirect effects the gateway cannot inspect. Preserve the existing disclosure and require explicit selection of these domains.
5. **Observe and finalize.** Use the [outcome predicates](../../custom_components/local_first_ai_gateway/dynamic_entities/verification.py) and shared bounded observation window. Never resend to verify. Save actual post-state, release locks, update references and emit one undo record for the eligible subset. A lost response after dispatch is `unknown`. Explicitly distinguish a job accepted for later from a service accepted by HA.

### Example output after execution

```json
{
  "ok": true,
  "status": "completed",
  "operation_id": "op_7a",
  "record_id": "undo_7a",
  "counts": {"planned":1,"accepted":1,"verified":1,"failed":0,"unknown":0,"skipped":0},
  "results": [
    {"item":0,"entity_id":"climate.living_room","status":"completed","service_accepted":true,"state_verified":true}
  ],
  "observations": [
    {"type":"open_window","area":"Living Room","duration_seconds":1080}
  ]
}
```

`planned` counts unique dispatch targets after eligible skips. Accepted includes verified and unverified service calls. Unknown dispatches count separately. A job that has only been scheduled returns `job_id`, `due_at` or `expires_at` in UTC and `target_count` without claiming any device changed. A refusal before dispatch returns `failed`. A pending approval returns `ok: false`, `pending_confirmation`, `confirmation_required` and `await_confirmation`. `partial` means some succeeded and others failed, became uncertain or were observably skipped. Return `ok: false` for partial execution and `next_action: "do_not_retry"`. If all calls were accepted but verification is incomplete, report `accepted_unverified` and `report_unconfirmed`.

Run contextual observations after authorized execution using already available state where possible. Limit observations to three and spend at most 100 ms of additional latency in total. Exclude stale or unauthorized data. Observation failure cannot veto a valid command. The model should mention relevant observations naturally, always disclose incomplete execution and avoid claiming unsupported causes. Example speech is “I set the living room to 24 degrees. The window has been open for 18 minutes.”

## 2. One-time scheduling

```json
{"name":"control","arguments":{"reference":"last_controlled","domain":"light","action":"turn_off","delay_seconds":1200}}
```

```json
{"name":"control","arguments":{"area":"Office","domain":"cover","action":"close_cover","condition":{"entity_id":"sensor.office_temperature","above":25,"unit":"°C"},"for_seconds":120,"expires_in_seconds":28800}}
```

```json
{"name":"control","arguments":{"entity_id":"switch.garden_lights","action":"turn_off","execute_at":"2026-12-24T23:00:00+01:00"}}
```

```json
{"name":"control","arguments":{"area":"Office","domain":"cover","action":"close_cover","condition":{"trigger":"on_crossing","all":[{"entity_id":"sensor.office_temperature","above":25,"unit":"°C"},{"entity_id":"binary_sensor.office_occupancy","state":"off"}]}}}
```

| Timing | Maximum | Rules |
|---|---:|---|
| `delay_seconds` or `execute_at` | 30 days | One future start. Specify an RFC 3339 timestamp with offset or Z. Convert the requested local time in the HA zone, clarify ambiguous or nonexistent times, validate the horizon against UTC now |
| `off_after_seconds` | 7 days | Measured from the accepted start |
| `expires_in_seconds` for conditions | 7 days | Default 24 hours. Count from creation (or from `condition.after` / `execute_at` when set), including downtime |
| `for_seconds` | Shorter than expiry | Continuous truth required |
| `transition` and `cycle_seconds` | 24 hours each | Per fade or cycle |

Durations are positive seconds. `delay_seconds` is mutually exclusive with `execute_at` and `condition`. A `condition` may specify `after` (or top-level `execute_at`, not both) to defer watching until a future RFC 3339 instant within 30 days, and `occurrence` (1–20, default 1) to fire on the Nth qualifying crossing (`occurrence > 1` uses `on_crossing` semantics and rejects `trigger: "when_true"`). Validate these limits in the scheduler and domain validators as well as the request schema. Replace the v1 one-day non-light cap for eligible extended delays and holds.

- `delay_seconds` starts a job after the delay. `off_after_seconds` schedules the approved inverse from each accepted start, for example turn off, pause or stop. Keep the existing domain/action mapping. A delay and hold may coexist. Persist the follow-up before acknowledging it. Never install a follow-up for a failed start.
- `transition` is the duration of a light change. `cycle_seconds` is one rainbow cycle. Retain the [light program semantics](../../custom_components/local_first_ai_gateway/dynamic_entities/lights.py) for relative brightness measured at start, concurrent brightness/color channels, takeover and explicit stop. Future programs survive reload. For an interrupted active fade reconcile the target against remaining time and current ownership. Mark an uncertain effect interrupted instead of restarting it blindly.
- `condition` is a single exact state predicate, a strict numeric interval with an exact unit, or `all` / `any` of 1–8 predicates. Use HA state events plus a timer for sustained truth. No polling by a model. Require authorization for every sensor. Missing, stale, unknown, unavailable and incompatible readings cannot satisfy a predicate. A sustained condition must remain true continuously for `for_seconds`. Reset the timer when false or indeterminate.
- `condition.trigger` applies to the whole expression. Default `when_true` evaluates at creation, on changes and after recovery. If already true, start immediately unless sustained truth is required. `on_crossing` waits for an observed false-to-true edge. A true initial value, missing samples or downtime alone cannot establish that edge. Require a known false baseline after any gap. In either mode start the sustained timer when the qualifying event occurs. Expiry wins at the deadline. Completed conditions never rearm.
- Freeze targets and exclusions when accepted. Never add newly matching devices. Recheck state filters and identities at execution. If conditions, current access or membership invalidate the frozen plan, skip unsafe dispatch and record why. A previous privacy decision cannot authorize additional data sources.

### Managing jobs

```json
{"name":"manage_schedules","arguments":{"operation":"list","limit":5}}
```

```json
{"name":"manage_schedules","arguments":{"operation":"reschedule","job_id":"job_42","delay_seconds":900}}
```

```json
{"name":"manage_schedules","arguments":{"operation":"cancel","job_id":"job_42"}}
```

`list` returns authorized pending jobs, due time, short action summary, current phase and expiry. `get` also returns terminal outcomes while retained. `reschedule` moves a waiting time-based start to now plus the supplied duration or to an absolute `execute_at` within the same horizon. Reject rescheduling a condition, dispatch in progress or started hold. Cancel and recreate a condition to change its expression. `cancel` cancels pending effects only, including pending auto-off, and reports what has already run. Repeated cancellation of the same cancelled job succeeds harmlessly. Never treat cancellation as device restoration. Display active jobs and cancellation in the HA integration dashboard with HA authorization.

### State transitions and recovery

| Stored phase | Transition or restart behavior |
|---|---|
| `waiting_time` | Restore UTC deadline. Apply the action-specific recovery rules below |
| `waiting_condition` | Resubscribe and evaluate current values. Restart continuous timing unless complete evidence proves uninterrupted truth |
| `dispatching` | Use per-leaf markers. Reconcile observable outcomes, never replay a possibly sent command. Mark unresolved leaves unknown |
| `waiting_follow_up` | Restore only the pending inverse, recheck ownership and subsequent changes. Never repeat the original start |
| `blocked` | Permission, identity or policy changed. Require a fresh authorized plan for further action |
| `completed`, `partial`, `failed`, `cancelled`, `expired`, `unknown`, `interrupted` | Terminal. No automatic dispatch |

### Missed actions

Apply recovery per leaf to overdue pending starts and follow-ups. A plan already marked dispatching always follows the reconciliation rule above. Revalidate identities, policy, permissions and newer user changes first. Report every missed follow-up in the dashboard. Never repeat a non-idempotent action to resolve uncertainty.

| Overdue operation | Recovery |
|---|---|
| Light or fan power-off | Execute on recovery if still needed and no newer operation or manual change superseded it. An already-off device needs no call |
| Power-on, opening blinds, starting a vacuum | Execute only within a five-minute grace period. Expire later starts, and never start a duration-based action whose intended end has passed |
| Button press, toggle, scene or script | Expire missed commands without catch-up |
| Thermostat restoration | Compare current mode, setpoint, ownership and any newer schedule. Restore only if the original temporary override remains in effect |
| Other overdue actions | **Proposed default** is to expire and report when safe catch-up cannot be established |

Job revision checks serialize reschedule, cancellation and dispatch. Commit the claim and check cancellation again after asynchronous authorization. Report if cancellation arrived too late. One claim per job, phase and leaf prevents concurrent event callbacks from running the same action twice. HA cannot guarantee exactly-once delivery across a crash.

## 3. Undo and snapshots

```json
{"name":"undo","arguments":{"operation":"revert","steps":1}}
```

```json
{"name":"undo","arguments":{"operation":"capture","name":"Before movie","target":{"area":"Living Room","domain":"light"}}}
```

```json
{"name":"undo","arguments":{"operation":"restore","snapshot_id":"snap_12"}}
```

- `revert` defaults to the last eligible record for the current actor, using the retained previous-action pointer when a conversation has idled out. Accept an explicit record ID or 1–5 steps, newest first. Process successive records against the expected intermediate state and stop on a conflicting chain. A duplicate revert never toggles a device back. `list` returns authorized record and snapshot metadata. `discard` deletes a named snapshot by ID.
- Automatic capture records the reversible changed fields immediately before dispatch and confirmed values afterward. Scheduled jobs capture when they actually run. Eligible fields include light power, brightness and color, eligible switch power, supported cover position, thermostat mode/setpoint, fan speed and speaker volume. Never issue an inverse for buttons, scenes, scripts or irreversible external effects. Identify skipped, unchanged and unverified fields. Link every associated job, follow-up and running effect to its originating operation. Undo reverses the **whole operation**. After authorization and preflight, atomically invalidate pending claims and stop associated effects before restoration. An entirely pending operation is cancelled with no device call. If execution raced with cancellation, reconcile first and skip uncertain inverses. Never cancel unrelated jobs. Keep a pending operation pointer while the job lives, even when its start lies beyond the undo window. Measure the restoration window from actual execution.

For “turn the fan on for an hour” followed by “undo that”, cancel the remaining auto-off and restore the previous power state if unchanged since dispatch. Compare only the fields the operation changed. A subsequent color edit must survive a brightness-only undo when HA supports independent changes. Skip a conflicting field, or the device when fields cannot be safely separated.
- Restore only if the stable entity still exists, the actor remains authorized, required features remain available and no intervening change conflicts with the expected post-state. Use observed attributes, tolerances and available HA context/version evidence. Skip a conflicting device and explain the partial result. Do not infer safety from a matching name. If an automatic restore cannot establish its baseline, skip it.
- An explicit snapshot captures current supported values without needing a preceding gateway action. A user-requested restore previews changes to devices modified independently since capture and requires confirmation before overwriting those changes. Reapply all control policies. Use explicit allowlisted service calls so individual failures remain visible. Arbitrary past scenes cannot be reconstructed if neither a snapshot nor an undo record exists.

## 4. Local storage contract

Use versioned HA `Store` data per owning integration entry, with a single coordinated writer for the shared runtime. Persist deadlines as UTC instants, durations in seconds and IDs as opaque identifiers. Retain HA registry identity and unique identity where available. If identity cannot be verified after restart, block unattended restoration or execution. Never use entity ID alone to bind a replacement device.

| Record | Minimum stored fields |
|---|---|
| Common | Schema version, ID, revision, owner binding, private classification, policy generation, creation and expiration instants |
| Job | Frozen normalized plan, condition identities and expression, timing, phase, per-leaf dispatch state, follow-up, cancellation and result summary |
| Replay | Invocation binding, request and plan digests, status, operation and result pointers |
| Undo | Operation ID, changed fields per leaf, before and verified after values, version evidence and reversal status |
| Snapshot | Name, authorized selected identities, captured allowlisted values and change evidence |
| Usage | Separate local ranking data with actor and privacy partition, stable device identity, score and timestamp. Never use as authorization |

An owner binding includes entry, agent and authenticated user. For anonymous voice use a verified satellite identity and isolate by conversation. Without durable owner identity, retain immediate HA-authorized control with conversation-local undo where possible. Reject persistent operations with `owner_required`. Cross-conversation durable management requires authenticated ownership or an authorized administrator in HA. An anonymous satellite may resume volatile references only and cannot claim another conversation’s stored jobs or undo records. Recheck privacy independently. Never store raw prompts, credentials, web results or whole HA states.

Per entry, retain up to 100 pending jobs, terminal jobs and completed replay records for 24 hours, 50 automatic undo records for up to 24 hours and 20 named snapshots until explicit deletion. Keep active replay claims for the entire job lifetime. Named snapshots have no automatic expiry. Enforce quotas before scheduling. Never evict active jobs or silently replace a snapshot. Fail closed on corrupt or unsupported store versions. Warn if recovery data cannot be saved. Do not dispatch a durable action without its committed claim.

On reload, detach listeners, persist outstanding work and reattach once after HA is ready. Explicit disabling stops dispatch and marks pending work blocked. Unloading another entry cannot adopt or remove its jobs. Removing the owning entry cancels its jobs and deletes its local records. The dashboard must show missed follow-ups and recovery failures even when request-content history is disabled.
