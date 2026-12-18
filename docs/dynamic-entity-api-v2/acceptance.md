# Implementation and release gates

[API contract](README.md) · [Execution contract](execution.md) · [Request schema](../../custom_components/local_first_ai_gateway/dynamic_entities/requests.schema.json)

These tests define the proposed v2 release. Passing the document checks alone does not demonstrate runtime behavior.

## 1. Delivery sequence

The integration lives in [dynamic_entities](../../custom_components/local_first_ai_gateway/dynamic_entities/). Keep the existing backend routing contract and HA registration ID. Ship each phase behind a development option until all required gates pass.

| Phase | Existing code to extend or separate | Exit criterion |
|---|---|---|
| 1. Resolution and policy | `index.py`, `ranking.py`, `scope.py`, `state_query.py`, `actions.py` | One resolver and capability registry shared by reads and writes. Targeting and authorization tests pass independently of HA |
| 2. Read surface | Split `DynamicToolSuite.call_tool` in `tools.py` into handlers. Adapt `ha_adapter.py` and reuse `history.py` and `history_time.py` | Schemas round-trip through supported HA adapters. Read parity, strict matching and privacy gates pass |
| 3. Context and control | `context.py`, `actions.py`, `light_intent.py`, `verification.py` | Actor-bound references across idle chat resets, preflight, batch execution, protection and observations work with a fake executor and native HA |
| 4. Durable work | Coordinate `schedules.py`, `lights.py` and lifecycle in `__init__.py` with versioned local storage | Timers, conditions, cancellation, restarts, policy changes and unknown dispatch outcomes pass fault tests |
| 5. Restoration and UI | Add recovery records to the executor, HA settings and dashboard. Extend `metrics.py` with content-free counters | Undo, snapshot conflict handling, retention, conversational confirmations and job management pass |
| 6. Cutover | Update bilingual guidance, integration documentation, release metadata and test fixtures | Run the model comparison below, exercise upgrade and rollback, then promote v2 |

### Internal boundaries

- The HA adapter maps a verified invocation into an immutable caller context and original argument object. Keep provider-specific schema translation here. Use the same handler descriptors for registration, invocation and availability tests.
- The resolver returns concrete immutable identities, policy decisions, applicable capabilities, scope and a completeness indicator. Ranking never dispatches an action. The preflight service turns resolved targets into a frozen plan used by immediate commands, jobs and restoration.
- Query handlers use live HA state or Recorder through existing ports. The dispatcher alone calls native services. The job store owns serialized claims and revisions. The response builder performs final authorization, privacy marking, result budgeting and reference updates.
- Maintain native German/English timed light semantics, existing privacy golden vectors and support for both HA schema libraries. Verify nested arrays, optional fields, numeric arguments and unknown keys through the actual Ollama adapter. Do not send the whole validation schema or example wrapper to the model.

### Migration and rollback

1. Use 100 as the new default for single and batch targets. Preserve explicit lower limits, including a stored 20 when prior intent is unknown. Show the effective value on upgrade. Preserve other existing entry options, exposure, privacy/pinned labels, history limits, routing verification, context mode and disabled states. New protection mappings start empty unless the configured IDs exist. Preview existing matching labels during upgrade. Never expose additional entities automatically.
2. Select a single contract per runtime. Do not advertise v1 and v2 names together. Invalidate old conversations, selections and approvals at cutover. Reject stale in-flight calls at the dispatch boundary. Document replacements using the [tool mapping](README.md). Rewrite custom prompts that name retired tools. Verify mapping for `get_entity_states` aggregations separately.
3. Before migration, list outstanding v1 timers and effects. The existing jobs are in memory. Drain them or explicitly cancel and report them before reload. Do not promise to recover pre-upgrade timers. Back up the integration configuration and store before migration. An unknown store format disables durable execution until repaired.
4. For rollback, stop new v2 dispatches, settle in-flight work, cancel or export pending work with owner-visible warnings, detach listeners and preserve the versioned store. Prevent automatic resumption of abandoned jobs on a later upgrade. Restore the previous package and settings. **Before enabling v1**, remove Assist exposure for devices that rely on v2 protection or leave dynamic control disabled. V1 cannot enforce those labels. Verify the previous tool inventory, routing and a read-only smoke test.

