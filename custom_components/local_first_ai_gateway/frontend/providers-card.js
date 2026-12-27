/* Dashboard cloud configuration. Credentials stay in the native options flow. */
const DOMAIN = 'local_first_ai_gateway';
const el = (tag, text, cls) => {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (cls) node.className = cls;
  return node;
};
const row = (...children) => {
  const node = el('div', undefined, 'row');
  node.append(...children);
  return node;
};
const button = (label, action, cls) => {
  const b = el('button', label, cls);
  b.type = 'button';
  b.addEventListener('click', action);
  return b;
};
const style = `
  :host{display:block;width:100%;color:var(--primary-text-color)}
  ha-card{display:block;padding:18px 20px;border-radius:var(--ha-card-border-radius,14px);
    background:var(--ha-card-background,var(--card-background-color,#fff));box-sizing:border-box}
  h2,h3,p{margin:0;overflow-wrap:anywhere}
  h2{font-size:1.12rem;font-weight:600;letter-spacing:-0.01em}
  h3{font-size:0.96rem;font-weight:600}
  .row{display:flex;align-items:center;gap:8px;flex-wrap:wrap}
  .row>h2,.row>h3,.row>span,.row>select{flex:1;min-width:0;overflow-wrap:anywhere}
  .hdr{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:10px;margin-bottom:8px}
  .muted,small{font-size:.83rem;color:var(--secondary-text-color);line-height:1.45}
  .muted{margin:4px 0 8px}
  .grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,320px),1fr));gap:12px;margin:12px 0}
  section,form{padding:14px 16px;border:1px solid color-mix(in srgb,var(--divider-color) 85%,transparent);
    border-radius:12px;min-width:0;overflow-wrap:anywhere}
  section{background:color-mix(in srgb,var(--secondary-background-color) 32%,var(--ha-card-background,var(--card-background-color,#fff)));
    display:flex;flex-direction:column;gap:8px}
  section.is-disabled{opacity:.78}
  form{margin:12px 0;border-color:var(--primary-color);background:var(--ha-card-background,var(--card-background-color,#fff));
    box-shadow:0 0 0 1px color-mix(in srgb,var(--primary-color) 28%,transparent)}
  .pill{display:inline-flex;align-items:center;padding:2px 8px;border-radius:999px;font-size:.73rem;font-weight:600;
    border:1px solid var(--divider-color);background:var(--secondary-background-color);color:var(--secondary-text-color);white-space:nowrap}
  .pill.ok{color:var(--success-color,#238354);border-color:color-mix(in srgb,var(--success-color,#238354) 45%,transparent);
    background:color-mix(in srgb,var(--success-color,#238354) 12%,transparent)}
  .pill.warn{color:var(--warning-color,#bc6216);border-color:color-mix(in srgb,var(--warning-color,#bc6216) 45%,transparent);
    background:color-mix(in srgb,var(--warning-color,#bc6216) 14%,transparent)}
  .pill.info{color:var(--primary-color);border-color:color-mix(in srgb,var(--primary-color) 40%,transparent);
    background:color-mix(in srgb,var(--primary-color) 11%,transparent)}
  .pills{display:flex;flex-wrap:wrap;gap:5px;align-items:center}
  .model{border-top:1px solid color-mix(in srgb,var(--divider-color) 75%,transparent);margin-top:4px;padding-top:10px;
    display:flex;flex-direction:column;gap:6px}
  .model.is-disabled{opacity:.72}
  .model-head{display:flex;align-items:center;justify-content:space-between;flex-wrap:wrap;gap:6px}
  .model-title{font-weight:600;font-size:.88rem;overflow-wrap:anywhere}
  button,input,select,textarea{font:inherit;font-size:.84rem;color:var(--primary-text-color);
    background:var(--card-background-color,var(--ha-card-background));
    border:1px solid var(--divider-color);border-radius:8px;padding:7px 10px;min-height:36px;box-sizing:border-box;max-width:100%;
    transition:border-color 0.15s ease,background 0.15s ease}
  button{cursor:pointer;background:var(--secondary-background-color);font-weight:500}
  button:disabled{opacity:.45;cursor:default}
  button:hover:not(:disabled){border-color:var(--primary-color)}
  .primary{background:var(--primary-color);color:var(--text-primary-color,#fff);border-color:var(--primary-color)}
  .danger,.error{color:var(--error-color,#b3261e)}
  button.danger{border-color:color-mix(in srgb,var(--error-color,#b3261e) 40%,transparent)}
  button.danger:hover:not(:disabled){border-color:var(--error-color,#b3261e);background:color-mix(in srgb,var(--error-color,#b3261e) 10%,transparent)}
  :focus-visible{outline:2px solid var(--primary-color);outline-offset:2px}
  label{display:grid;gap:5px;font-size:.84rem;align-content:center;min-width:0;color:var(--secondary-text-color)}
  label:has(input[type=checkbox]){display:flex;align-items:center;gap:7px;cursor:pointer;color:var(--primary-text-color);min-height:34px}
  input[type=checkbox]{accent-color:var(--primary-color);width:17px;height:17px;min-height:auto;padding:0}
  textarea{width:100%;min-height:68px;margin:8px 0 0;resize:vertical;font-family:var(--code-font-family,monospace);font-size:.82rem}
  .fields{grid-template-columns:repeat(auto-fit,minmax(min(100%,210px),1fr))}
  .wide{grid-column:1/-1}
  .order{margin:4px 0;display:grid;gap:6px}
  .order-item{display:flex;align-items:center;gap:6px;padding:6px 8px;border-radius:8px;
    border:1px solid color-mix(in srgb,var(--divider-color) 75%,transparent);
    background:var(--ha-card-background,var(--card-background-color,#fff))}
  .order-idx{display:inline-flex;align-items:center;justify-content:center;width:22px;height:22px;border-radius:999px;
    font-size:.73rem;font-weight:700;background:color-mix(in srgb,var(--primary-color) 14%,transparent);
    color:var(--primary-color);flex:none;font-variant-numeric:tabular-nums}
  .order-ref{flex:1;min-width:0;font-size:.84rem;font-weight:500;overflow-wrap:anywhere}
  .order-item button{padding:4px 8px;min-height:30px;min-width:30px}
  .orders{margin-top:18px}
  summary{cursor:pointer;color:var(--primary-color);font-size:.84rem;font-weight:500;user-select:none}
  details{margin:4px 0}
  @media (max-width:600px){
    ha-card{padding:14px}
    section,form{padding:12px}
    button,input,select{min-height:40px}
    .order-item button{min-height:34px;min-width:34px}
  }
  @media (prefers-reduced-motion:reduce){button,input,select,textarea{transition:none}}
`;

class GatewayProvidersCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this.generation = 0;
    this.config = {};
    this._styleEl = el('style', style);
    this._cardEl = el('ha-card');
  }
  setConfig(config) {
    this.config = { ...config };
    this.initialized = false;
    if (this.isConnected && this._hass) this.init();
  }
  set hass(value) {
    const old = this._hass?.user;
    this._hass = value;
    if (old?.id !== value?.user?.id || old?.is_admin !== value?.user?.is_admin) this.initialized = false;
    if (this.isConnected && !this.initialized) this.init();
  }
  connectedCallback() { if (this._hass && !this.initialized) this.init(); }
  disconnectedCallback() {
    this.initialized = false;
    this.generation++;
    this._cardEl.replaceChildren();
  }
  getCardSize() { return 9; }
  getGridOptions() { return { columns: 'full', rows: 'auto' }; }
  static getStubConfig() { return { title: 'Cloud providers and models' }; }

  async service(service, data = {}) {
    if (!this._hass?.user?.is_admin) throw Error('Administrator access required.');
    const scope = this.config.config_entry_id ? { config_entry_id: this.config.config_entry_id } : {};
    const result = await this._hass.callWS({
      type: 'call_service', domain: DOMAIN, service, service_data: { ...data, ...scope }, return_response: true,
    });
    if (!result?.response || typeof result.response !== 'object') throw Error('Unexpected response.');
    return result.response;
  }

  init() {
    this.initialized = true;
    this.generation++;
    if (!this._styleEl.isConnected) this.shadowRoot.replaceChildren(this._styleEl, this._cardEl);
    const card = this._cardEl;
    card.replaceChildren();
    const top = el('div', undefined, 'hdr');
    top.append(el('h2', this.config.title || 'Cloud providers and models'));
    card.append(top);
    if (!this._hass?.user?.is_admin) {
      card.append(el('p', 'Provider management is available only to Home Assistant administrators.', 'muted'));
      return;
    }
    this.status = el('p', '', 'muted');
    this.status.setAttribute('role', 'status');
    this.content = el('div');
    this.refresh = button('Refresh configuration', () => {
      if (!this.dirty || window.confirm('Discard unsaved edits and refresh?')) this.load();
    });
    top.append(this.refresh);
    card.append(this.status, this.content);
    this.load();
  }

  async load() {
    const seq = ++this.generation;
    this.content.replaceChildren();
    this.content.inert = false;
    this.dirty = false;
    this.refresh.disabled = false;
    this.status.className = 'muted';
    this.status.textContent = 'Loading configuration…';
    try {
      const doc = await this.service('list_provider_configuration');
      if (seq !== this.generation || !this.isConnected) return;
      if (!Number.isInteger(doc.revision) || !Array.isArray(doc.providers) || !doc.profiles) throw Error();
      this.render(doc, seq);
      this.status.textContent = 'Settings revision ' + doc.revision;
    } catch {
      if (seq === this.generation) this.status.textContent = 'Configuration unavailable. Check the gateway.';
    }
  }

  async mutate(service, data, message, doc, seq, owner) {
    if (seq !== this.generation || !this.isConnected || this.refresh.disabled) return;
    if (this.dirty && this.dirty !== owner) {
      this.status.textContent = 'Save or discard your pending edit first.';
      return;
    }
    if (!window.confirm(message)) return;
    this.refresh.disabled = true;
    this.content.inert = true;
    this.status.textContent = 'Saving…';
    try {
      await this.service(service, { ...data, revision: doc.revision, confirm: true });
      if (seq === this.generation) await this.load();
    } catch (error) {
      if (seq === this.generation) {
        this.status.className = 'error';
        this.status.textContent = (error?.message || 'Change rejected.') + ' Check your edit or refresh the configuration.';
      }
    } finally {
      if (seq === this.generation) {
        this.refresh.disabled = false;
        this.content.inert = false;
      }
    }
  }

  _modelBadges(m) {
    const pills = el('div', undefined, 'pills');
    pills.append(el('span', m.enabled ? 'Enabled' : 'Disabled', m.enabled ? 'pill ok' : 'pill'));
    if (m.supports_tools) pills.append(el('span', 'Tools', 'pill info'));
    if (m.supports_json) pills.append(el('span', 'JSON', 'pill'));
    if (m.supports_streaming) pills.append(el('span', 'Streaming', 'pill'));
    if (m.reasoning_effort) pills.append(el('span', 'Reasoning: ' + m.reasoning_effort, 'pill'));
    if (typeof m.temperature === 'number') pills.append(el('span', 'Temp ' + m.temperature, 'pill'));
    if (typeof m.input_usd_per_million === 'number' || typeof m.output_usd_per_million === 'number') {
      const inP = typeof m.input_usd_per_million === 'number' ? '$' + m.input_usd_per_million : 'auto';
      const outP = typeof m.output_usd_per_million === 'number' ? '$' + m.output_usd_per_million : 'auto';
      pills.append(el('span', `${inP} / ${outP} per M`, 'pill'));
    }
    return pills;
  }

  render(doc, seq) {
    this.content.inert = false;
    this.content.replaceChildren();
    const editor = el('div', undefined, 'editor');
    const grid = el('div', undefined, 'grid');
    const orders = el('div', undefined, 'grid');
    const change = (service, data, message, owner) => this.mutate(service, data, message, doc, seq, owner);
    const open = (provider, model) => {
      if (this.dirty && !window.confirm('Discard unsaved edits?')) return;
      const resetOrder = this.dirty && this.dirty !== editor.firstChild;
      this.dirty = false;
      if (resetOrder) renderOrders();
      orders.inert = true;
      const form = this.buildForm(provider, model, doc, change, () => {
        this.dirty = false;
        editor.replaceChildren();
        orders.inert = false;
      });
      editor.replaceChildren(form);
      form.querySelector('input:not(:disabled)')?.focus();
      form.scrollIntoView({ block: 'nearest' });
    };
    this.content.append(
      row(
        el('span', 'Manage API keys in the integration’s Configure menu.', 'muted'),
        button('Add provider', () => open(null), 'primary'),
      ),
      editor, grid, el('h2', 'Profile cloud model order', 'orders'), orders,
    );

    const refs = [];
    for (const p of doc.providers) {
      const section = el('section', undefined, p.enabled ? '' : 'is-disabled');
      const actions = (m) => {
        const item = m || p;
        const kind = m ? 'model' : 'provider';
        const id = m ? p.id + '/' + m.id : p.id;
        const target = { provider_id: p.id, ...(m ? { model_id: m.id } : {}) };
        const toggle = item.enabled ? 'Disable' : 'Enable';
        const remove = m ? 'Remove model ' + id + '?' :
          'Remove provider ' + id + ', its saved key and all ' + p.models.length + ' models?';
        return row(
          button(toggle + ' ' + kind, () => change('set_cloud_target_enabled', { ...target, enabled: !item.enabled }, toggle + ' ' + id + '?')),
          button('Edit ' + kind, () => open(p, m)),
          button('Remove ' + kind, () => change('manage_cloud_target', { ...target, operation: 'remove_' + kind }, remove), 'danger'),
        );
      };
      const statusPills = el('div', undefined, 'pills');
      statusPills.append(
        el('span', p.enabled ? 'Enabled' : 'Disabled', p.enabled ? 'pill ok' : 'pill'),
        el('span', p.key_configured ? 'Key configured' : 'No key', p.key_configured ? 'pill ok' : 'pill warn'),
      );
      section.append(
        row(el('h3', p.id), statusPills),
        el('p', p.endpoint || 'Endpoint unavailable', 'muted'),
        actions(),
      );
      for (const m of p.models) {
        refs.push(p.id + '/' + m.id);
        const block = el('div', undefined, m.enabled ? 'model' : 'model is-disabled');
        const mHead = el('div', undefined, 'model-head');
        mHead.append(el('span', m.id + ' · ' + m.model, 'model-title'));
        block.append(mHead, this._modelBadges(m), actions(m));
        section.append(block);
      }
      section.append(row(button('Add model', () => open(p, null))));
      grid.append(section);
    }
    if (!doc.providers.length) grid.append(el('p', 'No cloud providers configured.', 'muted'));
    const renderOrders = () => {
      orders.replaceChildren();
      for (const name of ['instant', doc.profiles.interactive ? 'interactive' : 'balanced', 'voice', 'background', 'eventually']) {
        const profile = doc.profiles[name];
        if (profile) orders.append(this.orderEditor(name, profile, refs, change));
      }
    };
    renderOrders();
  }

  buildForm(provider, model, doc, change, cancel) {
    const isModel = model !== undefined;
    const target = isModel ? model : provider;
    const kind = isModel ? 'model' : 'provider';
    const action = target ? 'edit' : 'add';
    const form = el('form');
    const title = (target ? 'Edit ' : 'Add ') + kind + (isModel ? ' · ' + provider.id : '') + (target ? ' · ' + target.id : '');
    const grid = el('div', undefined, 'grid fields');
    form.append(el('h3', title), grid);
    const field = (name, label, type = 'text', fallback = '', attrs = {}) => {
      const wrap = el('label', label);
      const input = el(type === 'select' ? 'select' : 'input');
      input.name = name;
      if (type !== 'select') input.type = type;
      else for (const option of ['', 'none', 'minimal', 'low', 'medium', 'high', 'xhigh']) {
        input.append(new Option(option || 'Provider default', option));
      }
      const value = target?.[name] ?? fallback;
      if (type === 'checkbox') input.checked = value;
      else input.value = value;
      input.setAttribute('aria-label', label);
      Object.assign(input, attrs);
      wrap.append(input);
      grid.append(wrap);
      return input;
    };
    if (!target) field('id', isModel ? 'Model ID' : 'Provider ID', 'text', '', { required: true, maxLength: 64, pattern: '[A-Za-z0-9_\\-]+' });
    if (isModel) {
      field('model', 'API model name', 'text', '', { required: true, maxLength: 256 });
      field('reasoning_effort', 'Reasoning effort', 'select');
      field('temperature', 'Temperature', 'number', '', { min: 0, max: 2, step: 'any', placeholder: 'Provider default' });
      field('max_completion_tokens', 'Maximum completion tokens', 'number', '', { min: 1, max: 1000000, placeholder: 'Provider default' });
      for (const side of ['input', 'output']) {
        field(side + '_usd_per_million', (side === 'input' ? 'Input' : 'Output') + ' USD per million tokens',
          'number', '', { min: 0, max: 1000000, step: 'any', placeholder: 'Automatic price' });
      }
      for (const [key, label] of [['tools', 'Tools'], ['json', 'JSON'], ['streaming', 'Streaming'], ['stream_usage', 'Stream usage']]) {
        field('supports_' + key, label, 'checkbox', true);
      }
    } else {
      field('endpoint', 'Chat completions endpoint', 'url', '', { required: true, disabled: !!target?.key_configured, placeholder: 'https://…' });
      field('concurrency', 'Concurrent requests', 'number', 4, { min: 1, max: 64, required: true });
      if (target?.key_configured) form.append(el('p', 'Changing this endpoint requires replacing or clearing its key in Configure.', 'muted'));
    }
    for (const period of ['daily', 'monthly']) {
      field(period + '_budget_cents', (period === 'daily' ? 'Daily' : 'Monthly') + ' budget (' + (doc.budget_currency || 'USD') + ' cents)',
        'number', 0, { min: 0, max: 10000000, required: true });
    }
    field('enabled', 'Enabled', 'checkbox', isModel);
    form.append(el('p', 'Zero means unlimited budget. ' + (isModel ?
      'Leave both prices blank for automatic pricing.' : 'Add the key in Configure before enabling cloud routing.'), 'muted'));
    const submit = el('button', 'Save ' + kind, 'primary');
    submit.type = 'submit';
    form.append(row(submit, button('Cancel', cancel)));
    form.addEventListener('input', () => { this.dirty = form; });
    form.addEventListener('submit', event => {
      event.preventDefault();
      const fields = {};
      for (const input of grid.querySelectorAll('input,select')) {
        if (input.disabled || input.name === 'id') continue;
        fields[input.name] = input.type === 'checkbox' ? input.checked :
          input.value.trim() === '' ? null : input.type === 'number' ? input.valueAsNumber : input.value.trim();
      }
      const id = target?.id || form.elements.namedItem('id').value.trim();
      change('manage_cloud_target', {
        operation: action + '_' + kind, provider_id: isModel ? provider.id : id,
        ...(isModel ? { model_id: id } : {}), fields,
      }, 'Save ' + kind + ' ' + id + '?', form);
    });
    return form;
  }

  orderEditor(name, profile, refs, change) {
    const section = el('section');
    const dirtyBadge = el('span', 'Unsaved', 'pill warn');
    dirtyBadge.hidden = true;
    const head = row(el('h3', name[0].toUpperCase() + name.slice(1) + ' model order'), dirtyBadge);
    section.append(head);
    if (!profile.allow_cloud) {
      section.append(el('p', 'Cloud disabled for this profile.', 'muted'));
      return section;
    }
    section.append(el('p', 'Blank uses all eligible models. Selection strategy · ' + profile.selection_strategy, 'muted'));
    const input = el('textarea');
    input.setAttribute('aria-label', name + ' model order');
    const manual = el('details');
    manual.append(el('summary', 'Edit ' + name + ' order as text'), input);
    const picker = el('select');
    picker.setAttribute('aria-label', 'Choose ' + name + ' model');
    const list = el('div', undefined, 'order');
    const read = () => input.value.split(/\r?\n/).map(x => x.trim()).filter(Boolean);
    const write = items => {
      input.value = items.join('\n');
      redraw();
    };
    const add = button('Append', () => write([...read(), picker.value]));
    const save = button('Save ' + name + ' order', () => {
      const items = read();
      change('set_profile_model_order', { profile: name, model_order: items },
        items.length ? 'Save ' + name + ' model order?' : 'Allow all eligible models for ' + name + '?', section);
    }, 'primary');
    const resetBtn = button('Reset', () => write(original));
    const original = profile.model_order || [];
    const redraw = () => {
      const items = read();
      const changed = JSON.stringify(items) !== JSON.stringify(original);
      if (changed && this.dirty && this.dirty !== section) {
        input.value = original.join('\n');
        this.status.textContent = 'Save or discard your pending edit first.';
        return;
      }
      if (changed) this.dirty = section;
      else if (this.dirty === section) this.dirty = false;
      dirtyBadge.hidden = !changed;
      resetBtn.disabled = !changed;
      const available = refs.filter(ref => !items.includes(ref));
      picker.replaceChildren(...available.map(ref => new Option(ref, ref)));
      if (!available.length) picker.append(new Option(refs.length ? 'All models selected' : 'No models configured', ''));
      picker.disabled = add.disabled = !available.length;
      list.replaceChildren();
      save.disabled = new Set(items).size !== items.length || items.some(ref => !refs.includes(ref));
      if (save.disabled) list.append(el('small', 'Use each configured model ID at most once.', 'error'));
      items.forEach((ref, i) => {
        const move = (offset, label) => {
          const index = i + offset;
          const b = button(label, () => {
            [items[i], items[index]] = [items[index], items[i]];
            write(items);
          });
          b.disabled = index < 0 || index >= items.length;
          b.setAttribute('aria-label', 'Move ' + ref + (offset < 0 ? ' up' : ' down'));
          return b;
        };
        const rm = button('×', () => write(items.filter((_, index) => index !== i)), 'danger');
        rm.setAttribute('aria-label', 'Remove ' + ref + ' from ' + name);
        const itemRow = el('div', undefined, 'order-item');
        itemRow.append(el('span', String(i + 1), 'order-idx'), el('span', ref, 'order-ref'), move(-1, '↑'), move(1, '↓'), rm);
        list.append(itemRow);
      });
    };
    input.addEventListener('input', redraw);
    write(original);
    section.append(row(picker, add), list, manual, row(save, resetBtn));
    return section;
  }
}
if (!customElements.get('local-first-ai-gateway-providers')) {
  customElements.define('local-first-ai-gateway-providers', GatewayProvidersCard);
}
window.customCards = window.customCards || [];
if (!window.customCards.some(c => c.type === 'local-first-ai-gateway-providers')) {
  window.customCards.push({
    type: 'local-first-ai-gateway-providers', name: 'AI Gateway providers',
    description: 'Manage cloud providers, models and per-profile order',
  });
}
