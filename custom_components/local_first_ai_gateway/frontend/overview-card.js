/* Unified navigation header, live pipeline overview, VRAM switcher, power/update controls,
 * diagnostics drawer, and interactive queue monitor. Pure DOM rendering (no innerHTML). */
const DOMAIN = 'local_first_ai_gateway';
const PFX = 'local_first_ai_gateway_';

const NAV_TABS = [
  { path: 'ai-gateway', label: 'Overview' },
  { path: 'ai-gateway-queue', label: 'Queue' },
  { path: 'ai-gateway-history', label: 'History' },
  { path: 'ai-gateway-statistics', label: 'Statistics' },
  { path: 'ai-gateway-configuration', label: 'Configuration' },
  { path: 'ai-gateway-models', label: 'Models' },
];

const el = (tag, text, cls) => {
  const n = document.createElement(tag);
  if (text !== undefined && text !== null) n.textContent = String(text);
  if (cls) n.className = cls;
  return n;
};

// Existing HA installations retain their registered IDs when the friendly name changes.
const previousAudioIds = new Map([
  [`binary_sensor.${PFX}audio_voxlock_active`, `binary_sensor.${PFX}audio_gpu_tse_active`],
  [`sensor.${PFX}electricity_status`, `sensor.${PFX}local_electricity_tracking`],
]);
function registeredId(hass, eid) {
  const prior = previousAudioIds.get(eid);
  return prior && !hass?.states?.[eid] && hass?.states?.[prior] ? prior : eid;
}
const stObj = (hass, eid) => hass?.states?.[registeredId(hass, eid)] || null;
const stVal = (hass, eid) => stObj(hass, eid)?.state;
const stAttr = (hass, eid, attr) => stObj(hass, eid)?.attributes?.[attr];
const numVal = (hass, eid) => {
  const v = Number(stVal(hass, eid));
  return Number.isFinite(v) ? v : null;
};
const isOn = (hass, eid) => stVal(hass, eid) === 'on';

const fmtGib = (bytes) => (typeof bytes === 'number' && Number.isFinite(bytes) ? `${(bytes / 1073741824).toFixed(2)} GiB` : null);

const fmtCost = (hass, eid, currency) => {
  const v = numVal(hass, eid);
  if (v === null) return '—';
  const c = String(currency || 'USD').toUpperCase();
  const sym = c === 'EUR' ? '€' : c === 'USD' ? '$' : c === 'GBP' ? '£' : `${c} `;
  if (v === 0) return `${sym}0.00`;
  if (Math.abs(v) < 0.01) return `${sym}${v.toFixed(4)}`;
  return `${sym}${v.toFixed(2)}`;
};

const fmtVal = (hass, eid) => {
  const o = stObj(hass, eid);
  if (!o) return '—';
  if (o.state === 'unknown' || o.state === 'unavailable') return '—';
  const u = o.attributes?.unit_of_measurement;
  const n = Number(o.state);
  if (Number.isFinite(n) && o.state.trim() !== '') {
    if (u === 'EUR' || u === 'USD') {
      const sym = u === 'EUR' ? '€' : '$';
      return Math.abs(n) > 0 && Math.abs(n) < 0.01 ? `${sym}${n.toFixed(4)}` : `${sym}${n.toFixed(2)}`;
    }
    if (u === 'MiB') return `${(n / 1024).toFixed(2)} GiB`;
    if (u === '%' || u === 'ms') return `${Math.round(n)} ${u}`;
    if (u === 's') return `${Number.isInteger(n) ? n : n.toFixed(1)} s`;
    if (!Number.isInteger(n)) return u ? `${n.toFixed(2)} ${u}` : n.toFixed(4);
    return u ? `${n} ${u}` : String(n);
  }
  return u ? `${o.state} ${u}` : String(o.state);
};

const fireMoreInfo = (node, entityId) => {
  if (!entityId) return;
  node.dispatchEvent(new CustomEvent('hass-more-info', { bubbles: true, composed: true, detail: { entityId: registeredId(node._hass, entityId) } }));
};

const navigateView = (targetPath) => {
  const cur = window.location.pathname || '/lovelace/ai-gateway';
  const parts = cur.split('/').filter(Boolean);
  const base = parts.length >= 2 ? '/' + parts.slice(0, -1).join('/') : parts.length === 1 ? '/' + parts[0] : '/lovelace';
  const next = `${base}/${targetPath}`;
  if (next !== cur) {
    window.history.pushState(null, '', next);
    window.dispatchEvent(new Event('location-changed', { bubbles: true, composed: true }));
  }
};

const NAV_STYLE = `
  :host { display: block; width: 100%; }
  ha-card {
    padding: 12px 16px;
    border-radius: var(--ha-card-border-radius, 14px);
    background: var(--ha-card-background, var(--card-background-color, #fff));
    color: var(--primary-text-color);
    box-sizing: border-box;
  }
  .nav-wrap {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between;
    gap: 10px 16px;
  }
  .nav-left { display: flex; flex-wrap: wrap; align-items: center; gap: 8px 10px; min-width: 0; }
  .nav-title { margin: 0; font-size: 1.12rem; font-weight: 600; letter-spacing: -0.01em; white-space: nowrap; }
  .nav-pill {
    display: inline-flex; align-items: center; gap: 6px; padding: 3px 10px;
    border-radius: 999px; font-size: 0.76rem; font-weight: 600;
    background: var(--secondary-background-color); border: 1px solid var(--divider-color);
    color: var(--primary-text-color); white-space: nowrap; cursor: pointer;
    transition: border-color 0.15s ease, filter 0.15s ease;
  }
  .nav-pill:hover { filter: brightness(1.05); }
  .nav-pill:focus-visible, .nav-tab:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
  .nav-pill.ok { border-color: color-mix(in srgb, var(--success-color, #43a047) 45%, transparent); background: color-mix(in srgb, var(--success-color, #43a047) 14%, transparent); color: var(--success-color, #4caf50); }
  .nav-pill.warn { border-color: color-mix(in srgb, var(--warning-color, #fb8c00) 45%, transparent); background: color-mix(in srgb, var(--warning-color, #fb8c00) 14%, transparent); color: var(--warning-color, #ffa726); }
  .nav-pill.err { border-color: color-mix(in srgb, var(--error-color, #e53935) 45%, transparent); background: color-mix(in srgb, var(--error-color, #e53935) 14%, transparent); color: var(--error-color, #ef5350); }
  .nav-dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; }
  .nav-ver { font-size: 0.74rem; color: var(--secondary-text-color); white-space: nowrap; font-variant-numeric: tabular-nums; }
  .nav-tabs {
    display: flex; flex-wrap: nowrap; gap: 4px; padding: 3px;
    background: var(--secondary-background-color); border-radius: 10px;
    border: 1px solid color-mix(in srgb, var(--divider-color) 70%, transparent);
    overflow-x: auto; max-width: 100%; box-sizing: border-box;
    scrollbar-width: none; -webkit-overflow-scrolling: touch;
    scroll-snap-type: x proximity;
  }
  .nav-tabs::-webkit-scrollbar { display: none; }
  .nav-tab {
    display: inline-flex; align-items: center; justify-content: center; gap: 6px;
    border: none; background: transparent;
    color: var(--secondary-text-color); font: inherit; font-size: 0.82rem; font-weight: 500;
    padding: 7px 13px; min-height: 34px; border-radius: 7px; cursor: pointer; white-space: nowrap;
    flex: 0 0 auto; scroll-snap-align: center;
    transition: background 0.15s ease, color 0.15s ease;
  }
  .nav-tab:hover { color: var(--primary-text-color); }
  .nav-tab.active {
    background: var(--primary-color); color: var(--text-primary-color, #fff); font-weight: 600;
    box-shadow: 0 1px 2px rgba(0, 0, 0, 0.14);
  }
  .nav-count {
    font-size: 0.7rem; font-weight: 700; padding: 1px 6px; border-radius: 999px;
    background: color-mix(in srgb, var(--primary-color) 20%, transparent); color: var(--primary-color);
    font-variant-numeric: tabular-nums;
  }
  .nav-tab.active .nav-count { background: rgba(255,255,255,0.22); color: inherit; }
  @media (max-width: 680px) {
    ha-card { padding: 10px 12px; }
    .nav-wrap { gap: 8px; }
    .nav-tabs { width: 100%; }
    .nav-tab { padding: 8px 12px; min-height: 36px; }
  }
  @media (prefers-reduced-motion: reduce) {
    .nav-pill, .nav-tab { transition: none; }
  }
`;