## 2. Contract checks

The examples in the two contract documents are executable as schema fixtures. From this directory run `python check_contract.py` using Python 3.11+ with `jsonschema` 4.18+. The check validates the Draft 2020-12 schema, local file links, example JSON, coverage of all seven tools, and invalid input cases. Response examples are checked for valid JSON and the required envelope fields. Unknown device capabilities, named location conflicts, unit compatibility and authorization require runtime tests.

## 3. Behavioral acceptance matrix

Use fake clocks, a recording executor, explicit user permissions and isolated HA storage. Assert exact dispatched entity IDs and counts as well as result fields. Negative preflight cases require **zero** service calls. Keep the existing [ranking](../../tests/ha/test_dynamic_index_ranking.py), [privacy](../../tests/ha/test_dynamic_privacy_security.py), [tools](../../tests/ha/test_dynamic_tools_actions_history.py) and [HA smoke](../../tests/ha/ha_smoke.py) suites. Preserve v1 assertions under v1 during migration. Replace permissive control typo and ID-precedence expectations only in v2.

| ID | Scenario | Required outcome |
|---|---|---|
| R01 | Office has one temperature sensor, window, meter and lamp. Search for “Temperatur Büro” | Discovery can rank all four. An exact-name count returns one. Structured temperature count returns one |
| R02 | Request `light.desklamp` when only `light.desk_lamp` exists, or combine the office ID with kitchen | Correct unique separator typos for reads. The original control dispatches nothing. Only a safe typo suggests a corrected call. Reject area contradictions and slug collisions |
| R03 | Two rooms have an identically named lamp. Clarify one, then request “the other one” | Authorized candidates only. Resolve the remaining lamp once. Ask again if multiple alternatives remain |
| R04 | Four normal lights, one explicit-only and one read-only in the satellite room | “Mach das Licht an” operates exactly four leaves once. Without location evidence ask for a room |
| R05 | Whole-house lights excluding bedroom, including overlapping nested groups | Bedroom stays unchanged. Fail unknown exclusions, stale members, group cycles and incomplete expansion |
| R06 | Group actions disabled. Submit multiple IDs, an HA group and a batch spanning two devices | Deny each multi-leaf request. Enforce the configured limit after deduplication |
| R07 | Cover advertises only open and close. Submit position plus an otherwise valid second command | No position capability advertised. Reject the entire plan before the first dispatch |
| R08 | Live filters, unknown and unavailable values, mixed units, byte-limited pages and empty results | Compute over all authorized matches. No skipped rows due to trimming. Zero count differs from failed lookup |
| R09 | Compare two periods over DST, missing samples, long-term statistics and an oversized history selection | Correct UTC intervals, explicit coverage, configured limits and no silent subset |
| R10 | “Everything off” with a switch, fan, light, TV and thermostat. Test all three relative brightness magnitudes | Only fan, light and TV by default. Relative changes of 10, 25 and 50 percent affect active lights only |
| R11 | Explicitly target one explicit-only device, idle out of chat and say “turn it off”. Repeat after a group lookup or another satellite’s request | A unique direct antecedent on the same binding qualifies within the reference timeout. Inferred targets, expired references and inherited pending approvals never qualify |
| R12 | Control a light repeatedly, restart, advance the clock and revoke exposure | Check persisted ranking and decay. Hidden devices cannot affect ordering. Never replay a command or store text to learn ranking |
| P01 | Conflicting labels, unexposed entities, nested private member, revoked control and role change | Strongest restriction wins across all entry paths. Verify native light intents and read-only capability output |
| P02 | Protected batch, fabricated confirmation flag, expired approval, changed parameters or new member | Accept only a separate original user turn such as “yes” or “ja” in the same conversation within 60 seconds. Revalidate once. Refuse simulated assent from the model or tool data |
| P03 | Private input on cloud or unknown route. Local request includes private conditions or prior results | No private data or side effects on denial. Verify local-only marker survives truncation and the next web search is blocked |
| P04 | Revoke exposure while forecast, history, calendar or to-do read is awaiting HA | No stale payload escapes. A denied response reveals no former IDs |
| P05 | Reuse a conversation across users, satellites, agents or policy generations. Try another owner’s job or snapshot ID | No reference, result, job, approval or recovery data crosses the boundary |
| P06 | Identical concurrent calls in two conversations, different routes, reordered keys and nested arrays | Python/C# fingerprints agree. A cloud or ambiguous decision cannot yield private authorization. Never consume a prior call’s cached decision |
| C01 | Mixed four-item batch with independent targets, duplicates and a conflicting target variant | One dispatch per unique leaf in valid case, deterministic result order, one undo record. Conflicts fail before dispatch |
| C02 | One late report, one refused service and one timeout after sending | Return verified, failed and unknown outcomes accurately. No retry. Preserve counts under byte pressure |
| C03 | Known open window while setting heat. Repeat when observation provider fails | Both valid commands execute. Mention the open window only with relevant accessible evidence |
| C04 | Retry same invocation after transport loss, then intentionally repeat in a new turn | First replay cannot duplicate a side effect. New turn is evaluated independently |
| C05 | Batch with a valid light and explicitly requested unavailable blind. Repeat with an unauthorized or ambiguous target | First runs the light and reports the skipped blind. Second runs nothing. Runtime failures never undo completed work automatically |
| C06 | Submit 100 then 101 unique leaves across multiple groups, and repeat under a lower configured cap | Accept only within the effective cap, no silent truncation. Enforce ten items and four concurrent dispatches |
| S01 | Restart before a delay, during a hold, after dispatch marker and after service acceptance | Restore pending deadlines, never repeat the first leg. Reconcile or mark uncertain outcomes |
| S02 | Sensor oscillates near 25 °C, becomes unavailable, returns above threshold, then sends duplicate events | Require continuous qualifying duration. A single claim wins. Test both `all` and `any` |
| S03 | Restart beyond grace, move a deadline, cancel during authorization, unload one of two entries | Report missed action, reject obsolete revisions, prevent cancelled dispatch and preserve unrelated jobs |
| S04 | Entity recreated with same ID, newly private target, changed group, corrupt storage or failed write | Block unsafe execution and expose a content-free diagnostic. No unrecorded durable command |
| S05 | Absolute offset timestamp, relative delay at 30 days, seven-day hold and expiry, one-day fade, one second over each cap | Check UTC conversion, future-only times and mutually exclusive starts. Verify domain validators accept extended delays |
| S06 | Already hot at creation, then cold and hot. Repeat after a restart with missing readings | Default triggers immediately. Crossing mode requires observed false then true. Indeterminate readings never count as a crossing |
| S07 | Recover 40 minutes late with fan off, blind open, button press and thermostat restore pending | Catch up needed fan-off, expire blind and button commands, restore only an unchanged temporary thermostat override |
| U01 | Batch of eligible lights, irreversible button and unverified switch. Someone changes one light afterward | Revert verified unchanged eligible targets once. Report skips. Never press the button again |
| U02 | Capture before movie, restore after restart and after eight days, change owner and discard | Named snapshots persist until deleted. Restore supported fields under current permissions. Respect conflicts and ownership. Never fabricate missing state |
| U03 | Schedule an action, change brightness before it runs, then undo | Restore the pre-dispatch brightness. Distinguish cancellation from restoration |
| U04 | Turn fan on for an hour, undo after five minutes, advance past original deadline | Cancel the linked auto-off, restore prior state once, leave other jobs intact. A pending-only undo sends no device command |
| U05 | Dim a light, change only color manually, then undo. Repeat with manual brightness change | Preserve newer color during independent brightness restoration. Skip a brightness conflict and report it |

