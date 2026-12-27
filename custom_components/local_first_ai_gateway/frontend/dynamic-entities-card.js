/* Dashboard multi-entity picker card for Local First AI Gateway dynamic entity lists. */
const DOMAIN = 'local_first_ai_gateway';
const ALL_SECTIONS = ['private', 'pinned', 'presence', 'satellites'];

const el = (tag, text, cls) => {
  const n = document.createElement(tag);
  if (text !== undefined) n.textContent = String(text);
  if (cls) n.className = cls;
  return n;
};

const CSS = `
  :host { display: block; width: 100%; color: var(--primary-text-color); }
  ha-card {
    display: block; padding: 18px 20px; border-radius: var(--ha-card-border-radius, 14px);
    background: var(--ha-card-background, var(--card-background-color, #fff));
    box-sizing: border-box;
  }
  h2 { font-size: 1.12rem; font-weight: 600; letter-spacing: -0.01em; margin: 0; }
  h3 { margin: 0; font-size: .94rem; font-weight: 600; }
  .top { display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 10px; margin-bottom: 6px; }
  .muted { color: var(--secondary-text-color); font-size: .82rem; line-height: 1.45; margin: 4px 0 8px; }
  .error { color: var(--error-color, #b3261e); font-size: .83rem; line-height: 1.45; margin: 4px 0 8px; }
  .sections-grid {
    display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin-top: 8px;
  }
  @media (max-width: 820px) { .sections-grid { grid-template-columns: 1fr; } }
  section {
    border: 1px solid color-mix(in srgb, var(--divider-color) 85%, transparent);
    border-radius: 12px; padding: 14px 16px;
    background: color-mix(in srgb, var(--secondary-background-color) 30%, var(--ha-card-background, var(--card-background-color, #fff)));
    display: flex; flex-direction: column; gap: 6px; min-width: 0;
  }
  section.full { grid-column: 1 / -1; }
  .sec-hdr { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
  .count-pill {
    font-size: .73rem; font-weight: 600; padding: 2px 8px; border-radius: 999px;
    background: var(--secondary-background-color); border: 1px solid var(--divider-color);
    color: var(--secondary-text-color); font-variant-numeric: tabular-nums;
  }
  .chips { display: flex; flex-wrap: wrap; gap: 6px; margin: 4px 0; }
  .chip {
    display: inline-flex; align-items: center; gap: 6px; padding: 5px 10px; border-radius: 999px;
    font-size: .83rem; background: var(--ha-card-background, var(--card-background-color, #fff));
    border: 1px solid var(--divider-color); max-width: 100%; box-sizing: border-box;
  }
  .chip.labeled { border-style: dashed; opacity: .9; }
  .chip-id { color: var(--secondary-text-color); font-size: .75rem; overflow-wrap: anywhere; }
  .chip button {
    border: none; background: transparent; color: var(--secondary-text-color); cursor: pointer;
    padding: 0 3px; font-weight: 700; font-size: 1rem; line-height: 1; border-radius: 4px;
  }
  .chip button:hover { color: var(--error-color, #b3261e); }
  .sat-list { display: grid; gap: 8px; margin: 4px 0; }
  .satellite {
    display: flex; flex-direction: column; align-items: flex-start; gap: 6px; max-width: 100%;
    padding: 10px 12px; border-radius: 10px;
    border: 1px solid color-mix(in srgb, var(--divider-color) 75%, transparent);
    background: var(--ha-card-background, var(--card-background-color, #fff));
  }
  .sat-opts { display: flex; flex-wrap: wrap; gap: 8px 16px; }
  .satellite label {
    display: inline-flex; align-items: center; gap: 6px; font-size: .82rem; cursor: pointer;
    color: var(--primary-text-color); min-height: 28px;
  }
  .satellite input[type="checkbox"] { accent-color: var(--primary-color); width: 16px; height: 16px; }
  .picker { position: relative; margin-top: 2px; }
  input[type="text"], input[type="search"] {
    width: 100%; box-sizing: border-box; font: inherit; font-size: .84rem;
    color: var(--primary-text-color); background: var(--card-background-color, var(--ha-card-background));
    border: 1px solid var(--divider-color); border-radius: 8px; padding: 7px 10px; min-height: 36px;
    transition: border-color 0.15s ease;
  }
  input[type="text"]:focus, input[type="search"]:focus { border-color: var(--primary-color); }
  :focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
  .dropdown {
    position: absolute; left: 0; right: 0; top: calc(100% + 4px); z-index: 25;
    max-height: 220px; overflow-y: auto; border: 1px solid var(--divider-color);
    border-radius: 10px; background: var(--ha-card-background, var(--card-background-color, #fff));
    box-shadow: 0 8px 24px rgba(0, 0, 0, 0.2); padding: 4px;
  }
  .dropdown[hidden] { display: none; }
  .opt {
    display: flex; flex-direction: column; width: 100%; text-align: left; border: none;
    border-radius: 7px; background: transparent; color: var(--primary-text-color);
    padding: 7px 10px; cursor: pointer; font: inherit; font-size: .84rem;
  }
  .opt:hover, .opt.is-active { background: var(--secondary-background-color); }
  .opt small { color: var(--secondary-text-color); font-size: .75rem; }
  .opt-empty { padding: 8px 10px; font-size: .82rem; color: var(--secondary-text-color); }
  .row { display: flex; align-items: center; gap: 8px; margin-top: 4px; flex-wrap: wrap; }
  .row > input { flex: 1 1 180px; min-width: 0; }
  .job-row {
    display: flex; align-items: center; justify-content: space-between; flex-wrap: wrap; gap: 8px;
    padding: 8px 10px; border-radius: 8px; font-size: .84rem;
    border: 1px solid color-mix(in srgb, var(--divider-color) 75%, transparent);
    background: var(--ha-card-background, var(--card-background-color, #fff));
  }
  button.btn {
    font: inherit; font-size: .83rem; font-weight: 500; color: var(--primary-text-color);
    background: var(--secondary-background-color); border: 1px solid var(--divider-color);
    border-radius: 8px; padding: 7px 12px; min-height: 36px; cursor: pointer; white-space: nowrap;
    transition: border-color 0.15s ease, background 0.15s ease;
  }
  button.btn:hover:not(:disabled) { border-color: var(--primary-color); }
  button.btn:disabled { opacity: .45; cursor: default; }
  .badge {
    font-size: .71rem; font-weight: 600; padding: 1px 7px; border-radius: 999px;
    background: color-mix(in srgb, var(--primary-color) 16%, transparent);
    color: var(--primary-color); border: 1px solid color-mix(in srgb, var(--primary-color) 35%, transparent);
  }
  .status { font-size: .82rem; color: var(--secondary-text-color); margin: 2px 0 6px; min-height: 1.2em; }
  @media (max-width: 600px) {
    ha-card { padding: 14px; }
    section { padding: 12px; }
    input[type="text"], input[type="search"], button.btn { min-height: 40px; }
  }
  @media (prefers-reduced-motion: reduce) {
    input[type="text"], input[type="search"], button.btn { transition: none; }
  }
`;

class GatewayDynamicEntitiesCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this.config = {};
    this.generation = 0;
    this.initialized = false;
    this.stateDoc = null;
    this._styleEl = el('style', CSS);
    this._cardEl = el('ha-card');
  }

  setConfig(config) {
    this.config = { ...config };
    this.initialized = false;
    this.generation++;
    if (this.isConnected && this._hass) this.init();
  }

  set hass(value) {
    const old = this._hass?.user;
    const changed = this.config.list_entities?.some(id =>
      this._hass?.states?.[id]?.last_updated !== value?.states?.[id]?.last_updated
    );
    this._hass = value;
    if (old && (old.id !== value?.user?.id || old.is_admin !== value?.user?.is_admin)) {
      this.initialized = false;
      this.generation++;
    }
    if (this.isConnected && !this.initialized) this.init();
    else if (this.isConnected && changed && value?.user?.is_admin && !this.saving) this.load();
  }

  connectedCallback() {
    if (this._hass && !this.initialized) this.init();
  }

  disconnectedCallback() {
    this.initialized = false;
    this.generation++;
    this._cardEl.replaceChildren();
  }

  getCardSize() {
    return 6;
  }

  getGridOptions() {
    return { columns: 'full', rows: 'auto' };
  }

  static getStubConfig() {
    return {
      title: 'AI Gateway entity lists',
      sections: ['private', 'pinned', 'presence', 'satellites'],
    };
  }

  async callAction(service, data = {}) {
    if (!this._hass?.user?.is_admin) throw Error('Administrator access required.');
    const serviceData = {
      ...data,
      ...(this.config.config_entry_id ? { config_entry_id: this.config.config_entry_id } : {}),
    };
    const result = await this._hass.callWS({
      type: 'call_service',
      domain: DOMAIN,
      service,
      service_data: serviceData,
      return_response: true,
    });
    if (!result?.response || typeof result.response !== 'object') throw Error('Unexpected response.');
    return result.response;
  }

  entityCandidates(domainFilter = null) {
    const states = this._hass?.states || {};
    const list = [];
    for (const [entityId, st] of Object.entries(states)) {
      if (domainFilter && !entityId.startsWith(domainFilter + '.')) continue;
      const friendly = st?.attributes?.friendly_name || '';
      list.push({ entityId, friendly });
    }
    list.sort((a, b) => a.entityId.localeCompare(b.entityId));
    return list;
  }

  friendlyName(entityId) {
    const st = this._hass?.states?.[entityId];
    return st?.attributes?.friendly_name || '';
  }

  init() {
    this.initialized = true;
    if (!this._styleEl.isConnected) this.shadowRoot.replaceChildren(this._styleEl, this._cardEl);
    const card = this._cardEl;
    card.replaceChildren();

    const top = el('div', undefined, 'top');
    top.append(el('h2', this.config.title || 'AI Gateway entity lists'));
    const refreshBtn = el('button', 'Refresh', 'btn');
    refreshBtn.type = 'button';
    refreshBtn.addEventListener('click', () => this.load());
    top.append(refreshBtn);
    card.append(top);

    if (!this._hass?.user?.is_admin) {
      card.append(el('p', 'Entity list management is available only to Home Assistant administrators.', 'muted'));
      return;
    }

    this.statusEl = el('p', '', 'status');
    this.statusEl.setAttribute('role', 'status');
    this.contentEl = el('div');
    card.append(this.statusEl, this.contentEl);
    this.load();
  }

  async load() {
    const seq = ++this.generation;
    this.statusEl.textContent = 'Loading entity lists…';
    try {
      const doc = await this.callAction('get_dynamic_entity_lists');
      if (seq !== this.generation || !this.isConnected) return;
      this.stateDoc = doc;
      this.statusEl.textContent = 'Ready (changes apply immediately).';
      this.render(seq);
    } catch {
      if (seq === this.generation) {
        this.statusEl.textContent = 'Could not load dynamic entity lists.';
      }
    }
  }

  async savePatch(patch, seq) {
    if (this.saving || seq !== this.generation) return;
    this.saving = true;
    this.contentEl.inert = true;
    this.statusEl.textContent = 'Saving…';
    try {
      const updated = await this.callAction('set_dynamic_entity_lists', patch);
      if (seq !== this.generation || !this.isConnected) return;
      this.stateDoc = updated;
      this.statusEl.textContent = 'Saved and applied.';
      this.render(seq);
    } catch (e) {
      if (seq === this.generation) {
        this.statusEl.textContent = e?.message || 'Save failed.';
      }
    } finally {
      this.saving = false;
      this.contentEl.inert = false;
    }
  }

  buildChip(entityId, { removable = true, badge = null, onRemove = null } = {}) {
    const chip = el('span', undefined, removable ? 'chip' : 'chip labeled');
    const name = this.friendlyName(entityId);
    const label = el('span', name ? `${name} ` : entityId);
    chip.append(label);
    if (name) chip.append(el('span', `(${entityId})`, 'chip-id'));
    if (badge) chip.append(el('span', badge, 'badge'));
    if (removable && onRemove) {
      const rm = el('button', '×');
      rm.type = 'button';
      rm.title = `Remove ${entityId}`;
      rm.setAttribute('aria-label', `Remove ${entityId}`);
      rm.addEventListener('click', onRemove);
      chip.append(rm);
    }
    return chip;
  }

  buildSearchPicker({ placeholder, selectedSet, domainFilter = null, onSelect }) {
    const wrap = el('div', undefined, 'picker');
    const input = document.createElement('input');
    input.type = 'search';
    input.placeholder = placeholder;
    input.setAttribute('aria-label', placeholder);
    input.setAttribute('autocomplete', 'off');
    const dropdown = el('div', undefined, 'dropdown');
    dropdown.hidden = true;
    let matches = [];
    let activeIdx = -1;

    const pick = (entityId) => {
      input.value = '';
      dropdown.hidden = true;
      activeIdx = -1;
      onSelect(entityId);
    };

    const renderOptions = () => {
      const q = input.value.trim().toLowerCase();
      matches = this.entityCandidates(domainFilter)
        .filter((item) => !selectedSet.has(item.entityId))
        .filter((item) => !q || item.entityId.toLowerCase().includes(q) || item.friendly.toLowerCase().includes(q))
        .slice(0, 30);
      if (activeIdx >= matches.length) activeIdx = matches.length - 1;
      dropdown.replaceChildren();
      if (!matches.length) {
        if (q) {
          dropdown.append(el('div', 'No matching entities.', 'opt-empty'));
          dropdown.hidden = false;
        } else {
          dropdown.hidden = true;
        }
        return;
      }
      matches.forEach((item, idx) => {
        const btn = el('button', undefined, idx === activeIdx ? 'opt is-active' : 'opt');
        btn.type = 'button';
        btn.append(el('span', item.friendly || item.entityId));
        if (item.friendly) btn.append(el('small', item.entityId));
        btn.addEventListener('pointerdown', (ev) => {
          ev.preventDefault();
          pick(item.entityId);
        });
        btn.addEventListener('click', () => pick(item.entityId));
        dropdown.append(btn);
      });
      dropdown.hidden = false;
    };

    input.addEventListener('focus', () => { activeIdx = -1; renderOptions(); });
    input.addEventListener('input', () => { activeIdx = -1; renderOptions(); });
    input.addEventListener('keydown', (ev) => {
      if (ev.key === 'Escape') {
        dropdown.hidden = true;
        activeIdx = -1;
        return;
      }
      if (dropdown.hidden || !matches.length) return;
      if (ev.key === 'ArrowDown') {
        ev.preventDefault();
        activeIdx = (activeIdx + 1) % matches.length;
        renderOptions();
        dropdown.querySelector('.opt.is-active')?.scrollIntoView({ block: 'nearest' });
      } else if (ev.key === 'ArrowUp') {
        ev.preventDefault();
        activeIdx = activeIdx <= 0 ? matches.length - 1 : activeIdx - 1;
        renderOptions();
        dropdown.querySelector('.opt.is-active')?.scrollIntoView({ block: 'nearest' });
      } else if (ev.key === 'Enter' && matches.length) {
        ev.preventDefault();
        pick(matches[activeIdx >= 0 ? activeIdx : 0].entityId);
      }
    });
    input.addEventListener('blur', () => {
      setTimeout(() => {
        dropdown.hidden = true;
      }, 150);
    });
    wrap.append(input, dropdown);
    return wrap;
  }

  buildLabelRow(title, fieldKey, currentValue, seq) {
    const initial = currentValue || '';
    const row = el('div', undefined, 'row');
    const input = document.createElement('input');
    input.type = 'text';
    input.value = initial;
    input.placeholder = `${title} (blank disables HA label matching)`;
    input.setAttribute('aria-label', title);
    const btn = el('button', 'Save label', 'btn');
    btn.type = 'button';
    btn.disabled = true;
    const syncDirty = () => { btn.disabled = input.value.trim() === initial; };
    const save = () => {
      if (!btn.disabled) this.savePatch({ [fieldKey]: input.value.trim() }, seq);
    };
    input.addEventListener('input', syncDirty);
    input.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' && !btn.disabled) {
        ev.preventDefault();
        save();
      }
    });
    btn.addEventListener('click', save);
    row.append(input, btn);
    return row;
  }

  render(seq) {
    const doc = this.stateDoc;
    if (!doc) return;
    this.contentEl.replaceChildren();
    const wanted = Array.isArray(this.config.sections) && this.config.sections.length
      ? this.config.sections
      : ALL_SECTIONS;

    const grid = el('div', undefined, 'sections-grid');

    if (Array.isArray(doc.entity_jobs)) {
      const section = el('section', undefined, 'full');
      const hdr = el('div', undefined, 'sec-hdr');
      hdr.append(
        el('h3', 'Scheduled device actions'),
        el('span', `${doc.entity_jobs.length} queued`, 'count-pill'),
      );
      section.append(hdr);
      if (doc.entity_storage_error) {
        section.append(el('p', 'Device control paused. Check the Home Assistant log and restore the job store before reloading.', 'error'));
      } else if (!doc.entity_jobs.length) section.append(el('p', 'No pending or missed actions.', 'muted'));
      for (const job of doc.entity_jobs) {
        const row = el('div', undefined, 'job-row');
        const when = job.due_at || job.expires_at;
        row.append(el('span', [job.actions.join(', '), job.target_count + ' targets',
          job.status.replaceAll('_', ' '), when && new Date(when).toLocaleString(),
          job.reason].filter(Boolean).join(' · ')));
        if (job.status.startsWith('waiting_')) {
          const cancel = el('button', 'Cancel', 'btn');
          cancel.type = 'button';
          cancel.addEventListener('click', () => this.savePatch({ cancel_entity_job: job.job_id }, seq));
          row.append(cancel);
        }
        section.append(row);
      }
      grid.append(section);
    }

    if (wanted.includes('private')) {
      const sec = el('section');
      const selected = doc.private_entities || [];
      const selectedSet = new Set(selected);
      const labeledExtra = (doc.labeled_private_entities || []).filter((eid) => !selectedSet.has(eid));
      const hdr = el('div', undefined, 'sec-hdr');
      hdr.append(
        el('h3', 'Private-only entities'),
        el('span', `${selected.length + labeledExtra.length} protected`, 'count-pill'),
      );
      sec.append(hdr);
      sec.append(el('p', 'Blocked on cloud routes and taints local-only conversations. Pick entities here or assign the HA label below.', 'muted'));
      const chips = el('div', undefined, 'chips');
      for (const eid of selected) {
        chips.append(
          this.buildChip(eid, {
            removable: true,
            onRemove: () => this.savePatch({ private_entities: selected.filter((x) => x !== eid) }, seq),
          })
        );
      }
      for (const eid of labeledExtra) {
        chips.append(this.buildChip(eid, { removable: false, badge: `label: ${doc.private_label}` }));
      }
      if (!chips.childElementCount) chips.append(el('span', 'No private entities configured.', 'muted'));
      sec.append(chips);
      sec.append(
        this.buildSearchPicker({
          placeholder: 'Search entity to add to Private-only…',
          selectedSet,
          onSelect: (eid) => this.savePatch({ private_entities: [...selected, eid] }, seq),
        })
      );
      sec.append(this.buildLabelRow('HA Private label', 'private_label', doc.private_label, seq));
      grid.append(sec);
    }

    if (wanted.includes('pinned')) {
      const sec = el('section');
      const selected = doc.pinned_entities || [];
      const selectedSet = new Set(selected);
      const labeledExtra = (doc.labeled_pinned_entities || []).filter((eid) => !selectedSet.has(eid));
      const hdr = el('div', undefined, 'sec-hdr');
      hdr.append(
        el('h3', 'Pinned entities (max 20)'),
        el('span', `${selected.length} / 20`, 'count-pill'),
      );
      sec.append(hdr);
      sec.append(el('p', 'Always included in hybrid initial context (never includes private entities on cloud routes).', 'muted'));
      const chips = el('div', undefined, 'chips');
      for (const eid of selected) {
        chips.append(
          this.buildChip(eid, {
            removable: true,
            onRemove: () => this.savePatch({ pinned_entities: selected.filter((x) => x !== eid) }, seq),
          })
        );
      }
      for (const eid of labeledExtra) {
        chips.append(this.buildChip(eid, { removable: false, badge: `label: ${doc.pinned_label}` }));
      }
      if (!chips.childElementCount) chips.append(el('span', 'No pinned entities configured.', 'muted'));
      sec.append(chips);
      if (selected.length < 20) {
        sec.append(
          this.buildSearchPicker({
            placeholder: 'Search entity to pin…',
            selectedSet,
            onSelect: (eid) => this.savePatch({ pinned_entities: [...selected, eid] }, seq),
          })
        );
      }
      sec.append(this.buildLabelRow('HA Pinned label', 'pinned_label', doc.pinned_label, seq));
      grid.append(sec);
    }

    if (wanted.includes('presence')) {
      const sec = el('section');
      const current = doc.presence_entity || '';
      const hdr = el('div', undefined, 'sec-hdr');
      hdr.append(
        el('h3', 'Presence sensor entity'),
        el('span', current ? 'Configured' : 'Not set', 'count-pill'),
      );
      sec.append(hdr);
      sec.append(el('p', 'Used by Dynamic Home Control (and Satellite Arbitration when no dedicated arbitration sensor is set).', 'muted'));
      const chips = el('div', undefined, 'chips');
      if (current) {
        chips.append(
          this.buildChip(current, {
            removable: true,
            onRemove: () => this.savePatch({ presence_entity: '' }, seq),
          })
        );
      } else {
        chips.append(el('span', 'No presence sensor configured.', 'muted'));
      }
      sec.append(chips);
      sec.append(
        this.buildSearchPicker({
          placeholder: 'Search presence sensor entity…',
          selectedSet: new Set(current ? [current] : []),
          onSelect: (eid) => this.savePatch({ presence_entity: eid }, seq),
        })
      );
      grid.append(sec);
    }

    if (wanted.includes('satellites')) {
      const sec = el('section');
      const selected = doc.voice_satellites || [];
      const selectedSet = new Set(selected);
      const hdr = el('div', undefined, 'sec-hdr');
      hdr.append(
        el('h3', 'Voice satellites'),
        el('span', `${selected.length} selected`, 'count-pill'),
      );
      sec.append(hdr);
      sec.append(el('p', 'Select assist_satellite entities managed by this gateway.', 'muted'));
      const satList = el('div', undefined, 'sat-list');
      for (const eid of selected) {
        const satCard = el('div', undefined, 'satellite');
        satCard.append(this.buildChip(eid, {
          onRemove: () => this.savePatch({ voice_satellites: selected.filter((x) => x !== eid) }, seq),
        }));
        const opts = el('div', undefined, 'sat-opts');
        for (const [key, title] of [
          ['arbitration_preferred_satellites', 'Preferred for arbitration'],
          ['voice_estimate_only', 'Estimate playback completion'],
        ]) {
          const members = doc[key] || [];
          const label = el('label');
          const input = el('input');
          input.type = 'checkbox';
          input.checked = members.includes(eid);
          input.setAttribute('aria-label', title + ' ' + eid);
          input.addEventListener('change', async () => {
            const next = input.checked ? [...members, eid] : members.filter(x => x !== eid);
            input.disabled = true;
            await this.savePatch({ [key]: next }, seq);
            input.checked = (this.stateDoc[key] || []).includes(eid);
            input.disabled = false;
          });
          label.append(input, title);
          opts.append(label);
        }
        satCard.append(opts);
        satList.append(satCard);
      }
      if (!satList.childElementCount) satList.append(el('span', 'No voice satellites configured.', 'muted'));
      sec.append(satList);
      sec.append(
        this.buildSearchPicker({
          placeholder: 'Search assist_satellite entity…',
          selectedSet,
          domainFilter: 'assist_satellite',
          onSelect: (eid) => this.savePatch({ voice_satellites: [...selected, eid] }, seq),
        })
      );
      grid.append(sec);
    }

    this.contentEl.append(grid);
  }
}

if (!customElements.get('local-first-ai-gateway-dynamic-entities')) {
  customElements.define('local-first-ai-gateway-dynamic-entities', GatewayDynamicEntitiesCard);
}
window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === 'local-first-ai-gateway-dynamic-entities')) {
  window.customCards.push({
    type: 'local-first-ai-gateway-dynamic-entities',
    name: 'AI Gateway dynamic entity lists',
    description: 'Searchable multi-entity pickers for private entities, pinned entities, presence sensor, and voice satellites',
  });
}