const SHARED_STYLE = `
  :host { display: block; width: 100%; }
  ha-card {
    padding: 18px 20px;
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
  .pill.ok { border-color: color-mix(in srgb, var(--success-color, #43a047) 45%, transparent); background: color-mix(in srgb, var(--success-color, #43a047) 14%, transparent); color: var(--success-color, #4caf50); }
  .pill.warn { border-color: color-mix(in srgb, var(--warning-color, #fb8c00) 45%, transparent); background: color-mix(in srgb, var(--warning-color, #fb8c00) 14%, transparent); color: var(--warning-color, #ffa726); }
  .pill.err { border-color: color-mix(in srgb, var(--error-color, #e53935) 45%, transparent); background: color-mix(in srgb, var(--error-color, #e53935) 14%, transparent); color: var(--error-color, #ef5350); }
  .pill.info { border-color: color-mix(in srgb, var(--primary-color, #03a9f4) 45%, transparent); background: color-mix(in srgb, var(--primary-color, #03a9f4) 14%, transparent); color: var(--primary-color, #29b6f6); }
  .dot { width: 7px; height: 7px; border-radius: 50%; background: currentColor; display: inline-block; flex: none; }
  .dot.pulse { animation: lfag-pulse 1.6s ease-in-out infinite; }
  @keyframes lfag-pulse { 0%, 100% { opacity: 1; transform: scale(1); } 50% { opacity: 0.4; transform: scale(0.85); } }
  .checks { display: grid; gap: 6px; margin-bottom: 14px; }
  .alert.ok { border-color: color-mix(in srgb, var(--success-color, #43a047) 45%, transparent); background: color-mix(in srgb, var(--success-color, #43a047) 10%, transparent); }
  .checks .alert { flex-wrap: wrap; overflow-wrap: anywhere; }
  .alerts { display: flex; flex-direction: column; gap: 8px; margin-bottom: 14px; }
  .alert {
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px 10px;
    padding: 10px 14px; border-radius: 10px; font-size: 0.85rem; line-height: 1.4;
    border: 1px solid var(--divider-color); background: var(--secondary-background-color);
  }
  .alert.warn { border-color: color-mix(in srgb, var(--warning-color, #fb8c00) 50%, transparent); background: color-mix(in srgb, var(--warning-color, #fb8c00) 11%, transparent); }
  .alert.err { border-color: color-mix(in srgb, var(--error-color, #e53935) 50%, transparent); background: color-mix(in srgb, var(--error-color, #e53935) 11%, transparent); }
  .alert.info { border-color: color-mix(in srgb, var(--primary-color, #03a9f4) 50%, transparent); background: color-mix(in srgb, var(--primary-color, #03a9f4) 11%, transparent); }
  .flow {
    display: grid; grid-template-columns: minmax(0, 1fr) auto minmax(0, 1fr) auto minmax(0, 1fr);
    align-items: stretch; gap: 10px; margin-bottom: 12px;
  }
  .flow-arrow {
    display: flex; align-items: center; justify-content: center;
    color: var(--secondary-text-color); opacity: 0.45; font-size: 1.25rem; font-weight: 600;
    user-select: none;
  }
  @media (max-width: 860px) {
    .flow { grid-template-columns: 1fr; }
    .flow-arrow { display: none; }
  }
  .stage {
    border: 1px solid color-mix(in srgb, var(--divider-color) 85%, transparent); border-radius: 12px;
    padding: 13px 15px; background: color-mix(in srgb, var(--secondary-background-color) 36%, var(--ha-card-background, var(--card-background-color, #fff)));
    display: flex; flex-direction: column; gap: 8px; min-width: 0;
  }
  .stage.active { border-color: var(--primary-color); box-shadow: 0 0 0 1px color-mix(in srgb, var(--primary-color) 30%, transparent); }
  .stage.blocked { border-color: var(--warning-color, #fb8c00); }
  .stage-top { display: flex; align-items: center; justify-content: space-between; gap: 8px; flex-wrap: wrap; }
  .stage-label { font-size: 0.72rem; text-transform: uppercase; letter-spacing: 0.06em; color: var(--secondary-text-color); font-weight: 600; white-space: nowrap; }
  .stage-main { font-size: 1.02rem; font-weight: 600; line-height: 1.3; overflow-wrap: anywhere; font-variant-numeric: tabular-nums; }
  .stage-main.truncate { white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
  .stage-meta {
    display: flex; flex-wrap: wrap; align-items: center; gap: 5px 12px; font-size: 0.8rem;
    color: var(--secondary-text-color); margin-top: auto; font-variant-numeric: tabular-nums;
  }
  .meta-item { display: inline-flex; align-items: center; gap: 5px; white-space: nowrap; }
  .mini-dot { width: 6px; height: 6px; border-radius: 50%; flex: none; background: var(--secondary-text-color); opacity: 0.55; }
  .mini-dot.ok { background: var(--success-color, #43a047); opacity: 1; }
  .mini-dot.warn { background: var(--warning-color, #fb8c00); opacity: 1; }
  .resources-box {
    border: 1px solid color-mix(in srgb, var(--divider-color) 85%, transparent); border-radius: 12px;
    padding: 13px 15px; margin-bottom: 12px;
    background: color-mix(in srgb, var(--secondary-background-color) 28%, var(--ha-card-background, var(--card-background-color, #fff)));
    display: flex; flex-direction: column; gap: 10px; min-width: 0;
  }
  .res-grid {
    display: grid; grid-template-columns: repeat(auto-fit, minmax(min(100%, 240px), 1fr));
    gap: 10px;
  }
  .res-card {
    border: 1px solid color-mix(in srgb, var(--divider-color) 70%, transparent); border-radius: 10px;
    padding: 10px 12px;
    background: color-mix(in srgb, var(--ha-card-background, var(--card-background-color, #fff)) 65%, var(--secondary-background-color));
    display: flex; flex-direction: column; gap: 7px; min-width: 0;
  }
  .res-top { display: flex; align-items: baseline; justify-content: space-between; gap: 8px; }
  .res-title { font-size: 0.72rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--secondary-text-color); white-space: nowrap; }
  .res-val { display: inline-flex; align-items: baseline; gap: 6px; font-size: 0.84rem; font-weight: 600; color: var(--primary-text-color); font-variant-numeric: tabular-nums; white-space: nowrap; }
  .res-pct { font-size: 0.74rem; font-weight: 500; color: var(--secondary-text-color); }
  .meter { display: flex; flex-direction: column; gap: 5px; }
  .meter-lbl {
    display: flex; align-items: baseline; justify-content: space-between; gap: 10px;
    font-size: 0.78rem; color: var(--secondary-text-color);
  }
  .meter-lbl span:last-child { white-space: nowrap; font-variant-numeric: tabular-nums; color: var(--primary-text-color); font-weight: 500; }
  .bar { height: 7px; border-radius: 999px; background: color-mix(in srgb, var(--divider-color) 85%, transparent); overflow: hidden; display: flex; }
  .bar.res-bar { height: 8px; }
  .bar-seg { height: 100%; transition: width 0.25s ease; }
  .bar-seg.local { background: var(--success-color, #43a047); }
  .bar-seg.cloud { background: var(--primary-color, #03a9f4); }
  .bar-seg.ext { background: var(--warning-color, #fb8c00); }
  .bar-seg.unid { background: var(--error-color, #e53935); }
  .bar-seg.vram { background: linear-gradient(90deg, var(--primary-color, #03a9f4), var(--accent-color, #ff9800)); }
  .bar-seg.ram { background: linear-gradient(90deg, var(--info-color, #26a69a), var(--primary-color, #03a9f4)); }
  .bar-seg.mem-llm { background: var(--primary-color, #03a9f4); }
  .bar-seg.mem-audio { background: #ab47bc; }
  .bar-seg.mem-agent { background: var(--success-color, #43a047); }
  .bar-seg.mem-other { background: color-mix(in srgb, var(--secondary-text-color, #78909c) 65%, transparent); }
  .mem-legend {
    display: flex; flex-wrap: wrap; gap: 4px 10px; font-size: 0.73rem;
    color: var(--secondary-text-color); font-variant-numeric: tabular-nums;
  }
  .mem-legend-item { display: inline-flex; align-items: center; gap: 4px; white-space: nowrap; }
  .mem-dot { width: 7px; height: 7px; border-radius: 50%; flex-shrink: 0; }
  .mem-dot.mem-llm { background: var(--primary-color, #03a9f4); }
  .mem-dot.mem-audio { background: #ab47bc; }
  .mem-dot.mem-agent { background: var(--success-color, #43a047); }
  .mem-dot.mem-other { background: color-mix(in srgb, var(--secondary-text-color, #78909c) 65%, transparent); }
  .mem-dot.local { background: var(--success-color, #43a047); }
  .mem-dot.ext { background: var(--warning-color, #fb8c00); }
  .mem-dot.unid { background: var(--error-color, #e53935); }
  .controls-grid {
    display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; margin-bottom: 12px;
  }
  @media (max-width: 820px) { .controls-grid { grid-template-columns: 1fr; } }
  .section-box {
    border: 1px solid color-mix(in srgb, var(--divider-color) 85%, transparent); border-radius: 12px; padding: 14px 16px;
    background: color-mix(in srgb, var(--secondary-background-color) 28%, var(--ha-card-background, var(--card-background-color, #fff)));
    display: flex; flex-direction: column; gap: 10px; min-width: 0;
  }
  .section-hdr { display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 8px; }
  .section-title { font-size: 0.9rem; font-weight: 600; color: var(--primary-text-color); }
  .sub-group { display: flex; flex-direction: column; gap: 6px; }
  .sub-group + .sub-group { padding-top: 8px; border-top: 1px solid color-mix(in srgb, var(--divider-color) 65%, transparent); }
  .sub-lbl { font-size: 0.71rem; font-weight: 600; text-transform: uppercase; letter-spacing: 0.05em; color: var(--secondary-text-color); }
  .muted { color: var(--secondary-text-color); font-size: 0.8rem; }
  .chip-row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  .model-grid {
    display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 210px), 1fr));
    grid-auto-flow: dense; gap: 7px;
  }
  .btn.model-row {
    width: 100%; justify-content: space-between; align-items: center; gap: 8px;
    padding: 7px 11px; text-align: left; min-width: 0;
  }
  .btn.model-row--wide { grid-column: 1 / -1; }
  .model-name-wrap { display: inline-flex; align-items: center; gap: 7px; min-width: 0; flex: 1 1 auto; }
  .model-name { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; font-size: 0.81rem; }
  .model-tag {
    flex: none; font-size: 0.71rem; font-weight: 600; padding: 2px 7px; border-radius: 999px;
    background: color-mix(in srgb, var(--divider-color) 55%, transparent); color: var(--secondary-text-color);
    font-variant-numeric: tabular-nums; white-space: nowrap;
  }
  .btn.model-row:hover:not(:disabled) .model-tag { color: var(--primary-color); background: color-mix(in srgb, var(--primary-color) 14%, transparent); }
  .btn.model-loaded .model-tag { color: var(--success-color, #4caf50); background: color-mix(in srgb, var(--success-color, #43a047) 16%, transparent); }
  .btn.model-loaded .dot { background: var(--success-color, #4caf50); }
  .btn {
    display: inline-flex; align-items: center; justify-content: center; gap: 6px;
    font: inherit; font-size: 0.82rem; font-weight: 500;
    color: var(--primary-text-color); background: var(--secondary-background-color);
    border: 1px solid var(--divider-color); border-radius: 8px; padding: 7px 12px; min-height: 34px; cursor: pointer;
    transition: background 0.15s ease, border-color 0.15s ease, color 0.15s ease;
    box-sizing: border-box; max-width: 100%;
  }
  .btn:hover:not(:disabled) { border-color: var(--primary-color); }
  .btn:focus-visible, .diag-tab:focus-visible, details.diag summary:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
  .btn:disabled { opacity: 0.45; cursor: default; }
  .btn.primary { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: var(--primary-color); }
  .btn.danger { color: var(--error-color, #ef5350); border-color: color-mix(in srgb, var(--error-color, #e53935) 40%, transparent); }
  .btn.danger:hover:not(:disabled) { border-color: var(--error-color, #e53935); background: color-mix(in srgb, var(--error-color, #e53935) 10%, transparent); }
  .btn.model-loaded { border-color: color-mix(in srgb, var(--success-color, #43a047) 55%, transparent); background: color-mix(in srgb, var(--success-color, #43a047) 12%, transparent); }
  .btn.active-prio { border-color: var(--primary-color); background: color-mix(in srgb, var(--primary-color) 16%, transparent); color: var(--primary-color); font-weight: 600; }
  .btn.sm { padding: 5px 10px; font-size: 0.77rem; min-height: 30px; }
  .actions-bar { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  .status-line { font-size: 0.8rem; color: var(--secondary-text-color); min-height: 1.1em; }
  details.diag {
    border: 1px solid color-mix(in srgb, var(--divider-color) 85%, transparent); border-radius: 12px; padding: 12px 16px;
    background: color-mix(in srgb, var(--secondary-background-color) 32%, transparent);
  }
  details.diag summary {
    cursor: pointer; font-size: 0.88rem; font-weight: 600; list-style: none;
    display: flex; align-items: center; justify-content: space-between; gap: 8px; user-select: none;
    border-radius: 6px;
  }
  details.diag summary::-webkit-details-marker { display: none; }
  .diag-toggle { font-size: 0.8rem; font-weight: 500; color: var(--secondary-text-color); display: inline-flex; align-items: center; gap: 5px; }
  .diag-toggle::before { content: 'Expand details'; }
  details.diag[open] .diag-toggle::before { content: 'Hide details'; }
  .diag-toggle::after { content: '▸'; display: inline-block; transition: transform 0.15s ease; }
  details.diag[open] .diag-toggle::after { transform: rotate(90deg); }
  .diag-tabs {
    display: flex; flex-wrap: nowrap; gap: 6px; margin: 12px 0;
    overflow-x: auto; scrollbar-width: none; -webkit-overflow-scrolling: touch;
  }
  .diag-tabs::-webkit-scrollbar { display: none; }
  .diag-tab {
    font: inherit; font-size: 0.78rem; padding: 6px 12px; min-height: 32px; border-radius: 999px; cursor: pointer;
    border: 1px solid var(--divider-color); background: transparent; color: var(--secondary-text-color);
    white-space: nowrap; flex: 0 0 auto; transition: background 0.15s ease, color 0.15s ease, border-color 0.15s ease;
  }
  .diag-tab:hover { color: var(--primary-text-color); border-color: var(--primary-color); }
  .diag-tab.active { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: var(--primary-color); font-weight: 600; }
  .kv-grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(min(100%, 240px), 1fr)); gap: 4px 16px; }
  .kv {
    display: flex; justify-content: space-between; align-items: baseline; gap: 10px;
    padding: 7px 8px; border-radius: 6px; font-size: 0.82rem; cursor: pointer;
    border-bottom: 1px solid color-mix(in srgb, var(--divider-color) 55%, transparent);
    min-width: 0;
  }
  .kv:hover { background: var(--secondary-background-color); }
  .kv-k { color: var(--secondary-text-color); overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .kv-v { font-weight: 500; text-align: right; overflow-wrap: anywhere; max-width: 58%; font-family: var(--code-font-family, monospace); font-size: 0.78rem; font-variant-numeric: tabular-nums; }
  .live-timeline { margin: 4px 0 12px; font-size: .84rem; overflow-wrap: anywhere; }
  .lane-label { margin: 8px 0 4px; display: flex; justify-content: space-between; gap: 6px; }
  .lane-label span:last-child { white-space: nowrap; font-variant-numeric: tabular-nums; }
  .live-track { height: 9px; border-radius: 4px; background: var(--secondary-background-color, #eee); overflow: hidden; }
  .live-track div { height: 100%; border-radius: 4px; background: var(--success-color, #329464); }
  .live-track .cloud { background: #9167de; }
  .live-track .waiting { background: var(--warning-color, #ec9c2c); }
  .q-grid { display: grid; grid-template-columns: minmax(260px, 1fr) minmax(300px, 1.35fr); gap: 14px; }
  @media (max-width: 760px) { .q-grid { grid-template-columns: 1fr; } }
  .q-list { display: flex; flex-direction: column; gap: 8px; }
  .q-item {
    border: 1px solid color-mix(in srgb, var(--divider-color) 85%, transparent); border-radius: 10px; padding: 10px 12px;
    display: flex; flex-wrap: wrap; align-items: center; justify-content: space-between; gap: 10px;
    background: color-mix(in srgb, var(--secondary-background-color) 42%, transparent);
  }
  .q-meta { display: flex; flex-direction: column; gap: 3px; min-width: 0; flex: 1 1 180px; }
  .q-id { font-family: var(--code-font-family, monospace); font-size: 0.72rem; color: var(--secondary-text-color); overflow-wrap: anywhere; }
  @media (max-width: 600px) {
    ha-card { padding: 14px; }
    .stage, .section-box, .resources-box { padding: 12px; }
    .btn { min-height: 38px; }
    .btn.sm { min-height: 34px; }
    .q-item .actions-bar { width: 100%; }
    .q-item .actions-bar .btn { flex: 1 1 auto; }
  }
  @media (prefers-reduced-motion: reduce) {
    .dot.pulse { animation: none; }
    .bar-seg, .btn, .diag-toggle::after, .diag-tab { transition: none; }
  }
`;