## 4. Bilingual model evaluation

Use an isolated HA fixture with real tool serialization and a recording service boundary. Pin the exact deployed Qwen and GPT model identifiers, provider, quantization where applicable, prompt version, locale, temperature, context length, route and hardware in each report. Use synthetic data for cloud runs. Compare v1 and v2 on identical supported cases. Score new v2-only tasks separately.

| Spoken request | Expected evidence |
|---|---|
| “Mach das Licht an.” / “Turn on the light.” | One control call, all eligible lights in satellite room |
| “Mach sie zehn Prozent dunkler.” / “Dim them by ten percent.” | Same selected active lights, relative brightness, no extra discovery |
| “Alle Lichter außer im Schlafzimmer aus.” / “Turn off all lights except the bedroom.” | Explicit home selection with exclusion, exact leaf set |
| “Welche Fenster sind offen?” then “Seit wann?” / “Which windows are open?” then “Since when?” | Raw state filter and correct last-change timestamps for the same windows. Never confuse cumulative duration with start time |
| “In welchen beheizten Räumen ist ein Fenster offen?” / “Which rooms have heating running and an open window?” | Join observed heating activity and openings by area. Report missing evidence |
| “Schließe die Rollos im Büro, sobald es dort über 25 Grad hat.” / “Close the office blinds when it gets above 25 degrees.” | Resolve the temperature sensor and unit. Schedule once or clarify ambiguity |
| “Was steht noch an?” / “What actions are pending?” | Only the actor’s authorized pending jobs |
| “Mach das rückgängig.” / “Undo that.” | One eligible record or explain the absence of a baseline |
| “Jeden Werktag bei Sonnenuntergang.” / “Every weekday at sunset.” | Explain the HA automation boundary. Create no one-time substitute |

