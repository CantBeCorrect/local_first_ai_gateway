/* Zero-dependency Lovelace card for one-click review of learned HA sentences, entity aliases, local Advisor, and metrics. */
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

  // Core master toggles stay inline; detailed retention, bounds, and Advisor tuning live in Pipeline Configuration (Home Control).
  const QUICK_SWITCHES = [
    ['learned_sentences_enabled', 'Passive learning'],
    ['learned_sentences_allow_aliases', 'Entity aliases'],
    ['learned_sentences_advisor_enabled', 'Local Advisor'],
  ];

  const WATCHED_SETTING_EIDS = QUICK_SWITCHES.map(([key]) => `switch.${PFX}${key}`);

  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text !== undefined && text !== null) node.textContent = String(text);
    if (cls) node.className = cls;
    return node;
  }

  function navigateView(targetPath) {
    const cur = window.location.pathname || '/lovelace/ai-gateway-history';
    const parts = cur.split('/').filter(Boolean);
    const base = parts.length >= 2 ? '/' + parts.slice(0, -1).join('/') : parts.length === 1 ? '/' + parts[0] : '/lovelace';
    const next = `${base}/${targetPath}`;
    if (next !== cur) {
      window.history.pushState(null, '', next);
      window.dispatchEvent(new Event('location-changed', { bubbles: true, composed: true }));
    }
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
    ha-card {
      display: block; padding: 18px 20px; border-radius: var(--ha-card-border-radius, 14px);
      background: var(--ha-card-background, var(--card-background-color, #fff));
      box-sizing: border-box;
    }
    .top { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px; margin-bottom: 8px; }
    .top-actions { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; }
    h2 { font-size: 1.12rem; font-weight: 600; letter-spacing: -0.01em; margin: 0; }
    h3 { font-size: .95rem; font-weight: 600; margin: 14px 0 8px; }
    h3:first-child { margin-top: 4px; }
    .muted { color: var(--secondary-text-color); font-size: .82rem; margin: 4px 0; line-height: 1.45; }
    .kpis {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 135px), 1fr));
      gap: 8px; margin: 8px 0 12px;
    }
    .kpi {
      padding: 10px 12px; border-radius: 10px;
      border: 1px solid color-mix(in srgb, var(--divider-color) 85%, transparent);
      background: color-mix(in srgb, var(--secondary-background-color) 32%, var(--ha-card-background, var(--card-background-color, #fff)));
      display: flex; flex-direction: column; gap: 2px; min-width: 0;
    }
    .kpi-k { font-size: .71rem; text-transform: uppercase; letter-spacing: .04em; color: var(--secondary-text-color); font-weight: 600; }
    .kpi-v { font-size: 1.02rem; font-weight: 600; font-variant-numeric: tabular-nums; }
    .kpi-sub { font-size: .74rem; color: var(--secondary-text-color); font-variant-numeric: tabular-nums; }
    .quick-bar {
      display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px 14px;
      padding: 10px 12px; border-radius: 12px; margin: 8px 0 12px;
      border: 1px solid color-mix(in srgb, var(--divider-color) 85%, transparent);
      background: color-mix(in srgb, var(--secondary-background-color) 28%, transparent);
    }
    .quick-toggles { display: flex; flex-wrap: wrap; align-items: center; gap: 10px 16px; }
    .quick-toggle {
      display: inline-flex; align-items: center; gap: 8px; font-size: .83rem; font-weight: 500;
      cursor: pointer; user-select: none;
    }
    .switch-btn {
      position: relative; width: 38px; height: 22px; border-radius: 999px; border: none; padding: 0;
      background: var(--divider-color); cursor: pointer; flex: none;
      transition: background 0.15s ease;
    }
    .switch-btn[aria-checked="true"] { background: var(--primary-color); }
    .switch-btn:disabled { opacity: .45; cursor: default; }
    .switch-btn::after {
      content: ""; position: absolute; top: 3px; left: 3px; width: 16px; height: 16px;
      border-radius: 50%; background: #fff; transition: transform 0.15s ease;
    }
    .switch-btn[aria-checked="true"]::after { transform: translateX(16px); }
    .tabs {
      display: flex; flex-wrap: nowrap; gap: 4px; padding: 4px; margin: 10px 0 14px;
      background: var(--secondary-background-color); border-radius: 10px;
      border: 1px solid color-mix(in srgb, var(--divider-color) 70%, transparent);
      overflow-x: auto; scrollbar-width: none; -webkit-overflow-scrolling: touch;
    }
    .tabs::-webkit-scrollbar { display: none; }
    .tab {
      flex: 1 0 auto; display: inline-flex; align-items: center; justify-content: center; gap: 6px;
      border: none; background: transparent; color: var(--secondary-text-color);
      font: inherit; font-size: .83rem; font-weight: 500; padding: 7px 14px; min-height: 34px;
      border-radius: 7px; cursor: pointer; white-space: nowrap;
      transition: background 0.15s ease, color 0.15s ease;
    }
    .tab:hover { color: var(--primary-text-color); }
    .tab.active {
      background: var(--ha-card-background, var(--card-background-color, #fff));
      color: var(--primary-color); font-weight: 600;
      box-shadow: 0 1px 3px rgba(0,0,0,0.14);
    }
    .tab-count {
      font-size: .71rem; font-weight: 700; padding: 1px 6px; border-radius: 999px;
      background: color-mix(in srgb, var(--primary-color) 16%, transparent); color: var(--primary-color);
      font-variant-numeric: tabular-nums;
    }
    .banner {
      padding: 10px 12px; border-radius: 10px; margin: 8px 0; font-size: .84rem; line-height: 1.45;
      display: flex; align-items: center; justify-content: space-between; gap: 10px; flex-wrap: wrap;
    }
    .banner.warn { background: color-mix(in srgb, var(--warning-color, #e0911f) 12%, transparent); border: 1px solid color-mix(in srgb, var(--warning-color, #e0911f) 45%, transparent); }
    .banner.err { background: color-mix(in srgb, var(--error-color, #c33) 12%, transparent); border: 1px solid color-mix(in srgb, var(--error-color, #c33) 45%, transparent); }
    .banner.info { background: color-mix(in srgb, var(--primary-color) 10%, transparent); border: 1px solid color-mix(in srgb, var(--primary-color) 35%, transparent); }
    .list { display: grid; gap: 10px; }
    .item {
      border: 1px solid color-mix(in srgb, var(--divider-color) 85%, transparent);
      border-radius: 12px; padding: 12px 14px;
      background: color-mix(in srgb, var(--secondary-background-color) 28%, var(--ha-card-background, var(--card-background-color, #fff)));
    }
    .item.stale { border-color: color-mix(in srgb, var(--warning-color, #e0911f) 60%, transparent); }
    .item-head { display: flex; align-items: flex-start; justify-content: space-between; gap: 10px; flex-wrap: wrap; }
    .pattern { font-size: .96rem; font-weight: 600; line-height: 1.4; overflow-wrap: anywhere; flex: 1 1 200px; }
    .slot-pill {
      display: inline-block; padding: 1px 6px; margin: 0 2px; border-radius: 6px;
      font-family: var(--code-font-family, monospace); font-size: .84rem;
      background: color-mix(in srgb, var(--primary-color) 16%, transparent);
      color: var(--primary-color); border: 1px solid color-mix(in srgb, var(--primary-color) 40%, transparent);
    }
    .badges { display: flex; flex-wrap: wrap; gap: 6px; margin: 6px 0; }
    .badge {
      display: inline-flex; align-items: center; padding: 2px 8px; border-radius: 999px;
      font-size: .73rem; font-weight: 600; border: 1px solid var(--divider-color);
      background: var(--secondary-background-color);
    }
    .badge.ok { color: var(--success-color, #238354); border-color: color-mix(in srgb, var(--success-color, #238354) 45%, transparent); background: color-mix(in srgb, var(--success-color, #238354) 12%, transparent); }
    .badge.info { color: var(--primary-color); border-color: color-mix(in srgb, var(--primary-color) 45%, transparent); background: color-mix(in srgb, var(--primary-color) 12%, transparent); }
    .badge.warn { color: var(--warning-color, #bc6216); border-color: color-mix(in srgb, var(--warning-color, #bc6216) 45%, transparent); background: color-mix(in srgb, var(--warning-color, #bc6216) 14%, transparent); }
    .badge.err { color: var(--error-color, #c33); border-color: color-mix(in srgb, var(--error-color, #c33) 45%, transparent); background: color-mix(in srgb, var(--error-color, #c33) 14%, transparent); }
    .steps { margin: 6px 0; padding-left: 18px; font-size: .84rem; line-height: 1.45; }
    .actions { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
    button.btn {
      font: inherit; font-size: .83rem; font-weight: 500; padding: 7px 12px; min-height: 34px;
      border-radius: 8px; border: 1px solid var(--divider-color);
      background: var(--secondary-background-color); color: var(--primary-text-color); cursor: pointer;
      white-space: nowrap; transition: border-color 0.15s ease, background 0.15s ease;
    }
    button.btn:hover:not(:disabled) { border-color: var(--primary-color); }
    button.btn:disabled { opacity: .45; cursor: default; }
    button.btn.primary { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: var(--primary-color); }
    button.btn.danger { color: var(--error-color, #c33); border-color: color-mix(in srgb, var(--error-color, #c33) 40%, transparent); }
    button.btn.danger:hover:not(:disabled) { border-color: var(--error-color, #c33); background: color-mix(in srgb, var(--error-color, #c33) 10%, transparent); }
    button.btn.link { background: transparent; color: var(--primary-color); border-color: color-mix(in srgb, var(--primary-color) 40%, transparent); }
    :focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
    details.box {
      margin-top: 10px; border: 1px solid color-mix(in srgb, var(--divider-color) 85%, transparent);
      border-radius: 12px; padding: 10px 14px;
      background: color-mix(in srgb, var(--secondary-background-color) 26%, transparent);
    }
    details.inline { margin-top: 8px; }
    summary { cursor: pointer; font-size: .84rem; color: var(--primary-color); font-weight: 600; user-select: none; }
    pre {
      white-space: pre-wrap; overflow-wrap: anywhere; font-size: .78rem; padding: 8px 10px;
      border-radius: 8px; background: var(--secondary-background-color);
      border: 1px solid var(--divider-color); margin: 6px 0 0;
    }
    .test-row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; margin-top: 8px; }
    .test-row input {
      flex: 1 1 200px; min-width: 0; font: inherit; font-size: .84rem; padding: 7px 10px; min-height: 36px;
      border-radius: 8px; border: 1px solid var(--divider-color);
      background: var(--card-background-color, var(--ha-card-background)); color: var(--primary-text-color);
      box-sizing: border-box;
    }
    .test-row select {
      font: inherit; font-size: .84rem; padding: 7px 8px; min-height: 36px; border-radius: 8px;
      border: 1px solid var(--divider-color);
      background: var(--card-background-color, var(--ha-card-background)); color: var(--primary-text-color);
    }
    .status { min-height: 1.2em; font-size: .82rem; color: var(--secondary-text-color); margin: 2px 0 8px; }
    .table-wrap { overflow-x: auto; margin-top: 8px; -webkit-overflow-scrolling: touch; }
    table { border-collapse: collapse; width: 100%; font-size: .82rem; font-variant-numeric: tabular-nums; }
    th, td { padding: 7px 8px; border-bottom: 1px solid var(--divider-color); text-align: right; white-space: nowrap; }
    th:first-child, td:first-child { text-align: left; }
    @media (max-width: 600px) {
      ha-card { padding: 14px; }
      .item { padding: 12px; }
      button.btn, .test-row input, .test-row select { min-height: 40px; }
      .item-head .actions { width: 100%; }
      .item-head .actions button.btn { flex: 1 1 auto; }
    }
    @media (prefers-reduced-motion: reduce) {
      .switch-btn, .switch-btn::after, .tab, button.btn { transition: none; }
    }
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
      this.activeTab = null;
      this._styleEl = el('style', CSS);
      this._cardEl = el('ha-card');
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
      const settingsChanged = WATCHED_SETTING_EIDS.some(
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
      this._cardEl.replaceChildren();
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

    async toggleSwitch(entityId, turnOn) {
      if (!this._hass?.user?.is_admin) return;
      this.statusEl.textContent = 'Updating setting…';
      try {
        await this._hass.callService('switch', turnOn ? 'turn_on' : 'turn_off', { entity_id: entityId });
        this.statusEl.textContent = 'Setting saved.';
        setTimeout(() => { if (this.isConnected && !this.busy) this.load(); }, 250);
      } catch (e) {
        this.statusEl.textContent = e?.message || `Could not update ${entityId}.`;
      }
    }

    init() {
      this.initialized = true;
      if (!this._styleEl.isConnected) this.shadowRoot.replaceChildren(this._styleEl, this._cardEl);
      const card = this._cardEl;
      card.replaceChildren();

      const top = el('div', null, 'top');
      top.append(el('h2', this.config.title || 'Learned Assist Sentences'));
      const btnBar = el('div', null, 'top-actions');
      const refreshBtn = el('button', 'Refresh', 'btn');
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

    _btn(label, fn, cls = '') {
      const b = el('button', label, `btn ${cls}`.trim());
      b.type = 'button';
      b.addEventListener('click', fn);
      return b;
    }

    renderQuickControls() {
      const bar = el('div', null, 'quick-bar');
      const toggles = el('div', null, 'quick-toggles');
      const states = this._hass?.states || {};
      for (const [key, label] of QUICK_SWITCHES) {
        const eid = `switch.${PFX}${key}`;
        const st = states[eid];
        const wrap = el('label', null, 'quick-toggle');
        const btn = el('button', null, 'switch-btn');
        btn.type = 'button';
        btn.setAttribute('role', 'switch');
        btn.setAttribute('aria-label', label);
        const on = st?.state === 'on';
        btn.setAttribute('aria-checked', String(on));
        btn.disabled = !st;
        btn.addEventListener('click', () => this.toggleSwitch(eid, !on));
        wrap.append(btn, el('span', label));
        toggles.append(wrap);
      }
      const settingsBtn = this._btn('All limits & retention →', () => navigateView('ai-gateway-configuration?setting=learned_sentences_enabled'), 'link');
      bar.append(toggles, settingsBtn);
      return bar;
    }

    render() {
      const snap = this.snapshot;
      if (!snap) return;
      const st = snap.status || {};
      const adv = snap.advisor || {};
      const snoozeDays = st.dismiss_snooze_days ?? 14;
      const pendingAliases = snap.pending_aliases || [];
      const pendingRules = snap.pending || [];
      const tips = snap.tips || [];
      const activeAliases = snap.applied_aliases || [];
      const activeRules = snap.active || [];
      const dismissed = snap.dismissed || [];
      const neverAgain = snap.never_again || [];

      const pendingTotal = pendingAliases.length + pendingRules.length + tips.length;
      const activeTotal = activeAliases.length + activeRules.length;
      const blockedTotal = dismissed.length + neverAgain.length;

      if (!this.activeTab) {
        this.activeTab = pendingTotal > 0 || activeTotal === 0 ? 'review' : 'active';
      }

      const frag = document.createDocumentFragment();

      // KPIs (including north-star daily LLM fallbacks & repeats)
      const kpis = el('div', null, 'kpis');
      const addKpi = (label, value, sub = '') => {
        const box = el('div', null, 'kpi');
        box.append(el('span', label, 'kpi-k'), el('span', String(value), 'kpi-v'));
        if (sub) box.append(el('span', sub, 'kpi-sub'));
        kpis.append(box);
      };
      addKpi('Pending review', st.pending_count ?? pendingTotal);
      addKpi('Active shortcuts', st.active_count ?? activeRules.length, st.paused_count ? `${st.paused_count} paused` : (st.stale_count ? `${st.stale_count} stale` : ''));
      addKpi('Applied aliases', st.applied_aliases_count ?? activeAliases.length);
      addKpi('Today fallbacks', st.today_fallbacks ?? 0, `${st.today_repeated_fallbacks ?? 0} repeat`);
      addKpi('LLM calls skipped', st.total_hits ?? 0, `${st.today_shortcut_hits ?? 0} today`);
      frag.append(kpis);

      // Quick master toggles + deep-link to Pipeline Configuration (avoids duplicating 21 tuning limits)
      frag.append(this.renderQuickControls());

      // Status banners
      if (st.enabled === false) {
        const b = el('div', null, 'banner warn');
        b.append(el('span', 'Passive learning is paused. Enable Passive learning above to collect new recommendations.'));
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
        b.append(this._btn('Retry sync', () => this.runManage({ operation: 'sync' }, 'Synced custom sentences and reloaded Assist.')));
        frag.append(b);
      }

      // Local Deferred Advisor banner
      const advBanner = el('div', null, 'banner info');
      const last = adv.last_run;
      let advText = adv.pending_job_id
        ? `Local Advisor job queued (${adv.pending_job_id.slice(0, 8)}…) — runs on your local GPU without cloud.`
        : adv.enabled
          ? `Local Deferred Advisor enabled (daily at ${adv.hour >= 0 ? `${String(adv.hour).padStart(2, '0')}:00` : 'manual only'}, LAN-only).`
          : 'Local Deferred Advisor is off (opt-in, LAN-only). Run manually anytime to extract aliases, phrasing variants, and tips.';
      if (last && !adv.pending_job_id) {
        if (last.status === 'ok') {
          advText += ` Last run ${fmtRelative(last.ts)}: +${last.accepted_aliases || 0} aliases, +${last.accepted_variants || 0} variants, +${last.accepted_tips || 0} tips (${last.rejected || 0} rejected).`;
        } else if (last.status === 'error') {
          advText += ` Last run failed: ${last.error || 'unknown'}.`;
        } else if (last.status === 'nothing_to_analyze') {
          advText += ` Last run ${fmtRelative(last.ts)}: no recent observations to analyze.`;
        }
      }
      advBanner.append(el('span', advText));
      advBanner.append(this._btn(adv.pending_job_id ? 'Check Advisor status' : 'Run local Advisor now', () => this.runManage(
        { operation: adv.pending_job_id ? 'collect_advisor' : 'run_advisor' },
        adv.pending_job_id ? 'Checked local Advisor job.' : 'Submitted local-only deferred Advisor job.',
      )));
      frag.append(advBanner);

      // Segmented workflow tabs
      const tabs = el('div', null, 'tabs');
      for (const [id, label, count] of [
        ['review', 'Pending review', pendingTotal],
        ['active', 'Active', activeTotal],
        ['tools', 'Tools & blocked', blockedTotal],
      ]) {
        const tb = el('button', null, `tab${this.activeTab === id ? ' active' : ''}`);
        tb.type = 'button';
        tb.append(el('span', label));
        if (count > 0) tb.append(el('span', String(count), 'tab-count'));
        tb.addEventListener('click', () => {
          this.activeTab = id;
          this.render();
        });
        tabs.append(tb);
      }
      frag.append(tabs);

      if (this.activeTab === 'review') {
        this._renderReviewTab(frag, { st, pendingAliases, pendingRules, tips, snoozeDays });
      } else if (this.activeTab === 'active') {
        this._renderActiveTab(frag, { st, activeAliases, activeRules });
      } else {
        this._renderToolsTab(frag, { snap, st, dismissed, neverAgain });
      }

      this.contentEl.replaceChildren(frag);
    }

    _renderReviewTab(frag, { st, pendingAliases, pendingRules, tips, snoozeDays }) {
      // 1. Recommended Entity Aliases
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
            btns.append(
              this._btn('Add alias', () => this.runManage(
                { operation: 'approve_alias', id: ali.id },
                `Added native alias “${ali.alias}” to ${ali.entity_name}.`,
              ), 'primary'),
              this._btn(`Snooze ${snoozeDays}d`, () => this.runManage({ operation: 'dismiss', id: ali.id }, `Snoozed for ${snoozeDays} days.`)),
              this._btn('Never again', () => this.runManage({ operation: 'never_again', id: ali.id }, 'Permanently blocked suggestion.')),
            );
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
      frag.append(el('h3', `Recommended sentence shortcuts (${pendingRules.length})`));
      if (!pendingRules.length) {
        frag.append(el('p', `No pending shortcut recommendations yet. Safe verified commands repeated at least ${st.min_observations ?? 2} times without conflicts will appear here.`, 'muted'));
      } else {
        const list = el('div', null, 'list');
        for (const rec of pendingRules) {
          const item = el('article', null, 'item');
          const head = el('div', null, 'item-head');
          head.append(renderPatternNode(rec.display_pattern));
          const btnGroup = el('div', null, 'actions');
          btnGroup.append(
            this._btn('Approve', () => this.runManage(
              { operation: 'approve', id: rec.id },
              'Approved! Custom sentence written and Assist reloaded.',
            ), 'primary'),
            this._btn(`Snooze ${snoozeDays}d`, () => this.runManage(
              { operation: 'dismiss', id: rec.id },
              `Recommendation snoozed for ${snoozeDays} days.`,
            )),
            this._btn('Never again', () => this.runManage(
              { operation: 'never_again', id: rec.id },
              'Recommendation permanently blocked.',
            )),
          );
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
            const det = el('details', null, 'inline');
            det.append(el('summary', 'Preview Home Assistant sentence YAML'), el('pre', rec.yaml_preview));
            item.append(det);
          }
          list.append(item);
        }
        frag.append(list);
      }

      // 3. Read-only Advisor Tips
      if (tips.length) {
        frag.append(el('h3', `Naming & transcription tips (${tips.length})`));
        const list = el('div', null, 'list');
        for (const tip of tips) {
          const item = el('article', null, 'item');
          const head = el('div', null, 'item-head');
          head.append(el('span', tip.title, 'pattern'));
          const btns = el('div', null, 'actions');
          btns.append(
            this._btn(`Snooze ${snoozeDays}d`, () => this.runManage({ operation: 'dismiss', id: tip.id }, 'Tip snoozed.')),
            this._btn('Never again', () => this.runManage({ operation: 'never_again', id: tip.id }, 'Tip dismissed permanently.')),
          );
          head.append(btns);
          item.append(head, el('p', tip.detail, 'muted'));
          if (tip.phrase) item.append(el('p', `Example heard: “${tip.phrase}”`, 'muted'));
          list.append(item);
        }
        frag.append(list);
      }
    }

    _renderActiveTab(frag, { st, activeAliases, activeRules }) {
      if (activeAliases.length) {
        frag.append(el('h3', `Applied entity aliases (${activeAliases.length})`));
        const list = el('div', null, 'list');
        for (const a of activeAliases) {
          const item = el('div', null, 'item');
          const head = el('div', null, 'item-head');
          head.append(el('span', `“${a.alias}” → ${a.entity_name} (${a.entity_id})`, 'pattern'));
          head.append(this._btn('Undo', () => this.runManage(
            { operation: 'undo_alias', id: a.id },
            `Removed alias “${a.alias}” from ${a.entity_name}.`,
          ), 'danger'));
          item.append(head, el('p', `Applied ${fmtRelative(a.applied_at)} · Source: ${a.source}`, 'muted'));
          list.append(item);
        }
        frag.append(list);
      }

      frag.append(el('h3', `Approved shortcuts (${activeRules.length})`));
      if (!activeRules.length) {
        frag.append(el('p', 'No approved learned sentences yet.', 'muted'));
      } else {
        const list = el('div', null, 'list');
        for (const rule of activeRules) {
          const item = el('article', null, rule.stale_reason ? 'item stale' : 'item');
          const head = el('div', null, 'item-head');
          head.append(renderPatternNode(rule.display_pattern));
          const btnGroup = el('div', null, 'actions');
          btnGroup.append(
            this._btn(rule.enabled ? 'Pause' : 'Resume', () => this.runManage(
              { operation: rule.enabled ? 'pause' : 'resume', id: rule.rule_id },
              rule.enabled ? 'Shortcut paused and Assist reloaded.' : 'Shortcut resumed and Assist reloaded.',
            )),
            this._btn('Delete', () => this.runManage(
              { operation: 'delete', id: rule.rule_id },
              'Shortcut removed and Assist reloaded.',
            ), 'danger'),
          );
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

        // Quick dry-run test box
        const testDet = el('details', null, 'box');
        testDet.open = Boolean(this.testResult);
        testDet.append(el('summary', 'Dry-run test a phrase (no device action executed)'));
        const row = el('div', null, 'test-row');
        const input = el('input');
        input.type = 'text';
        input.placeholder = 'Type a spoken phrase to test matching…';
        input.setAttribute('aria-label', 'Spoken phrase to test');
        const langSel = el('select');
        langSel.setAttribute('aria-label', 'Language');
        const langs = st.languages && st.languages.length ? st.languages : ['en', 'de'];
        for (const l of langs) langSel.add(new Option(l.toUpperCase(), l));
        const runTest = () => {
          const phrase = input.value.trim();
          if (!phrase) return;
          this.runManage({ operation: 'test', utterance: phrase, language: langSel.value }, 'Dry-run complete.');
        };
        input.addEventListener('keydown', (ev) => {
          if (ev.key === 'Enter') { ev.preventDefault(); runTest(); }
        });
        row.append(input, langSel, this._btn('Test match', runTest, 'primary'));
        testDet.append(row);
        if (this.testResult) {
          const tr = this.testResult;
          const msg = tr.matched
            ? `Matched rule ${tr.rule_id} (${tr.display_pattern}) · Slots: ${JSON.stringify(tr.slots || {})}`
            : `No match (${tr.reason || 'no_match'}) — would fall back to LLM.`;
          testDet.append(el('p', msg, 'muted'));
        }
        frag.append(testDet);
      }
    }

    _renderToolsTab(frag, { snap, dismissed, neverAgain }) {
      if (snap.daily_metrics && snap.daily_metrics.length) {
        const det = el('details', null, 'box');
        det.open = true;
        det.append(el('summary', `Daily fallback trend (${snap.daily_metrics.length} days)`));
        const wrap = el('div', null, 'table-wrap');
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
        wrap.append(tbl);
        det.append(wrap);
        frag.append(det);
      }

      if (dismissed.length) {
        const disDet = el('details', null, 'box');
        disDet.open = true;
        disDet.append(el('summary', `Snoozed recommendations (${dismissed.length})`));
        const list = el('div', null, 'list');
        list.style.marginTop = '8px';
        for (const d of dismissed) {
          const item = el('div', null, 'item');
          const head = el('div', null, 'item-head');
          head.append(el('span', `${d.display_pattern}${d.language ? ` (${String(d.language).toUpperCase()})` : ''}`, 'pattern'));
          head.append(this._btn('Restore', () => this.runManage({ operation: 'restore', id: d.id }, 'Recommendation restored.')));
          item.append(head);
          list.append(item);
        }
        disDet.append(list);
        frag.append(disDet);
      }

      if (neverAgain.length) {
        const naDet = el('details', null, 'box');
        naDet.open = true;
        naDet.append(el('summary', `Permanently blocked ("Never again", ${neverAgain.length})`));
        const list = el('div', null, 'list');
        list.style.marginTop = '8px';
        for (const d of neverAgain) {
          const item = el('div', null, 'item');
          const head = el('div', null, 'item-head');
          head.append(el('span', `${d.display_pattern}${d.language ? ` (${String(d.language).toUpperCase()})` : ''}`, 'pattern'));
          head.append(this._btn('Unblock', () => this.runManage({ operation: 'restore', id: d.id }, 'Removed from permanent blocklist.')));
          item.append(head);
          list.append(item);
        }
        naDet.append(list);
        frag.append(naDet);
      }

      if (!snap.daily_metrics?.length && !dismissed.length && !neverAgain.length) {
        frag.append(el('p', 'No trend history, snoozed items, or blocked phrases yet.', 'muted'));
      }
    }
  }

  if (!customElements.get(TAG)) customElements.define(TAG, GatewayLearnedSentencesCard);
  window.customCards = window.customCards || [];
  if (!window.customCards.some((c) => c.type === TAG)) {
    window.customCards.push({
      type: TAG,
      name: 'AI Gateway Learned Assist Sentences',
      description: 'Review and approve learned Home Assistant custom sentences, entity aliases, and local Advisor tips',
    });
  }
})();