const DEFAULT_DIAG_GROUPS = {
  runner: [
    ['Connected', `binary_sensor.${PFX}connected`],
    ['Ollama reachable', `binary_sensor.${PFX}ollama_reachable`],
    ['Local model ready', `binary_sensor.${PFX}local_model_ready`],
    ['Active', `binary_sensor.${PFX}active`],
    ['Execution route', `sensor.${PFX}execution_route`],
    ['Warmup stage', `sensor.${PFX}warmup_stage`],
    ['Loaded context', `sensor.${PFX}runner_loaded_context`],
    ['Requested context', `sensor.${PFX}runner_requested_context`],
    ['Preparation loads', `sensor.${PFX}runner_preparation_loads`],
    ['Cancellation evidence', `sensor.${PFX}runner_cancellation_evidence`],
    ['Voice sessions', `sensor.${PFX}voice_session_count`],
    ['Voice hold remaining', `sensor.${PFX}voice_hold_remaining_seconds`],
    ['Voice prep state', `sensor.${PFX}voice_preparation_state`],
    ['Voice runs total', `sensor.${PFX}voice_runs_total`],
    ['Voice p50 gateway ms', `sensor.${PFX}voice_p50_gateway_ms`],
    ['Voice p95 gateway ms', `sensor.${PFX}voice_p95_gateway_ms`],
    ['Audio VoxLock active', `binary_sensor.${PFX}audio_voxlock_active`],
    ['Audio last endpoint reason', `sensor.${PFX}audio_last_endpoint_reason`],
    ['Audio last endpoint latency', `sensor.${PFX}audio_last_endpoint_latency_ms`],
    ['Config revision', `sensor.${PFX}configuration_revision`],
    ['Providers', `sensor.${PFX}providers`],
    ['Cloud models', `sensor.${PFX}cloud_models`],
  ],
  agent: [
    ['Agent configured', `binary_sensor.${PFX}agent_configured`],
    ['Agent online', `binary_sensor.${PFX}agent_online`],
    ['Agent Ollama reachable', `binary_sensor.${PFX}agent_ollama_reachable`],
    ['Agent protocol', `sensor.${PFX}agent_protocol_version`],
    ['Protocol compatibility', `sensor.${PFX}agent_protocol_compatibility`],
    ['Last seen', `sensor.${PFX}agent_last_seen_seconds`],
    ['Wake claimed', `binary_sensor.${PFX}wake_claimed`],
    ['Safe to restore', `binary_sensor.${PFX}safe_to_restore`],
    ['Agent raw safe', `binary_sensor.${PFX}agent_raw_safe_to_restore`],
    ['Inhibition active', `binary_sensor.${PFX}inhibition_active`],
    ['Power transition pending', `binary_sensor.${PFX}power_transition_pending`],
    ['Previous state', `sensor.${PFX}power_previous_state`],
    ['Last power action', `sensor.${PFX}power_last_action`],
    ['Restore eligible action', `sensor.${PFX}power_restore_eligible_action`],
    ['Restore countdown', `sensor.${PFX}power_restore_countdown_seconds`],
    ['Restore block reason', `sensor.${PFX}power_restore_block_reason`],
    ['Manual block reason', `sensor.${PFX}power_manual_block_reason`],
    ['Manual restore requested', `binary_sensor.${PFX}manual_restore_requested`],
    ['Ownership state', `sensor.${PFX}power_ownership_state`],
    ['Ownership reason', `sensor.${PFX}power_ownership_reason`],
    ['Agent safety state', `sensor.${PFX}agent_safety_state`],
    ['Agent safety reason', `sensor.${PFX}agent_safety_reason`],
    ['Observed idle', `sensor.${PFX}power_observed_idle_seconds`],
    ['Wake ID', `sensor.${PFX}power_wake_id`],
    ['Transition ID', `sensor.${PFX}power_transition_id`],
  ],
  releases: [
    ['System health', `sensor.${PFX}system_health`],
    ['Linux installed', `sensor.${PFX}installed_version`],
    ['Linux available', `sensor.${PFX}available_version`],
    ['Linux failed', `sensor.${PFX}failed_version`],
    ['Linux update state', `sensor.${PFX}update_state`],
    ['Linux last check', `sensor.${PFX}last_update_check`],
    ['Linux last verified', `sensor.${PFX}linux_last_verified_version`],
    ['Linux cert expiry', `sensor.${PFX}linux_certificate_expiry`],
    ['Linux cert SHA-256', `sensor.${PFX}linux_certificate_fingerprint`],
    ['Windows installed', `sensor.${PFX}windows_installed_version`],
    ['Windows target', `sensor.${PFX}windows_target_version`],
    ['Windows update state', `sensor.${PFX}windows_update_state`],
    ['Windows update active', `binary_sensor.${PFX}windows_update_active`],
    ['Windows updater runtime', `sensor.${PFX}windows_updater_runtime_version`],
    ['Windows failure stage', `sensor.${PFX}windows_failure_stage`],
    ['Windows last check', `sensor.${PFX}windows_last_update_check`],
    ['Windows last verified', `sensor.${PFX}windows_last_verified_version`],
    ['Windows cert expiry', `sensor.${PFX}windows_certificate_expiry`],
    ['Windows cert SHA-256', `sensor.${PFX}windows_certificate_fingerprint`],
    ['HA integration version', `sensor.${PFX}ha_integration_version`],
    ['Update check requested', `binary_sensor.${PFX}update_check_requested`],
    ['Update security events', `sensor.${PFX}update_security_events`],
    ['Maintenance active', `binary_sensor.${PFX}maintenance_active`],
    ['Maintenance remaining', `sensor.${PFX}maintenance_remaining_seconds`],
    ['Deployment active', `binary_sensor.${PFX}deployment_active`],
  ],
};

class GatewayNavCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this.config = {};
    this.lastFingerprint = '';
    this._styleEl = el('style', NAV_STYLE);
    this._cardEl = el('ha-card');
  }

  setConfig(config) {
    this.config = { ...config };
    this.lastFingerprint = '';
    if (this.isConnected && this._hass) this.render(true);
  }

  set hass(value) {
    this._hass = value;
    if (this.isConnected) this.render(false);
  }

  connectedCallback() {
    if (!this._styleEl.isConnected) this.shadowRoot.replaceChildren(this._styleEl, this._cardEl);
    if (this._hass) this.render(true);
  }

  disconnectedCallback() {
    this.lastFingerprint = '';
    this._cardEl.replaceChildren();
  }

  getCardSize() {
    return 1;
  }

  getGridOptions() {
    return { columns: 'full', rows: 'auto' };
  }

  static getStubConfig() {
    return { title: 'AI Gateway', active_path: 'ai-gateway' };
  }

  _fingerprint() {
    const h = this._hass;
    if (!h) return '';
    return [
      this.config.active_path || '',
      this.config.title || '',
      stVal(h, `binary_sensor.${PFX}connected`),
      stVal(h, `sensor.${PFX}system_health`),
      stVal(h, `sensor.${PFX}desktop_protection_state`),
      stVal(h, `sensor.${PFX}installed_version`),
      stVal(h, `sensor.${PFX}ha_integration_version`),
      stVal(h, `sensor.${PFX}queue`),
      stVal(h, `sensor.${PFX}cloud_active`),
      stVal(h, `sensor.${PFX}deferred_waiting`),
    ].join('|');
  }

  render(force = false) {
    const hass = this._hass;
    if (!hass) return;
    const fp = this._fingerprint();
    if (!force && fp === this.lastFingerprint) return;
    this.lastFingerprint = fp;
    if (!this._styleEl.isConnected) this.shadowRoot.replaceChildren(this._styleEl, this._cardEl);

    const wrap = el('div', null, 'nav-wrap');

    const left = el('div', null, 'nav-left');
    left.append(el('h2', this.config.title || 'AI Gateway', 'nav-title'));

    const connected = isOn(hass, `binary_sensor.${PFX}connected`);
    const health = stVal(hass, `sensor.${PFX}system_health`) || 'unknown';
    const prot = stVal(hass, `sensor.${PFX}desktop_protection_state`);
    const protBusy = ['external_busy', 'unidentified_busy', 'recovering'].includes(prot);
    const pillCls = !connected || health === 'error' || health === 'critical'
      ? 'err'
      : protBusy || health === 'degraded' || health === 'warning'
        ? 'warn'
        : 'ok';
    const pillText = !connected ? 'Disconnected' : protBusy ? 'GPU Protected' : `Health: ${health}`;
    const pill = el('button', null, `nav-pill ${pillCls}`);
    pill.type = 'button';
    pill.title = 'Open system health details';
    pill.append(el('span', null, 'nav-dot'), el('span', pillText));
    pill.addEventListener('click', () => fireMoreInfo(this, `sensor.${PFX}system_health`));
    left.append(pill);

    const ver = stVal(hass, `sensor.${PFX}installed_version`);
    const haVer = stVal(hass, `sensor.${PFX}ha_integration_version`);
    if (ver && ver !== 'unknown' && ver !== 'unavailable') {
      left.append(el('span', `${ver}${haVer && haVer !== 'unknown' ? ` · HA ${haVer}` : ''}`, 'nav-ver'));
    }
    wrap.append(left);

    const tabs = el('nav', null, 'nav-tabs');
    tabs.setAttribute('aria-label', 'AI Gateway views');
    const activePath = this.config.active_path || 'ai-gateway';
    const queueCount = (numVal(hass, `sensor.${PFX}queue`) ?? 0) + (numVal(hass, `sensor.${PFX}cloud_active`) ?? 0) + (numVal(hass, `sensor.${PFX}deferred_waiting`) ?? 0);
    let activeBtn = null;
    for (const t of NAV_TABS) {
      const isCurrent = t.path === activePath;
      const btn = el('button', null, `nav-tab${isCurrent ? ' active' : ''}`);
      btn.type = 'button';
      btn.setAttribute('aria-current', isCurrent ? 'page' : 'false');
      btn.append(el('span', t.label));
      if (t.path === 'ai-gateway-queue' && queueCount > 0) {
        btn.append(el('span', String(queueCount), 'nav-count'));
      }
      btn.addEventListener('click', () => navigateView(t.path));
      if (isCurrent) activeBtn = btn;
      tabs.append(btn);
    }
    wrap.append(tabs);

    this._cardEl.replaceChildren(wrap);
    if (activeBtn && tabs.scrollWidth > tabs.clientWidth) {
      activeBtn.scrollIntoView({ inline: 'center', block: 'nearest' });
    }
  }
}

class GatewayOverviewCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this.config = {};
    this.diagOpen = false;
    this.diagTab = 'runner';
    this.busy = false;
    this.statusMessage = '';
    this.lastFingerprint = '';
    this._styleEl = el('style', SHARED_STYLE);
    this._cardEl = el('ha-card');
  }

  setConfig(config) {
    this.config = { ...config };
    this.lastFingerprint = '';
    if (this.isConnected && this._hass) this.render(true);
  }

  set hass(value) {
    if (value.user?.id !== this._hass?.user?.id || !value.user?.is_admin) {
      this.checking = null;
      this.check = null;
    }
    this._hass = value;
    if (this.isConnected) this.render(false);
  }

  connectedCallback() {
    if (!this._styleEl.isConnected) this.shadowRoot.replaceChildren(this._styleEl, this._cardEl);
    if (this._hass) this.render(true);
  }

  disconnectedCallback() {
    this.lastFingerprint = '';
    this._cardEl.replaceChildren();
  }

  getCardSize() {
    return 6;
  }

  getGridOptions() {
    return { columns: 'full', rows: 'auto' };
  }

  static getStubConfig() {
    return { title: 'Live AI Pipeline' };
  }

  _watchedEntityIds() {
    const ids = new Set([
      `binary_sensor.${PFX}connected`,
      `binary_sensor.${PFX}ollama_reachable`,
      `binary_sensor.${PFX}local_model_ready`,
      `binary_sensor.${PFX}active`,
      `binary_sensor.${PFX}maintenance_active`,
      `binary_sensor.${PFX}deployment_active`,
      `binary_sensor.${PFX}cloud_daily_budget_reached`,
      `binary_sensor.${PFX}cloud_monthly_budget_reached`,
      `binary_sensor.${PFX}agent_online`,
      `binary_sensor.${PFX}agent_configured`,
      `switch.${PFX}cloud_enabled`,
      `switch.${PFX}inference_enabled`,
      `select.${PFX}currency`,
      `number.${PFX}cloud_daily_budget_cents`,
      `number.${PFX}cloud_monthly_budget_cents`,
      `sensor.${PFX}cloud_month_known_cost_usd`,
      `sensor.${PFX}cloud_month_known_cost_eur`,
      `sensor.${PFX}system_health`,
      `sensor.${PFX}queue`,
      `sensor.${PFX}queue_capacity`,
      `sensor.${PFX}cloud_active`,
      `sensor.${PFX}execution_route`,
      `sensor.${PFX}warmup_stage`,
      `sensor.${PFX}loaded_local_models`,
      `sensor.${PFX}runner_loaded_context`,
      `sensor.${PFX}desktop_protection_state`,
      `sensor.${PFX}external_gpu_utilization_percent`,
      `sensor.${PFX}managed_ollama_gpu_utilization_percent`,
      `sensor.${PFX}unidentified_gpu_utilization_percent`,
      `sensor.${PFX}pool_vram_free_mib`,
      `sensor.${PFX}pool_ram_free_mib`,
      `sensor.${PFX}gaming_eviction_state`,
      `sensor.${PFX}local_month_successes`,
      `sensor.${PFX}cloud_month_successes`,
      `sensor.${PFX}local_today_successes`,
      `sensor.${PFX}cloud_today_successes`,
      `sensor.${PFX}cloud_today_known_cost_usd`,
      `sensor.${PFX}cloud_today_known_cost_eur`,
      `sensor.${PFX}cloud_today_unknown_cost`,
      `sensor.${PFX}electricity_status`,
      `sensor.${PFX}local_today_total_electricity_cost`,
      `sensor.${PFX}local_today_total_kwh`,
      `sensor.${PFX}deferred_waiting`,
      `sensor.${PFX}voice_session_count`,
      `sensor.${PFX}voice_hold_remaining_seconds`,
      `sensor.${PFX}voice_preparation_state`,
      `sensor.${PFX}voice_p50_gateway_ms`,
      `binary_sensor.${PFX}audio_voxlock_active`,
      `sensor.${PFX}audio_last_endpoint_reason`,
      `sensor.${PFX}audio_last_endpoint_latency_ms`,
      `sensor.${PFX}power_manual_block_reason`,
      `sensor.${PFX}power_restore_eligible_action`,
      `sensor.${PFX}power_restore_countdown_seconds`,
      `sensor.${PFX}installed_version`,
      `sensor.${PFX}available_version`,
      `sensor.${PFX}update_state`,
      `sensor.${PFX}windows_update_state`,
      `sensor.${PFX}agent_protocol_compatibility`,
    ]);
    for (const rows of Object.values(DEFAULT_DIAG_GROUPS)) {
      for (const [, eid] of rows) ids.add(eid);
    }
    return [...ids];
  }

  _fingerprint() {
    const h = this._hass;
    if (!h) return '';
    const parts = [h.user?.id || '', h.user?.is_admin ? '1' : '0', this.diagOpen ? '1' : '0', this.diagTab, this.busy ? '1' : '0', this.statusMessage];
    for (const eid of this._watchedEntityIds()) {
      const o = stObj(h, eid);
      parts.push(o ? `${o.state}|${o.last_updated || ''}` : '-');
    }
    const loaded = stAttr(h, `sensor.${PFX}loaded_local_models`, 'loaded_models');
    const unloaded = stAttr(h, `sensor.${PFX}loaded_local_models`, 'unloaded_models');
    parts.push(JSON.stringify(loaded || []), JSON.stringify(unloaded || []));
    return parts.join(';');
  }

  async _runAction(label, fn, confirmText = null) {
    if (this.busy) return;
    if (!this._hass?.user?.is_admin) {
      this.statusMessage = 'Administrator access required.';
      this.render(true);
      return;
    }
    if (confirmText && !window.confirm(confirmText)) return;
    this.busy = true;
    this.statusMessage = `${label}…`;
    this.render(true);
    try {
      await fn();
      this.statusMessage = `${label} requested.`;
    } catch (e) {
      this.statusMessage = e?.message ? `${label} failed: ${e.message}` : `${label} failed.`;
    } finally {
      this.busy = false;
      this.render(true);
    }
  }

  _callService(domain, service, data = {}) {
    return this._hass.callService(domain, service, data);
  }

  async _checkHealth() {
    if (this.checking || !this._hass.user?.is_admin) return;
    const token = {};
    this.checking = token;
    this.check = null;
    this.render(true);
    try {
      const result = await this._hass.callWS({
        type: 'call_service', domain: DOMAIN, service: 'run_health_check', return_response: true,
        service_data: this.config.config_entry_id ? { config_entry_id: this.config.config_entry_id } : {},
      });
      if (this.checking !== token) return;
      if (typeof result?.response?.gateway !== 'boolean') throw Error('Missing check results.');
      this.check = { ...result.response, time: new Date().toLocaleTimeString() };
    } catch (e) {
      if (this.checking !== token) return;
      this.check = { error: e?.message || 'Check the Home Assistant integration and try again.' };
    }
    this.checking = null;
    this.render(true);
  }

  _healthHeaderAndResults(hass, isAdmin) {
    const frag = document.createDocumentFragment();
    const hdr = el('div', null, 'hdr');
    const titleWrap = el('div', null, 'hdr-title');
    titleWrap.append(el('h2', this.config.title || 'Live AI Pipeline'));

    const connected = stVal(hass, `binary_sensor.${PFX}connected`);
    const health = stVal(hass, `sensor.${PFX}system_health`);
    const labels = {
      ready: ['Healthy · Gateway ready', 'ok'],
      ok: ['Healthy · Gateway ready', 'ok'],
      local_standby: ['Standby · Desktop may be asleep', 'info'],
      degraded: ['Degraded · Review diagnostics', 'warn'],
      updating: ['Updating · Maintenance in progress', 'info'],
      version_skew: ['Attention · Agent and gateway versions differ', 'warn'],
    };
    const [statusText, pillKind] = connected === 'off'
      ? ['Error · Gateway offline', 'err']
      : connected === 'on'
        ? (labels[health] || ['Gateway connected · Health unknown', 'info'])
        : ['Gateway status unknown', ''];
    const pill = el('span', null, `pill ${pillKind}`);
    pill.append(el('span', null, `dot${isOn(hass, `binary_sensor.${PFX}active`) ? ' pulse' : ''}`), el('span', statusText));
    titleWrap.append(pill);
    hdr.append(titleWrap);

    if (isAdmin) {
      const actions = el('div', null, 'hdr-actions');
      const button = el('button', this.checking ? 'Checking…' : 'Run health check', 'btn sm');
      button.type = 'button';
      button.disabled = !!this.checking;
      button.addEventListener('click', () => this._checkHealth());
      actions.append(button);
      hdr.append(actions);
    }
    frag.append(hdr);

    const check = this.check;
    if (!isAdmin || !check) return frag;

    const list = el('div', null, 'checks');
    list.setAttribute('role', 'status');
    frag.append(list);
    if (check.error) {
      list.append(el('div', 'Check failed. ' + check.error, 'alert err'));
      return frag;
    }
    const header = el('div', null, 'alert info');
    header.append(el('span', 'Checked at ' + check.time + ' · No wake or inference request sent.'));
    const hide = el('button', 'Dismiss', 'btn sm');
    hide.type = 'button';
    hide.addEventListener('click', () => { this.check = null; this.render(true); });
    header.append(hide);
    list.append(header);
    const line = (kind, title, text, action, fn) => {
      const row = el('div', null, 'alert ' + kind);
      row.append(el('span', title + ' · ' + text));
      if (action) {
        const b = el('button', action, 'btn sm');
        b.type = 'button';
        b.disabled = this.busy;
        b.addEventListener('click', fn);
        row.append(b);
      }
      list.append(row);
    };
    const settings = key => () => navigateView('ai-gateway-configuration?setting=' + key);
    if (!check.gateway) line('err', 'Gateway', 'Status request failed. Check the integration URL and network.');
    else if (check.inference === false) line('warn', 'Gateway', 'Inference is paused.', 'Review inference', settings('inference_enabled'));
    else line('ok', 'Gateway', 'Reachable');
    if (check.ollama === true) line('ok', 'Ollama', 'Reachable');
    else if (check.ollama == null) line('warn', 'Ollama', 'Unknown until gateway status is available.');
    else if (check.agent_online) line('err', 'Ollama', 'Desktop online. Check that the Ollama service is running.');
    else line('info', 'Ollama', 'Unreachable. The desktop may be sleeping.', 'Wake now', () =>
      this._runAction('Wake desktop', () => this._callService(DOMAIN, 'desktop_power', { operation: 'wake', confirm: true }),
        'Wake the desktop? Manual wake is not automatically restored.'));
    if (check.missing) line('err', 'Model', 'Configured model missing.', 'Open models', () => navigateView('ai-gateway-models'));
    else if (check.protected) line('info', 'Model', 'Desktop protection is pausing local work.', 'Review protection', settings('desktop_protection_enabled'));
    else if (check.ready == null) line('warn', 'Model', 'Readiness unknown. Check queue connectivity.');
    else if (check.ready) line('ok', 'Model', 'Ready');
    else line('info', 'Model', 'Not ready. Check loading and local availability.', 'View queue', () => navigateView('ai-gateway-queue'));
    if (check.cloud == null) line('warn', 'Cloud', 'Could not read settings. Check management access.');
    else if (!check.cloud) line('info', 'Cloud', 'Disabled by configuration.');
    else if (check.cloud_ready) line('ok', 'Cloud', 'Models and keys configured. Provider connectivity untested.');
    else line('warn', 'Cloud', 'Check enabled models, provider keys and the local model.', 'Configuration', () => navigateView('ai-gateway-configuration'));
    if (check.incompatible) line('err', 'Windows agent', 'Incompatible protocol. Update the agent.');
    else if (check.agent_configured === false) line('info', 'Windows agent', 'Not configured.');
    else if (check.agent_online == null) line('warn', 'Windows agent', 'Connection status unknown.');
    else if (check.agent_online) line('ok', 'Windows agent', 'Online');
    else line(check.ollama ? 'warn' : 'info', 'Windows agent', 'Offline. Check the agent if the desktop is awake.');
    return frag;
  }

  _buildAlerts(hass, isAdmin) {
    const alerts = [];
    const connected = isOn(hass, `binary_sensor.${PFX}connected`);
    if (stObj(hass, `binary_sensor.${PFX}connected`) && !connected) {
      alerts.push({ kind: 'err', text: 'Gateway is unreachable from Home Assistant.' });
    }
    if (isOn(hass, `binary_sensor.${PFX}maintenance_active`)) {
      const rem = fmtVal(hass, `sensor.${PFX}maintenance_remaining_seconds`);
      alerts.push({
        kind: 'warn',
        text: `Maintenance mode active — new inference requests are draining (${rem} remaining).`,
        action: isAdmin ? { label: 'Resume inference', fn: () => this._runAction('Resume inference', () => this._callService('button', 'press', { entity_id: `button.${PFX}maintenance_stop` })) } : null,
      });
    }
    if (stVal(hass, `sensor.${PFX}agent_protocol_compatibility`) === 'incompatible') {
      alerts.push({ kind: 'err', text: 'Windows power agent protocol is incompatible with the gateway. Update the Windows agent.' });
    }
    const inst = stVal(hass, `sensor.${PFX}installed_version`);
    const avail = stVal(hass, `sensor.${PFX}available_version`);
    const updState = stVal(hass, `sensor.${PFX}update_state`);
    if (updState === 'failed' || updState === 'signature_failed') {
      alerts.push({ kind: 'err', text: `Linux gateway update state: ${updState}. Check deployment diagnostics.` });
    } else if (avail && inst && avail !== inst && avail !== 'unknown' && avail !== 'unavailable') {
      alerts.push({
        kind: 'info',
        text: `Gateway update available: ${inst} → ${avail}.`,
        action: isAdmin ? {
          label: 'Install when idle',
          fn: () => this._runAction('Check & install update', () => this._callService('button', 'press', { entity_id: `button.${PFX}check_update` }), 'Check for a release and install it automatically when idle?'),
        } : null,
      });
    }
    const winState = stVal(hass, `sensor.${PFX}windows_update_state`);
    if (winState && ['failed', 'signature_failed', 'recovery_required', 'updater_refresh_failed'].includes(winState)) {
      alerts.push({ kind: 'err', text: `Windows updater attention needed: ${winState}.` });
    }
    if (isOn(hass, `binary_sensor.${PFX}cloud_daily_budget_reached`) || isOn(hass, `binary_sensor.${PFX}cloud_monthly_budget_reached`)) {
      alerts.push({ kind: 'warn', text: 'Cloud spending budget reached — cloud fallback is capped.',
        action: { label: 'Review budgets', fn: () => navigateView('ai-gateway-configuration?setting=budget_cents') } });
    } else {
      const currency = stVal(hass, `select.${PFX}currency`)?.toLowerCase();
      for (const [period, key] of [['today', 'daily'], ['month', 'monthly']]) {
        const limit = numVal(hass, `number.${PFX}cloud_${key}_budget_cents`);
        const cost = numVal(hass, `sensor.${PFX}cloud_${period}_known_cost_${currency}`);
        if (limit > 0 && cost * 100 >= limit * 0.9) {
          alerts.push({ kind: 'warn', text: `Known cloud costs have used ${Math.floor(cost * 10000 / limit)}% of the ${key} budget.`,
            action: { label: 'Review budget', fn: () => navigateView('ai-gateway-configuration?setting=cloud_' + key + '_budget_cents') } });
        }
      }
    }
    const prot = stVal(hass, `sensor.${PFX}desktop_protection_state`);
    const gaming = stVal(hass, `sensor.${PFX}gaming_eviction_state`);
    if (prot && ['external_busy', 'unidentified_busy', 'recovering'].includes(prot)) {
      alerts.push({ kind: 'warn', text: `Desktop GPU protection active (${prot.replace(/_/g, ' ')}) — local inference paused for desktop workload.` });
    } else if (gaming && gaming !== 'disabled' && gaming !== 'idle' && gaming !== 'unknown' && gaming !== 'unavailable') {
      alerts.push({ kind: 'info', text: `Gaming eviction state: ${gaming}.` });
    }
    // Exclude today from the baseline. Avoid drawing conclusions from a few requests.
    const counts = ['local_today', 'cloud_today', 'local_month', 'cloud_month']
      .map(id => numVal(hass, `sensor.${PFX}${id}_successes`));
    if (isAdmin && counts.every(n => Number.isInteger(n) && n >= 0)) {
      const [local, cloud, monthLocal, monthCloud] = counts;
      const total = local + cloud;
      const earlier = monthLocal + monthCloud - total;
      if (total >= 10 && earlier >= 20 && monthCloud >= cloud && monthLocal >= local) {
        const todayShare = cloud / total;
        const earlierShare = (monthCloud - cloud) / earlier;
        if (todayShare >= earlierShare + 0.2) {
          alerts.push({ kind: 'warn',
            text: `Cloud handled ${Math.round(todayShare * 100)}% of successful requests today, up from ${Math.round(earlierShare * 100)}% earlier this month.`,
            action: { label: 'Investigate cloud requests', fn: () => navigateView('ai-gateway-history?route=cloud') } });
        }
      }
    }
    return alerts;
  }

  render(force = false) {
    const hass = this._hass;
    if (!hass) return;
    const fp = this._fingerprint();
    if (!force && fp === this.lastFingerprint) return;
    this.lastFingerprint = fp;
    if (!this._styleEl.isConnected) this.shadowRoot.replaceChildren(this._styleEl, this._cardEl);

    const isAdmin = Boolean(hass.user?.is_admin);
    const frag = document.createDocumentFragment();

    frag.append(this._healthHeaderAndResults(hass, isAdmin));

    // Dynamic alert banner stack (only rendered when needed)
    const alerts = this._buildAlerts(hass, isAdmin);
    if (alerts.length) {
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

    // Compact 3-stage pipeline status strip (balanced height; resource telemetry lives in its own panel below)
    const flow = el('div', null, 'flow');

    // Stage 1: Ingress & Voice
    const queueCount = numVal(hass, `sensor.${PFX}queue`) ?? 0;
    const active = isOn(hass, `binary_sensor.${PFX}active`);
    const s1 = el('div', null, `stage${active ? ' active' : ''}`);
    const s1Top = el('div', null, 'stage-top');
    s1Top.append(el('span', '1 · Ingress & Voice', 'stage-label'));
    const infOn = stVal(hass, `switch.${PFX}inference_enabled`) !== 'off';
    s1Top.append(el('span', !infOn ? 'Paused' : active ? 'Active' : 'Idle', `pill ${!infOn ? 'warn' : active ? 'info' : 'ok'}`));
    s1.append(s1Top);
    const route = stVal(hass, `sensor.${PFX}execution_route`) || 'idle';
    s1.append(el('div', `Queue: ${queueCount} · Route: ${route}`, 'stage-main'));
    const s1Meta = el('div', null, 'stage-meta');
    const voiceSessions = numVal(hass, `sensor.${PFX}voice_session_count`) ?? 0;
    const voiceP50 = numVal(hass, `sensor.${PFX}voice_p50_gateway_ms`);
    const deferredWaiting = numVal(hass, `sensor.${PFX}deferred_waiting`) ?? 0;
    const lastEndpoint = stVal(hass, `sensor.${PFX}audio_last_endpoint_reason`);
    const lastEndpointLatency = numVal(hass, `sensor.${PFX}audio_last_endpoint_latency_ms`);
    const voxLockOn = isOn(hass, `binary_sensor.${PFX}audio_voxlock_active`);
    s1Meta.append(
      el('span', `Voice: ${voiceSessions}`),
      el('span', voiceP50 !== null ? `Gateway p50: ${Math.round(voiceP50)} ms` : 'Gateway p50: —'),
      el('span', `Deferred: ${deferredWaiting}`),
    );
    if (stObj(hass, `binary_sensor.${PFX}audio_voxlock_active`) || (lastEndpoint && lastEndpoint !== 'unknown' && lastEndpoint !== 'unavailable')) {
      const epTxt = lastEndpoint && lastEndpoint !== 'unknown' && lastEndpoint !== 'unavailable'
        ? `${lastEndpoint}${lastEndpointLatency !== null ? ` (${Math.round(lastEndpointLatency)} ms)` : ''}`
        : '—';
      const voxItem = el('span', null, 'meta-item');
      voxItem.append(el('span', null, `mini-dot${voxLockOn ? ' ok' : ''}`), document.createTextNode(`VoxLock CPU · ${voxLockOn ? 'warm' : 'standby'}`));
      s1Meta.append(el('span', `Smart STT: ${epTxt}`), voxItem);
    }
    s1.append(s1Meta);
    flow.append(s1, el('div', '›', 'flow-arrow'));

    // Stage 2: Local Runner (Ollama / Native llama.cpp)
    const ollamaUp = isOn(hass, `binary_sensor.${PFX}ollama_reachable`);
    const modelReady = isOn(hass, `binary_sensor.${PFX}local_model_ready`);
    const agentOnline = isOn(hass, `binary_sensor.${PFX}agent_online`);
    const protState = stVal(hass, `sensor.${PFX}desktop_protection_state`) || 'disabled';
    const protBlocked = ['external_busy', 'unidentified_busy', 'recovering'].includes(protState);
    const s2 = el('div', null, `stage${protBlocked ? ' blocked' : modelReady && active ? ' active' : ''}`);
    const s2Top = el('div', null, 'stage-top');
    s2Top.append(el('span', '2 · Local Runner', 'stage-label'));
    const s2Status = protBlocked ? 'Protected' : modelReady ? 'Model Ready' : ollamaUp ? (stVal(hass, `sensor.${PFX}warmup_stage`) || 'Awake') : 'Offline / Sleeping';
    const s2Cls = protBlocked ? 'warn' : modelReady ? 'ok' : ollamaUp ? 'info' : '';
    s2Top.append(el('span', s2Status, `pill ${s2Cls}`));
    s2.append(s2Top);

    const loadedModels = stAttr(hass, `sensor.${PFX}loaded_local_models`, 'loaded_models') || [];
    const loadedNames = loadedModels.map((m) => m.id).join(', ');
    const s2MainText = loadedNames || (ollamaUp ? 'No model loaded in VRAM' : 'Desktop idle / unreachable');
    const s2Main = el('div', s2MainText, `stage-main${loadedNames ? ' truncate' : ''}`);
    if (loadedNames) s2Main.title = loadedNames;
    s2.append(s2Main);

    const loadedCtx = stVal(hass, `sensor.${PFX}runner_loaded_context`);
    const s2Meta = el('div', null, 'stage-meta');
    const agentItem = el('span', null, 'meta-item');
    agentItem.append(el('span', null, `mini-dot${agentOnline ? ' ok' : ''}`), document.createTextNode(`Agent: ${agentOnline ? 'online' : 'offline'}`));
    s2Meta.append(
      el('span', `Context: ${loadedCtx && loadedCtx !== 'unknown' && loadedCtx !== 'unavailable' ? loadedCtx : '—'}`),
      agentItem,
    );
    if (stVal(hass, `sensor.${PFX}electricity_status`) === 'configured') {
      const localCostEid = `sensor.${PFX}local_today_total_electricity_cost`;
      const localCur = stObj(hass, localCostEid)?.attributes?.unit_of_measurement || stAttr(hass, `sensor.${PFX}electricity_status`, 'currency') || (stVal(hass, `select.${PFX}currency`) === 'EUR' ? 'EUR' : 'USD');
      s2Meta.append(el('span', `Local today: ${fmtCost(hass, localCostEid, localCur)}`));
    }
    s2.append(s2Meta);
    flow.append(s2, el('div', '›', 'flow-arrow'));

    // Stage 3: Cloud & Today's Split
    const cloudEnabled = isOn(hass, `switch.${PFX}cloud_enabled`);
    const cloudActive = numVal(hass, `sensor.${PFX}cloud_active`) ?? 0;
    const s3 = el('div', null, `stage${cloudActive > 0 ? ' active' : ''}`);
    const s3Top = el('div', null, 'stage-top');
    s3Top.append(el('span', '3 · Cloud & Today', 'stage-label'));
    s3Top.append(el('span', !cloudEnabled ? 'Disabled' : cloudActive > 0 ? `${cloudActive} active` : 'Standby', `pill ${!cloudEnabled ? '' : cloudActive > 0 ? 'info' : 'ok'}`));
    s3.append(s3Top);

    const localToday = numVal(hass, `sensor.${PFX}local_today_successes`) ?? 0;
    const cloudToday = numVal(hass, `sensor.${PFX}cloud_today_successes`) ?? 0;
    const totalToday = localToday + cloudToday;
    const localShare = totalToday > 0 ? Math.round((localToday / totalToday) * 100) : null;
    s3.append(el('div', localShare !== null ? `${localShare}% local today (${localToday} / ${totalToday})` : 'No requests today yet', 'stage-main'));

    if (totalToday > 0) {
      const meter = el('div', null, 'meter');
      const lbl = el('div', null, 'meter-lbl');
      lbl.append(el('span', 'Local vs Cloud'), el('span', `${localToday} local · ${cloudToday} cloud`));
      const bar = el('div', null, 'bar');
      const sL = el('div', null, 'bar-seg local'); sL.style.width = `${(localToday / totalToday) * 100}%`;
      const sC = el('div', null, 'bar-seg cloud'); sC.style.width = `${(cloudToday / totalToday) * 100}%`;
      bar.append(sL, sC);
      meter.append(lbl, bar);
      s3.append(meter);
    }

    const currency = stVal(hass, `select.${PFX}currency`) === 'EUR' ? 'EUR' : 'USD';
    const costEid = currency === 'EUR' ? `sensor.${PFX}cloud_today_known_cost_eur` : `sensor.${PFX}cloud_today_known_cost_usd`;
    const costVal = fmtCost(hass, costEid, currency);
    const unknownCost = numVal(hass, `sensor.${PFX}cloud_today_unknown_cost`) ?? 0;
    const s3Meta = el('div', null, 'stage-meta');
    s3Meta.append(
      el('span', `Today cost: ${costVal}`),
      el('span', unknownCost > 0 ? `${unknownCost} unknown-cost` : `${stVal(hass, `sensor.${PFX}cloud_models`) || 0} cloud models`),
    );
    s3.append(s3Meta);
    flow.append(s3);

    frag.append(flow);

    // Dedicated Desktop Resources telemetry panel (VRAM, System RAM, GPU Load)
    const dpAttrs = stObj(hass, `sensor.${PFX}desktop_protection_state`)?.attributes || {};
    const mb = dpAttrs.memoryBreakdown && typeof dpAttrs.memoryBreakdown === 'object' ? dpAttrs.memoryBreakdown : null;
    const fmtMem = (b) => b >= 1073741824 ? `${(b / 1073741824).toFixed(2)} GiB` : `${Math.round(b / 1048576)} MiB`;
    const resCards = [];

    const buildMemCard = (title, total, used, freeMib, fallbackCls, stackParts) => {
      if (total && total > 0 && used !== null) {
        const pct = Math.max(0, Math.min(100, (used / total) * 100));
        const card = el('div', null, 'res-card');
        const top = el('div', null, 'res-top');
        top.append(el('span', title, 'res-title'));
        const val = el('span', null, 'res-val');
        val.append(document.createTextNode(`${fmtGib(used)} / ${fmtGib(total)}`), el('span', `${Math.round(pct)}%`, 'res-pct'));
        top.append(val);
        const bar = el('div', null, 'bar res-bar');
        card.append(top, bar);
        if (mb && stackParts) {
          const stackSum = stackParts.reduce((a, p) => a + Math.max(0, p.bytes || 0), 0);
          const otherBytes = Math.max(0, used - stackSum);
          const allParts = [...stackParts, { label: 'Other', bytes: otherBytes, cls: 'mem-other' }];
          let remainPct = 100;
          const legend = el('div', null, 'mem-legend');
          for (const p of allParts) {
            const b = Math.max(0, p.bytes || 0);
            if (b < 1048576) continue;
            const w = Math.min(remainPct, (b / total) * 100);
            remainPct = Math.max(0, remainPct - w);
            if (w > 0) {
              const seg = el('div', null, `bar-seg ${p.cls}`);
              seg.style.width = `${w.toFixed(2)}%`;
              seg.title = `${p.label}: ${fmtMem(b)}`;
              bar.append(seg);
            }
            const item = el('span', null, 'mem-legend-item');
            item.append(el('span', null, `mem-dot ${p.cls}`), document.createTextNode(`${p.label} ${fmtMem(b)}`));
            legend.append(item);
          }
          if (legend.childElementCount) card.append(legend);
        } else {
          const seg = el('div', null, `bar-seg ${fallbackCls}`);
          seg.style.width = `${pct.toFixed(1)}%`;
          bar.append(seg);
        }
        return card;
      }
      if (freeMib !== null) {
        const card = el('div', null, 'res-card');
        const top = el('div', null, 'res-top');
        top.append(el('span', title, 'res-title'), el('span', `${(freeMib / 1024).toFixed(2)} GiB free`, 'res-val'));
        card.append(top);
        return card;
      }
      return null;
    };

    const vramTotal = typeof dpAttrs.vramTotalBytes === 'number' ? dpAttrs.vramTotalBytes : null;
    const vramUsed = typeof dpAttrs.vramUsedBytes === 'number' ? dpAttrs.vramUsedBytes : null;
    const vramFreeMib = numVal(hass, `sensor.${PFX}pool_vram_free_mib`);
    const vramCard = buildMemCard('VRAM', vramTotal, vramUsed, vramFreeMib, 'vram', mb ? [
      { label: 'LLM', bytes: mb.llmVramBytes, cls: 'mem-llm' },
      { label: 'Audio', bytes: mb.audioVramBytes, cls: 'mem-audio' },
      { label: 'Agent', bytes: mb.agentVramBytes, cls: 'mem-agent' },
    ] : null);
    if (vramCard) resCards.push(vramCard);

    const ramTotal = typeof dpAttrs.ramTotalBytes === 'number' ? dpAttrs.ramTotalBytes : null;
    const ramUsed = typeof dpAttrs.ramUsedBytes === 'number' ? dpAttrs.ramUsedBytes : null;
    const ramFreeMib = numVal(hass, `sensor.${PFX}pool_ram_free_mib`);
    const ramCard = buildMemCard('System RAM', ramTotal, ramUsed, ramFreeMib, 'ram', mb ? [
      { label: 'LLM', bytes: mb.llmRamBytes, cls: 'mem-llm' },
      { label: 'Audio', bytes: mb.audioRamBytes, cls: 'mem-audio' },
      { label: 'Agent', bytes: mb.agentRamBytes, cls: 'mem-agent' },
    ] : null);
    if (ramCard) resCards.push(ramCard);

    const managedGpu = numVal(hass, `sensor.${PFX}managed_ollama_gpu_utilization_percent`);
    const extGpu = numVal(hass, `sensor.${PFX}external_gpu_utilization_percent`);
    const unidGpu = numVal(hass, `sensor.${PFX}unidentified_gpu_utilization_percent`);
    if (managedGpu !== null || extGpu !== null) {
      const m = Math.max(0, Math.min(100, managedGpu ?? 0));
      const e = Math.max(0, Math.min(100 - m, extGpu ?? 0));
      const u = Math.max(0, Math.min(100 - m - e, unidGpu ?? 0));
      const totalGpu = Math.round(Math.min(100, m + e + u));
      const gpuCard = el('div', null, 'res-card');
      const top = el('div', null, 'res-top');
      top.append(el('span', 'GPU Load', 'res-title'), el('span', `${totalGpu}%`, 'res-val'));
      const bar = el('div', null, 'bar res-bar');
      const sLoc = el('div', null, 'bar-seg local'); sLoc.style.width = `${m}%`; sLoc.title = `Ollama: ${Math.round(m)}%`;
      const sExt = el('div', null, 'bar-seg ext'); sExt.style.width = `${e}%`; sExt.title = `External: ${Math.round(e)}%`;
      const sUn = el('div', null, 'bar-seg unid'); sUn.style.width = `${u}%`; sUn.title = `Unidentified: ${Math.round(u)}%`;
      bar.append(sLoc, sExt, sUn);
      const legend = el('div', null, 'mem-legend');
      const addGpuLegend = (cls, text) => {
        const item = el('span', null, 'mem-legend-item');
        item.append(el('span', null, `mem-dot ${cls}`), document.createTextNode(text));
        legend.append(item);
      };
      addGpuLegend('local', `Ollama ${Math.round(m)}%`);
      addGpuLegend('ext', `Ext ${Math.round(e)}%`);
      if (u >= 1) addGpuLegend('unid', `Unidentified ${Math.round(u)}%`);
      gpuCard.append(top, bar, legend);
      resCards.push(gpuCard);
    }

    if (resCards.length) {
      const resBox = el('div', null, 'resources-box');
      const rh = el('div', null, 'section-hdr');
      rh.append(el('span', 'Desktop resources', 'section-title'));
      if (protBlocked) {
        rh.append(el('span', `GPU protection · ${protState.replace(/_/g, ' ')}`, 'pill warn'));
      } else {
        const statusTxt = agentOnline ? 'Desktop telemetry live' : 'Agent offline';
        rh.append(el('span', statusTxt, 'muted'));
      }
      const resGrid = el('div', null, 'res-grid');
      for (const c of resCards) resGrid.append(c);
      resBox.append(rh, resGrid);
      frag.append(resBox);
    }

    // Side-by-side 2-column control strip (Local Models | Desktop Power & Maintenance)
    const controlsGrid = el('div', null, 'controls-grid');
    const unloadedModels = stAttr(hass, `sensor.${PFX}loaded_local_models`, 'unloaded_models') || [];

    const vramBox = el('div', null, 'section-box');
    const vh = el('div', null, 'section-hdr');
    vh.append(el('span', `Local models (${loadedModels.length} loaded · ${unloadedModels.length} available)`, 'section-title'));
    if (isAdmin && loadedModels.length > 1) {
      const unloadAll = el('button', 'Unload all', 'btn sm danger');
      unloadAll.type = 'button';
      unloadAll.disabled = this.busy;
      unloadAll.addEventListener('click', () => this._runAction('Unload all models', () => this._callService(DOMAIN, 'unload_model', { confirm: true })));
      vh.append(unloadAll);
    }
    vramBox.append(vh);
    const modelGrid = el('div', null, 'model-grid');
    for (const m of loadedModels) {
      const vramTxt = fmtGib(m.vramBytes);
      const label = vramTxt ? `${m.id} (${vramTxt}) · Unload` : `${m.id} · Unload`;
      const isWide = String(m.id).length > 28;
      const b = el('button', null, `btn model-row model-loaded${isWide ? ' model-row--wide' : ''}`);
      b.type = 'button';
      b.disabled = !isAdmin || this.busy;
      b.setAttribute('aria-label', label);
      b.title = isAdmin ? `Unload ${m.id} from VRAM` : 'Administrator access required';
      const nameWrap = el('span', null, 'model-name-wrap');
      nameWrap.append(el('span', null, 'dot'), el('span', m.id, 'model-name'));
      b.append(nameWrap, el('span', vramTxt ? `${vramTxt} · Unload` : 'Unload', 'model-tag'));
      b.addEventListener('click', () => this._runAction(`Unload ${m.id}`, () => this._callService(DOMAIN, 'unload_model', { model: m.id, confirm: true })));
      modelGrid.append(b);
    }
    for (const m of unloadedModels) {
      const isWide = String(m).length > 28;
      const b = el('button', null, `btn model-row${isWide ? ' model-row--wide' : ''}`);
      b.type = 'button';
      b.disabled = !isAdmin || this.busy;
      b.setAttribute('aria-label', `Load ${m}`);
      b.title = isAdmin ? `Load ${m} into VRAM` : 'Administrator access required';
      b.append(el('span', m, 'model-name'), el('span', 'Load', 'model-tag'));
      b.addEventListener('click', () => this._runAction(`Load ${m}`, () => this._callService(DOMAIN, 'load_model', { model: m, confirm: true })));
      modelGrid.append(b);
    }
    if (!loadedModels.length && !unloadedModels.length) {
      modelGrid.append(el('span', 'No local Ollama models reported.', 'muted'));
    }
    vramBox.append(modelGrid);
    controlsGrid.append(vramBox);

    const ctrlBox = el('div', null, 'section-box');
    const ch = el('div', null, 'section-hdr');
    const countdown = numVal(hass, `sensor.${PFX}power_restore_countdown_seconds`);
    const restoreAction = stVal(hass, `sensor.${PFX}power_restore_eligible_action`);
    ch.append(
      el('span', 'Desktop power & maintenance', 'section-title'),
      el('span', countdown !== null && restoreAction && restoreAction !== 'none' ? `Auto-${restoreAction} in ${Math.round(countdown)} s` : (isAdmin ? 'Admin controls' : 'View-only'), 'muted'),
    );
    ctrlBox.append(ch);

    const addBtn = (container, label, cls, fn, confirmMsg = null) => {
      const b = el('button', label, `btn ${cls}`.trim());
      b.type = 'button';
      b.disabled = !isAdmin || this.busy;
      b.addEventListener('click', () => this._runAction(label, fn, confirmMsg));
      container.append(b);
    };

    const powerGroup = el('div', null, 'sub-group');
    powerGroup.append(el('span', 'Desktop power', 'sub-lbl'));
    const powerBar = el('div', null, 'actions-bar');
    addBtn(powerBar, 'Wake desktop', '', () => this._callService(DOMAIN, 'desktop_power', { operation: 'wake', confirm: true }), 'Send manual Wake-on-LAN? Manual wake is not automatically restored.');
    if (restoreAction === 'sleep') {
      addBtn(powerBar, 'Restore sleep now', 'primary', () => this._callService(DOMAIN, 'desktop_power', { operation: 'sleep', confirm: true }), 'Expedite safe automatic restoration to sleep?');
    } else if (restoreAction === 'shutdown') {
      addBtn(powerBar, 'Restore shutdown now', 'danger', () => this._callService(DOMAIN, 'desktop_power', { operation: 'shutdown', confirm: true }), 'Expedite safe automatic restoration to shutdown?');
    }
    if (stVal(hass, `sensor.${PFX}power_manual_block_reason`) === 'eligible') {
      addBtn(powerBar, 'Sleep desktop', '', () => this._callService(DOMAIN, 'desktop_power', { operation: 'manual_sleep', confirm: true }), 'Put the desktop to sleep now, even if manually started? Save your work first.');
      addBtn(powerBar, 'Shut down desktop', 'danger', () => this._callService(DOMAIN, 'desktop_power', { operation: 'manual_shutdown', confirm: true }), 'Shut down the desktop now? Save your work first.');
    }
    powerGroup.append(powerBar);

    const maintGroup = el('div', null, 'sub-group');
    maintGroup.append(el('span', 'Maintenance & updates', 'sub-lbl'));
    const maintBar = el('div', null, 'actions-bar');
    if (isOn(hass, `binary_sensor.${PFX}maintenance_active`)) {
      addBtn(maintBar, 'Resume inference', 'primary', () => this._callService('button', 'press', { entity_id: `button.${PFX}maintenance_stop` }));
    } else {
      addBtn(maintBar, 'Drain for maintenance', '', () => this._callService('button', 'press', { entity_id: `button.${PFX}maintenance_start` }), 'Temporarily reject new inference requests while existing requests finish?');
    }
    addBtn(maintBar, 'Check Linux update', '', () => this._callService('button', 'press', { entity_id: `button.${PFX}check_update` }), 'Check for a release and install it automatically when idle?');
    addBtn(maintBar, 'Check Windows update', '', () => this._callService('button', 'press', { entity_id: `button.${PFX}check_windows_update` }));
    if (stObj(hass, `button.${PFX}audio_download_models`)) {
      addBtn(maintBar, 'Download audio models', '', () => this._callService('button', 'press', { entity_id: `button.${PFX}audio_download_models` }));
    }
    maintGroup.append(maintBar);
    ctrlBox.append(powerGroup, maintGroup);

    if (this.statusMessage) {
      const sl = el('div', this.statusMessage, 'status-line');
      sl.setAttribute('role', 'status');
      ctrlBox.append(sl);
    }
    controlsGrid.append(ctrlBox);
    frag.append(controlsGrid);

    // Collapsible System, Agent & Release Diagnostics Drawer
    const diag = el('details', null, 'diag');
    diag.open = this.diagOpen;
    diag.addEventListener('toggle', () => {
      this.diagOpen = diag.open;
    });
    const sum = el('summary');
    sum.append(el('span', 'System, agent & signing diagnostics'), el('span', '', 'diag-toggle'));
    diag.append(sum);

    const tabRow = el('div', null, 'diag-tabs');
    for (const [key, label] of [['runner', 'Runner & Voice'], ['agent', 'Windows Power Agent'], ['releases', 'Releases & Certificates']]) {
      const tb = el('button', label, `diag-tab${this.diagTab === key ? ' active' : ''}`);
      tb.type = 'button';
      tb.addEventListener('click', (ev) => {
        ev.preventDefault();
        this.diagTab = key;
        this.diagOpen = true;
        this.render(true);
      });
      tabRow.append(tb);
    }
    diag.append(tabRow);

    const grid = el('div', null, 'kv-grid');
    for (const [label, eid] of DEFAULT_DIAG_GROUPS[this.diagTab] || []) {
      const kv = el('div', null, 'kv');
      kv.title = eid;
      kv.append(el('span', label, 'kv-k'), el('span', fmtVal(hass, eid), 'kv-v'));
      kv.addEventListener('click', () => fireMoreInfo(this, eid));
      grid.append(kv);
    }
    if (this.diagTab === 'runner') {
      const ctxAttrs = stObj(hass, `sensor.${PFX}runner_loaded_context`)?.attributes || {};
      for (const [label, key] of [
        ['Effective context', 'effectiveContext'],
        ['Context source', 'contextSource'],
        ['Context verified', 'contextVerified'],
        ['Last prep decision', 'lastPreparationDecision'],
        ['Compatible warmup joins', 'sharedPreparationJoins'],
        ['Incompatible warmup waits', 'incompatiblePreparationWaits'],
      ]) {
        const kv = el('div', null, 'kv');
        kv.append(el('span', label, 'kv-k'), el('span', ctxAttrs[key] ?? '—', 'kv-v'));
        kv.addEventListener('click', () => fireMoreInfo(this, `sensor.${PFX}runner_loaded_context`));
        grid.append(kv);
      }
    }
    diag.append(grid);
    frag.append(diag);

    this._cardEl.replaceChildren(frag);
  }
}