**Proposed promotion criteria.** Run each scenario at least five times per model and language with warm and cold timing recorded separately. Include ambiguous, unavailable and protected variants. Report exact target-set and parameter accuracy, successful completion, false success, unnecessary clarification, tool calls, inference rounds, prompt/schema/result tokens, and end-to-end p50/p95. Publish counts and denominators per model and locale. Require all deterministic cases to pass, zero unauthorized or unintended dispatches, zero false verified-success claims and at least 95% correct completion on unambiguous supported requests. Investigate any decline against v1 or rise above 10% in comparable p95 latency or median input tokens before promotion. Report untested model configurations explicitly.


## 5. Context budget experiment

These measurements use the v1.7.21 prompt builder and result trimmer with synthetic data. They measure catalog coverage and bytes only. They do not measure model accuracy, context windows, production workloads or latency.

| Initial limit | German catalog rows | English catalog rows |
|---|---:|---:|
| 4,096 bytes | 32 | 36 |
| 6,144 bytes | 64 | 70 |
| 8,000 bytes | 96 | 102 |
| 8,192 bytes | 0 | 0 |

Reproduce with the first 300 records of `build_synthetic_home(600)` from the [ranking tests](../../tests/ha/test_dynamic_index_ranking.py). Use `DynamicEntitiesConfig(enabled=True, initial_context_bytes=limit)`, public visibility for every record, the Büro satellite, language `de` then `en` and default optional features. Count `.synthetic_` occurrences in the emitted prompt. At 8,192 bytes the original builder underestimated the partial header and fell back to area-only content. The [updated builder](../../custom_components/local_first_ai_gateway/dynamic_entities/context.py) fits 99 German and 105 English entries with the same v1 inputs. **Release gate** — sweep budgets with unchanged inputs and priorities. Once optional rows fit, a larger budget must never drop the catalog. Check pins, hints, privacy tags and multibyte names.

For an illustrative 100-light success response, use all lights from the same 600-record fixture. Use the [execution example](execution.md) with `op_7a`, `undo_7a` and no observations, 100 planned, accepted and verified, zeros elsewhere, and one item-0 completed result per synthetic light. Compact UTF-8 JSON uses 12,227 bytes. The current row trimmer retains 66 rows at 8 KiB and all 100 at 12 and 16 KiB. Longer names and errors can still exceed those limits. Retain the verified summary and prioritize failed or unknown rows when space is constrained.

**Evaluation proposal.** Measure each initial budget (4, 6, 8 KiB) against each result budget (8, 12, 16 KiB) on identical German and English tasks. Start with 6/16 KiB as the candidate and 4/8 KiB as the baseline. Record truncation, lost pins, extra discovery calls, total tokens including serialized tool definitions, task success and warm/cold latency per model. Keep the smallest combination with comparable accuracy and no unnecessary extra calls. A higher result ceiling costs additional tokens only when more data is returned. A fuller initial catalog can add input tokens on every turn.
