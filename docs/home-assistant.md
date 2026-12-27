# Home Assistant management integration

Version 1.17 supports [standalone llama.cpp on Windows](../windows/README.md#native-llamacpp). The Home Assistant Ollama client can connect to the Linux gateway even when the desktop has no Ollama application. In native mode the Models card searches Hugging Face for public GGUF files. Download or select one before configuring an Assist alias. Dual installations [automatically share compatible native downloads with Ollama](../windows/README.md#sharing-downloads-with-ollama). In native mode the Models card shows the sharing status. Deleting one entry leaves the other backend’s entry intact.

On paired dual installations, unload both engines and select **Compare backends** on the Models card for a shared GGUF. The [comparison job](../windows/README.md#comparing-backends) shows first-token latency, prompt reuse, generation speed, VRAM and simulated tool-call results side by side. It keeps your selected backend and profiles unchanged.

For existing installations, see the [v1.16 upgrade and performance guide](v1.16-upgrade.md). The [current Assist entity API guide](../README.md#assist-entity-api) describes the available schemas. The older version-specific notes below document previous releases.

## Whisper GPU arbitration and speculative prefill

Update the gateway, Windows agent (including its native worker) and HA integration together. The eight settings below are HA entities in **Pipeline → Voice & Assist → Whisper GPU arbitration & speculative prefill**.

**Voice GPU mode** defaults to **auto**. With a paired, reporting audio agent, both Ollama and native GPU model loads wait for an active Whisper GPU transcription. During a load, new desktop transcription uses CPU. Auto keeps Whisper resident when free VRAM covers the greater of **Voice LLM reserve MiB** (default 0) and a matching model digest and context calibration, plus the existing pool headroom. Unknown or insufficient capacity requires verified Whisper release. **Exclusive** always requests release for GPU loads. **Legacy** restores previous handling and is the fallback with older agents. The existing warmup timeout bounds an abandoned reservation. This controls load contention and speculative work, without preempting an answer already streaming.

To opt in to prefill on native llama.cpp, track the Assist satellite in the integration options. Choose **awake_only** or **wake_and_prepare** under Proactive Voice Preparation. Match the profile and preparation context to the HA Ollama conversation agent pointing at this gateway. Enable **Voice speculative prefill** (default off). **Voice prefill cold only** defaults on to preserve the cache after a real answer.

| Entity | Default | Effect |
| --- | ---: | --- |
| Voice prefill max tokens | 4096 | Cap on common prefix tokens |
| Voice prefill batch tokens | 256 | Tokens per cancellation checkpoint |
| Voice prefill yield time | 150 ms | Desktop Whisper switches to CPU if prefill has yet to stop. The N100 path continues independently. |
| Voice prefill timeout | 3000 ms | Total budget from listening, including HA prompt construction and waiting for the model |

During listening, the integration uses the current Assist run's own context to render the system prompt and tools. These may contain sensitive home information and go to the local gateway and desktop before the transcript is known, even if HA subsequently handles the command locally. No tools execute during prefill. The final request carries the full conversation and llama.cpp reuses only matching tokens. Prefill skips ambiguous runs, existing conversations, model pools, mismatched contexts and unavailable HA pipeline internals. It cannot wake or load the desktop on its own. Check the **Voice preparation state** sensor's **prefill** attribute for the last outcome and token count. Compare with cached prompt counts in real requests to verify reuse.

## Voice benchmark

Update the gateway, Windows sidecar and Home Assistant integration together. The test works on a paired standalone native desktop or a dual installation with a shared chat model. Standalone still uses the **Home Assistant Ollama integration** as its conversation client. It needs no Ollama desktop installation.

1. Unload the desktop models. In **Models → Voice benchmark settings**, choose an available Ollama conversation entity connected to this gateway. Its context must be between 1,024 and 65,536 tokens.
2. Choose **Text timing only** or an available Wyoming TTS entity such as Piper. Synthesis sends generated text to that configured engine. No speaker plays audio.
3. Set the simulated time from model readiness to final transcript, from 0 to 5,000 ms. The default is 1,000 ms. This is a per-run test input. It leaves your runtime settings unchanged.
4. Choose **Voice benchmark** next to the model. Confirm the agent and destination. Watch progress or cancel in **Operations and benchmark results**. A pending job expires after two minutes. Once running, the benchmark allows ten minutes for inference and synthesis.

Home Assistant renders the selected agent's system prompt and authorized tools for the initiating administrator in a new conversation without a satellite or prior messages. Room hints and user-specific context may differ from a real satellite. The gateway applies its clock normalization and configured spoken-response guidance. The test sends this potentially sensitive prompt and the schemas to the local desktop, bypasses cloud routing and never executes returned tools. Only aggregate benchmark results enter the job journal.

### Reading the results

Each engine runs four passes with freshly loaded weights in the order **model only → early prompt → early prompt → model only**. Model loading is excluded from both measurements. During the simulated transcription interval, native llama.cpp evaluates the shared prompt prefix without sampling. Ollama runs a one-output-token request with a placeholder. The real synthetic transcript is sent at the deadline or when that request finishes, whichever comes later. Overruns count against early processing. Live Assist prefill is a separate opt-in setting.

- **First reply** measures the first complete spoken-text reply per pass. The savings line compares matched first turns in each pair. A slower early pass is shown as time lost.
- **All replies** includes separate conversations and a follow-up when the preceding reply completed. The sample set uses short English questions at temperature zero. Incomplete replies and unexpected tool requests reduce the completion count. The benchmark does not judge answer quality.
- **First audio** measures from simulated transcript completion through a buffered reply and Home Assistant's acknowledgement of the first Wyoming WAV payload. It includes network time. **Check recorded Assist timings** separately shows real final-transcript-to-first-audio and playback-start intervals from retained local runs for that model across backends, when the satellite reports them.
- **Prompt cache** uses the engine's reported cached tokens divided by total prompt tokens, separately for the first and later requests. **Exact tool calls** requires a single matching function and arguments for supported examples validated against the agent's schemas. A dash means no compatible example or measurement.
- Times show the median and nearest-rank 95th percentile with sample counts. With up to ten spoken replies per mode, the p95 is the slowest observed sample. Repeat runs before drawing conclusions.

## Historical Dynamic Entity API v2 preview

V1 remains the default. To try the [seven core tools](dynamic-entity-api-v2/README.md), first let any v1 timers and effects finish. They cannot migrate across the change. Back up your HA configuration before installing the preview.

1. Copy the ZIP's `custom_components/local_first_ai_gateway` directory into HA's `/config/custom_components` and restart Home Assistant.
2. Open **AI Gateway → Configuration**. Under **Dynamic Home Control**, turn on **Enable discovery**. Under **Dynamic Entity API v2**, turn on **Enable v2 preview**. Review the existing target limit. New configurations default to 100 and existing lower limits are preserved.
3. Review the four label IDs before exposing devices to Assist. The defaults are `ai_gateway_explicit_only`, `ai_gateway_protected`, `ai_gateway_read_only` and `ai_gateway_hidden`. Unlabeled exposed entities have normal access. A device or group label can restrict its members. Protected operations need a separate user reply such as “yes” or “ja” within 60 seconds in the same HA chat.
4. Select **Local First AI Gateway — Dynamic Home Control** for the Ollama agent, update any custom prompts naming old tools and start a fresh chat. Try “Which lights are on?” first.

The default “everything off” scope includes lights, fans and media players. References expire after 20 minutes of inactivity, configurable from 15 to 30. The default initial prompt and result budgets remain 4,096 and 8,192 bytes. For a larger catalog, try 6,144 and 16,384 bytes respectively.

Use `manage_schedules` or the dynamic entities dashboard card to review and cancel pending one-time actions. Cancellation leaves changes that already happened in place. Use `undo` to restore eligible verified changes or capture a named snapshot before a movie. Recurring schedules still require HA automations.

**Before reverting to v1**, cancel outstanding jobs and remove Assist exposure for devices that rely on v2 protection. V1 cannot enforce the four protection labels. The remaining sections describe v1 unless explicitly marked otherwise.

## Voice control for lights

Enable the gateway's Dynamic Entity API and select **Local First AI Gateway — Dynamic Home Control** as the control API for the Ollama conversation agent. Lights must be exposed to Assist.

The gateway API gives the Ollama agent German tool guidance when the Assist pipeline uses German. For example, “Dimme die Schreibtischlampe in zehn Minuten über dreißig Minuten um zehn Prozent. Starte auf derselben Lampe schon in fünf Minuten einen Regenbogen mit 27 Minuten pro Durchlauf.” Common German color names such as Grün and Türkis are accepted directly.

The English sentence file supplies voice commands for the separate built-in Home Assistant conversation agent. For that agent, copy `custom_components/local_first_ai_gateway/assist_sentences/en.yaml` from the installed integration to `/config/custom_sentences/en/local_first_ai_gateway_lights.yaml`. Restart Home Assistant to load the file. The Dynamic Entity API setting also enables the command handler.

- “Dim the desk lamp to 20 percent over ten minutes.”
- “Fade the desk lamp out over half an hour.”
- “Turn off the desk lamp in five minutes.”
- “Turn on the desk lamp for an hour.”
- “Change the desk lamp to blue over two minutes.”
- “Change the desk lamp to green after thirty seconds.”
- “Cycle the desk lamp through the rainbow colors over half an hour and then start from the beginning.”
- “In ten minutes, start fading the desk lamp over thirty minutes to ten percent less than it currently is.”
- “In five minutes, start a rainbow cycle on the desk lamp lasting twenty-seven minutes per cycle.”
- “Stop the rainbow on the desk lamp.”

Relative fades use the brightness when the fade starts. A 10% reduction from 60% sets a target of about 54%. To schedule both effects in one request, say “In ten minutes, fade the desk lamp to ten percent less over thirty minutes, and in five minutes start a rainbow cycle on the same lamp lasting twenty-seven minutes per cycle.”

Pending actions start independently. A new light change takes over any active effect that changes the same setting, so a brightness fade and a color cycle can run together. A power-off ends active fades and cycles on that light. The stop command cancels active and pending timed changes for the light. V1 clears them when Home Assistant restarts or when the integration is reconfigured or unloaded.

v1.1.1 adds raw power diagnostics and independent administrator-confirmed manual sleep/shutdown. See [upgrade and acceptance](v1.1.1-upgrade.md) for dashboard/resource troubleshooting and safe rollout. Earlier sections document v1.1.0 behavior.

The custom integration manages Local First AI Gateway; the official Ollama integration continues to handle actual AI Task and conversation requests. The gateway must already be running v0.4.0 or newer with its management token configured. Use matching broker and HACS releases for the latest controls. Earlier version-specific notes below describe their historical scope; the [v1.3.1 upgrade and acceptance guide](v1.3.1-upgrade.md) is the current procedure. The 172 native entities (70 editable) and 17 actions are integration-owned; no YAML package is needed. History and provider cards register through HACS. Earlier notes about absent capabilities are historical.

## Live entity lookups

The Dynamic Entity API accepts exact IDs or a combination of filters in `get_entity_states`. Use the raw Home Assistant state for `state`. For example, an open window typically reports `on` even when the dashboard displays “Open”.

| Voice request | Tool arguments |
| --- | --- |
| Welche Lichter sind noch an? | `{"domain":"light","state":"on"}` |
| Welche Fenster sind offen? | `{"domain":"binary_sensor","device_class":"window","state":"on"}` |
| Welche Türen sind nicht abgeschlossen? | `{"domain":"lock","state":"unlocked"}` |
| Welche Geräte sind nicht erreichbar? | `{"state":"unavailable"}` |
| What is the status of devices in the living room? | `{"area":"Living Room"}` |
| Wie viele Lichter sind an? | `{"domain":"light","state":"on","aggregation":"count"}` |
| Welche Batterien haben weniger als 20 Prozent? | `{"domain":"sensor","device_class":"battery","unit":"%","below":20,"compact":true}` |
| Which room has the highest temperature? | `{"domain":"sensor","device_class":"temperature","unit":"°C","aggregation":"max"}` |
| What is the combined power above 100 watts? | `{"domain":"sensor","device_class":"power","unit":"W","above":100,"aggregation":"sum"}` |

Area, floor, domain, device class and name filters select candidates. Exact IDs take precedence over those selectors. The live state filter applies to both modes before pagination. Use `limit` from 1 to 20. When `has_more` is true, repeat the same request with `cursor` set to the returned `next_cursor`. Each page reads current values, so changes between requests can affect the results.

A failed lookup cannot establish a device’s state. A successful empty state filter means no visible candidate matched. Treat `unknown` and `unavailable` as distinct from `off`. If a response is truncated and there is no cursor, narrow the request. A single row larger than the response budget returns `result_too_large`.

Groups require access to their nested members. A private member makes the group private. Approximate name matches can help find devices, but a fuzzy action target requires clarification before any device in the group is controlled.

### Numeric filters and totals

`above` and `below` are exclusive and can be combined. Numeric filters and calculations skip nonnumeric, unknown, unavailable and non-finite readings and report their number as `skipped`. Mixed units produce `incompatible_units`. Specify `unit` to select an exact unit without converting it. Use `compact: true` for lists that only need the entity ID, name, area, state and unit.

`aggregation` accepts `count`, `min`, `max`, `average` and `sum`. Calculations cover all authorized matches regardless of page size or cursor. The response includes `value` and the number of matching entities in `count`. Min and max also identify the first matching entity at that value. Count includes exposed groups as entities. An empty numeric calculation returns `no_numeric_matches`, while a count of zero is valid after filtering.

### Device details, room totals and sorted lists

A full `get_entity_states` response includes `last_changed` for the age of the primary state and `last_updated` for the latest update, including attribute changes. Omit `compact` when you need these timestamps. All filters use the same exposure, permission and privacy checks as ordinary reads.

| Question | Arguments for `get_entity_states` |
| --- | --- |
| How many individual lights are on? | `{"domain":"light","state":"on","exclude_groups":true,"aggregation":"count"}` |
| What is the average temperature per room? | `{"domain":"sensor","device_class":"temperature","unit":"°C","group_by":"area","aggregation":"average"}` |
| Which five devices are drawing the most power? | `{"domain":"sensor","device_class":"power","unit":"W","sort_by":"value","order":"desc","limit":5}` |
| Which lights are on below 50% brightness? | `{"domain":"light","state":"on","attribute":"brightness_pct","below":50,"compact":true}` |
| What can the desk light do? | `{"entity_id":"light.desk_lamp","include_capabilities":true}` |

`attribute` selects an allowed scalar value. Numeric filters, sorting by `value` and calculations then use that value. `attribute_value` matches its exact text. `state` still filters the primary state. `brightness_pct` converts Home Assistant brightness from 0–255 to percent. Missing attributes and unavailable readings count as skipped.

`group_by: "area"` returns a page of `groups` with a count and aggregate value per area. It defaults to counting. An unassigned area is null. Use `sort_by` with `area`, `value` or `count` for groups. For individual entities, use `name`, `entity_id`, `area`, `state`, `value`, `last_changed` or `last_updated`. The default direction is `asc`. Sorting happens before paging.

`include_capabilities` adds reported ranges, modes, effects and choices, plus gateway actions and parameter names filtered by permissions and reported features. The device integration determines which details are available. Control requests still go through normal validation and authorization.

## Entity history and long-term statistics

Enable **Dynamic entity history enabled** in the integration options. The default maximum interval is 24 hours. Increase **Dynamic history max hours** for longer periods, for example to 744 hours for a 31-day month. The maximum setting is 8,784 hours. Each comparison window must fit this limit independently. Queries without a period, explicit range or hours use the smaller of 24 hours and the configured maximum.

`get_entity_history` accepts `entity_id` or up to four exact `entity_ids`. Use discovery first if necessary. Choose one time selector per request.

| Question | Arguments for `get_entity_history` |
| --- | --- |
| How long was the office window open yesterday? | `{"entity_id":"binary_sensor.window_office","period":"yesterday","aggregation":"duration","state":"on"}` |
| How many times did the door open today? | `{"entity_id":"binary_sensor.door","period":"today","aggregation":"count","state":"on"}` |
| When was the lamp last switched on? | `{"entity_id":"light.desk_lamp","hours":24,"aggregation":"last_occurrence","state":"on"}` |
| Was the garage closed at 10 pm? | `{"entity_id":"cover.garage","aggregation":"state_at","at":"2026-03-10T22:00:00"}` |
| What was the thermostat’s measured temperature? | `{"entity_id":"climate.office","attribute":"current_temperature","start":"2026-03-10T08:00","end":"2026-03-10T18:00","aggregation":"summary"}` |
| How did energy consumption change from yesterday to today? | `{"entity_id":"sensor.energy_kwh","aggregation":"delta","period":"today","compare_to":"yesterday"}` |
| How much solar energy was produced last month? | `{"entity_id":"sensor.solar_total","aggregation":"delta","period":"last_month"}` |

- Calendar periods are `today`, `yesterday`, `this_week`, `last_week`, `this_month` and `last_month`. Weeks start Monday in the Home Assistant time zone. Current periods end at the time of the request. Past periods cover the full local calendar interval.
- ISO timestamps without an offset use the Home Assistant time zone. Specify an offset for repeated hours when clocks change. The start is inclusive and the end exclusive. The end defaults to now. Returned timestamps use UTC.
- `duration_seconds` includes time already spent in the target state at the start of the window. Counts, transitions and last occurrence use actual state changes. A starting state does not establish a new entry. Unknown intervals reduce coverage. Transitions retain the newest changes within the response budget.
- Raw numeric summaries report a time-weighted mean over known readings. Use `delta` for cumulative meters. A reset on a `total_increasing` meter adds the new reading. Incompatible units fail the calculation.
- Compare summaries, deltas, durations or counts with `compare_to` set to a named period or `previous_period` for the preceding interval of equal elapsed length. Alternatively supply both `compare_start` and `compare_end`. Differences are primary minus comparison. Check the returned intervals, especially when comparing part of today with all of yesterday.
- With `source: "auto"`, primary-state summaries and deltas use Home Assistant statistics for intervals longer than 168 hours or older than Recorder retention. `source: "statistics"` requests statistics directly. Only compatible entities with stored statistics can answer these requests. Attribute history, exact state changes and point-in-time queries depend on raw Recorder data. `source: "recorder"` limits each raw query to 168 hours.
- Check `ok`, `partial`, `truncated` and per-entity coverage. A failed or incomplete read cannot establish that an event never happened.

### Action confirmation

For immediate controls, a successful service call means Home Assistant accepted the command. The gateway compares the reported state and relevant attributes with the requested outcome. It gives delayed reports a shared 750 ms window across the group without repeating the command. A match yields `completed`. A mismatch, a missing report or an action with no observable confirmation yields `accepted_unverified`. This confirms only what Home Assistant reports. Scheduled and running programs keep their own statuses.

## Install

Choose **one** installation method:

- HACS: add `https://github.com/CantBeCorrect/local_first_ai_gateway` as a custom repository, category **Integration**. Install Local First AI Gateway. HACS installation itself has not yet been verified on a live system; use the manual method if HACS rejects the repository.
- Manual: obtain `local-first-ai-gateway-home-assistant.zip` from the tagged GitHub release. Copy the `custom_components/local_first_ai_gateway` folder into your Home Assistant `/config/custom_components/` directory. Only that folder is needed for integration setup; docs and the dashboard view are optional.

Restart Home Assistant (not just reload YAML). In Settings → Devices & services → Add integration, select **Local First AI Gateway**. Enter the gateway's base URL (e.g. `http://192.168.1.50:11434`, without an API suffix) and the existing management token. The token can be read locally on your gateway container with `sudo jq -r '.Management.Token' /opt/local-first-ai-gateway/appsettings.Production.json`; do not share it in logs or chat. For an HTTP connection, use trusted isolated networking; HTTPS with certificate validation is preferable. The token is stored in HA's protected config-entry storage, and must be treated as sensitive in backups. Provider API keys are write-only through the options form and remain in the broker's configuration; they are not saved as HA options or entities. Do not expose the management API to the internet or share HA administrative access with untrusted users. HA users who have permission to control the configuration entities can modify broker settings.

Reconfigure or reauthenticate from the integration menu if the token or endpoint changes. Multiple gateways are supported as separate config entries; the included dashboard assumes a single gateway with default entity names.

## Settings and monitoring

Open **AI Gateway → Configuration** or the gateway device under **Settings → Devices & services**. The integration exposes polling, voice, arbitration, discovery, history and v2 protection settings as native configuration entities. See the [entity inventory](home-assistant-entities.md) for default IDs. Polling defaults to 5 seconds for the queue and 15 seconds each for settings and Ollama reachability.

Existing options carry over, including disabled arbitration. Changes apply immediately. Voice configuration changes can reload the integration, so make them between requests. The integration keeps these settings in Home Assistant. Gateway pipeline snapshots cover broker settings only.

After upgrading, restart Home Assistant. If you imported an earlier dashboard, update its gateway views from `home_assistant/dashboard-view.yaml` using [the merge utility](../tools/merge_dashboard.py) with `--replace-gateway`. Updating the integration alone leaves imported views unchanged.

Broker settings writes fetch a fresh revision, preserve existing credentials via `apiKey: null`, and send the full validated settings document. A change rejected by the broker (including busy or revision conflicts) is surfaced as an error; no optimistic success or silent retries. Wait until local/cloud inference and warm-up finish, then retry. An external edit made while a provider/model form is open causes a revision conflict: reopen that form. Polls do not wake the desktop; the reachability poll can briefly cause a busy conflict in v0.4. Cloud routing may need to be disabled first when removing or disabling the last enabled cloud model. The current broker supports a configured local Ollama model and OpenAI-compatible cloud endpoints, not native vendor APIs or automatic discovery.

Queue metadata includes active local, waiting local and active cloud requests, IDs, original/effective priorities, captured privacy policy and remaining budget where available. Prompts, histories, credentials and client addresses are not included. The integration filters queue fields and excludes request arrays from recorder attributes. The queue is a monitoring view; cancel/reprioritize/pause and manual wake/preload actions need future authenticated broker endpoints.

## Entity and satellite lists

Open **AI Gateway → Configuration → Private, Pinned & Voice Lists** to search and select multiple entities. The same five lists are available under the integration's **Configure** menu and as [configuration entities on the gateway device](home-assistant-entities.md#editable-entity-lists). All three editors use the same saved selections. Removing a participating satellite also removes it from the preferred and estimated-playback lists.

Each text entity shows the number selected. This keeps private IDs out of recorded entity state and avoids Home Assistant's 255-character state limit. For a quick edit, replace the count with `+light.kitchen,light.hall` to add both or `-light.hall` to remove one. To select multiple members with Home Assistant's entity picker, use **Developer tools → Actions → Local First AI Gateway → Manage gateway entity list**.

```yaml
action: local_first_ai_gateway.manage_entity_list
data:
  list_entity_id: text.local_first_ai_gateway_pinned_entities
  operation: add
  members:
    - light.kitchen
    - light.hall
```

Use `remove` to drop selected members or `replace` to set the entire list. **Replacing with `members: []` clears the list.** Action inputs can appear in automation traces. Only administrators can edit lists interactively.

## Providers and models

As an administrator, open **AI Gateway → Configuration → Cloud Providers & Model Order**. Use **Add provider**, then **Add model** under that provider. Edit or remove either from the same card. Set provider and model budgets in cents and model prices in USD per million tokens. Leave both prices empty for automatic pricing. Use **Configure → Edit provider** for credentials or to change the endpoint of a provider with a saved key.

Under **Profile cloud model order**, choose a model, click **Append**, then use the arrows to reorder it. You can also paste one `providerId/modelId` per line. Save each profile separately. An empty list allows all eligible models. Remove references from every profile before deleting a provider or model.

You can also use **Settings → Devices & services → Local First AI Gateway → Configure**.

- Add, edit or remove a provider: immutable identifier, endpoint, enabled state, concurrency and write-only key replacement/clear. When changing a provider's endpoint, the broker requires explicitly replacing or clearing its old key; do not silently reuse credentials at a new destination. A provider ID can be changed by adding a new provider and migrating model references, then deleting the old one.
- Add, edit or remove models under each provider: immutable identifier, exact provider API model name, enabled state, capabilities (tools, structured JSON, streaming), optional reasoning effort, temperature and output-token limit. `provider_default` / blank leaves a parameter unset. Only declare capabilities the provider really supports.
- Edit profile model order: choose a cloud-enabled profile, then enter existing `providerId/modelId` values, one per line in order. **An empty order means every eligible enabled model**, not no cloud. To prohibit cloud use, turn off that profile's cloud permission (private profiles are always prohibited). Disabling a non-private profile's cloud permission clears its model order because the broker requires local-only profiles to have an empty order; explicitly re-establish the order if you later re-enable cloud. Removing a model/provider referenced in a nonempty order is blocked until the references are explicitly removed; this avoids accidentally turning a restricted order into an unrestricted one.
- Select participating, preferred and estimated-playback satellites under **Voice satellite lists**. Manage private and pinned lists under **Pinned and private entity lists**. These multi-entity pickers also appear in the dashboard.
- Replace or clear the Brave search key under **Web lookup**.

The migrated v0.3 provider typically has ID `legacy` and model `default`. Keep the original credentials by choosing **keep**. To add another provider without disturbing that one, create it disabled, add a model, set its credential and enable it; then update the desired profile's model order. The gateway rejects invalid dependent configurations.

## AI Task and voice assistant

Use the official Ollama integration with the same gateway URL. Add separate AI Task or conversation subentries for the intended models:

| Alias | Purpose |
|---|---|
| `gateway-instant:latest` | Voice / interactive calls |
| `gateway-balanced:latest` | Short local wait, cloud if necessary |
| `gateway-background:latest` | Long local wait, cloud if permitted |
| `gateway-private:latest` | Local-only nonurgent analysis |
| `gateway-private-interactive:latest` | Higher priority local-only calls |

Use the private aliases for sensitive household/calendar or finance tasks; their cloud prohibition is broker-enforced. Ordinary local model names also stay local at the gateway level. The official integration must discover model metadata: start the desktop and let the gateway cache it once if not yet populated. Use the actual AI Task entities HA creates; do not invent fixed entity IDs or duplicate them in YAML. For long local waits, HA's own client timeout must be long enough, otherwise the request is cancelled; the gateway cannot extend HA's timeout. The gateway's private guarantee does not protect against a misconfigured upstream that itself sends requests to a cloud backend.

### General web search

Keep **Local First AI Gateway — Dynamic Home Control** selected in your Ollama conversation agent. Open **Local First AI Gateway → Configure → Web lookup**, choose **replace**, and enter a Brave Search API key. The same agent can then answer public factual questions using search snippets and source links. Try “Search the web and tell me when the first season of Breaking Bad premiered.”

Brave Search is a search engine with an API for applications. The key authenticates Home Assistant's requests with Brave. Home Assistant needs outbound HTTPS access to `api.search.brave.com` and sends the search terms to Brave. Ollama can still run the model locally. Private gateway profiles and conversations that have accessed private entities keep web search disabled.

For a fixed headline briefing, Home Assistant's Feedreader integration already creates an event entity for the latest item. A trigger-based template sensor can collect several titles from `feedreader` events, and an Assist-triggered script can read them aloud. [Home Assistant Feedreader](https://www.home-assistant.io/integrations/feedreader/)

## Dashboard preview

The dashboard file contains six views and uses cards bundled with the integration. Verify the default entity IDs against your registry. Existing names or a second entry can create suffixes.

Remove any old temporary REST queue sensor only after verifying the native integration. If HA packages are in use, do not add a YAML helper for each setting: doing so duplicates native entities. The final consolidated package and complete merge of the user's existing dashboard are still mandatory later; see [the delivery checklist](home-assistant-delivery-checklist.md). We will need the then-current dashboard YAML to preserve unrelated cards and templates.

## Verification

1. Verify the gateway reports v0.4 or newer and `/gateway/manage/settings` responds with valid authorization.
2. Add the integration, confirm the device and 44 default entities exist; the queue stays updated even if Ollama is offline.
3. While idle, change priority aging to a different valid number, confirm the management API revision increments, restart HA and verify the value is still present. Restore the original value if desired.
4. Add a disabled test provider/model, verify the registry and key status, remove it when finished. Do not send test prompts to an unintended provider.
5. Send an instant and private AI Task test. Observe route and privacy metadata during activity. Existing v0.4 privacy regression tests cover cloud prohibition; this HA integration does not alter it.
6. Stop gateway or interrupt networking temporarily; verify entity availability and recovery. Restore service before using automations.

Local standalone HTTP client tests use a mock aiohttp server; the release workflow runs them plus import/schema/dashboard checks in the official HA stable container, in addition to the existing .NET regression suite. These checks do not replace a real Home Assistant installation test, and no integration UI test has yet been run on the user's actual instance. If a form error occurs, report the safe error message without the token or keys.

## v0.6.0 Windows power agent

Upgrade to broker and HA integration v0.6.0, then follow [the Windows agent guide](../windows/README.md). New settings and telemetry appear automatically, and the dashboard preview includes a Windows power management card. Keep restoration policy `never` until locked and pre-login GPU inference have been verified. The agent token is separate from the Home Assistant management token and is never configured through a normal HA entity. The old HA integration can continue controlling previous settings. The new integration marks unsupported settings unavailable if the broker is still on v0.5.0. See the [entity inventory](home-assistant-entities.md) for all new IDs.

## v0.7 usage and budgets

Upgrade gateway via the release updater, then upgrade the HACS integration and restart HA. No new secrets or YAML needed. Open the integration's Configure → Edit model to enter the provider's input/output USD per million tokens, and set model budgets if wanted. Configure → Edit provider offers provider-level budgets. The global budgets are editable number entities; use 0 for unlimited, 100 for $1. Set model prices before enabling budgets. Select the model selection strategy per cloud-eligible profile; explicit model order stays an allowlist. The dashboard preview includes all new scalar controls and stats. Current budgets are UTC day/month admission thresholds, not hard caps. If a budgeted period contains unresolved charges, that scope blocks further cloud admission. Consult the provider's billing portal; do not treat known-cost estimates as complete invoices. Private aliases continue to be local-only. Final package and full dashboard merge will be provided separately.

## v0.8 automatic pricing and queue/deployment controls

Update the broker first and then HACS; restart HA. For automatic pricing, open Configure → Edit model and leave both manual USD/million price fields blank. Explicit prices override the catalogue. Review the effective pricing card or `sensor.local_first_ai_gateway_pricing_unknown_models` attributes for sources, rates and refresh dates. The refresh button requests public catalogue downloads; stale/unmatched models remain unknown and cannot pass enabled budgets. Do not clear the usage ledger to bypass unknown-charge controls.

The queue sensor still shows ordered local waiting, active local and active cloud work. Use Configure → Cancel or reprioritize a waiting request, or Clear waiting requests; both require confirmation. Cancellation is not cloud fallback. Active inference continues; priority changes never change cloud permission.

The Maintenance start/stop buttons control bounded admission draining; the timeout number controls automatic expiry. The Check update button requests an eligible newer stable release check and installation, not merely metadata retrieval. Install the v0.8 managed updater script following [its migration instructions](../deploy/systemd/README.md#v08-managed-updater-migration) before relying on update controls. The Windows services need no change. All new scalar values are native entities; no new YAML is required to enable these features. The standalone preview is still not the final existing-dashboard merge.

### Live acceptance test after v0.8

1. With desktop awake, check `GET /api/tags` includes the five virtual model aliases and `POST /api/show` for each alias succeeds. Metadata calls do not wake the desktop; cache the metadata while it is available. If model discovery fails, capture the official Ollama integration error and those two responses before proceeding.
2. Add an official Ollama integration pointing to the gateway URL, not the desktop IP. Select a virtual alias for an AI Task and, separately, a Conversation subentry. Keep the management integration installed. Select a cloud-allowed profile only for data permitted to leave the LAN. Verify actual model capability metadata and request compatibility; do not assume successful management integration setup proves inference works.
3. Test an innocuous prompt while local is ready; monitor queue and response. With desktop asleep or model unloaded, verify an instant alias uses cloud while initiating an independent local warm-up. Test a subsequent request after readiness; it should use local. A single in-progress cloud response never migrates mid-generation.
4. Verify a private alias never invokes a cloud provider, even on timeout. Check budget/pricing and usage counters; unknown costs are not free. Test local tool calls and structured AI Task output separately; actual provider compatibility and HA client timeouts must be measured.
5. Keep automatic Windows restoration disabled until locked/pre-login inference and safe restoration have been tested. Record actual HA entity IDs for the mandatory final YAML package and dashboard merge.

## v0.9 deferred local jobs

Update through HACS and restart HA. Enable `switch.local_first_ai_gateway_deferred_enabled` only after deciding that locally persisted deferred prompts/results are acceptable (not encrypted; the gateway stores them mode 0600, and HA traces/backups can also contain submitted or retrieved text). Optionally enable `switch.local_first_ai_gateway_deferred_wake_at_deadline`. Configure the wait budget, grace, capacity, polling, retention, output token limit and execution timeout on the native number entities. The deferred queue and store health are in the dashboard preview. A waiting job never wakes the PC early; foreground requests are served first. A running job cannot be preempted. Only the new explicit actions submit deferred work; the official Ollama integration and existing AI Tasks remain synchronous.

In Developer Tools → Actions select `local_first_ai_gateway.submit_deferred`, enter a prompt, optional system instruction, wait and delay, and run it. The response includes the job ID immediately. Use `local_first_ai_gateway.get_deferred_result` with that ID; its response has `job.state` and `result`. `result` is null until a successful completion. `local_first_ai_gateway.list_deferred` lists metadata only; `cancel_deferred` cancels waiting jobs; `delete_deferred` deletes terminal records. Actions return response data (use `response_variable` in automations). If more than one gateway entry is loaded, provide its `config_entry_id`. Explicit user calls require administrator status; trusted HA automations may call without a user ID.

Example submission action for an automation (YAML, not a complete automation):

```yaml
- action: local_first_ai_gateway.submit_deferred
  data:
    prompt: "Summarize the following non-urgent information: ..."
    wait_seconds: 3600
  response_variable: deferred_submission
```

A separate automation can check metadata and retrieve a terminal result using the job ID, rather than holding an HA action open for an hour. Persist IDs only if needed; avoid putting prompts/results in helpers, sensor state, notifications, or recorder history. There is no automatic delivery of a result into an existing AI Task or conversation. All job data is accessible to the gateway management credential; protect network and backups. Cancel only waiting jobs. In case of gateway crash during execution, state `interrupted` is terminal; explicitly submit a new job if appropriate. Ordinary synchronous inference and the Windows agent need no changes.

## v1.0 delivery and acceptance

See [the v1.0 acceptance guide](home-assistant-acceptance.md) for the installable consolidated package, full-dashboard merge utility, preflight, exact AI Task/agent setup and test matrix. The package adds two explicit test scripts; all settings remain native and no YAML or secrets are required for normal inference. The public release deliberately does not contain any user's personalized dashboard. The personalized merged dashboard is delivered separately, or regenerate it from your current export. No changes to the Windows agent or installed v0.8 updater are required by v1.0.

## v1.1 current workflow

Use the six gateway views in `home_assistant/dashboard-view.yaml` and the merge utility with `--replace-gateway` for an existing dashboard. The history card has metadata-only defaults, explicit content retrieval, filters and page export. Use the cloud providers card to manage providers, models, prices, budgets and profile order. Manage API keys in Configure. Queue actions and safeguarded desktop actions are direct dashboard controls. The native `test_ai_task` and `test_conversation` actions replace the optional package. See [upgrade guide](v1.1-upgrade.md) and [inventory](home-assistant-entities.md). Inferred conversation IDs are not authoritative HA conversation IDs.

## Export conversations for LLM troubleshooting

As an administrator, open **Request history → Conversation log → Export conversations**. The dialog uses the applied source and conversation filters across history pages. It shows the latest 20 conversations. **Select 20 more** adds another batch and preserves earlier choices. Any conversation containing a `private`, `private-interactive` or `voice-private` request starts unchecked. You can opt in individually.

Expand **Options** to choose fields. The defaults include user and assistant messages, tool calls with arguments, tool results, profile, model, routing, outcome, errors and timing. IDs, timestamps, token counts, costs and detailed handover diagnostics are optional. **Select all**, **Deselect all** and **Restore default** only change the fields.

**Download JSON** retrieves selected content and saves `gateway-conversations.json` with requests in chronological order within each conversation. History content must have been enabled at the time to include messages and tool data. The gateway may truncate these values and does not retain system prompts or tool schemas. Review the file for personal information, entity names and secrets before sharing it with an LLM. The card does not upload the file. **Technical history → Export displayed JSON** still exports only the current page of metadata.

## Forecasts with Dynamic Home Control

Expose a `weather` entity that supports daily forecasts to the assistant. Dynamic Home Control offers `get_weather_forecast` when a weather entity is visible. The tool calls Home Assistant's `weather.get_forecasts` action for one entity and selects `today`, `tomorrow` or a requested ISO date in the Home Assistant time zone. The response includes available conditions, high and low temperatures, precipitation, wind speed and units. A missing day returns an error. For other locations or unavailable forecasts, the agent can use web search if configured. The prompt asks it to name sources only on request.

## Troubleshooting satellite replies

Update both the gateway and the Home Assistant integration, then restart Home Assistant and refresh the browser. Under **AI Gateway → Configuration → Private, Pinned & Voice Lists → Voice satellites**, select each participating `assist_satellite` entity. Enable extended voice run events for additional timing when available. Voice monitoring does not require exposing a speaker for control.

### When two satellites answer one question

1. Under **AI Gateway → Configuration → Private, Pinned & Voice Lists → Voice satellites**, select the satellites that can hear the same wake word. The integration treats the selection as one group. Two people speaking at once in separate rooms can interfere if both rooms are in that group.
2. Under **Satellite arbitration**, set **Arbitration mode** to `active` (`select.local_first_ai_gateway_satellite_arbitration_mode`). The default `off` skips arbitration. The `dry_run` mode records which satellite would win and lets both continue. Start with the **250 ms** collection window. Optionally select a preferred satellite if both hear you equally well.
3. Ask a harmless question once where both microphones can hear it. Listen for one spoken answer. A wake chime can still sound on both devices. Wait for both to return to idle and repeat from the other room.
4. If both answer, check **Settings → System → Repairs** and download the integration diagnostics. In `satellite_arbitration`, check `active_enforcement_enabled`, `counters.gate_errors` and `recent_decisions`. A suppression decision alone cannot confirm the device stopped. Compare the Assist debug runs for that time with the gateway's **Technical history**. Redact entity names and private text before sharing.

Active mode tries to cancel the other pipeline during speech recognition. It depends on Home Assistant's internal satellite cancellation hook and on observing the listening state in time. A client that bypasses the satellite entity can escape arbitration. The gateway's separate **Voice duplicate utterance window** (default 4000 ms) covers matching voice chat requests that reach it. It cannot stop commands handled locally by Assist.

### Reading satellite history

With routing enabled, the gateway advertises support for opaque Assist labels. Dynamic Home Control adds a hash of the current HA chat ID and the configured satellite key when the caller's device matches a single configured satellite. The gateway strips the labels before forwarding chat requests. With history grouping enabled, the chat label keeps requests and tool follow-ups together even if the earlier message prefix was trimmed. An explicit conversation header takes precedence. Without labels the gateway can infer a conversation from its message prefix and a satellite from a unique active session. Ambiguous matches can remain unassigned. Older unassigned conversations cannot be reconstructed reliably.

* **Technical history** shows the satellite and run summary on each request. Expand a suppressed request for the original request ID, suppression reason and delay. The gateway sends an empty reply for the duplicate. Repeated commands from the same identified satellite are exempt from cross-satellite suppression.
* **Conversation log → Show conversations** shows the satellite and run summary alongside retained messages. Expand **Voice requests without retained text** to inspect metadata even when message capture is off. An inferred match is labeled. If the satellite is no longer configured, the card can display only an abbreviated key.
* **Export conversations → Options** includes playback and deduplication diagnostics by default. Enable **Satellite identity** to include the HA entity ID and opaque key. Enable **Request and conversation IDs** to link a suppressed request to its original. Review identifiers before sharing.

Refresh history after the satellite returns to idle. Run-level information can appear on multiple requests in one turn. A responding state, generated speech, and a return to idle cannot prove that sound was audible. First-audio and playback timing depend on the satellite or adapter providing those events. Missing events mean playback is unconfirmed. Voice telemetry has separate retention from request history.

### Diagnosing a slow voice response

Select the satellites as described above. In **Configuration → Voice & Assist → Voice timing**, enable **Extended run events**. Arbitration can stay off. Repeat the same short command a few times on one satellite, then open **Technical history → All timings and technical details** after each turn. The gateway request duration covers only one part of the wait.

| Interval | What it tells you |
|---|---|
| Listening to processing | How long Assist stayed in its listening state, including your speech, end detection and transcription. |
| Listening to detected end | Time until Assist reported the end event. This can include speech, pauses and transcription. Compare commands of similar length. |
| Last voiced frame to verified device change | Time to the first changed state verified by a dynamic control tool on the same satellite and conversation. Already-satisfied targets, unverified actions and native Assist commands without an adapter supply no sample. |
| Last voiced frame to playback start | Time until the satellite reports playback or its paired media player enters playing with a content ID matching this Assist reply. Progress sounds and unrelated media are excluded. |
| Last voiced frame to first audio | Time until an adapter reports the first reply audio. The speaker may still be buffering. |
| Last voiced frame to detected end | Delay until Assist reports the end event. The configured silence target is a separate setting. |
| Detected end to final transcript | Gap between the end event and transcript event. Assist can emit both when the transcript arrives, so a zero gap can hide transcription time. |
| Processing to responding | Time until Assist entered the responding state. Check intent, HA preparation, model load, prompt processing, tool rounds and cloud fallback in the same turn. |
| Detected end to first audio | Time from detection until an adapter reports first audio. Responding can precede playback. |

Use **Smart STT** with Silero enabled to estimate the end of the last word. Smart STT returns the end position of the last voiced 32 ms frame. The integration maps it to the delivery time of the corresponding PCM chunk on Home Assistant's monotonic clock, accounting for any samples after that frame in the chunk. This uses a bounded list of positions and times. It stores no additional audio. Ambiguous listening runs, speaker cutoffs and missing frame positions produce no estimate. Satellite buffering, VAD classification, service completion and player state reporting affect precision. Use an external recording for acoustic or physical timing.

Standard Assist events alone do not provide the last voiced frame or first audio. Adapters using `report_run_event` can supply `lastSpeechMonotonic`, `deviceActionMonotonic`, `firstAudioMonotonic` and `playbackStartMonotonic` in seconds from the HA monotonic clock. The bridge checks conversation IDs and TTS media references locally without adding them to timing reports. It sends the device action field only to gateways advertising support.

For desktop recognition, **Wyoming finalization** measures the backup from the start of final recognition, including unfinished connection and send work. **Usable backup held** measures the actual wait for a preferred desktop transcript. A cancelled backup may have no completion time. When the desktop is eligible, Wyoming opens and streams in order in the background. A full queue discards the backup to avoid transcribing partial audio. Wyoming-only turns continue to send directly. Smart Turn shares one timeout per check, reserving half for a local retry when available. The displayed time includes both attempts. With speculative prefill enabled, the first Smart Turn pause starts draining native work for GPU Whisper. Check for early cutoffs and CPU fallbacks before reducing silence or grace settings.

In **Technical history → All timings and technical details**, compare **Elapsed between speech detection events** with **Audio between detected positions**. The first uses the times Home Assistant emitted the two events. The second uses the positions in the audio stream reported by the detector. **Elapsed minus audio** can reflect buffering, delayed reporting or transcription. It can be negative when Assist catches up on buffered audio. Neither interval identifies when you physically stopped speaking.

The integration keeps the last 64 matched audio comparisons in memory. They appear in history and the playback section of exports for the same satellite and run until eviction or reload. The integration diagnostics download includes them under `voice_sessions.recent_listening_timings`. For v2 tools, `dynamic_entities.tool_lifecycle.recent_events` shows the total `duration_ms` of each completed call, including `lock_wait_ms` waiting for the tool lock. These calls happen during processing.

For a listening delay with **Next generation voice** enabled, compare three repetitions of the same short question with the Labs setting on and three with it off. Keep the satellite, speech recognizer and room the same. Compare listening to processing first. If only the split between detection and transcription changes, the perceived wait may be the same. Restore the original setting after the test.

**Voice timing** shows the median, 95th percentile and sample count per interval for up to 2,000 recent retained runs. Intervals overlap. Missing endpoints stay unavailable and do not count as zero. The integration diagnostics download includes these aggregates and missing event counts under `voice_timing`. The bridge reads timing metadata from Home Assistant's in-memory Assist debug history for the matching satellite and STT start. It uses state changes alone if the internal format is unavailable or a match is ambiguous. It requires no audio recording and sends no audio or transcript for timing.

If the delay is before detection, compare the satellite's **End of speech detection** setting with its previous value. A more aggressive setting can cut off a pause inside a command.

### Speaker volume

For voice commands, expose the satellite's volume-capable `media_player` to Assist, or its dedicated `number` entity if the device provides one. Use an alias specific to that speaker. The integration supports `volume_up`, `volume_down`, `volume_set` (0 to 1) and `volume_mute` on media players, and `set_value` for numbers. The device must support the action. Satellite diagnostics do not grant control or automatically bind “your volume” to a speaker. For scheduled quiet hours, a Home Assistant automation can set volume directly without exposing that control to the model.
