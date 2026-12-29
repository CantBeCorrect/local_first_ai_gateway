/* Unified Statistics, Local Electricity & Cloud Cost, Trends, and Pricing Card.
 * Pure DOM rendering (no innerHTML). Zero external dependencies. */
const DOMAIN = 'local_first_ai_gateway';
const PFX = 'local_first_ai_gateway_';
const SVG_NS = 'http://www.w3.org/2000/svg';

const el = (tag, text, cls) => {
  const n = document.createElement(tag);
  if (text !== undefined && text !== null) n.textContent = String(text);
  if (cls) n.className = cls;
  return n;
};

const svgEl = (tag, attrs = {}) => {
  const n = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs)) {
    if (v !== undefined && v !== null) n.setAttribute(k, String(v));
  }
  return n;
};

// Existing HA installations retain their registered IDs when friendly names change.
const LEGACY_IDS = new Map([
  [`sensor.${PFX}electricity_status`, `sensor.${PFX}local_electricity_tracking`],
]);

function registeredId(hass, eid) {
  const prior = LEGACY_IDS.get(eid);
  return prior && !hass?.states?.[eid] && hass?.states?.[prior] ? prior : eid;
}

const stObj = (hass, eid) => hass?.states?.[registeredId(hass, eid)] || null;
const stVal = (hass, eid) => stObj(hass, eid)?.state;
const stAttr = (hass, eid, attr) => stObj(hass, eid)?.attributes?.[attr];
const numVal = (hass, eid) => {
  const raw = stVal(hass, eid);
  if (raw === undefined || raw === null || raw === '' || raw === 'unknown' || raw === 'unavailable') return null;
  const v = Number(raw);
  return Number.isFinite(v) ? v : null;
};
const isOn = (hass, eid) => stVal(hass, eid) === 'on';

const currencySymbol = (cur) => {
  const c = String(cur || 'USD').toUpperCase();
  if (c === 'EUR') return '€';
  if (c === 'USD') return '$';
  if (c === 'GBP') return '£';
  return `${c} `;
};

const fmtMoney = (v, currency = 'USD', precise = false) => {
  if (v === null || v === undefined || !Number.isFinite(v)) return '—';
  const sym = currencySymbol(currency);
  const abs = Math.abs(v);
  if (abs === 0) return `${sym}0.00`;
  if (precise ? abs < 1 : abs < 0.01) return `${sym}${v.toFixed(4)}`;
  return `${sym}${v.toFixed(2)}`;
};

const fmtEnergy = (kwh) => {
  if (kwh === null || kwh === undefined || !Number.isFinite(kwh)) return '—';
  if (kwh === 0) return '0 Wh';
  if (Math.abs(kwh) < 0.1) return `${(kwh * 1000).toFixed(1)} Wh`;
  return `${kwh.toFixed(3)} kWh`;
};

const fmtLatency = (s) => {
  if (s === null || s === undefined || !Number.isFinite(s)) return '—';
  return `${s.toFixed(2)} s`;
};

const fmtInt = (n) => {
  if (n === null || n === undefined || !Number.isFinite(n)) return '—';
  return Math.round(n).toLocaleString();
};

const fmtCompact = (n) => {
  if (n === null || n === undefined || !Number.isFinite(n)) return '—';
  const abs = Math.abs(n);
  if (abs >= 1_000_000) return `${(n / 1_000_000).toFixed(2)}M`;
  if (abs >= 10_000) return `${(n / 1_000).toFixed(1)}k`;
  return Math.round(n).toLocaleString();
};

const fmtUtcShort = (iso) => {
  if (!iso || typeof iso !== 'string') return 'never refreshed';
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso.slice(0, 16).replace('T', ' ') + ' UTC';
  return d.toISOString().slice(0, 16).replace('T', ' ') + ' UTC';
};

const convertCurrency = (amount, fromCur, toCur, usdToEur) => {
  if (amount === null || amount === undefined || !Number.isFinite(amount)) return null;
  const from = String(fromCur || '').toUpperCase();
  const to = String(toCur || '').toUpperCase();
  if (!from || !to || from === to) return { value: amount, converted: false };
  if (usdToEur && Number.isFinite(usdToEur) && usdToEur > 0) {
    if (from === 'USD' && to === 'EUR') return { value: amount * usdToEur, converted: true };
    if (from === 'EUR' && to === 'USD') return { value: amount / usdToEur, converted: true };
  }
  return null;
};

const fireMoreInfo = (node, entityId) => {
  if (!entityId) return;
  node.dispatchEvent(new CustomEvent('hass-more-info', {
    bubbles: true,
    composed: true,
    detail: { entityId: registeredId(node._hass, entityId) },
  }));
};

const navigateView = (targetPath) => {
  const cur = window.location.pathname || '/lovelace/ai-gateway-statistics';
  const parts = cur.split('/').filter(Boolean);
  const base = parts.length >= 2 ? '/' + parts.slice(0, -1).join('/') : parts.length === 1 ? '/' + parts[0] : '/lovelace';
  const next = `${base}/${targetPath}`;
  if (next !== cur) {
    window.history.pushState(null, '', next);
    window.dispatchEvent(new Event('location-changed', { bubbles: true, composed: true }));
  }
};

