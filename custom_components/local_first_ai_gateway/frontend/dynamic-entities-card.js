/* Dashboard multi-entity picker card for Local First AI Gateway dynamic entity lists. */
const DOMAIN = 'local_first_ai_gateway';
const ALL_SECTIONS = ['private', 'pinned', 'presence', 'satellites'];

const el = (tag, text, cls) => {
  const n = document.createElement(tag);
  if (text !== undefined) n.textContent = String(text);
  if (cls) n.className = cls;
  return n;
};

class GatewayDynamicEntitiesCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this.config = {};
    this.generation = 0;
    this.initialized = false;
    this.stateDoc = null;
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
    this.shadowRoot.replaceChildren();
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
    const style = el(
      'style',
      `:host{display:block;width:100%}
      ha-card{padding:18px 20px;border-radius:var(--ha-card-border-radius,14px)}
      h2{font-size:1.1rem;font-weight:600;margin:0 0 10px}
      h3{margin:0 0 6px;font-size:.94rem;font-weight:600}
      .top{display:flex;align-items:center;justify-content:space-between;gap:8px;margin-bottom:8px}
      .muted{color:var(--secondary-text-color);font-size:.82rem;margin:2px 0 8px}
      section{border:1px solid var(--divider-color);border-radius:12px;padding:12px 14px;margin:10px 0;background:color-mix(in srgb,var(--secondary-background-color) 28%,var(--ha-card-background,var(--card-background-color,#fff)))}
      .chips{display:flex;flex-wrap:wrap;gap:6px;margin:8px 0}
      .chip{display:inline-flex;align-items:center;gap:6px;padding:4px 10px;border-radius:16px;font-size:.84rem;background:var(--secondary-background-color);border:1px solid var(--divider-color);max-width:100%}
      .satellite{display:flex;flex-direction:column;align-items:flex-start;gap:4px;max-width:100%}
      .satellite label{font-size:.83rem;cursor:pointer}
      .chip.labeled{border-style:dashed;opacity:.9}
      .chip-id{color:var(--secondary-text-color);font-size:.76rem;overflow-wrap:anywhere}
      .chip button{border:none;background:transparent;color:var(--primary-text-color);cursor:pointer;padding:0 2px;font-weight:bold;font-size:.95rem;line-height:1}
      .picker{position:relative;margin-top:6px}
      input[type="text"],input[type="search"]{width:100%;box-sizing:border-box;font:inherit;color:var(--primary-text-color);background:var(--card-background-color);border:1px solid var(--divider-color);border-radius:8px;padding:8px}
      .dropdown{position:relative;margin-top:4px;max-height:190px;overflow-y:auto;border:1px solid var(--divider-color);border-radius:8px;background:var(--card-background-color)}
      .opt{display:flex;flex-direction:column;width:100%;text-align:left;border:none;border-bottom:1px solid var(--divider-color);background:transparent;color:var(--primary-text-color);padding:7px 10px;cursor:pointer;font:inherit}
      .opt:last-child{border-bottom:none}
      .opt:hover{background:var(--secondary-background-color)}
      .opt small{color:var(--secondary-text-color);font-size:.76rem}
      .row{display:flex;align-items:center;gap:8px;margin-top:8px}
      button.btn{font:inherit;color:var(--primary-text-color);background:var(--card-background-color);border:1px solid var(--divider-color);border-radius:8px;padding:6px 12px;cursor:pointer}
      button.btn:disabled{opacity:.5;cursor:default}
      .badge{font-size:.72rem;padding:1px 6px;border-radius:10px;background:var(--primary-color);color:var(--text-primary-color,#fff)}
      .status{font-size:.84rem;color:var(--secondary-text-color);margin:4px 0}`
    );
    const card = el('ha-card');
    this.shadowRoot.replaceChildren(style, card);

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
    } catch (e) {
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
    const dropdown = el('div', undefined, 'dropdown');
    dropdown.hidden = true;

    const renderOptions = () => {
      const q = input.value.trim().toLowerCase();
      const matches = this.entityCandidates(domainFilter)
        .filter((item) => !selectedSet.has(item.entityId))
        .filter((item) => !q || item.entityId.toLowerCase().includes(q) || item.friendly.toLowerCase().includes(q))
        .slice(0, 30);
      dropdown.replaceChildren();
      if (!matches.length) {
        dropdown.hidden = true;
        return;
      }
      for (const item of matches) {
        const btn = el('button', undefined, 'opt');
        btn.type = 'button';
        btn.append(el('span', item.friendly || item.entityId));
        if (item.friendly) btn.append(el('small', item.entityId));
        btn.addEventListener('mousedown', (ev) => {
          ev.preventDefault();
          input.value = '';
          dropdown.hidden = true;
          onSelect(item.entityId);
        });
        dropdown.append(btn);
      }
      dropdown.hidden = false;
    };

    input.addEventListener('focus', renderOptions);
    input.addEventListener('input', renderOptions);
    input.addEventListener('blur', () => {
      setTimeout(() => {
        dropdown.hidden = true;
      }, 150);
    });
    wrap.append(input, dropdown);
    return wrap;
  }

  buildLabelRow(title, fieldKey, currentValue, seq) {
    const row = el('div', undefined, 'row');
    const input = document.createElement('input');
    input.type = 'text';
    input.value = currentValue || '';
    input.placeholder = `${title} (blank disables HA label matching)`;
    input.setAttribute('aria-label', title);
    const btn = el('button', 'Save label', 'btn');
    btn.type = 'button';
    btn.addEventListener('click', () => this.savePatch({ [fieldKey]: input.value.trim() }, seq));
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

    if (Array.isArray(doc.entity_jobs)) {
      const section = el('section');
      section.append(el('h3', 'Scheduled device actions'));
      if (doc.entity_storage_error) {
        section.append(el('p', 'Device control paused. Check the Home Assistant log and restore the job store before reloading.', 'error'));
      } else if (!doc.entity_jobs.length) section.append(el('p', 'No pending or missed actions.', 'muted'));
      for (const job of doc.entity_jobs) {
        const row = el('div', undefined, 'row');
        const when = job.due_at || job.expires_at;
        row.append(el('span', [job.actions.join(', '), job.target_count + ' targets',
          job.status.replaceAll('_', ' '), when && new Date(when).toLocaleString(),
          job.reason].filter(Boolean).join(' · ')));
        if (job.status.startsWith('waiting_')) {
          const cancel = el('button', 'Cancel', 'btn');
          cancel.type = 'button';
          cancel.addEventListener('click', () => this.savePatch({cancel_entity_job: job.job_id}, seq));
          row.append(cancel);
        }
        section.append(row);
      }
      this.contentEl.append(section);
    }

    if (wanted.includes('private')) {
      const sec = el('section');
      sec.append(el('h3', 'Private-only entities'));
      sec.append(el('p', 'Blocked on cloud routes and taints local-only conversations. You can pick entities here or assign the HA label below.', 'muted'));
      const chips = el('div', undefined, 'chips');
      const selected = doc.private_entities || [];
      const selectedSet = new Set(selected);
      for (const eid of selected) {
        chips.append(
          this.buildChip(eid, {
            removable: true,
            onRemove: () => this.savePatch({ private_entities: selected.filter((x) => x !== eid) }, seq),
          })
        );
      }
      for (const eid of doc.labeled_private_entities || []) {
        if (!selectedSet.has(eid)) {
          chips.append(this.buildChip(eid, { removable: false, badge: `label: ${doc.private_label}` }));
        }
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
      this.contentEl.append(sec);
    }

    if (wanted.includes('pinned')) {
      const sec = el('section');
      sec.append(el('h3', 'Pinned entities (max 20)'));
      sec.append(el('p', 'Always included in hybrid initial context (never includes private entities on cloud routes).', 'muted'));
      const chips = el('div', undefined, 'chips');
      const selected = doc.pinned_entities || [];
      const selectedSet = new Set(selected);
      for (const eid of selected) {
        chips.append(
          this.buildChip(eid, {
            removable: true,
            onRemove: () => this.savePatch({ pinned_entities: selected.filter((x) => x !== eid) }, seq),
          })
        );
      }
      for (const eid of doc.labeled_pinned_entities || []) {
        if (!selectedSet.has(eid)) {
          chips.append(this.buildChip(eid, { removable: false, badge: `label: ${doc.pinned_label}` }));
        }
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
      this.contentEl.append(sec);
    }

    if (wanted.includes('presence')) {
      const sec = el('section');
      sec.append(el('h3', 'Presence sensor entity'));
      const chips = el('div', undefined, 'chips');
      const current = doc.presence_entity || '';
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
      this.contentEl.append(sec);
    }

    if (wanted.includes('satellites')) {
      const sec = el('section');
      sec.append(el('h3', 'Voice satellites'));
      sec.append(el('p', 'Select assist_satellite entities managed by this gateway.', 'muted'));
      const chips = el('div', undefined, 'chips');
      const selected = doc.voice_satellites || [];
      const selectedSet = new Set(selected);
      for (const eid of selected) {
        const row = el('div', undefined, 'satellite');
        row.append(this.buildChip(eid, {
          onRemove: () => this.savePatch({ voice_satellites: selected.filter((x) => x !== eid) }, seq),
        }));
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
          row.append(label);
        }
        chips.append(row);
      }
      if (!chips.childElementCount) chips.append(el('span', 'No voice satellites configured.', 'muted'));
      sec.append(chips);
      sec.append(
        this.buildSearchPicker({
          placeholder: 'Search assist_satellite entity…',
          selectedSet,
          domainFilter: 'assist_satellite',
          onSelect: (eid) => this.savePatch({ voice_satellites: [...selected, eid] }, seq),
        })
      );
      this.contentEl.append(sec);
    }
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