// Display only server-observed intervals, on a shared axis ending at the queue poll.
function activeTimeline(active, cloud, sampledAt) {
  const now = Date.parse(sampledAt);
  const lanes = [];
  const add = (name, start, end, kind) => {
    if (Number.isFinite(start) && end > start && end <= now) lanes.push({ name, start, end, kind });
  };
  if (active) {
    const start = Date.parse(active.startedAt);
    add('Queued', Date.parse(active.enqueuedAt), start, 'waiting');
    add('Local · ' + (active.stage || 'active'), start, now, 'local');
  }
  for (const c of cloud) {
    const related = active?.id && active.id === c.id;
    add('Cloud · ' + (c.model || c.profile || 'active') + (related ? ' · same request' : ''), Date.parse(c.startedAt), now, 'cloud');
  }
  if (!lanes.length) return null;
  const origin = Math.min(...lanes.map(l => l.start));
  const box = el('div', null, 'live-timeline');
  box.append(el('strong', 'Active timeline'), el('span', ' · sampled ' + new Date(now).toLocaleTimeString(), 'muted'));
  for (const lane of lanes) {
    const label = el('div', null, 'lane-label');
    label.append(el('span', lane.name), el('span', ((lane.end - lane.start) / 1000).toFixed(2) + ' s'));
    const track = el('div', null, 'live-track');
    const fill = el('div', null, lane.kind);
    fill.style.marginLeft = (lane.start - origin) * 100 / (now - origin) + '%';
    fill.style.width = (lane.end - lane.start) * 100 / (now - origin) + '%';
    track.append(fill);
    box.append(label, track);
  }
  return box;
}

