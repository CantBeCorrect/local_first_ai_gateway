/* Zero-dependency Lovelace card for one-click review of learned HA sentences, entity aliases, local Advisor, metrics, and live entity-backed settings. */
(() => {
  const DOMAIN = 'local_first_ai_gateway';
  const PFX = 'local_first_ai_gateway_';
  const TAG = 'local-first-ai-gateway-learned-sentences';

  const CAUTION_LABELS = {
    side_effect_domain: ['Scene / Script', 'warn', 'Scenes and scripts can trigger multiple internal actions that cannot be statically inspected.'],
    non_idempotent: ['Toggle / Relative', 'warn', 'Repeating this action flips or steps device state.'],
    multi_action: ['Multi-action', 'info', 'Executes multiple verified actions in one spoken command.'],
    group_target: ['Group target', 'info', 'Controls a Home Assistant entity group.'],
  };

  const SETTINGS_GROUPS = [
    {
      title: 'Learning & Matching',
      items: [
        ['switch', 'learned_sentences_enabled', 'Learn repeatable Assist sentences'],
        ['number', 'learned_sentences_min_observations', 'Min observations before recommending'],
        ['switch', 'learned_sentences_allow_aliases', 'Recommend native HA entity aliases'],
        ['number', 'learned_sentences_max_alias_length', 'Max alias length (chars)'],
        ['switch', 'learned_sentences_allow_parameterized', 'Generalize parameterized templates'],
        ['switch', 'learned_sentences_allow_scenes_scripts', 'Allow scene & script recommendations'],
      ],
    },
    {
      title: 'Safety, Bounds & Retention',
      items: [
        ['number', 'learned_sentences_dismiss_snooze_days', 'Dismiss snooze duration (days)'],
        ['number', 'learned_sentences_observation_retention_days', 'Observation retention (days)'],
        ['number', 'learned_sentences_max_observations', 'Max stored observations'],
        ['number', 'learned_sentences_max_approved_rules', 'Max approved shortcuts'],
        ['number', 'learned_sentences_max_steps_per_rule', 'Max actions per routine'],
        ['number', 'learned_sentences_min_content_words', 'Min content words'],
        ['number', 'learned_sentences_min_utterance_chars', 'Min phrase length (chars)'],
        ['number', 'learned_sentences_max_utterance_chars', 'Max phrase length (chars)'],
        ['number', 'learned_sentences_turn_commit_delay_ms', 'Multi-call turn debounce (ms)'],
        ['number', 'learned_sentences_temp_min', 'Template temperature min (°C)'],
        ['number', 'learned_sentences_temp_max', 'Template temperature max (°C)'],
      ],
    },
    {
      title: 'Local Deferred LLM Advisor (Opt-in, LAN-only)',
      items: [
        ['switch', 'learned_sentences_advisor_enabled', 'Enable local deferred Advisor'],
        ['number', 'learned_sentences_advisor_hour', 'Daily local run hour (-1 = manual only)'],
        ['number', 'learned_sentences_advisor_lookback_days', 'Fallback lookback window (days)'],
        ['number', 'learned_sentences_advisor_max_phrases', 'Max phrases per Advisor run'],
        ['number', 'learned_sentences_advisor_max_tips', 'Max read-only tips per run'],
        ['number', 'learned_sentences_advisor_wait_seconds', 'Deferred wait budget (seconds)'],
        ['switch', 'learned_sentences_advisor_wake_at_deadline', 'Wake desktop at Advisor deadline'],
      ],
    },
  ];

  const ALL_SETTING_EIDS = SETTINGS_GROUPS.flatMap((g) => g.items.map(([kind, key]) => `${kind}.${PFX}${key}`));

  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = String(text);
    if (cls) node.className = cls;
    return node;
  }

  function fmtRelative(ts) {
    if (!Number.isFinite(ts) || ts <= 0) return 'never';
    const diff = Math.max(0, Math.round(Date.now() / 1000 - ts));
    if (diff < 60) return 'just now';
    if (diff < 3600) return `${Math.floor(diff / 60)}m ago`;
    if (diff < 86400) return `${Math.floor(diff / 3600)}h ago`;
    return `${Math.floor(diff / 86400)}d ago`;
  }

  function formatStep(step) {
    const label = step.entity_name && step.entity_name !== step.entity_id
      ? `${step.entity_name} (${step.entity_id})`
      : step.entity_id;
    const parts = [];
    for (const [k, v] of Object.entries(step.params || {})) {
      parts.push(`${k}=${JSON.stringify(v)}`);
    }
    for (const [k, b] of Object.entries(step.slot_bindings || {})) {
      parts.push(`${k}={${b.slot || k}}`);
    }
    const suffix = parts.length ? ` (${parts.join(', ')})` : '';
    return `${label} → ${step.action}${suffix}`;
  }

  function renderPatternNode(pattern) {
    const wrap = el('span', null, 'pattern');
    const pieces = String(pattern || '').split(/(\{[a-z0-9_]+\})/gi);
    for (const piece of pieces) {
      if (!piece) continue;
      if (/^\{[a-z0-9_]+\}$/i.test(piece)) {
        wrap.append(el('span', piece, 'slot-pill'));
      } else {
        wrap.append(document.createTextNode(piece));
      }
    }
    return wrap;
  }

  const CSS = `
    :host { display: block; width: 100%; color: var(--primary-text-color); }
    ha-card { display: block; padding: 18px 20px; border-radius: var(--ha-card-border-radius, 14px); }
    .top { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px; margin-bottom: 10px; }
    h2 { font-size: 1.15rem; font-weight: 600; margin: 0; }
    h3 { font-size: .96rem; font-weight: 600; margin: 16px 0 8px; }
    h4 { font-size: .88rem; font-weight: 600; margin: 10px 0 6px; color: var(--secondary-text-color); }
    .muted { color: var(--secondary-text-color); font-size: .83rem; margin: 4px 0; line-height: 1.45; }
    .kpis { display: flex; flex-wrap: wrap; gap: 8px; margin: 8px 0 12px; }
    .kpi { padding: 6px 10px; border-radius: 10px; border: 1px solid var(--divider-color); background: var(--secondary-background-color); font-size: .82rem; }
    .kpi strong { margin-right: 4px; }
    .banner { padding: 10px 12px; border-radius: 10px; margin: 8px 0; font-size: .84rem; line-height: 1.45; display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
    .banner.warn { background: color-mix(in srgb, var(--warning-color, #e0911f) 14%, transparent); border: 1px solid color-mix(in srgb, var(--warning-color, #e0911f) 45%, transparent); }
    .banner.err { background: color-mix(in srgb, var(--error-color, #c33) 14%, transparent); border: 1px solid color-mix(in srgb, var(--error-color, #c33) 45%, transparent); }
    .banner.info { background: color-mix(in srgb, var(--primary-color) 10%, transparent); border: 1px solid color-mix(in srgb, var(--primary-color) 35%, transparent); }
    .list { display: grid; gap: 10px; }
    .item { border: 1px solid var(--divider-color); border-radius: 12px; padding: 12px 14px; background: color-mix(in srgb, var(--secondary-background-color) 28%, var(--ha-card-background, var(--card-background-color, #fff))); }
    .item.stale { border-color: color-mix(in srgb, var(--warning-color, #e0911f) 60%, transparent); }
    .item-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
    .pattern { font-size: .98rem; font-weight: 600; line-height: 1.4; overflow-wrap: anywhere; }
    .slot-pill { display: inline-block; padding: 1px 6px; margin: 0 2px; border-radius: 6px; font-family: monospace; font-size: .86rem; background: color-mix(in srgb, var(--primary-color) 16%, transparent); color: var(--primary-color); border: 1px solid color-mix(in srgb, var(--primary-color) 40%, transparent); }
    .badges { display: flex; flex-wrap: wrap; gap: 6px; margin: 6px 0; }
    .badge { display: inline-flex; align-items: center; padding: 2px 8px; border-radius: 999px; font-size: .74rem; font-weight: 600; border: 1px solid var(--divider-color); background: var(--secondary-background-color); }
    .badge.ok { color: var(--success-color, #238354); border-color: color-mix(in srgb, var(--success-color, #238354) 45%, transparent); background: color-mix(in srgb, var(--success-color, #238354) 12%, transparent); }
    .badge.info { color: var(--primary-color); border-color: color-mix(in srgb, var(--primary-color) 45%, transparent); background: color-mix(in srgb, var(--primary-color) 12%, transparent); }
    .badge.warn { color: var(--warning-color, #bc6216); border-color: color-mix(in srgb, var(--warning-color, #bc6216) 45%, transparent); background: color-mix(in srgb, var(--warning-color, #bc6216) 14%, transparent); }
    .badge.err { color: var(--error-color, #c33); border-color: color-mix(in srgb, var(--error-color, #c33) 45%, transparent); background: color-mix(in srgb, var(--error-color, #c33) 14%, transparent); }
    .steps { margin: 6px 0; padding-left: 18px; font-size: .84rem; line-height: 1.45; }
    .actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 10px; align-items: center; }
    button { font: inherit; font-size: .84rem; font-weight: 550; padding: 6px 12px; border-radius: 8px; border: 1px solid var(--divider-color); background: var(--card-background-color); color: var(--primary-text-color); cursor: pointer; }
    button:hover:not(:disabled) { border-color: var(--primary-color); }
    button:disabled { opacity: .5; cursor: default; }
    button.primary { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: var(--primary-color); }
    button.danger { color: var(--error-color, #c33); }
    details { margin-top: 10px; }
    summary { cursor: pointer; font-size: .84rem; color: var(--primary-color); font-weight: 550; }
    pre { white-space: pre-wrap; overflow-wrap: anywhere; font-size: .78rem; padding: 8px 10px; border-radius: 8px; background: var(--secondary-background-color); border: 1px solid var(--divider-color); margin: 6px 0 0; }
    .test-row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-top: 8px; }
    .test-row input { flex: 1; min-width: 180px; font: inherit; font-size: .84rem; padding: 7px 10px; border-radius: 8px; border: 1px solid var(--divider-color); background: var(--card-background-color); color: var(--primary-text-color); }
    .test-row select { font: inherit; font-size: .84rem; padding: 7px 8px; border-radius: 8px; border: 1px solid var(--divider-color); background: var(--card-background-color); color: var(--primary-text-color); }
    .status { min-height: 1.3em; font-size: .83rem; color: var(--secondary-text-color); margin: 4px 0 8px; }
    table { border-collapse: collapse; width: 100%; font-size: .82rem; margin-top: 6px; font-variant-numeric: tabular-nums; }
    th, td { padding: 6px 8px; border-bottom: 1px solid var(--divider-color); text-align: right; }
    th:first-child, td:first-child { text-align: left; }
    .settings-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(260px, 1fr)); gap: 8px 14px; margin-top: 6px; }
    .setting-row { display: flex; align-items: center; justify-content: space-between; gap: 8px; padding: 6px 10px; border-radius: 8px; border: 1px solid var(--divider-color); background: var(--card-background-color); font-size: .82rem; }
    .setting-row label { flex: 1; line-height: 1.3; }
    .setting-row input[type="number"] { width: 82px; font: inherit; padding: 4px 6px; border-radius: 6px; border: 1px solid var(--divider-color); background: var(--secondary-background-color); color: var(--primary-text-color); text-align: right; }
    .setting-row input[type="checkbox"] { width: 18px; height: 18px; accent-color: var(--primary-color); cursor: pointer; }
  `;

  class GatewayLearnedSentencesCard extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({ mode: 'open' });
      this.config = {};
      this.seq = 0;
      this.busy = false;
      this.initialized = false;
      this.snapshot = null;
      this.testResult = null;
      this.settingsOpen = false;
    }

    setConfig(config) {
      this.config = { ...config };
      this.initialized = false;
      this.seq++;
      if (this.isConnected && this._hass) this.init();
    }

    set hass(value) {
      const oldUser = this._hass?.user;
      const sensorId = 'sensor.local_first_ai_gateway_learned_sentence_recommendations';
      const sensorChanged = this._hass?.states?.[sensorId]?.last_updated !== value?.states?.[sensorId]?.last_updated;
      const settingsChanged = ALL_SETTING_EIDS.some(
        (eid) => this._hass?.states?.[eid]?.state !== value?.states?.[eid]?.state,
      );
      this._hass = value;
      if (oldUser && (oldUser.id !== value?.user?.id || oldUser.is_admin !== value?.user?.is_admin)) {
        this.initialized = false;
        this.seq++;
      }
      if (this.isConnected && !this.initialized) this.init();
      else if (this.isConnected && sensorChanged && value?.user?.is_admin && !this.busy) this.load();
      else if (this.isConnected && settingsChanged && this.snapshot && !this.busy) this.render();
    }

    connectedCallback() {
      if (this._hass && !this.initialized) this.init();
    }

    disconnectedCallback() {
      this.initialized = false;
      this.seq++;
      this.shadowRoot.replaceChildren();
    }

    getCardSize() { return 7; }
    getGridOptions() { return { columns: 'full', rows: 'auto' }; }

    static getStubConfig() {
      return { title: 'Learned Assist Sentences' };
    }

    async callAction(service, data = {}) {
      if (!this._hass?.user?.is_admin) throw Error('Administrator access required.');
      const serviceData = {
        ...data,
        ...(this.config.config_entry_id ? { config_entry_id: this.config.config_entry_id } : {}),
      };
      const res = await this._hass.callWS({
        type: 'call_service',
        domain: DOMAIN,
        service,
        service_data: serviceData,
        return_response: true,
      });
      if (!res?.response || typeof res.response !== 'object') throw Error('Unexpected response.');
      return res.response;
    }

    async updateHaEntity(kind, entityId, value) {
      if (!this._hass?.user?.is_admin) return;
      this.statusEl.textContent = `Updating ${entityId}…`;
      try {
        if (kind === 'switch') {
          await this._hass.callService('switch', value ? 'turn_on' : 'turn_off', { entity_id: entityId });
        } else {
          await this._hass.callService('number', 'set_value', { entity_id: entityId, value: Number(value) });
        }
        this.statusEl.textContent = 'Setting saved.';
        setTimeout(() => { if (this.isConnected && !this.busy) this.load(); }, 250);
      } catch (e) {
        this.statusEl.textContent = e?.message || `Could not update ${entityId}.`;
      }
    }

    init() {
      this.initialized = true;
      const card = el('ha-card');
      this.shadowRoot.replaceChildren(el('style', CSS), card);

      const top = el('div', null, 'top');
      top.append(el('h2', this.config.title || 'Learned Assist Sentences'));
      const btnBar = el('div', null, 'actions');
      btnBar.style.marginTop = '0';
      const refreshBtn = el('button', 'Refresh');
      refreshBtn.type = 'button';
      refreshBtn.addEventListener('click', () => this.load());
      btnBar.append(refreshBtn);
      top.append(btnBar);
      card.append(top);

      if (!this._hass?.user?.is_admin) {
        card.append(el('p', 'Administrator access required.', 'muted'));
        return;
      }

      this.statusEl = el('div', '', 'status');
      this.statusEl.setAttribute('role', 'status');
      this.contentEl = el('div');
      card.append(this.statusEl, this.contentEl);
      this.load();
    }

    async load() {
      const seq = ++this.seq;
      this.statusEl.textContent = 'Loading learned sentence & alias recommendations…';
      try {
        const snap = await this.callAction('list_learned_sentences');
        if (seq !== this.seq || !this.isConnected) return;
        this.snapshot = snap;
        this.statusEl.textContent = 'Nothing is activated automatically. Approve any safe alias or shortcut in one click.';
        this.render();
      } catch (e) {
        if (seq === this.seq) {
          this.statusEl.textContent = e?.message || 'Could not load learned sentences.';
        }
      }
    }

    async runManage(payload, successMessage) {
      if (this.busy) return;
      this.busy = true;
      this.contentEl.inert = true;
      this.statusEl.textContent = 'Updating Home Assistant…';
      try {
        const res = await this.callAction('manage_learned_sentence', payload);
        if (!this.isConnected) return;
        if (payload.operation === 'test') {
          this.testResult = res;
          this.statusEl.textContent = res.matched ? 'Dry-run matched an active learned sentence.' : 'Dry-run did not match any active learned sentence.';
        } else {
          this.snapshot = res;
          this.statusEl.textContent = successMessage;
        }
        this.render();
      } catch (e) {
        this.statusEl.textContent = e?.message || 'Operation failed.';
      } finally {
        this.busy = false;
        this.contentEl.inert = false;
      }
    }

    renderSettingsDrawer() {
      const det = el('details');
      det.open = this.settingsOpen;
      det.addEventListener('toggle', () => { this.settingsOpen = det.open; });
      det.append(el('summary', 'Settings & runtime limits (Home Assistant entities)'));
      det.append(el('p', 'All runtime thresholds, retention caps, alias rules, and local Advisor controls are backed by native Home Assistant integration entities and apply immediately.', 'muted'));

      const states = this._hass?.states || {};
      for (const group of SETTINGS_GROUPS) {
        det.append(el('h4', group.title));
        const grid = el('div', null, 'settings-grid');
        for (const [kind, key, label] of group.items) {
          const eid = `${kind}.${PFX}${key}`;
          const st = states[eid];
          const row = el('div', null, 'setting-row');
          const lbl = el('label', label);
          lbl.title = eid;
          row.append(lbl);
          if (!st) {
            row.append(el('span', 'Unavailable', 'muted'));
          } else if (kind === 'switch') {
            const cb = document.createElement('input');
            cb.type = 'checkbox';
            cb.checked = st.state === 'on';
            cb.setAttribute('aria-label', label);
            cb.addEventListener('change', () => this.updateHaEntity('switch', eid, cb.checked));
            row.append(cb);
          } else {
            const num = document.createElement('input');
            num.type = 'number';
            num.value = st.state;
            if (st.attributes?.min !== undefined) num.min = String(st.attributes.min);
            if (st.attributes?.max !== undefined) num.max = String(st.attributes.max);
            if (st.attributes?.step !== undefined) num.step = String(st.attributes.step);
            num.setAttribute('aria-label', label);
            num.addEventListener('change', () => {
              if (num.value !== '' && Number.isFinite(Number(num.value))) {
                this.updateHaEntity('number', eid, Number(num.value));
              }
            });
            row.append(num);
          }
          grid.append(row);
        }
        det.append(grid);
      }
      return det;
    }

    render() {
      const snap = this.snapshot;
      if (!snap) return;
      const st = snap.status || {};
      const adv = snap.advisor || {};
      const snoozeDays = st.dismiss_snooze_days ?? 14;
      const frag = document.createDocumentFragment();

      // KPIs (including north-star daily LLM fallbacks & repeats)
      const kpis = el('div', null, 'kpis');
      const addKpi = (label, value) => {
        const box = el('span', null, 'kpi');
        box.append(el('strong', value), document.createTextNode(label));
        kpis.append(box);
      };
      addKpi('Pending recommendations', st.pending_count ?? 0);
      addKpi('Active shortcuts', st.active_count ?? 0);
      addKpi('Applied aliases', st.applied_aliases_count ?? 0);
      addKpi('Today LLM fallbacks', `${st.today_fallbacks ?? 0} (${st.today_repeated_fallbacks ?? 0} repeat)`);
      addKpi('LLM calls skipped', `${st.total_hits ?? 0} (${st.today_shortcut_hits ?? 0} today)`);
      if (st.paused_count) addKpi('Paused', st.paused_count);
      if (st.stale_count) addKpi('Stale', st.stale_count);
      frag.append(kpis);

      // Daily trend collapsible
      if (snap.daily_metrics && snap.daily_metrics.length) {
        const det = el('details');
        det.append(el('summary', `Daily fallback trend (${snap.daily_metrics.length} days)`));
        const tbl = el('table');
        const head = el('tr');
        for (const h of ['Date', 'LLM fallbacks', 'Repeated phrases', 'Skipped via shortcuts']) head.append(el('th', h));
        tbl.append(head);
        for (const row of [...snap.daily_metrics].reverse()) {
          const tr = el('tr');
          tr.append(
            el('td', row.date),
            el('td', row.fallbacks ?? 0),
            el('td', row.repeated_fallbacks ?? 0),
            el('td', row.shortcut_hits ?? 0),
          );
          tbl.append(tr);
        }
        det.append(tbl);
        frag.append(det);
      }

      // Banners
      if (st.enabled === false) {
        const b = el('div', null, 'banner warn');
        b.append(el('span', 'Passive learning is paused. Enable "Learn repeatable Assist sentences" below to collect new recommendations.'));
        frag.append(b);
      }
      if (st.prefer_local_intents_ok === false) {
        const b = el('div', null, 'banner warn');
        b.append(el('span', 'One or more Assist pipelines have "Prefer handling commands locally" disabled. Enable it in Settings → Voice assistants so approved sentences run before the LLM.'));
        frag.append(b);
      }
      if (st.sync_error) {
        const b = el('div', null, 'banner err');
        b.append(el('span', `Custom sentence sync warning: ${st.sync_error}`));
        const retry = el('button', 'Retry sync');
        retry.type = 'button';
        retry.addEventListener('click', () => this.runManage({ operation: 'sync' }, 'Synced custom sentences and reloaded Assist.'));
        b.append(retry);
        frag.append(b);
      }

      // Local Deferred Advisor banner
      const advBanner = el('div', null, 'banner info');
      const last = adv.last_run;
      let advText = adv.pending_job_id
        ? `Local Advisor job queued (${adv.pending_job_id.slice(0, 8)}…) — runs on your local GPU without cloud.`
        : adv.enabled
          ? `Local Deferred Advisor enabled (daily at ${adv.hour >= 0 ? `${String(adv.hour).padStart(2, '0')}:00` : 'manual only'}, LAN-only).`
          : 'Local Deferred Advisor is off (opt-in, LAN-only). You can still run it manually anytime to extract aliases, phrasing variants, and tips.';
      if (last && !adv.pending_job_id) {
        if (last.status === 'ok') {
          advText += ` Last run ${fmtRelative(last.ts)}: +${last.accepted_aliases || 0} aliases, +${last.accepted_variants || 0} variants, +${last.accepted_tips || 0} tips (${last.rejected || 0} rejected by validator).`;
        } else if (last.status === 'error') {
          advText += ` Last run failed: ${last.error || 'unknown'}.`;
        } else if (last.status === 'nothing_to_analyze') {
          advText += ` Last run ${fmtRelative(last.ts)}: no recent observations to analyze.`;
        }
      }
      advBanner.append(el('span', advText));
      const advBtn = el('button', adv.pending_job_id ? 'Check Advisor status' : 'Run local Advisor now');
      advBtn.type = 'button';
      advBtn.addEventListener('click', () => this.runManage(
        { operation: adv.pending_job_id ? 'collect_advisor' : 'run_advisor' },
        adv.pending_job_id ? 'Checked local Advisor job.' : 'Submitted local-only deferred Advisor job.',
      ));
      advBanner.append(advBtn);
      frag.append(advBanner);

      // 1. Recommended Entity Aliases
      const pendingAliases = snap.pending_aliases || [];
      if (pendingAliases.length || st.allow_aliases !== false) {
        frag.append(el('h3', `Recommended entity aliases (${pendingAliases.length})`));
        if (!pendingAliases.length) {
          frag.append(el('p', 'No pending entity alias suggestions. When you consistently refer to a device by another name, a one-click native HA alias will be suggested here.', 'muted'));
        } else {
          const list = el('div', null, 'list');
          for (const ali of pendingAliases) {
            const item = el('article', null, 'item');
            const head = el('div', null, 'item-head');
            head.append(el('span', `“${ali.alias}” → ${ali.entity_name} (${ali.entity_id})`, 'pattern'));
            const btns = el('div', null, 'actions');
            btns.style.marginTop = '0';
            const okBtn = el('button', 'Add alias', 'primary');
            okBtn.type = 'button';
            okBtn.addEventListener('click', () => this.runManage(
              { operation: 'approve_alias', id: ali.id },
              `Added native alias “${ali.alias}” to ${ali.entity_name}.`,
            ));
            const snoozeBtn = el('button', `Snooze ${snoozeDays}d`);
            snoozeBtn.type = 'button';
            snoozeBtn.addEventListener('click', () => this.runManage({ operation: 'dismiss', id: ali.id }, `Snoozed for ${snoozeDays} days.`));
            const blockBtn = el('button', 'Never again');
            blockBtn.type = 'button';
            blockBtn.addEventListener('click', () => this.runManage({ operation: 'never_again', id: ali.id }, 'Permanently blocked suggestion.'));
            btns.append(okBtn, snoozeBtn, blockBtn);
            head.append(btns);
            item.append(head);

            const badges = el('div', null, 'badges');
            badges.append(
              el('span', String(ali.language || 'en').toUpperCase(), 'badge'),
              el('span', 'Native HA alias', 'badge ok'),
              el('span', ali.source === 'advisor_llm' ? 'Local Advisor' : 'Deterministic', 'badge info'),
            );
            item.append(badges);
            if (ali.reason) item.append(el('p', ali.reason, 'muted'));
            const samples = (ali.sample_utterances || []).map((s) => `“${s}”`).join(', ');
            item.append(el('p', `Observed ${ali.observations}× · Last seen ${fmtRelative(ali.last_seen)}${samples ? ` · From: ${samples}` : ''}`, 'muted'));
            list.append(item);
          }
          frag.append(list);
        }
      }

      // 2. Pending Sentence Shortcuts
      frag.append(el('h3', `Recommended sentence shortcuts (${(snap.pending || []).length})`));
      if (!snap.pending || !snap.pending.length) {
        frag.append(el('p', `No pending shortcut recommendations yet. Safe verified commands repeated at least ${st.min_observations ?? 2} times without conflicts will appear here.`, 'muted'));
      } else {
        const list = el('div', null, 'list');
        for (const rec of snap.pending) {
          const item = el('article', null, 'item');
          const head = el('div', null, 'item-head');
          head.append(renderPatternNode(rec.display_pattern));
          const btnGroup = el('div', null, 'actions');
          btnGroup.style.marginTop = '0';
          const approveBtn = el('button', 'Approve', 'primary');
          approveBtn.type = 'button';
          approveBtn.addEventListener('click', () => this.runManage(
            { operation: 'approve', id: rec.id },
            'Approved! Custom sentence written and Assist reloaded.',
          ));
          const dismissBtn = el('button', `Snooze ${snoozeDays}d`);
          dismissBtn.type = 'button';
          dismissBtn.addEventListener('click', () => this.runManage(
            { operation: 'dismiss', id: rec.id },
            `Recommendation snoozed for ${snoozeDays} days.`,
          ));
          const blockBtn = el('button', 'Never again');
          blockBtn.type = 'button';
          blockBtn.addEventListener('click', () => this.runManage(
            { operation: 'never_again', id: rec.id },
            'Recommendation permanently blocked.',
          ));
          btnGroup.append(approveBtn, dismissBtn, blockBtn);
          head.append(btnGroup);
          item.append(head);

          const badges = el('div', null, 'badges');
          badges.append(
            el('span', String(rec.language || 'en').toUpperCase(), 'badge'),
            el('span', rec.kind === 'template' ? 'Parameterized template' : 'Exact phrase', 'badge info'),
            el('span', 'Verified safe', 'badge ok'),
          );
          if (rec.advisor_variants && rec.advisor_variants.length) {
            badges.append(el('span', `+${rec.advisor_variants.length} Advisor variants`, 'badge info'));
          }
          for (const c of rec.cautions || []) {
            const [lbl, cls, tip] = CAUTION_LABELS[c] || [c, 'warn', ''];
            const b = el('span', lbl, `badge ${cls}`);
            if (tip) b.title = tip;
            badges.append(b);
          }
          for (const w of rec.collision_warnings || []) {
            badges.append(el('span', w.replace('overlaps_builtin:', 'Overlaps built-in: '), 'badge warn'));
          }
          item.append(badges);

          const ul = el('ul', null, 'steps');
          for (const step of rec.steps || []) ul.append(el('li', formatStep(step)));
          item.append(ul);

          if (rec.advisor_variants && rec.advisor_variants.length) {
            item.append(el('p', `Extra phrasings: ${rec.advisor_variants.map((v) => `“${v}”`).join(', ')}`, 'muted'));
          }
          const samples = (rec.sample_utterances || []).map((s) => `“${s}”`).join(', ');
          item.append(el('p', `Observed ${rec.observations}× · 100% consistent · Last seen ${fmtRelative(rec.last_seen)}${samples ? ` · From: ${samples}` : ''}`, 'muted'));

          if (rec.yaml_preview) {
            const det = el('details');
            det.append(el('summary', 'Preview Home Assistant sentence YAML'), el('pre', rec.yaml_preview));
            item.append(det);
          }
          list.append(item);
        }
        frag.append(list);
      }

      // 3. Read-only Advisor Tips
      if (snap.tips && snap.tips.length) {
        frag.append(el('h3', `Naming & transcription tips (${snap.tips.length})`));
        const list = el('div', null, 'list');
        for (const tip of snap.tips) {
          const item = el('article', null, 'item');
          const head = el('div', null, 'item-head');
          head.append(el('span', tip.title, 'pattern'));
          const btns = el('div', null, 'actions');
          btns.style.marginTop = '0';
          const snoozeBtn = el('button', `Snooze ${snoozeDays}d`);
          snoozeBtn.type = 'button';
          snoozeBtn.addEventListener('click', () => this.runManage({ operation: 'dismiss', id: tip.id }, 'Tip snoozed.'));
          const blockBtn = el('button', 'Never again');
          blockBtn.type = 'button';
          blockBtn.addEventListener('click', () => this.runManage({ operation: 'never_again', id: tip.id }, 'Tip dismissed permanently.'));
          btns.append(snoozeBtn, blockBtn);
          head.append(btns);
          item.append(head, el('p', tip.detail, 'muted'));
          if (tip.phrase) item.append(el('p', `Example heard: “${tip.phrase}”`, 'muted'));
          list.append(item);
        }
        frag.append(list);
      }

      // 4. Applied Aliases (with Undo)
      if (snap.applied_aliases && snap.applied_aliases.length) {
        frag.append(el('h3', `Applied entity aliases (${snap.applied_aliases.length})`));
        const list = el('div', null, 'list');
        for (const a of snap.applied_aliases) {
          const item = el('div', null, 'item');
          const head = el('div', null, 'item-head');
          head.append(el('span', `“${a.alias}” → ${a.entity_name} (${a.entity_id})`, 'pattern'));
          const undoBtn = el('button', 'Undo', 'danger');
          undoBtn.type = 'button';
          undoBtn.addEventListener('click', () => this.runManage(
            { operation: 'undo_alias', id: a.id },
            `Removed alias “${a.alias}” from ${a.entity_name}.`,
          ));
          head.append(undoBtn);
          item.append(head, el('p', `Applied ${fmtRelative(a.applied_at)} · Source: ${a.source}`, 'muted'));
          list.append(item);
        }
        frag.append(list);
      }

      // 5. Active Approved Shortcuts
      frag.append(el('h3', `Approved shortcuts (${(snap.active || []).length})`));
      if (!snap.active || !snap.active.length) {
        frag.append(el('p', 'No approved learned sentences yet.', 'muted'));
      } else {
        const list = el('div', null, 'list');
        for (const rule of snap.active) {
          const item = el('article', null, rule.stale_reason ? 'item stale' : 'item');
          const head = el('div', null, 'item-head');
          head.append(renderPatternNode(rule.display_pattern));
          const btnGroup = el('div', null, 'actions');
          btnGroup.style.marginTop = '0';
          const toggleBtn = el('button', rule.enabled ? 'Pause' : 'Resume');
          toggleBtn.type = 'button';
          toggleBtn.addEventListener('click', () => this.runManage(
            { operation: rule.enabled ? 'pause' : 'resume', id: rule.rule_id },
            rule.enabled ? 'Shortcut paused and Assist reloaded.' : 'Shortcut resumed and Assist reloaded.',
          ));
          const delBtn = el('button', 'Delete', 'danger');
          delBtn.type = 'button';
          delBtn.addEventListener('click', () => this.runManage(
            { operation: 'delete', id: rule.rule_id },
            'Shortcut removed and Assist reloaded.',
          ));
          btnGroup.append(toggleBtn, delBtn);
          head.append(btnGroup);
          item.append(head);

          const badges = el('div', null, 'badges');
          badges.append(
            el('span', String(rule.language || 'en').toUpperCase(), 'badge'),
            el('span', rule.enabled ? 'Active' : 'Paused', rule.enabled ? 'badge ok' : 'badge'),
            el('span', rule.kind === 'template' ? 'Template' : 'Exact', 'badge info'),
          );
          if (rule.stale_reason) {
            badges.append(el('span', `Blocked: ${rule.stale_reason}`, 'badge err'));
          }
          item.append(badges);

          const ul = el('ul', null, 'steps');
          for (const step of rule.steps || []) ul.append(el('li', formatStep(step)));
          item.append(ul);

          item.append(el('p', `Used ${rule.hit_count ?? 0}× · Last used ${fmtRelative(rule.last_hit_at)} · Rule ID ${rule.rule_id}`, 'muted'));
          list.append(item);
        }
        frag.append(list);

        // Dry-run test box
        const testDet = el('details');
        testDet.append(el('summary', 'Dry-run test a phrase (no device action executed)'));
        const row = el('div', null, 'test-row');
        const input = el('input');
        input.type = 'text';
        input.placeholder = 'Type a spoken phrase to test matching…';
        const langSel = el('select');
        const langs = st.languages && st.languages.length ? st.languages : ['en', 'de'];
        for (const l of langs) langSel.add(new Option(l.toUpperCase(), l));
        const testBtn = el('button', 'Test match');
        testBtn.type = 'button';
        testBtn.addEventListener('click', () => {
          const phrase = input.value.trim();
          if (!phrase) return;
          this.runManage({ operation: 'test', utterance: phrase, language: langSel.value }, 'Dry-run complete.');
        });
        row.append(input, langSel, testBtn);
        testDet.append(row);
        if (this.testResult) {
          testDet.open = true;
          const tr = this.testResult;
          const msg = tr.matched
            ? `Matched rule ${tr.rule_id} (${tr.display_pattern}) · Slots: ${JSON.stringify(tr.slots || {})}`
            : `No match (${tr.reason || 'no_match'}) — would fall back to LLM.`;
          testDet.append(el('p', msg, 'muted'));
        }
        frag.append(testDet);
      }

      // 6. Snoozed (Dismissed) & Never Again drawers
      if (snap.dismissed && snap.dismissed.length) {
        const disDet = el('details');
        disDet.append(el('summary', `Snoozed recommendations (${snap.dismissed.length})`));
        const list = el('div', null, 'list');
        for (const d of snap.dismissed) {
          const item = el('div', null, 'item');
          const head = el('div', null, 'item-head');
          head.append(el('span', `${d.display_pattern}${d.language ? ` (${String(d.language).toUpperCase()})` : ''}`, 'pattern'));
          const restoreBtn = el('button', 'Restore');
          restoreBtn.type = 'button';
          restoreBtn.addEventListener('click', () => this.runManage({ operation: 'restore', id: d.id }, 'Recommendation restored.'));
          head.append(restoreBtn);
          item.append(head);
          list.append(item);
        }
        disDet.append(list);
        frag.append(disDet);
      }

      if (snap.never_again && snap.never_again.length) {
        const naDet = el('details');
        naDet.append(el('summary', `Permanently blocked ("Never again", ${snap.never_again.length})`));
        const list = el('div', null, 'list');
        for (const d of snap.never_again) {
          const item = el('div', null, 'item');
          const head = el('div', null, 'item-head');
          head.append(el('span', `${d.display_pattern}${d.language ? ` (${String(d.language).toUpperCase()})` : ''}`, 'pattern'));
          const unblockBtn = el('button', 'Unblock');
          unblockBtn.type = 'button';
          unblockBtn.addEventListener('click', () => this.runManage({ operation: 'restore', id: d.id }, 'Removed from permanent blocklist.'));
          head.append(unblockBtn);
          item.append(head);
          list.append(item);
        }
        naDet.append(list);
        frag.append(naDet);
      }

      // 7. Live HA Entity-Backed Settings Drawer
      frag.append(this.renderSettingsDrawer());

      this.contentEl.replaceChildren(frag);
    }
  }

  if (!customElements.get(TAG)) customElements.define(TAG, GatewayLearnedSentencesCard);
  window.customCards = window.customCards || [];
  if (!window.customCards.some((c) => c.type === TAG)) {
    window.customCards.push({
      type: TAG,
      name: 'AI Gateway Learned Assist Sentences',
      description: 'Review and approve learned Home Assistant custom sentences, entity aliases, local Advisor tips, and runtime limits',
    });
  }
})();