const STYLE = `
  :host { display: block; width: 100%; color: var(--primary-text-color); }
  ha-card {
    display: block; padding: 18px 20px;
    border-radius: var(--ha-card-border-radius, 14px);
    background: var(--ha-card-background, var(--card-background-color, #fff));
    color: var(--primary-text-color);
    box-sizing: border-box;
  }
  .hdr {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 10px 14px; margin-bottom: 14px;
  }
  .hdr-title { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 10px; min-width: 0; }
  .hdr-title h2 { margin: 0; font-size: 1.12rem; font-weight: 600; letter-spacing: -0.01em; }
  .hdr-actions { display: flex; flex-wrap: wrap; align-items: center; gap: 8px; }
  .pill {
    display: inline-flex; align-items: center; gap: 6px; padding: 3px 10px;
    border-radius: 999px; font-size: 0.76rem; font-weight: 600;
    background: var(--secondary-background-color); border: 1px solid var(--divider-color);
    color: var(--primary-text-color); white-space: nowrap; font-variant-numeric: tabular-nums;
  }
  button.pill { cursor: pointer; font-family: inherit; transition: border-color 0.15s ease, filter 0.15s ease; }
  button.pill:hover { filter: brightness(1.06); }
  .pill.ok { border-color: color-mix(in srgb, var(--success-color, #43a047) 45%, transparent); background: color-mix(in srgb, var(--success-color, #43a047) 14%, transparent); color: var(--success-color, #4caf50); }
  .pill.warn { border-color: color-mix(in srgb, var(--warning-color, #fb8c00) 45%, transparent); background: color-mix(in srgb, var(--warning-color, #fb8c00) 14%, transparent); color: var(--warning-color, #ffa726); }
  .pill.err { border-color: color-mix(in srgb, var(--error-color, #e53935) 45%, transparent); background: color-mix(in srgb, var(--error-color, #e53935) 14%, transparent); color: var(--error-color, #ef5350); }
  .pill.info { border-color: color-mix(in srgb, var(--primary-color, #03a9f4) 45%, transparent); background: color-mix(in srgb, var(--primary-color, #03a9f4) 14%, transparent); color: var(--primary-color, #29b6f6); }
  .dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; display: inline-block; flex: none; }
  .seg {
    display: inline-flex; gap: 3px; padding: 3px;
    background: var(--secondary-background-color); border-radius: 9px;
    border: 1px solid color-mix(in srgb, var(--divider-color) 75%, transparent);
  }
  .seg-btn {
    border: none; background: transparent; color: var(--secondary-text-color);
    font: inherit; font-size: 0.8rem; font-weight: 500;
    padding: 5px 11px; min-height: 30px; border-radius: 6px; cursor: pointer; white-space: nowrap;
    transition: background 0.15s ease, color 0.15s ease;
  }
  .seg-btn:hover { color: var(--primary-text-color); }
  .seg-btn.active {
    background: var(--primary-color); color: var(--text-primary-color, #fff); font-weight: 600;
    box-shadow: 0 1px 2px rgba(0, 0, 0, 0.14);
  }
  .btn {
    display: inline-flex; align-items: center; justify-content: center; gap: 6px;
    font: inherit; font-size: 0.82rem; font-weight: 500;
    color: var(--primary-text-color); background: var(--secondary-background-color);
    border: 1px solid var(--divider-color); border-radius: 8px; padding: 6px 12px; min-height: 34px; cursor: pointer;
    transition: background 0.15s ease, border-color 0.15s ease, color 0.15s ease;
    box-sizing: border-box; white-space: nowrap;
  }
  .btn:hover:not(:disabled) { border-color: var(--primary-color); }
  .btn:disabled { opacity: 0.45; cursor: default; }
  .btn.primary { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: var(--primary-color); }
  .btn.sm { padding: 4px 10px; font-size: 0.77rem; min-height: 30px; }
  :focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
  .alerts { display: flex; flex-direction: column; gap: 8px; margin-bottom: 14px; }
  .alert {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px 10px;
    padding: 10px 14px; border-radius: 10px; font-size: 0.84rem; line-height: 1.4;
    border: 1px solid var(--divider-color); background: var(--secondary-background-color);
  }
  .alert.warn { border-color: color-mix(in srgb, var(--warning-color, #fb8c00) 50%, transparent); background: color-mix(in srgb, var(--warning-color, #fb8c00) 11%, transparent); }
  .alert.err { border-color: color-mix(in srgb, var(--error-color, #e53935) 50%, transparent); background: color-mix(in srgb, var(--error-color, #e53935) 11%, transparent); }
  .alert.info { border-color: color-mix(in srgb, var(--primary-color, #03a9f4) 45%, transparent); background: color-mix(in srgb, var(--primary-color, #03a9f4) 9%, transparent); }
  .hero-grid {
    display: grid; grid-template-columns: repeat(3, minmax(0, 1fr));
    gap: 12px; margin-bottom: 14px;
  }
  @media (max-width: 960px) { .hero-grid { grid-template-columns: 1fr; } }
  .stage {
    border: 1px solid color-mix(in srgb, var(--divider-color) 85%, transparent); border-radius: 12px;
    padding: 14px 16px;
    background: color-mix(in srgb, var(--secondary-background-color) 36%, var(--ha-card-background, var(--card-background-color, #fff)));
    display: flex; flex-direction: column; gap: 10px; min-width: 0;
  }
  .stage-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
  .stage-label { font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.06em; color: var(--secondary-text-color); font-weight: 600; white-space: nowrap; }
  .stage-big { font-size: 1.52rem; font-weight: 700; line-height: 1.15; letter-spacing: -0.02em; font-variant-numeric: tabular-nums; }
  .stage-sub { font-size: 0.82rem; color: var(--secondary-text-color); font-variant-numeric: tabular-nums; line-height: 1.35; }
  .stage-meta {
    display: flex; flex-wrap: wrap; gap: 6px 12px; font-size: 0.79rem;
    color: var(--secondary-text-color); margin-top: auto; font-variant-numeric: tabular-nums;
    padding-top: 6px; border-top: 1px solid color-mix(in srgb, var(--divider-color) 60%, transparent);
  }
  .meter { display: flex; flex-direction: column; gap: 5px; }
  .meter-lbl {
    display: flex; align-items: baseline; justify-content: space-between; gap: 8px;
    font-size: 0.77rem; color: var(--secondary-text-color);
  }
  .meter-lbl span:last-child { white-space: nowrap; font-variant-numeric: tabular-nums; color: var(--primary-text-color); font-weight: 500; }
  .bar { height: 7px; border-radius: 999px; background: color-mix(in srgb, var(--divider-color) 85%, transparent); overflow: hidden; display: flex; }
  .bar-seg { height: 100%; transition: width 0.25s ease; }
  .bar-seg.local { background: var(--success-color, #43a047); }
  .bar-seg.cloud { background: var(--primary-color, #03a9f4); }
  .bar-seg.wake { background: var(--warning-color, #fb8c00); }
  .bar-seg.base { background: #8e63d6; }
  .bar-seg.warn { background: var(--warning-color, #fb8c00); }
  .bar-seg.err { background: var(--error-color, #e53935); }
  .mini-rows { display: flex; flex-direction: column; gap: 4px; }
  .mini-row {
    display: flex; align-items: baseline; justify-content: space-between; gap: 8px;
    font-size: 0.8rem; padding: 4px 6px; border-radius: 6px; cursor: pointer;
  }
  .mini-row:hover { background: color-mix(in srgb, var(--secondary-background-color) 70%, transparent); }
  .mini-k { display: inline-flex; align-items: center; gap: 6px; color: var(--secondary-text-color); min-width: 0; }
  .mini-v { font-weight: 600; font-variant-numeric: tabular-nums; text-align: right; white-space: nowrap; }
  .swatch { width: 8px; height: 8px; border-radius: 2px; display: inline-block; flex: none; }
  .swatch.local { background: var(--success-color, #43a047); }
  .swatch.cloud { background: var(--primary-color, #03a9f4); }
  .swatch.wake { background: var(--warning-color, #fb8c00); }
  .swatch.base { background: #8e63d6; }
  .two-col { display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin-bottom: 14px; }
  .two-col:last-child { margin-bottom: 0; }
  @media (max-width: 900px) { .two-col { grid-template-columns: 1fr; } }
  .section-box {
    border: 1px solid color-mix(in srgb, var(--divider-color) 85%, transparent); border-radius: 12px;
    padding: 14px 16px;
    background: color-mix(in srgb, var(--secondary-background-color) 28%, var(--ha-card-background, var(--card-background-color, #fff)));
    display: flex; flex-direction: column; gap: 10px; min-width: 0;
  }
  .section-hdr { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
  .section-title { font-size: 0.92rem; font-weight: 600; color: var(--primary-text-color); }
  .muted { color: var(--secondary-text-color); font-size: 0.8rem; line-height: 1.4; }
  .chart-wrap { display: flex; flex-direction: column; gap: 8px; }
  .chart-svg { width: 100%; height: 155px; display: block; overflow: visible; }
  .chart-legend { display: flex; flex-wrap: wrap; gap: 6px 12px; align-items: center; }
  .legend-btn {
    display: inline-flex; align-items: center; gap: 6px; padding: 3px 8px; border-radius: 6px;
    border: 1px solid color-mix(in srgb, var(--divider-color) 75%, transparent);
    background: transparent; color: var(--primary-text-color);
    font: inherit; font-size: 0.77rem; cursor: pointer; font-variant-numeric: tabular-nums;
  }
  .legend-btn:hover { border-color: var(--primary-color); background: var(--secondary-background-color); }
  .chart-empty {
    min-height: 110px; display: flex; align-items: center; justify-content: center; text-align: center;
    border: 1px dashed color-mix(in srgb, var(--divider-color) 85%, transparent);
    border-radius: 8px; padding: 12px; color: var(--secondary-text-color); font-size: 0.81rem;
  }
  .table-wrap {
    overflow-x: auto; border: 1px solid color-mix(in srgb, var(--divider-color) 80%, transparent);
    border-radius: 10px; -webkit-overflow-scrolling: touch;
  }
  table { width: 100%; border-collapse: separate; border-spacing: 0; font-size: 0.82rem; font-variant-numeric: tabular-nums; }
  th, td {
    padding: 7px 10px; border-bottom: 1px solid color-mix(in srgb, var(--divider-color) 65%, transparent);
    text-align: right; white-space: nowrap;
  }
  th {
    background: var(--secondary-background-color); color: var(--secondary-text-color);
    font-weight: 600; font-size: 0.74rem; text-transform: uppercase; letter-spacing: 0.03em;
  }
  th:first-child, td:first-child { text-align: left; }
  tr:last-child td { border-bottom: none; }
  tr.group-row td {
    background: color-mix(in srgb, var(--secondary-background-color) 55%, transparent);
    font-weight: 600; font-size: 0.74rem; text-transform: uppercase; letter-spacing: 0.04em;
    color: var(--secondary-text-color); padding: 6px 10px;
  }
  td.clickable { cursor: pointer; }
  td.clickable:hover { background: color-mix(in srgb, var(--primary-color) 10%, transparent); color: var(--primary-color); }
  .model-cell { max-width: 220px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-weight: 500; }
  .chip-row { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
  .budget-strip { display: grid; grid-template-columns: repeat(auto-fit, minmax(125px, 1fr)); gap: 8px; }
  .stat-tile {
    border: 1px solid color-mix(in srgb, var(--divider-color) 80%, transparent); border-radius: 9px;
    padding: 8px 10px; cursor: pointer;
    background: color-mix(in srgb, var(--secondary-background-color) 35%, var(--ha-card-background, var(--card-background-color, #fff)));
    display: flex; flex-direction: column; gap: 2px; min-width: 0;
  }
  .stat-tile:hover { border-color: var(--primary-color); }
  .stat-k { font-size: 0.71rem; text-transform: uppercase; letter-spacing: 0.04em; color: var(--secondary-text-color); font-weight: 600; }
  .stat-v { font-size: 0.94rem; font-weight: 600; font-variant-numeric: tabular-nums; overflow-wrap: anywhere; }
  .status-line { font-size: 0.79rem; color: var(--secondary-text-color); }
  .footnote { font-size: 0.77rem; color: var(--secondary-text-color); line-height: 1.45; margin: 0; }
  @media (max-width: 600px) {
    ha-card { padding: 14px; }
    .stage, .section-box { padding: 12px; }
    .stage-big { font-size: 1.32rem; }
    .btn { min-height: 36px; }
    th, td { padding: 6px 8px; font-size: 0.79rem; }
  }
  @media (prefers-reduced-motion: reduce) {
    .bar-seg, .btn, .seg-btn, button.pill { transition: none; }
  }
`;

class GatewayStatisticsCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this.config = {};
    this.period = 'today'; // 'today' | 'month'
    this.chartHours = 24;  // 24 | 168
    this.busy = false;
    this.statusMessage = '';
    this.lastFingerprint = '';
    this._history = null;
    this._historyLoading = false;
    this._historyError = '';
    this._historySeq = 0;
    this._historyFetchedAt = 0;
    this._historyKey = '';
    this._styleEl = el('style', STYLE);
    this._cardEl = el('ha-card');
  }

  setConfig(config) {
    this.config = { ...config };
    if (config?.default_period === 'month') this.period = 'month';
    this.lastFingerprint = '';
    if (this.isConnected && this._hass) {
      this.render(true);
      this._maybeLoadHistory(true);
    }
  }

  set hass(value) {
    this._hass = value;
    if (this.isConnected) {
      this.render(false);
      this._maybeLoadHistory(false);
    }
  }

  connectedCallback() {
    if (!this._styleEl.isConnected) this.shadowRoot.replaceChildren(this._styleEl, this._cardEl);
    if (this._hass) {
      this.render(true);
      this._maybeLoadHistory(true);
    }
  }

  disconnectedCallback() {
    this.lastFingerprint = '';
    this._historySeq++;
    this._cardEl.replaceChildren();
  }

  getCardSize() {
    return 10;
  }

  getGridOptions() {
    return { columns: 'full', rows: 'auto' };
  }

  static getStubConfig() {
    return { title: 'Statistics & Costs' };
  }

  _watchedEntityIds() {
    const ids = [
      `select.${PFX}currency`,
      `number.${PFX}cloud_daily_budget_cents`,
      `number.${PFX}cloud_monthly_budget_cents`,
      `binary_sensor.${PFX}usage_ledger_healthy`,
      `binary_sensor.${PFX}cloud_daily_budget_reached`,
      `binary_sensor.${PFX}cloud_monthly_budget_reached`,
      `sensor.${PFX}electricity_status`,
      `sensor.${PFX}pricing_unknown_models`,
      `sensor.${PFX}pricing_stale_models`,
      `sensor.${PFX}usd_to_eur_rate`,
      `button.${PFX}refresh_prices`,
    ];
    for (const p of ['today', 'month']) {
      for (const r of ['local', 'cloud']) {
        for (const s of ['attempts', 'successes', 'failures', 'average_latency_seconds']) {
          ids.push(`sensor.${PFX}${r}_${p}_${s}`);
        }
      }
      for (const s of [
        'active_electricity_cost', 'wake_cooldown_electricity_cost',
        'base_price_share', 'total_electricity_cost',
        'active_kwh', 'wake_cooldown_kwh', 'total_kwh',
      ]) {
        ids.push(`sensor.${PFX}local_${p}_${s}`);
      }
      for (const s of ['known_cost_usd', 'known_cost_eur', 'unknown_cost', 'input_tokens', 'output_tokens']) {
        ids.push(`sensor.${PFX}cloud_${p}_${s}`);
      }
    }
    return ids;
  }

  _fingerprint() {
    const h = this._hass;
    if (!h) return '';
    const parts = [
      h.user?.id || '',
      h.user?.is_admin ? '1' : '0',
      this.period,
      String(this.chartHours),
      this.busy ? '1' : '0',
      this.statusMessage,
      this._historyLoading ? '1' : '0',
      this._historyError,
      String(this._historyFetchedAt),
    ];
    for (const eid of this._watchedEntityIds()) {
      const o = stObj(h, eid);
      parts.push(o ? `${o.state}|${o.attributes?.unit_of_measurement || ''}|${o.last_updated || ''}` : '-');
    }
    const elec = stObj(h, `sensor.${PFX}electricity_status`)?.attributes;
    parts.push(JSON.stringify(elec || {}));
    const pricing = stObj(h, `sensor.${PFX}pricing_unknown_models`)?.attributes;
    parts.push(JSON.stringify(pricing || {}));
    const cur = stVal(h, `select.${PFX}currency`) === 'EUR' ? 'eur' : 'usd';
    for (const p of ['today', 'month']) {
      const a = stObj(h, `sensor.${PFX}cloud_${p}_known_cost_${cur}`)?.attributes;
      parts.push(JSON.stringify({ m: a?.models || [], f: a?.fallback_reasons || {} }));
    }
    return parts.join(';');
  }

  _displayCurrency(hass) {
    return stVal(hass, `select.${PFX}currency`) === 'EUR' ? 'EUR' : 'USD';
  }

  _electricityConfigured(hass) {
    const obj = stObj(hass, `sensor.${PFX}electricity_status`);
    return obj?.state === 'configured' || obj?.attributes?.configured === true;
  }

  _localCurrency(hass, period) {
    const totalUnit = stObj(hass, `sensor.${PFX}local_${period}_total_electricity_cost`)?.attributes?.unit_of_measurement;
    const statusCur = stAttr(hass, `sensor.${PFX}electricity_status`, 'currency');
    return String(totalUnit || statusCur || this._displayCurrency(hass)).toUpperCase();
  }

  _chartEntities(hass) {
    const p = this.period;
    const cur = this._displayCurrency(hass).toLowerCase();
    const list = [
      `sensor.${PFX}cloud_${p}_known_cost_${cur}`,
      `sensor.${PFX}local_${p}_average_latency_seconds`,
      `sensor.${PFX}cloud_${p}_average_latency_seconds`,
    ];
    if (this._electricityConfigured(hass)) {
      list.push(`sensor.${PFX}local_${p}_total_electricity_cost`);
    }
    return list.map((eid) => registeredId(hass, eid));
  }

  async _maybeLoadHistory(force = false) {
    const hass = this._hass;
    if (!hass || typeof hass.callWS !== 'function') return;
    const entities = this._chartEntities(hass);
    const key = `${this.period}|${this.chartHours}|${entities.join(',')}`;
    const now = Date.now();
    if (!force && this._historyKey === key && (this._historyLoading || now - this._historyFetchedAt < 60_000)) {
      return;
    }
    this._historyKey = key;
    const seq = ++this._historySeq;
    this._historyLoading = true;
    this._historyError = '';
    this.render(true);
    try {
      const end = new Date();
      const start = new Date(end.getTime() - this.chartHours * 3600_000);
      const res = await hass.callWS({
        type: 'history/history_during_period',
        start_time: start.toISOString(),
        end_time: end.toISOString(),
        entity_ids: entities,
        minimal_response: true,
        no_attributes: true,
        significant_changes_only: false,
      });
      if (seq !== this._historySeq || !this.isConnected) return;
      this._history = {
        startMs: start.getTime(),
        endMs: end.getTime(),
        data: (res && typeof res === 'object') ? res : {},
      };
      this._historyFetchedAt = Date.now();
      this._historyError = '';
    } catch {
      if (seq !== this._historySeq || !this.isConnected) return;
      this._history = null;
      this._historyFetchedAt = Date.now();
      this._historyError = 'Trend history unavailable from Home Assistant recorder.';
    } finally {
      if (seq === this._historySeq) {
        this._historyLoading = false;
        this.render(true);
      }
    }
  }

  _extractSeries(entityId, transform = (v) => v) {
    const raw = this._history?.data?.[entityId];
    if (!Array.isArray(raw) || raw.length === 0) return [];
    const pts = [];
    for (const item of raw) {
      if (!item || typeof item !== 'object') continue;
      const stateStr = item.s !== undefined ? item.s : item.state;
      if (stateStr === null || stateStr === undefined || stateStr === '' || stateStr === 'unknown' || stateStr === 'unavailable') continue;
      const y = Number(stateStr);
      if (!Number.isFinite(y)) continue;
      const ty = transform(y);
      if (!Number.isFinite(ty)) continue;
      let t = null;
      if (typeof item.lu === 'number' && Number.isFinite(item.lu)) {
        t = item.lu * 1000;
      } else if (typeof item.lc === 'number' && Number.isFinite(item.lc)) {
        t = item.lc * 1000;
      } else if (typeof item.last_updated === 'string') {
        t = Date.parse(item.last_updated);
      }
      if (t !== null && Number.isFinite(t)) pts.push({ t, y: ty });
    }
    pts.sort((a, b) => a.t - b.t);
    return pts;
  }

  async _refreshPrices() {
    if (this.busy || !this._hass?.user?.is_admin) return;
    this.busy = true;
    this.statusMessage = 'Refreshing model prices…';
    this.render(true);
    try {
      await this._hass.callService('button', 'press', { entity_id: `button.${PFX}refresh_prices` });
      this.statusMessage = 'Price refresh requested.';
    } catch (e) {
      this.statusMessage = e?.message ? `Price refresh failed: ${e.message}` : 'Price refresh failed.';
    } finally {
      this.busy = false;
      this.render(true);
    }
  }

  _readPeriod(hass, period) {
    const displayCur = this._displayCurrency(hass);
    const curSlug = displayCur.toLowerCase();
    const usdToEur = numVal(hass, `sensor.${PFX}usd_to_eur_rate`);
    const elecConfigured = this._electricityConfigured(hass);
    const localCur = this._localCurrency(hass, period);

    const localAttempts = numVal(hass, `sensor.${PFX}local_${period}_attempts`);
    const localOk = numVal(hass, `sensor.${PFX}local_${period}_successes`);
    const localFail = numVal(hass, `sensor.${PFX}local_${period}_failures`);
    const localAvg = numVal(hass, `sensor.${PFX}local_${period}_average_latency_seconds`);

    const localActiveCost = numVal(hass, `sensor.${PFX}local_${period}_active_electricity_cost`);
    const localWakeCost = numVal(hass, `sensor.${PFX}local_${period}_wake_cooldown_electricity_cost`);
    const localBaseCost = numVal(hass, `sensor.${PFX}local_${period}_base_price_share`);
    const localTotalCost = numVal(hass, `sensor.${PFX}local_${period}_total_electricity_cost`);
    const localActiveKwh = numVal(hass, `sensor.${PFX}local_${period}_active_kwh`);
    const localWakeKwh = numVal(hass, `sensor.${PFX}local_${period}_wake_cooldown_kwh`);
    const localTotalKwh = numVal(hass, `sensor.${PFX}local_${period}_total_kwh`);

    const cloudAttempts = numVal(hass, `sensor.${PFX}cloud_${period}_attempts`);
    const cloudOk = numVal(hass, `sensor.${PFX}cloud_${period}_successes`);
    const cloudFail = numVal(hass, `sensor.${PFX}cloud_${period}_failures`);
    const cloudAvg = numVal(hass, `sensor.${PFX}cloud_${period}_average_latency_seconds`);
    const cloudCostEid = `sensor.${PFX}cloud_${period}_known_cost_${curSlug}`;
    const cloudCost = numVal(hass, cloudCostEid);
    const cloudUnknown = numVal(hass, `sensor.${PFX}cloud_${period}_unknown_cost`);
    const cloudInTok = numVal(hass, `sensor.${PFX}cloud_${period}_input_tokens`);
    const cloudOutTok = numVal(hass, `sensor.${PFX}cloud_${period}_output_tokens`);
    const cloudAttrs = stObj(hass, cloudCostEid)?.attributes || {};

    const localConverted = elecConfigured && localTotalCost !== null
      ? convertCurrency(localTotalCost, localCur, displayCur, usdToEur)
      : null;

    const combinedCost = (cloudCost !== null && localConverted !== null)
      ? cloudCost + localConverted.value
      : (elecConfigured && localConverted !== null ? localConverted.value : cloudCost);

    const hasCurrencyMismatch = elecConfigured && localTotalCost !== null && localConverted === null;

    return {
      period,
      displayCur,
      localCur,
      usdToEur,
      elecConfigured,
      localAttempts,
      localOk,
      localFail,
      localAvg,
      localActiveCost,
      localWakeCost,
      localBaseCost,
      localTotalCost,
      localActiveKwh,
      localWakeKwh,
      localTotalKwh,
      localConverted,
      cloudAttempts,
      cloudOk,
      cloudFail,
      cloudAvg,
      cloudCostEid,
      cloudCost,
      cloudUnknown,
      cloudInTok,
      cloudOutTok,
      models: Array.isArray(cloudAttrs.models) ? cloudAttrs.models : [],
      fallbackReasons: (cloudAttrs.fallback_reasons && typeof cloudAttrs.fallback_reasons === 'object') ? cloudAttrs.fallback_reasons : {},
      combinedCost,
      hasCurrencyMismatch,
    };
  }

  _buildAlerts(hass, data, isAdmin) {
    const alerts = [];
    if (stObj(hass, `binary_sensor.${PFX}usage_ledger_healthy`) && !isOn(hass, `binary_sensor.${PFX}usage_ledger_healthy`)) {
      alerts.push({ kind: 'err', text: 'Usage ledger is unhealthy — budgeted cloud routing is blocked until recovery.' });
    }
    const dailyCap = isOn(hass, `binary_sensor.${PFX}cloud_daily_budget_reached`);
    const monthlyCap = isOn(hass, `binary_sensor.${PFX}cloud_monthly_budget_reached`);
    if (dailyCap || monthlyCap) {
      const which = dailyCap && monthlyCap ? 'Daily and monthly cloud budgets' : dailyCap ? 'Daily cloud budget' : 'Monthly cloud budget';
      alerts.push({
        kind: 'warn',
        text: `${which} reached — cloud fallback is capped.`,
        action: { label: 'Review budgets', fn: () => navigateView('ai-gateway-configuration?setting=cloud_daily_budget_cents') },
      });
    }
    if ((data.cloudUnknown ?? 0) > 0) {
      alerts.push({
        kind: 'warn',
        text: `${fmtInt(data.cloudUnknown)} cloud call${data.cloudUnknown === 1 ? '' : 's'} ${data.period === 'today' ? 'today' : 'this month'} had unknown pricing or unreturned usage and are excluded from known cloud cost.`,
      });
    }
    const unknownPrices = numVal(hass, `sensor.${PFX}pricing_unknown_models`) ?? 0;
    const stalePrices = numVal(hass, `sensor.${PFX}pricing_stale_models`) ?? 0;
    if (unknownPrices > 0 || stalePrices > 0) {
      const parts = [];
      if (unknownPrices > 0) parts.push(`${unknownPrices} model${unknownPrices === 1 ? '' : 's'} without pricing`);
      if (stalePrices > 0) parts.push(`${stalePrices} stale price${stalePrices === 1 ? '' : 's'}`);
      alerts.push({
        kind: 'warn',
        text: `Cloud pricing catalog needs attention: ${parts.join(', ')}.`,
        action: isAdmin ? { label: 'Refresh prices', fn: () => this._refreshPrices() } : null,
      });
    }
    if (!data.elecConfigured) {
      alerts.push({
        kind: 'info',
        text: 'Local electricity cost tracking is off. Link your Home Assistant electricity price and optional desktop power/energy sensors to track local costs alongside cloud costs.',
        action: { label: 'Configure electricity', fn: () => navigateView('ai-gateway-configuration?setting=electricity_price_entity') },
      });
    }
    return alerts;
  }

  _buildTotalCostCard(hass, data, otherData) {
    const card = el('div', null, 'stage');
    const top = el('div', null, 'stage-top');
    const label = data.period === 'today' ? 'Total Cost · Today (UTC)' : 'Total Cost · This Month (UTC)';
    top.append(el('span', label, 'stage-label'));
    const modePill = data.elecConfigured
      ? (data.hasCurrencyMismatch ? `${data.displayCur} + ${data.localCur}` : `Local + Cloud (${data.displayCur})`)
      : `Cloud only (${data.displayCur})`;
    top.append(el('span', modePill, `pill ${data.elecConfigured ? 'ok' : 'info'}`));
    card.append(top);

    let bigText;
    if (data.hasCurrencyMismatch) {
      bigText = `${fmtMoney(data.cloudCost, data.displayCur, true)} + ${fmtMoney(data.localTotalCost, data.localCur, true)}`;
    } else {
      bigText = fmtMoney(data.combinedCost, data.displayCur, true);
    }
    card.append(el('div', bigText, 'stage-big'));

    // Secondary comparison line with the other period
    const otherLabel = otherData.period === 'today' ? 'Today' : 'This month';
    const otherText = otherData.hasCurrencyMismatch
      ? `${fmtMoney(otherData.cloudCost, otherData.displayCur, true)} + ${fmtMoney(otherData.localTotalCost, otherData.localCur, true)}`
      : fmtMoney(otherData.combinedCost, otherData.displayCur, true);
    const subParts = [`${otherLabel}: ${otherText}`];
    if (data.localConverted?.converted) {
      subParts.push(`Local converted from ${data.localCur} at ${data.usdToEur?.toFixed(4)}`);
    }
    card.append(el('div', subParts.join(' · '), 'stage-sub'));

    // Local vs Cloud cost split bar (when electricity is configured and comparable)
    if (data.elecConfigured && !data.hasCurrencyMismatch && data.localConverted !== null && data.cloudCost !== null) {
      const localVal = Math.max(0, data.localConverted.value);
      const cloudVal = Math.max(0, data.cloudCost);
      const sum = localVal + cloudVal;
      const localPct = sum > 0 ? (localVal / sum) * 100 : 0;
      const cloudPct = sum > 0 ? (cloudVal / sum) * 100 : 0;
      const meter = el('div', null, 'meter');
      const lbl = el('div', null, 'meter-lbl');
      lbl.append(
        el('span', 'Cost split (Local vs Cloud)'),
        el('span', sum > 0 ? `${Math.round(localPct)}% local · ${Math.round(cloudPct)}% cloud` : 'No cost yet'),
      );
      const bar = el('div', null, 'bar');
      if (sum > 0) {
        const sL = el('div', null, 'bar-seg local');
        sL.style.width = `${localPct.toFixed(1)}%`;
        const sC = el('div', null, 'bar-seg cloud');
        sC.style.width = `${cloudPct.toFixed(1)}%`;
        bar.append(sL, sC);
      }
      meter.append(lbl, bar);
      card.append(meter);
    }

    // Mini rows for Local cost, Cloud cost, Avg per request
    const rows = el('div', null, 'mini-rows');
    const addMini = (swatch, key, val, eid) => {
      const r = el('div', null, 'mini-row');
      if (eid) r.title = eid;
      const k = el('span', null, 'mini-k');
      if (swatch) k.append(el('span', null, `swatch ${swatch}`));
      k.append(el('span', key));
      r.append(k, el('span', val, 'mini-v'));
      if (eid) r.addEventListener('click', () => fireMoreInfo(this, eid));
      rows.append(r);
    };

    if (data.elecConfigured) {
      addMini(
        'local',
        'Local electricity',
        fmtMoney(data.localTotalCost, data.localCur, true),
        `sensor.${PFX}local_${data.period}_total_electricity_cost`,
      );
    }
    addMini(
      'cloud',
      `Cloud API (${data.displayCur})`,
      fmtMoney(data.cloudCost, data.displayCur, true),
      data.cloudCostEid,
    );

    const totalOk = (data.localOk ?? 0) + (data.cloudOk ?? 0);
    if (totalOk > 0 && !data.hasCurrencyMismatch && data.combinedCost !== null) {
      addMini(null, 'Avg / completed request', fmtMoney(data.combinedCost / totalOk, data.displayCur, true), null);
    }
    card.append(rows);

    // Budget progress meter (if cloud daily or monthly budget is configured)
    const budgetKey = data.period === 'today' ? 'daily' : 'monthly';
    const budgetCents = numVal(hass, `number.${PFX}cloud_${budgetKey}_budget_cents`);
    const capReached = isOn(hass, `binary_sensor.${PFX}cloud_${budgetKey}_budget_reached`);
    if (budgetCents !== null && budgetCents > 0) {
      const limit = budgetCents / 100;
      const pct = data.cloudCost !== null ? Math.min(100, Math.max(0, (data.cloudCost / limit) * 100)) : 0;
      const meter = el('div', null, 'meter');
      const lbl = el('div', null, 'meter-lbl');
      lbl.append(
        el('span', `Cloud ${budgetKey} budget`),
        el('span', `${fmtMoney(data.cloudCost, data.displayCur, true)} / ${fmtMoney(limit, data.displayCur)} (${Math.round(pct)}%)`),
      );
      const bar = el('div', null, 'bar');
      const seg = el('div', null, `bar-seg ${capReached || pct >= 100 ? 'err' : pct >= 85 ? 'warn' : 'cloud'}`);
      seg.style.width = `${pct.toFixed(1)}%`;
      bar.append(seg);
      meter.append(lbl, bar);
      card.append(meter);
    }

    const meta = el('div', null, 'stage-meta');
    meta.append(
      el('span', `Completed: ${fmtInt(totalOk)}`),
      el('span', `Cloud ${budgetKey} cap: ${capReached ? 'reached' : budgetCents > 0 ? 'within limit' : 'uncapped'}`),
    );
    card.append(meta);
    return card;
  }

  _buildLocalCard(hass, data) {
    const card = el('div', null, 'stage');
    const top = el('div', null, 'stage-top');
    top.append(el('span', 'Local Inference & Electricity', 'stage-label'));
    const okCount = data.localOk ?? 0;
    const attCount = data.localAttempts ?? 0;
    const failCount = data.localFail ?? 0;
    const okPill = attCount > 0 ? `${Math.round((okCount / attCount) * 100)}% ok` : 'No calls';
    top.append(el('span', okPill, `pill ${failCount > 0 && okCount === 0 ? 'err' : failCount > 0 ? 'warn' : 'ok'}`));
    card.append(top);

    const headline = data.elecConfigured
      ? fmtMoney(data.localTotalCost, data.localCur, true)
      : `${fmtInt(data.localOk)} ok`;
    card.append(el('div', headline, 'stage-big'));

    const subText = data.elecConfigured
      ? `${fmtEnergy(data.localTotalKwh)} · ${fmtInt(data.localOk)} ok · ${fmtInt(data.localFail)} failed · avg ${fmtLatency(data.localAvg)}`
      : `${fmtInt(data.localAttempts)} attempts · ${fmtInt(data.localFail)} failed · avg ${fmtLatency(data.localAvg)}`;
    card.append(el('div', subText, 'stage-sub'));

    if (data.elecConfigured) {
      const active = Math.max(0, data.localActiveCost ?? 0);
      const wake = Math.max(0, data.localWakeCost ?? 0);
      const base = Math.max(0, data.localBaseCost ?? 0);
      const sum = active + wake + base;
      const meter = el('div', null, 'meter');
      const lbl = el('div', null, 'meter-lbl');
      lbl.append(el('span', 'Local cost breakdown'), el('span', fmtEnergy(data.localTotalKwh)));
      const bar = el('div', null, 'bar');
      if (sum > 0) {
        const sA = el('div', null, 'bar-seg local'); sA.style.width = `${(active / sum) * 100}%`;
        const sW = el('div', null, 'bar-seg wake'); sW.style.width = `${(wake / sum) * 100}%`;
        const sB = el('div', null, 'bar-seg base'); sB.style.width = `${(base / sum) * 100}%`;
        bar.append(sA, sW, sB);
      }
      meter.append(lbl, bar);
      card.append(meter);

      const rows = el('div', null, 'mini-rows');
      const addRow = (swatch, label, costVal, kwhVal, eid) => {
        const r = el('div', null, 'mini-row');
        r.title = eid;
        const k = el('span', null, 'mini-k');
        k.append(el('span', null, `swatch ${swatch}`), el('span', label));
        const valText = kwhVal !== undefined
          ? `${fmtMoney(costVal, data.localCur, true)} (${fmtEnergy(kwhVal)})`
          : fmtMoney(costVal, data.localCur, true);
        r.append(k, el('span', valText, 'mini-v'));
        r.addEventListener('click', () => fireMoreInfo(this, eid));
        rows.append(r);
      };
      addRow('local', 'Active inference', data.localActiveCost, data.localActiveKwh, `sensor.${PFX}local_${data.period}_active_electricity_cost`);
      addRow('wake', 'Wake & cooldown', data.localWakeCost, data.localWakeKwh, `sensor.${PFX}local_${data.period}_wake_cooldown_electricity_cost`);
      addRow('base', data.period === 'today' ? 'Base-price share (daily)' : 'Base-price share (month)', data.localBaseCost, undefined, `sensor.${PFX}local_${data.period}_base_price_share`);
      card.append(rows);
    } else {
      const box = el('div', null, 'mini-rows');
      const info = el('div', 'Electricity sensors not configured yet. Configure a price-per-kWh entity in Configuration → Power, Budgets & Ops to calculate active inference, wake & cooldown, and base-price share.', 'muted');
      const cfgBtn = el('button', 'Set up electricity tracking', 'btn sm');
      cfgBtn.type = 'button';
      cfgBtn.style.alignSelf = 'flex-start';
      cfgBtn.style.marginTop = '4px';
      cfgBtn.addEventListener('click', () => navigateView('ai-gateway-configuration?setting=electricity_price_entity'));
      box.append(info, cfgBtn);
      card.append(box);
    }

    const elecAttrs = stObj(hass, `sensor.${PFX}electricity_status`)?.attributes || {};
    const meta = el('div', null, 'stage-meta');
    if (data.elecConfigured) {
      if (typeof elecAttrs.pricePerKwh === 'number') {
        meta.append(el('span', `Rate: ${fmtMoney(elecAttrs.pricePerKwh, data.localCur, true)}/kWh`));
      }
      if (typeof elecAttrs.gpuPowerWatts === 'number') {
        const idle = typeof elecAttrs.idleGpuBaselineWatts === 'number' ? ` (idle ${Math.round(elecAttrs.idleGpuBaselineWatts)} W)` : '';
        meta.append(el('span', `GPU: ${Math.round(elecAttrs.gpuPowerWatts)} W${idle}`));
      }
      if (typeof elecAttrs.desktopPowerWatts === 'number') {
        meta.append(el('span', `Wall: ${Math.round(elecAttrs.desktopPowerWatts)} W`));
      }
      if (typeof elecAttrs.psuEfficiencyPercent === 'number') {
        meta.append(el('span', `PSU: ${Math.round(elecAttrs.psuEfficiencyPercent)}%`));
      }
      if (elecAttrs.activeWakeSession) {
        meta.append(el('span', `Wake session: ${elecAttrs.activeWakeTurns ?? 0} turns`));
      }
    } else {
      meta.append(el('span', `Avg latency: ${fmtLatency(data.localAvg)}`), el('span', `Attempts: ${fmtInt(data.localAttempts)}`));
    }
    card.append(meta);
    return card;
  }

  _buildCloudCard(hass, data) {
    const card = el('div', null, 'stage');
    const top = el('div', null, 'stage-top');
    top.append(el('span', 'Cloud Fallback & API', 'stage-label'));
    const okCount = data.cloudOk ?? 0;
    const attCount = data.cloudAttempts ?? 0;
    const failCount = data.cloudFail ?? 0;
    const pillTxt = attCount > 0 ? `${Math.round((okCount / attCount) * 100)}% ok` : 'No calls';
    top.append(el('span', pillTxt, `pill ${failCount > 0 && okCount === 0 ? 'err' : failCount > 0 ? 'warn' : 'info'}`));
    card.append(top);

    card.append(el('div', fmtMoney(data.cloudCost, data.displayCur, true), 'stage-big'));
    card.append(el('div', `${fmtInt(data.cloudOk)} ok · ${fmtInt(data.cloudFail)} failed · avg ${fmtLatency(data.cloudAvg)}`, 'stage-sub'));

    // Traffic split bar (Local vs Cloud successes)
    const totalOk = (data.localOk ?? 0) + okCount;
    const localShare = totalOk > 0 ? ((data.localOk ?? 0) / totalOk) * 100 : 0;
    const cloudShare = totalOk > 0 ? (okCount / totalOk) * 100 : 0;
    const meter = el('div', null, 'meter');
    const lbl = el('div', null, 'meter-lbl');
    lbl.append(
      el('span', 'Traffic share (Local vs Cloud)'),
      el('span', totalOk > 0 ? `${Math.round(localShare)}% local · ${Math.round(cloudShare)}% cloud` : 'No completed requests'),
    );
    const bar = el('div', null, 'bar');
    if (totalOk > 0) {
      const sL = el('div', null, 'bar-seg local'); sL.style.width = `${localShare.toFixed(1)}%`;
      const sC = el('div', null, 'bar-seg cloud'); sC.style.width = `${cloudShare.toFixed(1)}%`;
      bar.append(sL, sC);
    }
    meter.append(lbl, bar);
    card.append(meter);

    const rows = el('div', null, 'mini-rows');
    const addRow = (key, val, eid, titleText) => {
      const r = el('div', null, 'mini-row');
      r.title = titleText || eid;
      r.append(el('span', key, 'mini-k'), el('span', val, 'mini-v'));
      if (eid) r.addEventListener('click', () => fireMoreInfo(this, eid));
      rows.append(r);
    };
    addRow('Input tokens', fmtCompact(data.cloudInTok), `sensor.${PFX}cloud_${data.period}_input_tokens`, `${fmtInt(data.cloudInTok)} input tokens`);
    addRow('Output tokens', fmtCompact(data.cloudOutTok), `sensor.${PFX}cloud_${data.period}_output_tokens`, `${fmtInt(data.cloudOutTok)} output tokens`);
    addRow('Unknown-cost calls', fmtInt(data.cloudUnknown), `sensor.${PFX}cloud_${data.period}_unknown_cost`);
    card.append(rows);

    const totalTok = (data.cloudInTok ?? 0) + (data.cloudOutTok ?? 0);
    const meta = el('div', null, 'stage-meta');
    meta.append(
      el('span', `Total tokens: ${fmtCompact(totalTok)}`),
      el('span', okCount > 0 && data.cloudCost !== null ? `Avg/call: ${fmtMoney(data.cloudCost / okCount, data.displayCur, true)}` : `Attempts: ${fmtInt(data.cloudAttempts)}`),
    );
    card.append(meta);
    return card;
  }

  _renderSvgChart(title, subtitle, seriesList, yFormat, refLine = null) {
    const box = el('div', null, 'section-box');
    const hdr = el('div', null, 'section-hdr');
    hdr.append(el('span', title, 'section-title'));
    if (subtitle) hdr.append(el('span', subtitle, 'muted'));
    box.append(hdr);

    const legend = el('div', null, 'chart-legend');
    for (const s of seriesList) {
      const btn = el('button', null, 'legend-btn');
      btn.type = 'button';
      btn.title = `Inspect ${s.entityId}`;
      const sw = el('span', null, 'swatch');
      sw.style.background = s.color;
      const latestVal = s.points.length ? yFormat(s.points[s.points.length - 1].y) : (s.currentValue !== null ? yFormat(s.currentValue) : '—');
      btn.append(sw, el('span', `${s.label}: ${latestVal}`));
      btn.addEventListener('click', () => fireMoreInfo(this, s.entityId));
      legend.append(btn);
    }
    box.append(legend);

    const allPts = seriesList.flatMap((s) => s.points);
    if (this._historyLoading && !this._history) {
      box.append(el('div', 'Loading recorder history…', 'chart-empty'));
      return box;
    }
    if (this._historyError && allPts.length === 0) {
      box.append(el('div', this._historyError, 'chart-empty'));
      return box;
    }
    if (allPts.length === 0) {
      box.append(el('div', 'No recorder history recorded in this window yet. Click any legend badge to view entity details.', 'chart-empty'));
      return box;
    }

    const W = 480;
    const H = 150;
    const padL = 56;
    const padR = 12;
    const padT = 12;
    const padB = 24;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;

    const minT = this._history?.startMs ?? Math.min(...allPts.map((p) => p.t));
    const maxT = Math.max(this._history?.endMs ?? Math.max(...allPts.map((p) => p.t)), minT + 1000);
    let maxY = Math.max(0, ...allPts.map((p) => p.y));
    if (refLine && Number.isFinite(refLine.value) && refLine.value > 0 && refLine.value <= Math.max(maxY * 2.5, refLine.value)) {
      if (maxY > 0 && refLine.value <= maxY * 2) maxY = Math.max(maxY, refLine.value);
    }
    if (maxY <= 0) maxY = 1;
    else maxY = maxY * 1.12;

    const xOf = (t) => padL + ((t - minT) / (maxT - minT)) * plotW;
    const yOf = (y) => padT + plotH - (Math.max(0, y) / maxY) * plotH;

    const svg = svgEl('svg', { viewBox: `0 0 ${W} ${H}`, class: 'chart-svg', role: 'img', 'aria-label': title });

    // Horizontal grid lines + Y ticks
    const ticks = [0, maxY / 2, maxY];
    for (const val of ticks) {
      const y = yOf(val);
      svg.append(svgEl('line', {
        x1: padL, y1: y.toFixed(1), x2: W - padR, y2: y.toFixed(1),
        stroke: 'var(--divider-color, #ccc)', 'stroke-opacity': '0.55', 'stroke-width': '1',
      }));
      const txt = svgEl('text', {
        x: padL - 6, y: (y + 3.5).toFixed(1),
        'text-anchor': 'end', fill: 'var(--secondary-text-color, #777)',
        'font-size': '10', 'font-family': 'inherit',
      });
      txt.textContent = yFormat(val);
      svg.append(txt);
    }

    // Optional reference budget line
    if (refLine && Number.isFinite(refLine.value) && refLine.value > 0 && refLine.value <= maxY) {
      const ry = yOf(refLine.value);
      svg.append(svgEl('line', {
        x1: padL, y1: ry.toFixed(1), x2: W - padR, y2: ry.toFixed(1),
        stroke: 'var(--warning-color, #fb8c00)', 'stroke-dasharray': '4 3', 'stroke-width': '1.2',
      }));
    }

    // X-axis time labels
    const fmtTickTime = (ms) => {
      const d = new Date(ms);
      if (this.chartHours > 48) {
        return d.toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
      }
      return d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
    };
    for (const [frac, anchor] of [[0, 'start'], [0.5, 'middle'], [1, 'end']]) {
      const t = minT + (maxT - minT) * frac;
      const x = xOf(t);
      const txt = svgEl('text', {
        x: x.toFixed(1), y: H - 6,
        'text-anchor': anchor, fill: 'var(--secondary-text-color, #777)',
        'font-size': '10', 'font-family': 'inherit',
      });
      txt.textContent = fmtTickTime(t);
      svg.append(txt);
    }

    // Series paths (step-after style for cumulative/state sensors, or linear for latency)
    for (const s of seriesList) {
      if (!s.points.length) continue;
      // Extend last known state to maxT so the line stays current across the right edge
      const pts = [...s.points];
      const last = pts[pts.length - 1];
      if (last.t < maxT) pts.push({ t: maxT, y: last.y });

      const coords = pts.map((p) => `${xOf(p.t).toFixed(1)},${yOf(p.y).toFixed(1)}`);
      const areaD = `M ${xOf(pts[0].t).toFixed(1)},${yOf(0).toFixed(1)} L ${coords.join(' L ')} L ${xOf(pts[pts.length - 1].t).toFixed(1)},${yOf(0).toFixed(1)} Z`;
      svg.append(svgEl('path', { d: areaD, fill: s.color, 'fill-opacity': '0.10' }));
      svg.append(svgEl('polyline', {
        points: coords.join(' '),
        fill: 'none', stroke: s.color, 'stroke-width': '2', 'stroke-linejoin': 'round', 'stroke-linecap': 'round',
      }));
      const endPt = pts[pts.length - 1];
      svg.append(svgEl('circle', {
        cx: xOf(endPt.t).toFixed(1), cy: yOf(endPt.y).toFixed(1), r: '3.2', fill: s.color,
      }));
    }

    const wrap = el('div', null, 'chart-wrap');
    wrap.append(svg);
    box.append(wrap);
    return box;
  }

  _buildTrendsSection(hass, data) {
    const container = el('div');

    const bar = el('div', null, 'section-hdr');
    bar.style.marginBottom = '10px';
    const titleSpan = el('span', `Trends (${data.period === 'today' ? 'Today' : 'This Month'} · ${this.chartHours === 24 ? '24h' : '7d'})`, 'section-title');
    const right = el('div', null, 'hdr-actions');

    const winSeg = el('div', null, 'seg');
    for (const [hrs, lbl] of [[24, '24h'], [168, '7d']]) {
      const b = el('button', lbl, `seg-btn${this.chartHours === hrs ? ' active' : ''}`);
      b.type = 'button';
      b.addEventListener('click', () => {
        if (this.chartHours === hrs) return;
        this.chartHours = hrs;
        this.render(true);
        this._maybeLoadHistory(true);
      });
      winSeg.append(b);
    }
    const refBtn = el('button', this._historyLoading ? 'Loading…' : 'Refresh', 'btn sm');
    refBtn.type = 'button';
    refBtn.disabled = this._historyLoading;
    refBtn.addEventListener('click', () => this._maybeLoadHistory(true));
    right.append(winSeg, refBtn);
    bar.append(titleSpan, right);
    container.append(bar);

    const grid = el('div', null, 'two-col');

    // Chart 1: Estimated Cost (Local electricity + Cloud API)
    const costSeries = [];
    const cloudEid = registeredId(hass, data.cloudCostEid);
    costSeries.push({
      label: `Cloud (${data.displayCur})`,
      entityId: cloudEid,
      color: 'var(--primary-color, #03a9f4)',
      currentValue: data.cloudCost,
      points: this._extractSeries(cloudEid),
    });

    let costSub = `${data.displayCur} · Local & Cloud`;
    if (data.elecConfigured) {
      const localEid = registeredId(hass, `sensor.${PFX}local_${data.period}_total_electricity_cost`);
      const conv = convertCurrency(1, data.localCur, data.displayCur, data.usdToEur);
      if (conv !== null) {
        const factor = conv.value;
        costSeries.unshift({
          label: conv.converted ? `Local electricity (${data.localCur}→${data.displayCur})` : `Local electricity (${data.localCur})`,
          entityId: localEid,
          color: 'var(--success-color, #43a047)',
          currentValue: data.localTotalCost !== null ? data.localTotalCost * factor : null,
          points: this._extractSeries(localEid, (v) => v * factor),
        });
      } else {
        costSub = `${data.displayCur} cloud · local tracked in ${data.localCur}`;
      }
    } else {
      costSub = `${data.displayCur} · Cloud only`;
    }

    const budgetKey = data.period === 'today' ? 'daily' : 'monthly';
    const budgetCents = numVal(hass, `number.${PFX}cloud_${budgetKey}_budget_cents`);
    const refLine = budgetCents && budgetCents > 0 ? { value: budgetCents / 100 } : null;

    grid.append(
      this._renderSvgChart(
        'Estimated Cost',
        costSub,
        costSeries,
        (v) => fmtMoney(v, data.displayCur, true),
        refLine,
      ),
    );

    // Chart 2: Average Latency (Local vs Cloud)
    const localLatEid = registeredId(hass, `sensor.${PFX}local_${data.period}_average_latency_seconds`);
    const cloudLatEid = registeredId(hass, `sensor.${PFX}cloud_${data.period}_average_latency_seconds`);
    const latSeries = [
      {
        label: 'Local avg',
        entityId: localLatEid,
        color: 'var(--success-color, #43a047)',
        currentValue: data.localAvg,
        points: this._extractSeries(localLatEid),
      },
      {
        label: 'Cloud avg',
        entityId: cloudLatEid,
        color: 'var(--primary-color, #03a9f4)',
        currentValue: data.cloudAvg,
        points: this._extractSeries(cloudLatEid),
      },
    ];
    grid.append(
      this._renderSvgChart(
        'Average Latency',
        'seconds',
        latSeries,
        (v) => `${v.toFixed(1)} s`,
      ),
    );

    container.append(grid);
    return container;
  }

  _buildBreakdownTable(today, month) {
    const box = el('div', null, 'section-box');
    const hdr = el('div', null, 'section-hdr');
    hdr.append(el('span', 'Today vs This Month (UTC)', 'section-title'), el('span', 'Click any metric for history', 'muted'));
    box.append(hdr);

    const wrap = el('div', null, 'table-wrap');
    const table = el('table');
    const thead = el('thead');
    const hr = el('tr');
    hr.append(el('th', 'Metric'), el('th', 'Today'), el('th', 'This Month'));
    thead.append(hr);
    table.append(thead);

    const tbody = el('tbody');
    const addGroup = (title) => {
      const tr = el('tr', null, 'group-row');
      const td = el('td', title);
      td.colSpan = 3;
      tr.append(td);
      tbody.append(tr);
    };
    const addRow = (label, tVal, mVal, tEid, mEid) => {
      const tr = el('tr');
      tr.append(el('td', label));
      const tdT = el('td', tVal, tEid ? 'clickable' : '');
      if (tEid) {
        tdT.title = tEid;
        tdT.addEventListener('click', () => fireMoreInfo(this, tEid));
      }
      const tdM = el('td', mVal, mEid ? 'clickable' : '');
      if (mEid) {
        tdM.title = mEid;
        tdM.addEventListener('click', () => fireMoreInfo(this, mEid));
      }
      tr.append(tdT, tdM);
      tbody.append(tr);
    };

    const cur = today.displayCur;
    const curSlug = cur.toLowerCase();

    addGroup('Local Inference');
    addRow('Completions', fmtInt(today.localOk), fmtInt(month.localOk), `sensor.${PFX}local_today_successes`, `sensor.${PFX}local_month_successes`);
    addRow('Attempts', fmtInt(today.localAttempts), fmtInt(month.localAttempts), `sensor.${PFX}local_today_attempts`, `sensor.${PFX}local_month_attempts`);
    addRow('Failures', fmtInt(today.localFail), fmtInt(month.localFail), `sensor.${PFX}local_today_failures`, `sensor.${PFX}local_month_failures`);
    addRow('Avg latency', fmtLatency(today.localAvg), fmtLatency(month.localAvg), `sensor.${PFX}local_today_average_latency_seconds`, `sensor.${PFX}local_month_average_latency_seconds`);

    if (today.elecConfigured) {
      addGroup(`Local Electricity (${today.localCur})`);
      addRow('Total electricity cost', fmtMoney(today.localTotalCost, today.localCur, true), fmtMoney(month.localTotalCost, month.localCur, true), `sensor.${PFX}local_today_total_electricity_cost`, `sensor.${PFX}local_month_total_electricity_cost`);
      addRow('Active inference cost', fmtMoney(today.localActiveCost, today.localCur, true), fmtMoney(month.localActiveCost, month.localCur, true), `sensor.${PFX}local_today_active_electricity_cost`, `sensor.${PFX}local_month_active_electricity_cost`);
      addRow('Wake & cooldown cost', fmtMoney(today.localWakeCost, today.localCur, true), fmtMoney(month.localWakeCost, month.localCur, true), `sensor.${PFX}local_today_wake_cooldown_electricity_cost`, `sensor.${PFX}local_month_wake_cooldown_electricity_cost`);
      addRow('Base-price share', fmtMoney(today.localBaseCost, today.localCur, true), fmtMoney(month.localBaseCost, month.localCur, true), `sensor.${PFX}local_today_base_price_share`, `sensor.${PFX}local_month_base_price_share`);
      addRow('Total energy used', fmtEnergy(today.localTotalKwh), fmtEnergy(month.localTotalKwh), `sensor.${PFX}local_today_total_kwh`, `sensor.${PFX}local_month_total_kwh`);
      addRow('Active energy', fmtEnergy(today.localActiveKwh), fmtEnergy(month.localActiveKwh), `sensor.${PFX}local_today_active_kwh`, `sensor.${PFX}local_month_active_kwh`);
      addRow('Wake & cooldown energy', fmtEnergy(today.localWakeKwh), fmtEnergy(month.localWakeKwh), `sensor.${PFX}local_today_wake_cooldown_kwh`, `sensor.${PFX}local_month_wake_cooldown_kwh`);
    }

    addGroup(`Cloud Fallback (${cur})`);
    addRow('Completions', fmtInt(today.cloudOk), fmtInt(month.cloudOk), `sensor.${PFX}cloud_today_successes`, `sensor.${PFX}cloud_month_successes`);
    addRow('Attempts', fmtInt(today.cloudAttempts), fmtInt(month.cloudAttempts), `sensor.${PFX}cloud_today_attempts`, `sensor.${PFX}cloud_month_attempts`);
    addRow('Failures', fmtInt(today.cloudFail), fmtInt(month.cloudFail), `sensor.${PFX}cloud_today_failures`, `sensor.${PFX}cloud_month_failures`);
    addRow('Avg latency', fmtLatency(today.cloudAvg), fmtLatency(month.cloudAvg), `sensor.${PFX}cloud_today_average_latency_seconds`, `sensor.${PFX}cloud_month_average_latency_seconds`);
    addRow(`Known cloud cost (${cur})`, fmtMoney(today.cloudCost, cur, true), fmtMoney(month.cloudCost, cur, true), `sensor.${PFX}cloud_today_known_cost_${curSlug}`, `sensor.${PFX}cloud_month_known_cost_${curSlug}`);
    addRow('Unknown-cost calls', fmtInt(today.cloudUnknown), fmtInt(month.cloudUnknown), `sensor.${PFX}cloud_today_unknown_cost`, `sensor.${PFX}cloud_month_unknown_cost`);
    addRow('Input tokens', fmtInt(today.cloudInTok), fmtInt(month.cloudInTok), `sensor.${PFX}cloud_today_input_tokens`, `sensor.${PFX}cloud_month_input_tokens`);
    addRow('Output tokens', fmtInt(today.cloudOutTok), fmtInt(month.cloudOutTok), `sensor.${PFX}cloud_today_output_tokens`, `sensor.${PFX}cloud_month_output_tokens`);

    if (today.elecConfigured && !today.hasCurrencyMismatch) {
      addGroup(`Combined Total (${cur})`);
      addRow('Local + Cloud cost', fmtMoney(today.combinedCost, cur, true), fmtMoney(month.combinedCost, cur, true), null, null);
    }

    table.append(tbody);
    wrap.append(table);
    box.append(wrap);
    return box;
  }

  _buildModelsAndPricingPanel(hass, data, isAdmin) {
    const col = el('div');
    col.style.display = 'flex';
    col.style.flexDirection = 'column';
    col.style.gap = '12px';
    col.style.minWidth = '0';

    // Panel A: Active period Cloud Model Usage & Fallback Reasons
    const usageBox = el('div', null, 'section-box');
    const uh = el('div', null, 'section-hdr');
    uh.append(
      el('span', `Cloud Usage by Model (${data.period === 'today' ? 'Today' : 'This Month'})`, 'section-title'),
      el('span', `${data.models.length} model${data.models.length === 1 ? '' : 's'}`, 'muted'),
    );
    usageBox.append(uh);

    if (data.models.length > 0) {
      const wrap = el('div', null, 'table-wrap');
      const table = el('table');
      const thead = el('thead');
      const hr = el('tr');
      hr.append(el('th', 'Model'), el('th', 'Ok / Fail'), el('th', 'Tokens'), el('th', 'Avg'), el('th', `Cost (${data.displayCur})`));
      thead.append(hr);
      table.append(thead);

      const tbody = el('tbody');
      const sorted = [...data.models].sort((a, b) => {
        const costA = data.displayCur === 'EUR' ? (a.usage?.knownCostEur ?? a.usage?.knownCostUsd ?? 0) : (a.usage?.knownCostUsd ?? 0);
        const costB = data.displayCur === 'EUR' ? (b.usage?.knownCostEur ?? b.usage?.knownCostUsd ?? 0) : (b.usage?.knownCostUsd ?? 0);
        return costB - costA || (b.usage?.attempts ?? 0) - (a.usage?.attempts ?? 0);
      });
      for (const m of sorted) {
        const u = m.usage || {};
        const tr = el('tr');
        const nameTd = el('td', `${m.provider}/${m.model}`, 'model-cell');
        nameTd.title = `${m.provider}/${m.model}`;
        const tok = (u.inputTokens ?? 0) + (u.outputTokens ?? 0);
        const cost = data.displayCur === 'EUR' ? (u.knownCostEur ?? null) : (u.knownCostUsd ?? null);
        tr.append(
          nameTd,
          el('td', `${fmtInt(u.successes ?? 0)} / ${fmtInt(u.failures ?? 0)}`),
          el('td', fmtCompact(tok)),
          el('td', fmtLatency(u.averageLatencySeconds ?? null)),
          el('td', fmtMoney(cost, data.displayCur, true)),
        );
        tbody.append(tr);
      }
      table.append(tbody);
      wrap.append(table);
      usageBox.append(wrap);
    } else {
      usageBox.append(el('div', `No cloud model usage recorded ${data.period === 'today' ? 'today' : 'this month'}.`, 'muted'));
    }

    const reasonEntries = Object.entries(data.fallbackReasons || {}).filter(([, v]) => typeof v === 'number' && v > 0).sort((a, b) => b[1] - a[1]);
    if (reasonEntries.length > 0) {
      const rTitle = el('span', 'Fallback reasons', 'stage-label');
      const chips = el('div', null, 'chip-row');
      for (const [reason, count] of reasonEntries) {
        chips.append(el('span', `${reason.replaceAll('_', ' ')} × ${fmtInt(count)}`, 'pill'));
      }
      usageBox.append(rTitle, chips);
    }
    col.append(usageBox);

    // Panel B: Budgets & Effective Pricing Catalog
    const priceBox = el('div', null, 'section-box');
    const ph = el('div', null, 'section-hdr');
    ph.append(el('span', 'Budgets & Effective Prices', 'section-title'));
    if (isAdmin) {
      const ref = el('button', this.busy ? 'Refreshing…' : 'Refresh prices', 'btn sm');
      ref.type = 'button';
      ref.disabled = this.busy;
      ref.addEventListener('click', () => this._refreshPrices());
      ph.append(ref);
    }
    priceBox.append(ph);

    const strip = el('div', null, 'budget-strip');
    const addTile = (label, value, eid) => {
      const t = el('div', null, 'stat-tile');
      t.title = eid;
      t.append(el('span', label, 'stat-k'), el('span', value, 'stat-v'));
      t.addEventListener('click', () => fireMoreInfo(this, eid));
      strip.append(t);
    };
    const dailyCap = isOn(hass, `binary_sensor.${PFX}cloud_daily_budget_reached`);
    const monthlyCap = isOn(hass, `binary_sensor.${PFX}cloud_monthly_budget_reached`);
    const unknownPrices = numVal(hass, `sensor.${PFX}pricing_unknown_models`);
    const stalePrices = numVal(hass, `sensor.${PFX}pricing_stale_models`);
    const fxRate = numVal(hass, `sensor.${PFX}usd_to_eur_rate`);
    addTile('Daily cap', dailyCap ? 'Reached' : 'OK', `binary_sensor.${PFX}cloud_daily_budget_reached`);
    addTile('Monthly cap', monthlyCap ? 'Reached' : 'OK', `binary_sensor.${PFX}cloud_monthly_budget_reached`);
    addTile('Unknown prices', fmtInt(unknownPrices), `sensor.${PFX}pricing_unknown_models`);
    addTile('Stale prices', fmtInt(stalePrices), `sensor.${PFX}pricing_stale_models`);
    addTile('USD → EUR', fxRate !== null ? fxRate.toFixed(4) : '—', `sensor.${PFX}usd_to_eur_rate`);
    priceBox.append(strip);

    const pricingAttrs = stObj(hass, `sensor.${PFX}pricing_unknown_models`)?.attributes || {};
    const priceModels = Array.isArray(pricingAttrs.models) ? pricingAttrs.models : [];
    const sources = Array.isArray(pricingAttrs.sources) ? pricingAttrs.sources : [];

    if (priceModels.length > 0) {
      const wrap = el('div', null, 'table-wrap');
      const table = el('table');
      const thead = el('thead');
      const hr = el('tr');
      hr.append(el('th', 'Model (per 1M tokens)'), el('th', 'Input'), el('th', 'Output'), el('th', 'Source'));
      thead.append(hr);
      table.append(thead);

      const tbody = el('tbody');
      for (const m of priceModels) {
        const q = m.displayQuote || {};
        const rawQ = m.quote || {};
        const hasPrice = typeof q.input === 'number' && typeof q.output === 'number';
        const qCur = q.currency || data.displayCur;
        const tr = el('tr');
        const mCell = el('td', `${m.provider}/${m.model}`, 'model-cell');
        mCell.title = `${m.provider}/${m.model}`;
        const srcCell = el('td');
        const srcTxt = `${rawQ.source || 'unknown'}${rawQ.stale ? ' · stale' : ''}`;
        srcCell.append(el('span', srcTxt, `pill ${!hasPrice ? 'err' : rawQ.stale ? 'warn' : 'ok'}`));
        tr.append(
          mCell,
          el('td', hasPrice ? `${currencySymbol(qCur)}${q.input.toFixed(4)}` : 'Unknown'),
          el('td', hasPrice ? `${currencySymbol(qCur)}${q.output.toFixed(4)}` : 'Unknown'),
          srcCell,
        );
        tbody.append(tr);
      }
      table.append(tbody);
      wrap.append(table);
      priceBox.append(wrap);
    } else {
      priceBox.append(el('div', 'No cloud model pricing data available.', 'muted'));
    }

    if (sources.length > 0) {
      const chips = el('div', null, 'chip-row');
      for (const src of sources) {
        const txt = `${src.source}: ${fmtUtcShort(src.lastSuccess)}${src.error ? ' · failed' : ''}`;
        chips.append(el('span', txt, `pill ${src.error ? 'err' : src.lastSuccess ? '' : 'warn'}`));
      }
      priceBox.append(chips);
    }

    priceBox.append(el(
      'p',
      'Cloud costs are estimated from token usage. Local electricity cost (active inference, amortized wake & cooldown, and daily base-price share) is calculated from your configured Home Assistant electricity sensors and GPU power telemetry.',
      'footnote',
    ));

    col.append(priceBox);
    return col;
  }

  render(force = false) {
    const hass = this._hass;
    if (!hass) return;
    const fp = this._fingerprint();
    if (!force && fp === this.lastFingerprint) return;
    this.lastFingerprint = fp;
    if (!this._styleEl.isConnected) this.shadowRoot.replaceChildren(this._styleEl, this._cardEl);

    const isAdmin = Boolean(hass.user?.is_admin);
    const today = this._readPeriod(hass, 'today');
    const month = this._readPeriod(hass, 'month');
    const active = this.period === 'today' ? today : month;
    const other = this.period === 'today' ? month : today;

    const frag = document.createDocumentFragment();

    // Header
    const hdr = el('div', null, 'hdr');
    const left = el('div', null, 'hdr-title');
    left.append(el('h2', this.config.title || 'Statistics & Costs'));

    const ledgerObj = stObj(hass, `binary_sensor.${PFX}usage_ledger_healthy`);
    const ledgerOk = ledgerObj ? ledgerObj.state === 'on' : true;
    const ledgerPill = el('button', null, `pill ${ledgerObj ? (ledgerOk ? 'ok' : 'err') : ''}`);
    ledgerPill.type = 'button';
    ledgerPill.title = 'Inspect usage ledger health';
    ledgerPill.append(el('span', null, 'dot'), el('span', ledgerOk ? 'Ledger healthy' : 'Ledger unhealthy'));
    ledgerPill.addEventListener('click', () => fireMoreInfo(this, `binary_sensor.${PFX}usage_ledger_healthy`));
    left.append(ledgerPill);

    const elecPill = el('button', null, `pill ${active.elecConfigured ? 'ok' : ''}`);
    elecPill.type = 'button';
    const elecRate = stAttr(hass, `sensor.${PFX}electricity_status`, 'pricePerKwh');
    const elecText = active.elecConfigured
      ? (typeof elecRate === 'number' ? `Electricity: ${fmtMoney(elecRate, active.localCur, true)}/kWh` : 'Electricity: configured')
      : 'Electricity: off';
    elecPill.title = 'Inspect local electricity tracking';
    elecPill.append(el('span', null, 'dot'), el('span', elecText));
    elecPill.addEventListener('click', () => fireMoreInfo(this, `sensor.${PFX}electricity_status`));
    left.append(elecPill);

    const fx = numVal(hass, `sensor.${PFX}usd_to_eur_rate`);
    const curPill = el('button', fx !== null && active.displayCur === 'EUR' ? `EUR · 1 USD = ${fx.toFixed(4)} EUR` : active.displayCur, 'pill info');
    curPill.type = 'button';
    curPill.title = 'Inspect exchange rate';
    curPill.addEventListener('click', () => fireMoreInfo(this, `sensor.${PFX}usd_to_eur_rate`));
    left.append(curPill);
    hdr.append(left);

    const right = el('div', null, 'hdr-actions');
    const periodSeg = el('div', null, 'seg');
    periodSeg.setAttribute('role', 'tablist');
    periodSeg.setAttribute('aria-label', 'Statistics period');
    for (const [key, lbl] of [['today', 'Today (UTC)'], ['month', 'This Month (UTC)']]) {
      const b = el('button', lbl, `seg-btn${this.period === key ? ' active' : ''}`);
      b.type = 'button';
      b.setAttribute('role', 'tab');
      b.setAttribute('aria-selected', String(this.period === key));
      b.addEventListener('click', () => {
        if (this.period === key) return;
        this.period = key;
        this.render(true);
        this._maybeLoadHistory(true);
      });
      periodSeg.append(b);
    }
    right.append(periodSeg);

    const cfgElecBtn = el('button', 'Electricity settings', 'btn sm');
    cfgElecBtn.type = 'button';
    cfgElecBtn.addEventListener('click', () => navigateView('ai-gateway-configuration?setting=electricity_price_entity'));
    right.append(cfgElecBtn);
    hdr.append(right);
    frag.append(hdr);

    if (this.statusMessage) {
      const sl = el('div', this.statusMessage, 'status-line');
      sl.setAttribute('role', 'status');
      sl.style.marginBottom = '10px';
      frag.append(sl);
    }

    // Alerts
    const alerts = this._buildAlerts(hass, active, isAdmin);
    if (alerts.length > 0) {
      const alertBox = el('div', null, 'alerts');
      for (const a of alerts) {
        const row = el('div', null, `alert ${a.kind}`);
        row.append(el('span', a.text));
        if (a.action) {
          const b = el('button', a.action.label, 'btn sm primary');
          b.type = 'button';
          b.disabled = this.busy;
          b.addEventListener('click', a.action.fn);
          row.append(b);
        }
        alertBox.append(row);
      }
      frag.append(alertBox);
    }

    // 3-Column Hero: Total Cost | Local & Electricity | Cloud & Tokens
    const hero = el('div', null, 'hero-grid');
    hero.append(
      this._buildTotalCostCard(hass, active, other),
      this._buildLocalCard(hass, active),
      this._buildCloudCard(hass, active),
    );
    frag.append(hero);

    // 2-Column Trends: Cost (Local + Cloud) | Latency (Local + Cloud)
    frag.append(this._buildTrendsSection(hass, active));

    // 2-Column Detailed Breakdowns: Today vs Month Table | Models + Pricing
    const lower = el('div', null, 'two-col');
    lower.append(
      this._buildBreakdownTable(today, month),
      this._buildModelsAndPricingPanel(hass, active, isAdmin),
    );
    frag.append(lower);

    this._cardEl.replaceChildren(frag);
  }
}

if (!customElements.get('local-first-ai-gateway-statistics')) {
  customElements.define('local-first-ai-gateway-statistics', GatewayStatisticsCard);
}
window.customCards = window.customCards || [];
if (!window.customCards.some((c) => c.type === 'local-first-ai-gateway-statistics')) {
  window.customCards.push({
    type: 'local-first-ai-gateway-statistics',
    name: 'AI Gateway Statistics & Costs',
    description: 'Combined local electricity and cloud API costs, usage breakdowns, 24h/7d trends, budgets, and effective model pricing',
  });
}