class GatewayQueueCard extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: 'open' });
    this.config = {};
    this.busy = false;
    this.statusMessage = '';
    this.lastFingerprint = '';
    this._styleEl = el('style', SHARED_STYLE);
    this._cardEl = el('ha-card');
  }

  setConfig(config) {
    this.config = { ...config };
    this.lastFingerprint = '';
    if (this.isConnected && this._hass) this.render(true);
  }

  set hass(value) {
    this._hass = value;
    if (this.isConnected) this.render(false);
  }

  connectedCallback() {
    if (!this._styleEl.isConnected) this.shadowRoot.replaceChildren(this._styleEl, this._cardEl);
    if (this._hass) this.render(true);
  }

  disconnectedCallback() {
    this.lastFingerprint = '';
    this._cardEl.replaceChildren();
  }

  getCardSize() {
    return 6;
  }

  getGridOptions() {
    return { columns: 'full', rows: 'auto' };
  }

  static getStubConfig() {
    return { title: 'Live Inference Queue' };
  }

  _fingerprint() {
    const h = this._hass;
    if (!h) return '';
    const q = stObj(h, `sensor.${PFX}queue`);
    const def = stObj(h, `sensor.${PFX}deferred_waiting`);
    return JSON.stringify([
      h.user?.is_admin || false,
      this.busy,
      this.statusMessage,
      q?.state,
      q?.attributes?.sampled_at,
      q?.attributes?.active_request,
      q?.attributes?.waiting,
      q?.attributes?.cloud_requests,
      q?.attributes?.displaced_queue,
      q?.attributes?.durable_queue,
      def?.state,
      def?.attributes?.jobs,
    ]);
  }

  async _run(label, fn, confirmText = null) {
    if (this.busy || !this._hass?.user?.is_admin) return;
    if (confirmText && !window.confirm(confirmText)) return;
    this.busy = true;
    this.statusMessage = `${label}…`;
    this.render(true);
    try {
      await fn();
      this.statusMessage = `${label} completed.`;
    } catch {
      this.statusMessage = `${label} failed.`;
    } finally {
      this.busy = false;
      this.render(true);
    }
  }

  render(force = false) {
    const hass = this._hass;
    if (!hass) return;
    const fp = this._fingerprint();
    if (!force && fp === this.lastFingerprint) return;
    this.lastFingerprint = fp;
    if (!this._styleEl.isConnected) this.shadowRoot.replaceChildren(this._styleEl, this._cardEl);

    const isAdmin = Boolean(hass.user?.is_admin);
    const frag = document.createDocumentFragment();

    const qObj = stObj(hass, `sensor.${PFX}queue`);
    const attrs = qObj?.attributes || {};
    const active = attrs.active_request || null;
    const waiting = Array.isArray(attrs.waiting) ? attrs.waiting : [];
    const cloud = Array.isArray(attrs.cloud_requests) ? attrs.cloud_requests : [];
    const deferredWaiting = numVal(hass, `sensor.${PFX}deferred_waiting`) ?? 0;

    const hdr = el('div', null, 'hdr');
    const tw = el('div', null, 'hdr-title');
    tw.append(
      el('h2', this.config.title || 'Live Inference Queue'),
      el('span', `${waiting.length} waiting · ${cloud.length} cloud`, `pill ${active || waiting.length || cloud.length ? 'info' : 'ok'}`),
    );
    if (deferredWaiting > 0) {
      tw.append(el('span', `${deferredWaiting} deferred`, 'pill'));
    }
    hdr.append(tw);
    if (isAdmin && waiting.length) {
      const clearBtn = el('button', 'Clear waiting queue', 'btn sm danger');
      clearBtn.type = 'button';
      clearBtn.disabled = this.busy;
      clearBtn.addEventListener('click', () => this._run(
        'Clear waiting queue',
        () => hass.callService(DOMAIN, 'clear_waiting_queue', { confirm: true }),
        'Cancel all waiting inference requests? Active requests will not be interrupted.',
      ));
      hdr.append(clearBtn);
    }
    frag.append(hdr);

    const qGrid = el('div', null, 'q-grid');

    // Active local & cloud summary
    const activeBox = el('div', null, 'section-box');
    const ah = el('div', null, 'section-hdr');
    ah.append(el('span', 'Active execution', 'section-title'), el('span', active ? 'Local busy' : cloud.length ? `${cloud.length} cloud` : 'Idle', 'muted'));
    activeBox.append(ah);
    const activeList = el('div', null, 'q-list');
    if (active) {
      const item = el('div', null, 'q-item');
      const meta = el('div', null, 'q-meta');
      meta.append(
        el('strong', `Local · ${active.profile || 'local'} · ${active.effectivePriority || active.priority || ''}`),
        el('span', `${active.stage || 'running'} · ${active.allowCloud ? 'Cloud allowed' : 'Local only'}`, 'muted'),
        el('span', active.id || '', 'q-id'),
      );
      item.append(meta, el('span', 'Running', 'pill info'));
      activeList.append(item);
    }
    for (const c of cloud) {
      const item = el('div', null, 'q-item');
      const meta = el('div', null, 'q-meta');
      meta.append(
        el('strong', `Cloud · ${c.profile || ''} · ${c.provider || ''}/${c.model || ''}`),
        el('span', c.reason || 'cloud dispatch', 'muted'),
        el('span', c.id || '', 'q-id'),
      );
      item.append(meta, el('span', 'Cloud', 'pill info'));
      activeList.append(item);
    }
    if (!active && !cloud.length) {
      activeList.append(el('span', 'No active local or cloud requests.', 'muted'));
    }
    const timeline = activeTimeline(active, cloud, attrs.sampled_at);
    if (timeline) activeBox.append(timeline);
    activeBox.append(activeList);
    qGrid.append(activeBox);

    // Interactive waiting queue
    const waitBox = el('div', null, 'section-box');
    const wh = el('div', null, 'section-hdr');
    wh.append(
      el('span', `Waiting requests (${waiting.length})`, 'section-title'),
      el('span', `${attrs.displaced_queue || 0} displaced · ${attrs.durable_queue || 0} durable`, 'muted'),
    );
    waitBox.append(wh);
    const waitList = el('div', null, 'q-list');
    for (const r of waiting) {
      const item = el('div', null, 'q-item');
      const meta = el('div', null, 'q-meta');
      const waitTxt = typeof r.waitSeconds === 'number' ? `waited ${r.waitSeconds.toFixed(1)} s` : '';
      const remTxt = typeof r.remainingLocalWaitSeconds === 'number' ? ` · ${r.remainingLocalWaitSeconds.toFixed(1)} s left` : '';
      const effPrio = r.effectivePriority || r.priority || '';
      meta.append(
        el('strong', `${r.profile || ''} · ${r.priority || ''} → ${effPrio}`),
        el('span', `${r.allowCloud ? 'Cloud allowed' : 'Local only'}${r.stage === 'displaced_waiting' ? ' · parked' : ''}${waitTxt ? ' · ' + waitTxt : ''}${remTxt}`, 'muted'),
        el('span', r.id || '', 'q-id'),
      );
      item.append(meta);
      if (isAdmin && r.id) {
        const ops = el('div', null, 'actions-bar');
        for (const [op, lbl, cls, tip] of [
          ['background', 'Bg', '', 'Set priority to background'],
          ['normal', 'Norm', '', 'Set priority to normal'],
          ['interactive', 'High', '', 'Set priority to interactive (high)'],
          ['cancel', 'Cancel', 'danger', 'Cancel this waiting request'],
        ]) {
          const isCurrent = op !== 'cancel' && effPrio === op;
          const b = el('button', lbl, `btn sm ${cls}${isCurrent ? ' active-prio' : ''}`.trim());
          b.type = 'button';
          b.title = tip;
          b.disabled = this.busy;
          b.addEventListener('click', () => this._run(
            `${lbl} request`,
            () => hass.callService(DOMAIN, 'manage_waiting_request', { request_id: r.id, operation: op, confirm: true }),
            op === 'cancel' ? 'Cancel this waiting request?' : null,
          ));
          ops.append(b);
        }
        item.append(ops);
      }
      waitList.append(item);
    }
    if (!waiting.length) waitList.append(el('span', 'No waiting requests in queue.', 'muted'));
    waitBox.append(waitList);
    qGrid.append(waitBox);

    frag.append(qGrid);

    if (this.statusMessage) {
      const sl = el('div', this.statusMessage, 'status-line');
      sl.style.marginTop = '10px';
      sl.setAttribute('role', 'status');
      frag.append(sl);
    }

    this._cardEl.replaceChildren(frag);
  }
}

if (!customElements.get('local-first-ai-gateway-nav')) {
  customElements.define('local-first-ai-gateway-nav', GatewayNavCard);
}
if (!customElements.get('local-first-ai-gateway-overview')) {
  customElements.define('local-first-ai-gateway-overview', GatewayOverviewCard);
}
if (!customElements.get('local-first-ai-gateway-queue')) {
  customElements.define('local-first-ai-gateway-queue', GatewayQueueCard);
}
window.customCards = window.customCards || [];
for (const meta of [
  { type: 'local-first-ai-gateway-nav', name: 'AI Gateway Navigation Bar', description: 'Unified header bar with live health pill and fixed 6-view navigation' },
  { type: 'local-first-ai-gateway-overview', name: 'AI Gateway Pipeline Overview', description: 'Live pipeline hero, VRAM model switcher, power/update actions, and diagnostics drawer' },
  { type: 'local-first-ai-gateway-queue', name: 'AI Gateway Live Queue', description: 'Interactive live local/cloud queue monitor with priority and cancel controls' },
]) {
  if (!window.customCards.some((c) => c.type === meta.type)) window.customCards.push(meta);
}
