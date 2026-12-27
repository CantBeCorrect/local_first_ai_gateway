// Standalone Lovelace card, also opened on demand by the existing History card.
(() => {
  const name = 'local-first-ai-gateway-performance';
  const dimensions = {
    release: 'Gateway version', revision: 'Configuration revision', integration: 'Integration',
    agent: 'Windows agent', schema: 'Entity API', profile: 'Profile', model: 'Model', digest: 'Model digest',
    satellite: 'Satellite', load: 'Model load', kind: 'Request type', tools: 'Tools supplied',
    stt: 'Transcription', turn: 'Smart Turn backend', route: 'Answer route',
  };
  const timings = {
    lastSpeechToPlaybackStart: 'Last voiced frame → playback start',
    lastSpeechToFirstAudio: 'Last voiced frame → first audio',
    lastSpeechToDeviceAction: 'Last voiced frame → verified device change',
    speechToAudio: 'Detected end → first audio', endpoint: 'End detection', smartTurn: 'Smart Turn',
    stt: 'Transcription', context: 'Entity context', tts: 'TTS → first audio', total: 'Completed requests',
    toolOffer: 'First usable tool offer', budget: 'Local first content budget', offerLag: 'Local offer after cloud dispatch',
    firstText: 'First streamed text', queue: 'Queue', load: 'Model loading',
  };
  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }
  function button(label, fn, cls) {
    const b = el('button', label, cls);
    b.type = 'button';
    b.onclick = fn;
    return b;
  }
  function select(label, options, selected, change) {
    const box = el('label', null, 'field-lbl');
    box.append(el('span', label));
    const input = el('select');
    input.setAttribute('aria-label', label);
    for (const [value, text] of options) input.add(new Option(text, value));
    input.value = selected;
    input.onchange = () => change(input.value);
    box.append(input);
    return box;
  }
  const format = (n, unit = '') => Number.isFinite(n)
    ? n.toLocaleString(undefined, { maximumFractionDigits: unit === ' USD' ? 4 : 1 }) + unit : '—';
  const css = `
    :host { display: block; width: 100%; color: var(--primary-text-color); }
    ha-card {
      display: block; padding: 18px 20px; border-radius: var(--ha-card-border-radius, 14px);
      background: var(--ha-card-background, var(--card-background-color, #fff));
      box-sizing: border-box;
    }
    header {
      display: flex; align-items: center; justify-content: space-between;
      flex-wrap: wrap; gap: 10px; margin-bottom: 10px;
    }
    h2 { font-size: 1.12rem; font-weight: 600; letter-spacing: -0.01em; margin: 0; }
    h3 { font-size: 0.96rem; font-weight: 600; margin: 14px 0 8px; }
    p, summary { line-height: 1.5; color: var(--secondary-text-color); font-size: 0.84rem; margin: 6px 0; }
    a { color: var(--primary-color); font-weight: 500; text-decoration: none; }
    a:hover { text-decoration: underline; }
    .controls {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 175px), 1fr));
      gap: 10px; align-items: end; margin: 10px 0;
    }
    .actions-row { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; margin-top: 8px; }
    .field-lbl {
      display: flex; flex-direction: column; gap: 4px; font-size: 0.8rem;
      color: var(--secondary-text-color); min-width: 0;
    }
    button, select {
      font: inherit; font-size: 0.84rem; color: var(--primary-text-color);
      background: var(--card-background-color, var(--ha-card-background));
      border: 1px solid var(--divider-color); border-radius: 8px;
      padding: 7px 10px; min-height: 36px; box-sizing: border-box;
      transition: border-color 0.15s ease, background 0.15s ease;
    }
    select { width: 100%; cursor: pointer; }
    button {
      cursor: pointer; font-weight: 500; background: var(--secondary-background-color);
      white-space: nowrap;
    }
    button:hover:not(:disabled), select:hover:not(:disabled) { border-color: var(--primary-color); }
    button:focus-visible, select:focus-visible, summary:focus-visible, a:focus-visible {
      outline: 2px solid var(--primary-color); outline-offset: 2px;
    }
    details.box {
      border: 1px solid color-mix(in srgb, var(--divider-color) 85%, transparent);
      border-radius: 12px; padding: 10px 14px; margin: 10px 0;
      background: color-mix(in srgb, var(--secondary-background-color) 28%, var(--ha-card-background, var(--card-background-color, #fff)));
    }
    details.box > summary {
      cursor: pointer; color: var(--primary-text-color); font-weight: 600; font-size: 0.86rem;
      padding: 2px 0; user-select: none;
    }
    .kpis {
      display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 140px), 1fr));
      gap: 10px; margin: 12px 0;
    }
    .kpi {
      border: 1px solid color-mix(in srgb, var(--divider-color) 85%, transparent);
      border-radius: 10px; padding: 10px 12px;
      background: color-mix(in srgb, var(--secondary-background-color) 32%, var(--ha-card-background, var(--card-background-color, #fff)));
      display: flex; flex-direction: column; gap: 3px; min-width: 0;
    }
    .kpi-k { font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--secondary-text-color); font-weight: 600; }
    .kpi-v { font-size: 1.08rem; font-weight: 600; font-variant-numeric: tabular-nums; color: var(--primary-text-color); }
    .kpi-d { font-size: 0.76rem; font-variant-numeric: tabular-nums; color: var(--secondary-text-color); }
    .table-wrap {
      overflow-x: auto; border: 1px solid color-mix(in srgb, var(--divider-color) 85%, transparent);
      border-radius: 12px; margin: 10px 0; -webkit-overflow-scrolling: touch;
    }
    table {
      border-collapse: separate; border-spacing: 0; width: 100%; font-size: 0.85rem;
      font-variant-numeric: tabular-nums;
    }
    td, th {
      padding: 9px 10px; border-bottom: 1px solid color-mix(in srgb, var(--divider-color) 70%, transparent);
      text-align: right; white-space: nowrap;
    }
    tr:last-child td { border-bottom: none; }
    th {
      background: var(--secondary-background-color); color: var(--secondary-text-color);
      font-weight: 600; font-size: 0.78rem; max-width: 210px; text-overflow: ellipsis; overflow: hidden;
    }
    td:first-child, th:first-child {
      text-align: left; position: sticky; left: 0; z-index: 1;
      background: var(--ha-card-background, var(--card-background-color, #fff));
      border-right: 1px solid color-mix(in srgb, var(--divider-color) 55%, transparent);
    }
    th:first-child { background: var(--secondary-background-color); z-index: 2; }
    tbody tr:hover td, tr:hover td { background: color-mix(in srgb, var(--secondary-background-color) 45%, transparent); }
    .good { color: var(--success-color, #238354); font-weight: 600; }
    .bad { color: var(--warning-color, #bc6216); font-weight: 600; }
    .note {
      border-left: 3px solid var(--primary-color); padding: 6px 12px; border-radius: 0 8px 8px 0;
      background: color-mix(in srgb, var(--primary-color) 8%, transparent);
    }
    .cards-grid { display: grid; gap: 10px; margin: 8px 0; }
    article.card-item {
      padding: 12px 14px; border: 1px solid color-mix(in srgb, var(--divider-color) 85%, transparent);
      border-radius: 12px;
      background: color-mix(in srgb, var(--secondary-background-color) 28%, var(--ha-card-background, var(--card-background-color, #fff)));
      display: grid; gap: 6px;
    }
    .card-item-head { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 6px 10px; }
    .pill {
      display: inline-flex; align-items: center; padding: 2px 8px; border-radius: 999px;
      font-size: 0.73rem; font-weight: 600; border: 1px solid var(--divider-color);
      background: var(--secondary-background-color); color: var(--primary-text-color);
    }
    .trial-val {
      display: inline-block; width: fit-content; padding: 3px 9px; border-radius: 8px;
      font-family: var(--code-font-family, monospace); font-size: 0.82rem;
      background: color-mix(in srgb, var(--primary-color) 12%, transparent);
      color: var(--primary-color); border: 1px solid color-mix(in srgb, var(--primary-color) 35%, transparent);
    }
    .meta-strip {
      display: flex; flex-wrap: wrap; gap: 6px 14px; align-items: center;
      font-size: 0.81rem; color: var(--secondary-text-color); margin: 8px 0;
    }
    @media (max-width: 600px) {
      ha-card { padding: 14px; }
      button, select { min-height: 40px; }
      td, th { padding: 8px; font-size: 0.82rem; }
      td:first-child, th:first-child { max-width: 170px; white-space: normal; }
    }
    @media (prefers-reduced-motion: reduce) {
      button, select { transition: none; }
    }
  `;
  class PerformanceCard extends HTMLElement {
    constructor() {
      super();
      this.attachShadow({ mode: 'open' });
      this.seq = 0;
      this._styleEl = el('style', css);
      this._cardEl = el('ha-card');
    }
    setConfig(cfg) {
      this.cfg = cfg;
      this.query = { groupBy: 'release', filters: {} };
      this.loaded = false;
      this.start();
    }
    connectedCallback() { this.start(); }
    disconnectedCallback() { this.loaded = false; this.seq++; }
    getCardSize() { return 8; }
    getGridOptions() { return { columns: 'full', rows: 'auto' }; }
    static getStubConfig() { return { title: 'Performance' }; }
    set hass(value) {
      if (value?.user?.id !== this._hass?.user?.id || value?.user?.is_admin !== this._hass?.user?.is_admin) {
        this.seq++; this.loaded = false; this._cardEl.replaceChildren();
      }
      this._hass = value;
      this.start();
    }
    start() {
      if (!this.isConnected || !this.cfg || !this._hass || this.loaded) return;
      this.loaded = true;
      if (!this._styleEl.isConnected) this.shadowRoot.replaceChildren(this._styleEl, this._cardEl);
      if (!this._hass.user?.is_admin) {
        this._cardEl.replaceChildren(el('p', 'Administrator access required.'));
        return;
      }
      this.refresh();
    }
    async refresh() {
      const seq = ++this.seq;
      if (!this._styleEl.isConnected) this.shadowRoot.replaceChildren(this._styleEl, this._cardEl);
      const card = this._cardEl;
      const header = el('header');
      header.append(el('h2', this.cfg?.title || 'Performance'), button('Refresh', () => this.refresh()));
      const status = el('p', 'Reading local measurements…');
      status.setAttribute('role', 'status');
      card.replaceChildren(header, status);
      try {
        const data = { query: this.query };
        if (this.cfg.config_entry_id) data.config_entry_id = this.cfg.config_entry_id;
        const result = await this._hass.callWS({
          type: 'call_service', domain: 'local_first_ai_gateway',
          service: 'performance_report', service_data: data, return_response: true,
        });
        if (seq !== this.seq) return;
        const report = result.response;
        this.controls(card, report);
        if (Number.isInteger(report.retentionDays)) {
          const info = el('p', report.retentionDays ? 'Performance summaries · ' + report.retentionDays + ' days. ' :
            'Performance archive disabled. ');
          const link = el('a', 'Configure retention and recommendations');
          link.href = 'ai-gateway-configuration?setting=performance_retention_days';
          info.append('Raw history and audio have separate limits. ', link);
          card.append(info);
        }
        this.renderSession(card, report);
        if (report.recordings) {
          const { saved, pending, dropped, failed, cancelled } = report.recordings;
          card.append(el('p', 'Diagnostic recordings since startup · ' + saved + ' saved · ' + pending + ' pending · ' +
            dropped + ' dropped · ' + failed + ' failed · ' + cancelled + ' canceled'));
        }
        status.textContent = 'Requests and voice runs are counted separately. Missing measurements are excluded.';
        if (!report.after) { card.append(el('p', 'No matching measurements. Clear filters or collect more requests.')); return; }
        this.renderHighlights(card, report);
        this.renderTable(card, report);
        if (report.controls?.performance_advice_enabled !== false) this.renderSuggestions(card, report);
      } catch {
        if (seq === this.seq) status.textContent = 'Performance unavailable. Check gateway and integration versions, then refresh.';
      }
    }
    renderHighlights(card, r) {
      const minimum = r.controls?.performance_comparison_min_samples ?? 30;
      const before = r.before;
      const after = r.after;
      const kpis = el('div', null, 'kpis');
      const requests = s => s.counts.requests || 0;
      const rate = (key, den) => s => den(s) ? 100 * (s.counts[key] || 0) / den(s) : null;
      const addTile = (title, get, unit = '', direction = 0, sample = null) => {
        const b = get(after);
        const a = before ? get(before) : null;
        const delta = Number.isFinite(a) && Number.isFinite(b) ? b - a : null;
        const enough = before && sample && sample(before) >= minimum && sample(after) >= minimum;
        const box = el('div', null, 'kpi');
        box.append(el('span', title, 'kpi-k'), el('span', format(b, unit), 'kpi-v'));
        if (delta != null) {
          const cls = enough && delta && direction ? (direction * delta > 0 ? 'kpi-d good' : 'kpi-d bad') : 'kpi-d';
          box.append(el('span', `${delta > 0 ? '+' : ''}${format(delta, unit === '%' ? ' pp' : unit)} vs baseline`, cls));
        }
        kpis.append(box);
      };
      addTile('Requests', requests);
      addTile('Local share', rate('local', s => s.counts.completed), '%', 1, s => s.counts.completed || 0);
      addTile('Failed', rate('failed', requests), '%', -1, requests);
      if (after.times?.total) {
        addTile('Total p50', s => s.times?.total?.p50, ' ms', -1, s => s.times?.total?.n || 0);
        addTile('Total p95', s => s.times?.total?.p95, ' ms', -1, s => s.times?.total?.n || 0);
      }
      if (after.times?.lastSpeechToPlaybackStart) {
        addTile('Speech → playback p50', s => s.times?.lastSpeechToPlaybackStart?.p50, ' ms', -1, s => s.times?.lastSpeechToPlaybackStart?.n || 0);
      }
      card.append(kpis);
    }
    renderSuggestions(card, report) {
      const area = el('div'), hidden = new Set();
      const scope = [this.cfg.config_entry_id || 'default', report.active?.release, report.active?.revision].join('.');
      const key = 'lfag.dismissed.' + scope;
      try { for (const value of JSON.parse(localStorage.getItem(key) || '[]')) hidden.add(value); } catch {}
      const save = () => { try { localStorage.setItem(key, JSON.stringify([...hidden])); } catch {} };
      const render = () => {
        area.replaceChildren(
          el('h3', 'Suggested trials'),
          el('p', 'Read-only advice for the current configuration. Change one setting manually, then compare revisions. Ratings only describe requests you reviewed.'),
        );
        const grid = el('div', null, 'cards-grid');
        let shown = 0;
        for (const tip of report.suggestions || []) {
          if (hidden.has(tip.setting)) continue;
          shown++;
          const item = el('article', null, 'card-item');
          const head = el('div', null, 'card-item-head');
          head.append(el('strong', tip.title), el('span', tip.scope + ' · ' + tip.confidence + ' confidence', 'pill'));
          item.append(
            head,
            el('p', tip.evidence + ' ' + tip.benefit),
            el('strong', tip.current + ' → ' + tip.trial, 'trial-val'),
            el('p', tip.tradeoff + ' ' + tip.verify),
          );
          const controls = el('div', null, 'actions-row'), link = el('a', 'Open setting');
          link.href = 'ai-gateway-configuration?setting=' + encodeURIComponent(tip.setting);
          controls.append(link, button('Dismiss', () => { hidden.add(tip.setting); save(); render(); }));
          item.append(controls);
          grid.append(item);
        }
        if (shown) {
          area.append(grid);
        } else {
          const c = report.controls || {};
          area.append(el('p', 'No active suggestion. Minimum evidence · ' + (c.performance_advice_min_samples ?? 10) +
            ' observations · ' + (c.performance_advice_min_matches ?? 3) + ' matches · ' + (c.performance_advice_min_percent ?? 20) + '% match rate.'));
        }
        if (hidden.size) area.append(button('Restore dismissed suggestions', () => { hidden.clear(); save(); render(); }));
      };
      render(); card.append(area);
    }
    controls(card, r) {
      const q = this.query, controls = el('div', null, 'controls');
      const days = r.controls?.performance_report_days ?? 90;
      const windows = [['', 'Default (' + days + ' days)'], ...[1, 7, 14, 30, 90, 180, 365, 730].map(d => [d, d + ' days'])];
      const reset = () => { delete q.current; delete q.previous; this.refresh(); };
      controls.append(
        select('Compare by', Object.entries(dimensions), q.groupBy, v => {
          q.groupBy = v; delete q.filters[v]; reset();
        }),
        select('Window', windows, q.days ?? '', v => { if (v) q.days = Number(v); else delete q.days; reset(); }),
      );
      const choices = r.choices.map(v => [v, r.labels?.[v] || v]);
      if (choices.length) {
        controls.append(select('Current', choices, r.current, v => { q.current = v; delete q.previous; this.refresh(); }));
        controls.append(select('Baseline', [['', 'Automatic'], ...choices.filter(([v]) => v !== r.current)], r.previous || '', v => {
          if (v) q.previous = v; else delete q.previous;
          this.refresh();
        }));
      }
      const activeFilters = Object.keys(q.filters).length;
      const filters = el('details', null, 'box'), group = el('div', null, 'controls');
      filters.open = activeFilters > 0;
      filters.append(el('summary', activeFilters ? `Filter comparable workloads (${activeFilters} active)` : 'Filter comparable workloads'), group);
      for (const [key, title] of Object.entries(dimensions)) {
        const options = r.options[key] || [];
        if (q.groupBy === key || (!options.length && !q.filters[key])) continue;
        group.append(select(title, [['', 'All'], ...options.sort().map(v => [v, r.labels?.[v] || v])], q.filters[key] || '', v => {
          if (v) q.filters[key] = v; else delete q.filters[key];
          reset();
        }));
      }
      const clearRow = el('div', null, 'actions-row');
      clearRow.append(button('Clear filters', () => { q.filters = {}; reset(); }));
      filters.append(clearRow);
      card.append(controls, filters);
    }
    renderSession(card, r) {
      if (!r.pairs?.length && !r.entities && !r.corrections?.length) return;
      const area = el('details', null, 'box');
      area.append(el('summary', 'Satellite decisions and Assist tools'));
      const label = key => r.labels?.[key] || key;
      for (const row of r.corrections || []) {
        area.append(el('p', 'Rated wrong satellite · ' + label(row.actual) + ' → ' + label(row.intended) + ' · ' + row.count +
          ' in the selected group (retained requests only)'));
      }
      area.append(el('p', 'The following observations cover this Home Assistant session. Comparison filters do not apply.'));
      if (r.pairs?.length) {
        area.append(el('h3', 'Recent competing satellites'));
        const grid = el('div', null, 'cards-grid');
        for (const pair of r.pairs) {
          const item = el('article', null, 'card-item'), d = pair.latest;
          item.append(
            el('strong', label(pair.left) + ' vs ' + label(pair.right) + (pair.observed ? ' · dry run' : '')),
            el('p', pair.shared + ' competitions · ' + pair.leftWins + ' vs ' + pair.rightWins + ' wins · ' +
              pair.comparable + ' with comparable audio'),
            el('p', Object.entries(pair.reasons).map(([k, n]) => k.replaceAll('_', ' ') + ' × ' + n).join(' · ')),
          );
          const details = ['Last winner ' + label(d.winner), d.reason.replaceAll('_', ' '),
            'other candidate waited ' + format(d.waitMs, ' ms')];
          if (d.winnerArrivalDeltaMs != null) details.push('winner arrived ' + format(Math.abs(d.winnerArrivalDeltaMs), ' ms') +
            (d.winnerArrivalDeltaMs > 0 ? ' later' : d.winnerArrivalDeltaMs < 0 ? ' earlier' : ' apart'));
          if (d.kind) details.push(d.kind + ' · winner ' + format(d.winnerScore) + ' vs ' + format(d.otherScore));
          if (d.skip) details.push('audio skipped · ' + d.skip.replaceAll('_', ' '));
          item.append(el('p', details.join(' · ')));
          grid.append(item);
        }
        area.append(grid);
      }
      if (r.entities) {
        const c = r.entities.counters, t = r.entities.latency_ms;
        area.append(
          el('h3', 'Assist entity API'),
          el('p', c.tool_invocations + ' tool calls · ' + c.errors + ' errors · ' + c.truncated_responses + ' truncated results'),
          el('p', c.ambiguous_matches + ' ambiguous searches · ' + c.no_matches + ' empty searches · ' +
            c.ambiguous_targets + ' ambiguous targets · search P95 ' + format(t.search_p95, ' ms')),
          el('p', c.reference_errors + ' failed calls among ' + c.references + ' using a reference to a previous selection'),
          el('p', c.accepted_targets + ' targets accepted · ' + c.verified_targets + ' state changes verified · ' +
            c.failed_targets + ' failed · ' + c.unknown_targets + ' unknown outcomes'),
          el('p', 'Service acceptance alone does not confirm the requested state. Replayed results are excluded from target counts.'),
        );
      }
      card.append(area);
    }
    renderTable(card, r) {
      const minimum = r.controls?.performance_comparison_min_samples ?? 30;
      const before = r.before, after = r.after, table = el('table'), head = el('tr');
      for (const h of ['Metric', r.labels?.[r.previous] || r.previous || 'Baseline', r.labels?.[r.current] || r.current, 'Change']) head.append(el('th', h));
      table.append(head);
      const add = (label, get, unit = '', direction = 0, sample = null) => {
        const tr = el('tr'), a = before ? get(before) : null, b = get(after);
        const delta = Number.isFinite(a) && Number.isFinite(b) ? b - a : null;
        const count = side => sample && side ? ' · n=' + sample(side) : '';
        const enough = before && sample && sample(before) >= minimum && sample(after) >= minimum;
        tr.append(
          el('td', label),
          el('td', format(a, unit) + count(before)),
          el('td', format(b, unit) + count(after)),
          el('td', (delta > 0 ? '+' : '') + format(delta, unit === '%' ? ' pp' : unit),
            enough && delta && direction ? (direction * delta > 0 ? 'good' : 'bad') : ''),
        );
        table.append(tr);
      };
      const requests = s => s.counts.requests || 0, runs = s => s.counts.runs || 0;
      const rate = (key, den) => s => den(s) ? 100 * (s.counts[key] || 0) / den(s) : null;
      add('Requests', requests); add('Voice runs', runs);
      add('Local answers', rate('local', s => s.counts.completed), '%', 1, s => s.counts.completed || 0);
      add('Cloud contacted', rate('dispatched', requests), '%', 0, requests);
      add('Failed requests', rate('failed', requests), '%', -1, requests);
      add('Rated requests', s => s.counts.rated || 0);
      add('Unrated requests', s => requests(s) - (s.counts.rated || 0));
      add('Correct among rated', rate('rating_correct', s => s.counts.rated), '%', 1, s => s.counts.rated || 0);
      for (const key of new Set([...Object.keys(before?.counts || {}), ...Object.keys(after.counts)])) {
        if (key.startsWith('rating_') && key !== 'rating_correct') add('Reported · ' + key.slice(7).replaceAll('_', ' '), s => s.counts[key] || 0);
      }
      add('Duplicate requests suppressed', s => s.counts.suppressed || 0);
      const extras = {
        localOnly: 'Cloud disallowed', continued: 'Conversation continuations', races: 'Both routes attempted',
        localAfterDispatch: 'Local answers after cloud contact', waitExpired: 'Local first content timeouts',
        queueExpired: 'Local queue timeouts', stalled: 'Generation stalls', lateLocal: 'Late local candidates',
        nearMiss: 'Usable local offer within 100 ms of dispatch', toolFollowup: 'Requests with tool results',
        repeatedTools: 'Requests after multiple tool rounds', nudged: 'Read-only retries', recovered: 'Read-only recoveries',
        pauseRuns: 'Runs with pause diagnostics', held: 'Held for possible continuation', resumed: 'Speech resumed after hold',
        heldRecheck: 'Rechecked without resumption', maxWait: 'Maximum wait reached', turnTimeout: 'Smart Turn timeout',
        desktopMiss: 'Desktop turn check unavailable', speakerChanges: 'Stopped on speaker change', isolated: 'Speaker isolation used',
      };
      for (const [key, label] of Object.entries(extras)) {
        if (before?.counts[key] || after.counts[key]) add(label, s => s.counts[key] || 0);
      }
      add('Estimated cost / 100 requests', s => requests(s) && !s.counts.unknownCost ? 100 * s.costUsd / requests(s) : null, ' USD', -1, requests);
      for (const [key, label] of Object.entries(timings)) {
        if (!after.times[key] && !before?.times[key]) continue;
        for (const p of ['p50', 'p95']) add(label + ' · ' + p, s => s.times[key]?.[p], ' ms', -1, s => s.times[key]?.n || 0);
      }
      const wrap = el('section', null, 'table-wrap'); wrap.append(table);
      card.append(
        el('p', before ? 'Compare similar workloads. Changes with fewer than ' + minimum + ' samples per side are uncolored.' : 'Collect a second version or choose another comparison. Older records may have unknown versions.', 'note'),
        wrap,
        el('p', 'Durations are rounded to 10 ms. P50 is the median. P95 covers 95% of timed events. Cost is omitted if cloud pricing is incomplete.'),
      );
    }
  }
  if (!customElements.get(name)) customElements.define(name, PerformanceCard);
  window.customCards = window.customCards || [];
  if (!window.customCards.some(c => c.type === name)) window.customCards.push({ type: name, name: 'AI Gateway performance', description: 'Compare versions and workloads' });
})();
