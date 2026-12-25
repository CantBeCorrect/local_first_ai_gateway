/* Admin-only catalog. Never write provider credentials to localStorage, HA events, or logs. */
const elem=(tag,text)=>{const e=document.createElement(tag);if(text!==undefined)e.textContent=String(text);return e;};
const gb=n=>typeof n==='number'?(n/1073741824).toFixed(2)+' GiB':'Unknown';
const time=n=>typeof n==='number'?n.toFixed(2)+' s':'Unknown';
const sameModel = (a,b) => !!a && !!b && a.replace(/:latest$/i, '').toLowerCase() === b.replace(/:latest$/i, '').toLowerCase();
class GatewayModelsCard extends HTMLElement {
  constructor(){super();this.attachShadow({mode:'open'});this.doc={};this.catalog=[];this.serial=0;}
  setConfig(config){this.config={...config};}
  set hass(hass){const changed=this._hass?.user?.id!==hass.user?.id||this._hass?.user?.is_admin!==hass.user?.is_admin;this._hass=hass;if(this.isConnected&&(!this.initialized||changed))this.init();}
  connectedCallback(){if(this._hass&&!this.initialized)this.init();}
  disconnectedCallback(){this.initialized=false;this.serial++;if(this.key)this.key.value='';clearInterval(this.timer);this.shadowRoot.replaceChildren();}
  getCardSize(){return 10;}
  getGridOptions(){return {columns:'full',rows:'auto'};}
  static getStubConfig(){return {title:'Model library'};}
  button(label,fn){const b=elem('button',label);b.type='button';b.addEventListener('click',fn);return b;}
  async ws(operation,data={}){if(!this._hass?.user?.is_admin)throw Error('Administrator required');const serial=this.serial;const result=await this._hass.callWS({type:'local_first_ai_gateway/models',operation,...data,...(this.config?.config_entry_id?{config_entry_id:this.config.config_entry_id}:{})});if(serial!==this.serial||!this.isConnected||!this._hass.user?.is_admin)throw Error('Stale request');return result;}
  async run(fn){if(this.busy)return;this.busy=true;const serial=this.serial;this.message.textContent='Working…';try{await fn();if(serial===this.serial)this.message.textContent='Ready';}catch{if(serial===this.serial)this.message.textContent='Operation failed. Check API key, model name, gateway activity or connectivity.';}finally{this.busy=false;}}
  init(){this.initialized=true;this.assignment=null;this.assigning=false;this.assignMessage='';this.picks=[];this.customPicks=false;this.serial++;clearInterval(this.timer);if(this.key)this.key.value='';this.catalog=[];this.doc={};const style=elem('style',`:host{display:block;width:100%}ha-card{padding:18px 20px;border-radius:var(--ha-card-border-radius,14px)}.top-hdr{display:flex;flex-wrap:wrap;align-items:center;justify-content:space-between;gap:10px;margin-bottom:14px}.top-hdr h2{font-size:1.12rem;font-weight:600;margin:0}.top-right{display:flex;align-items:center;gap:10px}h3{margin:0 0 10px;font-size:.96rem;font-weight:600}p{margin:6px 0}.muted{color:var(--secondary-text-color);font-size:.83rem}.grid2{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:16px;margin-bottom:16px}@media (max-width:960px){.grid2{grid-template-columns:1fr}}.panel{border:1px solid var(--divider-color);border-radius:12px;padding:16px;background:color-mix(in srgb,var(--secondary-background-color) 28%,var(--ha-card-background,var(--card-background-color,#fff)));min-width:0}section{border:1px solid var(--divider-color);border-radius:10px;padding:12px;margin:8px 0;overflow-wrap:anywhere;background:var(--ha-card-background,var(--card-background-color,#fff))}button,input,select{font:inherit;font-size:.84rem;color:var(--primary-text-color);background:var(--card-background-color);border:1px solid var(--divider-color);padding:7px 10px;border-radius:8px;max-width:100%;box-sizing:border-box}button{cursor:pointer;background:var(--secondary-background-color)}button:hover:not(:disabled){border-color:var(--primary-color)}button:disabled{opacity:.45;cursor:default}.row{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:8px 0}.chip{background:var(--secondary-background-color);border:1px solid var(--divider-color);padding:3px 9px;border-radius:999px;font-size:.78rem}input[type=search],input[type=password],input[type=text]{min-width:120px;flex:1}label{display:inline-flex;align-items:center;gap:6px;font-size:.84rem}.models{max-height:520px;overflow:auto}progress{width:100%}a{color:var(--primary-color);font-size:.84rem}`);const card=elem('ha-card');this.shadowRoot.replaceChildren(style,card);const top=elem('div');top.className='top-hdr';top.append(elem('h2',this.config?.title||'Model library'));if(!this._hass?.user?.is_admin){card.append(top,elem('p','Model management requires an administrator.'));return;}
    const topRight=elem('div');topRight.className='top-right';this.message=elem('span');this.message.className='muted';this.message.setAttribute('role','status');topRight.append(this.message,this.button('Refresh library',()=>this.run(()=>this.refresh())));top.append(topRight);card.append(top);
    style.textContent += `
      .compare { margin-bottom:16px; overflow-wrap:anywhere; font-size:.86rem }
      .compare label { max-width:100%; flex-wrap:wrap }
      .choices { max-height:105px; overflow:auto }
      .matrix { overflow-x:auto; margin:12px 0 }
      .matrix table { width:100%; border-collapse:separate; border-spacing:0; text-align:start; }
      .matrix td, .matrix th { min-width:138px; max-width:260px; padding:9px; text-align:start; border-bottom:1px solid var(--divider-color) }
      .matrix th { background:var(--card-background-color,#fff); position:sticky; left:0; min-width:90px; color:var(--secondary-text-color); font-weight:500; }
      .matrix tr:first-child td { background:var(--secondary-background-color) }
      .vram { display:flex; background:var(--divider-color,#ddd); height:10px; border-radius:6px; overflow:hidden; }
      .vram span { flex-shrink:0 }
      .compare section button { margin:4px; }
      .engine-results { overflow:auto; margin:10px 0; }
      .engine-results table { width:100%; border-collapse:collapse; font-size:.86rem; font-variant-numeric:tabular-nums; }
      .engine-results td, .engine-results th { padding:7px 4px; border-bottom:1px solid var(--divider-color); text-align:end; }
      .engine-results th:first-child { text-align:start; font-weight:500; color:var(--secondary-text-color); }
      .engine-results td { white-space:nowrap; }
      .engine-results .better { font-weight:700; color:var(--primary-color); }
    `;
    this.comparison=elem('div');this.comparison.className='panel compare';this.comparison.hidden=true;card.append(this.comparison);
    const upper=elem('div');upper.className='grid2';
    const cloudPanel=elem('div');cloudPanel.className='panel';
    cloudPanel.append(elem('h3','Cloud providers'));this.provider=elem('select');this.provider.setAttribute('aria-label','Cloud provider');this.provider.addEventListener('change',()=>{this.key.value='';this.catalog=[];this.renderCloud();this.keyHint();});this.key=elem('input');this.key.type='password';this.key.autocomplete='new-password';this.key.placeholder='API key, if not stored';this.key.setAttribute('aria-label','Provider API key');this.keyhint=elem('p');this.keyhint.className='muted';const cloudrow=elem('div');cloudrow.className='row';cloudrow.append(this.provider,this.key,this.button('Discover models',()=>this.run(async()=>{const p=this.provider.value;const res=await this.ws('discover',{provider:p,api_key:this.key.value});if(this.provider.value!==p)return;this.catalog=Array.isArray(res.models)?res.models:[];this.renderCloud();})));cloudPanel.append(cloudrow,this.keyhint);const filterRow=elem('div');filterRow.className='row';this.search=elem('input');this.search.type='search';this.search.placeholder='Filter cloud model IDs';this.search.addEventListener('input',()=>this.renderCloud());this.enable=elem('input');this.enable.type='checkbox';const enableLabel=elem('label','Enable for existing routing profiles ');enableLabel.append(this.enable);filterRow.append(this.search,enableLabel);cloudPanel.append(filterRow);this.cloud=elem('div');this.cloud.className='models';cloudPanel.append(this.cloud);
    const localPanel=elem('div');localPanel.className='panel';
    this.localHeading=elem('h3');
    this.localNote=elem('p');this.localNote.className='muted';
    this.libraryLink=elem('a');this.libraryLink.target='_blank';this.libraryLink.rel='noopener noreferrer';
    this.hardware=elem('div');
    localPanel.append(this.localHeading,this.localNote,this.libraryLink,this.hardware);
    const remoteRow=elem('div');remoteRow.className='row';
    this.remoteSearch=elem('input');this.remoteSearch.type='search';this.remoteSearch.placeholder='Search downloadable models';
    this.searchLibrary=this.button('Search Ollama',()=>this.run(async()=>{
      const r=await this.ws('browse',{query:this.remoteSearch.value});
      this.renderRemote(r.models||[],false);
    }));
    remoteRow.append(this.remoteSearch,this.searchLibrary);localPanel.append(remoteRow);
    this.remote=elem('div');this.remote.className='models';localPanel.append(this.remote);
    const localrow=elem('div');localrow.className='row';this.tag=elem('input');this.tag.type='text';
    localrow.append(this.tag,this.button('Select / install',()=>this.job('select',this.tag.value.trim())),this.button('Download only',()=>this.job('pull',this.tag.value.trim())));
    localPanel.append(localrow);const optRow=elem('div');optRow.className='row';this.wake=elem('input');this.wake.type='checkbox';const label=elem('label','Wake desktop if necessary ');label.append(this.wake);this.afterBenchmark=elem('input');this.afterBenchmark.type='checkbox';const benchmarkLabel=elem('label','Benchmark after install/select ');benchmarkLabel.append(this.afterBenchmark);this.scenario=elem('select');this.scenario.setAttribute('aria-label','Benchmark workload');for(const [v,t] of [['simple','Simple generation'],['json','Structured JSON'],['tool','Tool calling'],['context','Context recall']]){const o=elem('option',t);o.value=v;this.scenario.append(o);}optRow.append(label,benchmarkLabel,this.scenario);localPanel.append(optRow,this.voiceControls());this.local=elem('div');this.local.className='models';localPanel.append(this.local);
    upper.append(localPanel,cloudPanel);card.append(upper);
    const lower=elem('div');lower.className='grid2';lower.style.marginBottom='0';
    const jobsPanel=elem('div');jobsPanel.className='panel';jobsPanel.append(elem('h3','Operations and benchmark results'));this.jobs=elem('div');jobsPanel.append(this.jobs);
    const statsPanel=elem('div');statsPanel.className='panel';statsPanel.append(elem('h3','Observed inference performance'));this.sort=elem('select');this.sort.setAttribute('aria-label','Sort model comparison');for(const [v,t] of [['samples','Most measured requests'],['meanTotalSeconds','Lowest mean response time'],['meanTokensPerSecond','Highest local generation speed'],['meanObservedCloudTokensPerSecond','Highest observed cloud output rate'],['meanEffectiveTokensPerSecond','Highest effective throughput']]){const o=elem('option',t);o.value=v;this.sort.append(o);}this.sort.addEventListener('change',()=>this.renderStats());this.stats=elem('div');statsPanel.append(this.sort,this.stats);
    lower.append(jobsPanel,statsPanel);card.append(lower);
    this.run(()=>this.refresh());this.timer=setInterval(()=>{if(!this.busy&&this.isConnected&&this.doc.jobs?.some(j=>['running','waiting_for_desktop'].includes(j.state)))this.run(()=>this.refresh());},3000);}
  async refresh(){const serial=this.serial;const result=await this.ws('list');if(serial!==this.serial||!this.isConnected)return;this.configureLibrary(!!result.nativeLlamaEnabled);this.doc=result;this.inventoryTime=Date.now();const prev=this.provider.value;this.provider.replaceChildren();for(const p of result.providers||[]){const o=elem('option',p.name+(p.keyConfigured?' · connected':''));o.value=p.id;this.provider.append(o);}if([...this.provider.options].some(o=>o.value===prev))this.provider.value=prev;this.keyHint();this.renderCloud();this.renderLocal();this.renderJobs();this.renderStats();this.renderHardware();
    if (this.assignment && (result.routing?.revision !== this.assignment.revision || !result.online ||
        !result.local?.some(m => m.id === this.assignment.model))) {
      this.assignment = null;
      this.assignMessage = 'Inventory or configuration changed. Review the assignment again.';
    }
    this.renderComparison();
  }
  keyHint(){const p=(this.doc.providers||[]).find(p=>p.id===this.provider.value);this.keyhint.textContent=p?.keyConfigured?'Stored key available; leave blank to reuse it.':'Enter a key to authenticate discovery. It is saved only when a model is added.';}
  chips(parent,items){const row=elem('div');row.className='row';for(const item of items){const e=elem('span',item);e.className='chip';row.append(e);}parent.append(row);}
  renderCloud(){this.cloud.replaceChildren();const q=this.search.value.toLowerCase();const candidates=this.catalog.filter(m=>m.id.toLowerCase().includes(q));if(candidates.length>150)this.cloud.append(elem('p',`Showing 150 of ${candidates.length}; narrow the search.`));for(const m of candidates.slice(0,150)){const section=elem('section');section.append(elem('strong',m.id));this.chips(section,[m.context?`${m.context.toLocaleString()} context`:'Context unknown',typeof m.inputPrice==='number'?`$${m.inputPrice}/M input`:'Input cost unknown',typeof m.outputPrice==='number'?`$${m.outputPrice}/M output`:'Output cost unknown',...(m.capabilities||[]),`Price source: ${m.priceSource||'unknown'}`,'Capabilities not guaranteed',...this.speedChips(m.id,'cloud',this.provider.value)]);const configured=(this.doc.configured||[]).some(x=>x.model===m.id&&x.providerPreset===this.provider.value);const tool=elem('input');tool.type='checkbox';tool.checked=(m.capabilities||[]).includes('tools');const toolLabel=elem('label',' Tools (verify support) ');toolLabel.append(tool);const structured=elem('input');structured.type='checkbox';structured.checked=(m.capabilities||[]).includes('json');const jsonLabel=elem('label',' JSON (verify support) ');jsonLabel.append(structured);section.append(toolLabel,jsonLabel);section.append(this.button(configured?'Already configured':'Add model',()=>{if(!confirm(this.enable.checked?'Save the key and enable this model. Existing profile allowlists, privacy rules and budgets apply; profiles without explicit orders may use it immediately.':'Add this model disabled, and securely save the validated provider key?'))return;this.run(async()=>{await this.ws('add',{provider:this.provider.value,model:m.id,api_key:this.key.value,confirm:true,enable:this.enable.checked,supports_tools:tool.checked,supports_json:structured.checked});this.key.value='';await this.refresh();});}));if(configured)section.querySelector('button').disabled=true;this.cloud.append(section);}if(!candidates.length)this.cloud.append(elem('p','Discover models to populate this catalog.'));}
  speedChips(id,route,preset){const configured=(this.doc.configured||[]).find(x=>x.model===id&&x.providerPreset===preset);const p=(this.doc.performance||[]).find(x=>x.model===id&&x.route===route&&(route==='local'||configured&&x.provider===configured.provider));const b=route==='local'&&(this.doc.jobs||[]).find(x=>x.model===id&&x.state==='completed'&&x.tokensPerSecond!=null);return [...(p?[`Observed ${time(p.meanTotalSeconds)} · ${p.samples} requests`]:[]),...(p?.meanObservedCloudTokensPerSecond!=null?[`${p.meanObservedCloudTokensPerSecond.toFixed(1)} observed cloud tok/s (estimate)`]:[]),...(p?.meanEffectiveTokensPerSecond!=null?[`${p.meanEffectiveTokensPerSecond.toFixed(1)} effective tok/s`]:[]),...(p?.meanTokensPerSecond!=null?[`${p.meanTokensPerSecond.toFixed(1)} observed tok/s`]:b?[`${b.tokensPerSecond.toFixed(1)} benchmark tok/s`]:[])];}
  references(model) {
    const cfg = this.doc.routing;
    if (!cfg) return 'Routing data unavailable';
    const used = sameModel(model.id, cfg.defaultModel) ? ['Default'] : [];
    for (const [name, profile] of Object.entries(cfg.profiles)) {
      if (sameModel(profile.override, model.id)) used.push(name);
      if (profile.pool.split(',').some(tag => sameModel(tag.trim(), model.id))) used.push(name + ' pool');
    }
    return used.join(' · ') || (model.running ? 'Loaded · unassigned' : 'Unassigned');
  }

  _measure(model) {
    const jobs = (this.doc.jobs || []).filter(j => sameModel(j.model, model.id));
    const bench = jobs.find(j => j.scenario === this.workload && j.seconds != null &&
      (j.kind === 'benchmark' || j.checkPassed != null) && ['completed','installed_not_selected'].includes(j.state));
    const perf = (this.doc.performance || []).find(p => p.route === 'local' && sameModel(p.model, model.id));
    const plans = (this.doc.routing?.plans || '').split(',').map(p => p.trim().split('@'));
    const digest = s => s?.replace(/^sha256:/i, '').toLowerCase();
    const plan = plans.find(([tag,, ,hash]) => sameModel(tag, model.id) && hash && digest(hash) === digest(model.digest));
    const tool = jobs.find(j => j.scenario === 'tool' && j.checkPassed != null);
    return {model, bench, perf, plan, tool};
  }

  _memory(panel) {
    const hardware = this.doc.hardware;
    const reserve = this.doc.routing?.headroomMiB;
    const gpus = hardware?.sample?.gpus || [];
    const known = gpus.length && gpus.every(g => g.vramTotalBytes > 0 && Number.isFinite(g.vramUsedBytes) &&
      g.vramUsedBytes >= 0 && g.vramUsedBytes <= g.vramTotalBytes);
    if (!known || !this.doc.online || hardware.stale !== false || !Number.isFinite(reserve)) {
      panel.append(elem('p', 'Available VRAM unknown. Fresh GPU readings and configured headroom are required.'));
      return null;
    }
    const total = gpus.reduce((sum,g) => sum + g.vramTotalBytes, 0);
    const used = gpus.reduce((sum,g) => sum + g.vramUsedBytes, 0);
    const headroom = reserve * 1048576;
    const free = Math.max(0, total - used - headroom);
    const summary = elem('p', `VRAM at ${new Date(this.inventoryTime).toLocaleTimeString()} · ${gb(used)} used · ${gb(headroom)} reserved · ${gb(free)} available of ${gb(total)}`);
    const bar = elem('div');
    bar.className = 'vram';
    for (const [amount, color] of [[used, 'var(--primary-color, #168acf)'], [headroom, 'var(--warning-color, #e29727)']]) {
      const segment = elem('span');
      segment.style.width = 100 * amount / total + '%';
      segment.style.background = color;
      bar.append(segment);
    }
    panel.append(summary, bar);
    if (gpus.length > 1) panel.append(elem('p', 'Combined GPU capacity. Individual devices may have less room.'));
    return free;
  }

  _fit({model, plan}, free) {
    if (!this.doc.online || free == null) return 'Capacity unknown';
    if (model.running) return model.loadedDigest && model.digest && model.loadedDigest !== model.digest
      ? 'Loaded version differs from installed version' : 'Already loaded';
    if (!plan) return 'No matching calibrated plan';
    const budget = Number(plan[2]) * 1048576;
    return `${gb(budget)} at ${plan[1]} tokens · ${budget > free ? 'Exceeds available VRAM' : 'Within reported capacity'}`;
  }

  renderComparison() {
    const panel = this.comparison;
    panel.replaceChildren();
    const models = this.doc.local || [];
    panel.hidden = !models.length;
    if (panel.hidden) return;
    panel.append(elem('h3', 'Compare installed models'));
    const free = this._memory(panel);
    const controls = elem('div');
    controls.className = 'row';
    const select = (label, options, current, onChange) => {
      const input = elem('select');
      input.setAttribute('aria-label', label);
      for (const [value, text] of options) input.append(new Option(text, value));
      input.value = current;
      input.addEventListener('change', () => { onChange(input.value); this.assignment = null; this.renderComparison(); });
      input.disabled = !!this.assigning;
      const wrap = elem('label', label);
      wrap.append(input);
      controls.append(wrap);
    };
    this.workload ||= 'simple';
    select('Compare workload', [...this.scenario.options].map(o => [o.value, o.textContent]), this.workload, value => this.workload = value);
    const profiles = Object.keys(this.doc.routing?.profiles || {});
    if (!profiles.includes(this.targetProfile)) this.targetProfile = profiles.includes('voice') ? 'voice' : profiles[0];
    if (profiles.length) select('Target profile', profiles.map(name => [name, name]), this.targetProfile, value => this.targetProfile = value);
    panel.append(controls);
    this.picks = this.picks?.filter(id => models.some(m => m.id === id)) || [];
    if (!this.customPicks || !this.picks.length) this.picks = models.slice(0, 3).map(m => m.id);
    const choices = elem('div');
    choices.className = 'row choices';
    for (const model of models) {
      const label = elem('label');
      const check = elem('input');
      check.type = 'checkbox';
      check.checked = this.picks.includes(model.id);
      check.disabled = !!this.assigning || (check.checked ? this.picks.length === 1 : this.picks.length >= 4);
      check.addEventListener('change', () => {
        this.customPicks = true;
        this.picks = check.checked ? [...this.picks, model.id] : this.picks.filter(id => id !== model.id);
        this.assignment = null;
        this.renderComparison();
      });
      label.append(check, model.id);
      choices.append(label);
    }
    panel.append(elem('p','Choose up to four models. Benchmarks use the latest recorded run of the selected workload. Live request averages use retained successes for each tag.'), choices);
    const wrapper = elem('div');
    wrapper.className = 'matrix';
    const table = elem('table');
    wrapper.append(table);
    const items = this.picks.map(id => this._measure(models.find(m => m.id === id)));
    const row = (label, get) => {
      const tr = elem('tr');
      tr.append(elem('th', label));
      for (const data of items) {
        const cell = elem('td');
        cell.append(get(data));
        tr.append(cell);
      }
      table.append(tr);
    };
    const rate = value => Number.isFinite(value) ? value.toFixed(1) + ' tok/s' : '—';
    const seconds = value => Number.isFinite(value) ? time(value) : '—';
    row('Model', d => elem('strong', d.model.id));
    row('Configuration', d => this.references(d.model));
    row('Reported VRAM', d => gb(d.model.vramBytes));
    row('Load estimate', d => this._fit(d, free));
    row('Workload check', d => d.bench ? d.bench.checkPassed == null ? 'Measured' : d.bench.checkPassed ? 'Passed' : 'Failed' : 'No result');
    if (profiles.length) row('Profile guidance', d => {
      if (this.targetProfile.startsWith('voice')) {
        if (!d.tool) return 'Test tool calling before using Assist actions';
        if (!d.tool.checkPassed) return 'Assist actions may fail';
        return 'Tool check passed · compare first-byte times for voice';
      }
      if (d.bench?.checkPassed === false) return 'Check failed · try another model for this workload';
      if (!d.bench) return 'Run this workload to assess fit';
      const times = items.filter(i => i.bench?.checkPassed && Number.isFinite(i.bench.seconds)).map(i => i.bench.seconds);
      if (d.bench.checkPassed && times.length > 1 && d.bench.seconds === Math.min(...times))
        return 'Fastest passing run in this comparison';
      return d.bench.checkPassed ? 'Passed this workload' : 'Speed measured · quality unverified';
    });
    row('Benchmark speed', d => rate(d.bench?.tokensPerSecond));
    row('Benchmark time', d => seconds(d.bench?.seconds));
    row('Model load', d => seconds(d.bench?.loadSeconds));
    row('Mean first byte', d => seconds(d.perf?.meanFirstByteSeconds));
    row('Mean generation', d => rate(d.perf?.meanTokensPerSecond));
    row('Successful requests', d => String(d.perf?.samples ?? '—'));
    row('Tool calling', d => d.tool ? (d.tool.checkPassed ? 'Passed' : 'Failed') : 'Untested');
    if (profiles.length) row('Assignment', data => {
      const { model } = data;
      const already = !this.doc.routing.profiles[this.targetProfile].pool && sameModel(this.doc.routing.profiles[this.targetProfile].override, model.id);
      const button = this.button(already ? 'Assigned' : 'Review assignment', () => this._reviewAssignment(data, free));
      button.setAttribute('aria-label', button.textContent + ' · ' + model.id);
      button.disabled = already || !!this.assigning || !this.doc.online;
      return button;
    });
    panel.append(wrapper);
    const note = elem('p', !this.doc.online ? 'Last known inventory. Reconnect the desktop to assign models.'
      : !profiles.length ? 'Refresh the library after gateway settings become available to assign models.'
      : 'Unassigned means outside the default, overrides and pools. Other clients can still use the model. Results may include earlier versions of a tag.');
    note.className = 'muted';
    panel.append(note);
    this.assignStatus = elem('p', this.assignMessage || '');
    this.assignStatus.setAttribute('role', 'status');
    panel.append(this.assignStatus);
    const review = this.assignment;
    if (!review) return;
    const box = elem('section');
    box.append(elem('strong', `${review.profile} · ${review.previous} → ${review.model}`));
    for (const text of review.notes) box.append(elem('p', text));
    const apply = this.button('Confirm assignment', () => this._assign(review));
    const cancel = this.button('Cancel assignment', () => { this.assignment = null; this.assignMessage = ''; this.renderComparison(); });
    apply.disabled = cancel.disabled = !!this.assigning;
    box.append(apply, cancel);
    panel.append(box);
  }

  async _reviewAssignment(data, free) {
    const { model, tool, bench } = data;
    const profile = this.targetProfile;
    const routing = this.doc.routing;
    const current = routing.profiles[profile];
    const serial = this.serial;
    this.assignment = null;
    this.assigning = true;
    this.assignMessage = 'Checking local model compatibility…';
    this.renderComparison();
    try {
      const detail = await this.ws('detail', {model:model.id});
      const notes = ['At last library refresh · ' + this._fit(data, free)];
      if (serial !== this.serial) return;
      if (routing.revision !== this.doc.routing?.revision || !this.doc.online)
        throw Error('Inventory or configuration changed. Refresh the library and review again.');
      if (current.pool) notes.push('This removes the profile’s model pool. Other profiles are unchanged.');
      if (detail.capabilities?.length && !detail.capabilities.includes('completion')) {
        throw Error('This model does not advertise completion support.');
      }
      if (!detail.capabilities?.includes('tools') || tool?.checkPassed === false) {
        notes.push(tool?.checkPassed === false ? 'The last tool-calling check failed. Assist actions may fail.'
          : 'Tool support is unverified. Run a tool-calling benchmark before relying on Assist actions.');
      }
      if (bench?.checkPassed === false) notes.push('This model failed the selected workload check.');
      notes.push('Cloud permissions stay unchanged. A pipeline snapshot is saved before the update.');
      this.assignment = {model:model.id, profile, revision:routing.revision, pool:current.pool, notes,
        previous:current.pool || current.override || routing.defaultModel || 'Default'};
      this.assignMessage = '';
    } catch (e) {
      if (serial === this.serial) this.assignMessage = e.message || 'Could not verify local compatibility.';
    } finally {
      if (serial === this.serial) { this.assigning = false; this.renderComparison(); }
    }
  }

  async _assign(review) {
    if (this.assigning || review !== this.assignment || !this._hass?.user?.is_admin) return;
    const key = review.profile === 'interactive' ? 'balanced' : review.profile.replaceAll('-', '_');
    const changes = { [key + '_local_model_override']: review.model };
    if (review.pool) changes[key + '_local_pool'] = '';
    const serial = this.serial;
    this.assigning = true;
    this.assignMessage = 'Assigning model…';
    this.renderComparison();
    try {
      await this._hass.callWS({type:'call_service', domain:'local_first_ai_gateway', service:'apply_pipeline_changes',
        return_response:true, service_data:{changes, revision:review.revision, confirm:true,
          ...(this.config.config_entry_id ? {config_entry_id:this.config.config_entry_id} : {})}});
      if (serial !== this.serial) return;
      this.assignment = null;
      this.assignMessage = `${review.model} assigned to ${review.profile}.`;
      try { await this.refresh(); }
      catch { if (serial === this.serial) this.assignMessage += ' Refresh the library to see current settings.'; }
    } catch (e) {
      if (serial === this.serial) this.assignMessage = e.message || 'Assignment failed. Refresh the library and retry.';
    } finally {
      if (serial === this.serial) { this.assigning = false; this.renderComparison(); }
    }
  }
  renderHardware(){this.hardware.replaceChildren();const h=this.doc.hardware;if(!h?.sample){this.hardware.append(elem('p','Desktop hardware telemetry unavailable.'));return;}const s=h.sample;this.hardware.append(elem('p',h.stale?'Last known hardware sample (stale)':'Desktop hardware · agent reported'));this.chips(this.hardware,[`RAM ${gb(s.ramFreeBytes)} free / ${gb(s.ramTotalBytes)}`,`Model disk ${gb(s.diskFreeBytes)} free / ${gb(s.diskTotalBytes)}`]);for(const gpu of s.gpus||[]){this.chips(this.hardware,[gpu.name,`${gb(gpu.vramUsedBytes)} / ${gb(gpu.vramTotalBytes)} VRAM`,gpu.temperatureC!=null?`${gpu.temperatureC} °C`:'Temperature unknown',gpu.utilizationPercent!=null?`${gpu.utilizationPercent}% GPU`:'Utilization unknown']);}}
  configureLibrary(native){
    if(this.native===native)return;
    this.native=native;
    this.remote.replaceChildren();
    this.tag.value='';
    this.localHeading.textContent=native?'Local GGUF models':'Local Ollama models';
    this.localNote.textContent=native
      ? 'Search public Hugging Face repositories, choose a single GGUF file and check its size. Downloads resume on retry and are verified before installation. Dual installations share compatible downloads with Ollama. Use Details to check tool support.'
      : 'Select an installed model or enter an exact Ollama library tag. A missing model is downloaded and verified before changing the active model.';
    this.libraryLink.textContent=native?'Browse GGUF models':'Browse Ollama library';
    this.libraryLink.href=native?'https://huggingface.co/models?library=gguf':'https://ollama.com/search';
    this.searchLibrary.textContent=native?'Search Hugging Face':'Search Ollama';
    this.tag.placeholder=native?'owner/repository:filename.gguf':'e.g. qwen3:8b';
    this.tag.setAttribute('aria-label',native?'Hugging Face GGUF tag':'Ollama model tag');
  }
  renderRemote(models,tags){
    if(this.native){
      this.remote.replaceChildren();
      for(const m of models){
        const section=elem('section');section.append(elem('strong',m.id));
        const row=elem('div');row.className='row';
        if(!tags)row.append(this.button('GGUF variants',()=>this.run(async()=>{
          const r=await this.ws('browse',{family:m.id});
          this.renderRemote(r.models||[],true);
        })));
        else {
          const sample=this.doc.hardware?.stale?null:this.doc.hardware?.sample;
          const free=Math.max(0,...(sample?.gpus||[]).map(g=>(g.vramTotalBytes||0)-(g.vramUsedBytes||0)));
          section.append(elem('p',gb(m.bytes)+' download · '+gb(m.bytes)+' weights before context, cache and runtime overhead'));
          if(sample?.diskFreeBytes!=null && m.bytes>sample.diskFreeBytes)section.append(elem('p','Insufficient free disk space.'));
          if(sample?.ramFreeBytes!=null && m.bytes>sample.ramFreeBytes)section.append(elem('p','Weights exceed free system RAM.'));
          if(free && m.bytes>free)section.append(elem('p','Weights exceed free VRAM. Partial GPU offload may be needed.'));
          row.append(this.button('Download GGUF',()=>this.job('pull',m.id)),this.button('Select / install',()=>this.job('select',m.id)));
        }
        section.append(row);this.remote.append(section);
      }
      if(!models.length)this.remote.append(elem('p','No compatible single-file GGUF results found.'));
      return;
    }
    this.remote.replaceChildren();for(const m of models.slice(0,200)){const section=elem('section');section.append(elem('strong',m.id));const row=elem('div');row.className='row';if(!tags){row.append(this.button('Variants',()=>this.run(async()=>{const r=await this.ws('browse',{family:m.id});this.renderRemote(r.models||[],true);})));}row.append(this.button('Check download size',()=>this.run(async()=>{const r=await this.ws('remote_size',{model:m.id});const label=elem('p',`Download layers: ${gb(r.bytes)} (public manifest; not a VRAM estimate)`);section.append(label);const hardware=this.doc.hardware;if(!hardware?.stale&&r.bytes>0&&hardware.sample?.diskFreeBytes!=null&&r.bytes>hardware.sample.diskFreeBytes)section.append(elem('p','Download may exceed free disk space.'));if(!hardware?.stale&&r.bytes>0&&hardware.sample?.gpus?.length){const total=Math.max(...hardware.sample.gpus.map(g=>g.vramTotalBytes||0));const free=Math.max(...hardware.sample.gpus.map(g=>Math.max(0,(g.vramTotalBytes||0)-(g.vramUsedBytes||0))));if(total>0)section.append(elem('p',r.bytes>total?'Model files exceed a single GPU’s total VRAM; offload may be needed.':r.bytes>free?'Model files exceed currently free VRAM; loading may require evicting models.':'Model files fit within currently free VRAM by size alone; context and runtime overhead are not included.'));}})),this.button('Select / install',()=>this.job('select',m.id)));section.append(row);this.remote.append(section);}if(!models.length)this.remote.append(elem('p','No results. Enter an exact model tag instead.'));}
  sharingChips(m){
    if(!this.native)return [];
    if(m.source==='ollama_import')return ['From Ollama · read only'];
    const label={
      shared:'Shared with Ollama',pending:'Ollama sharing pending',failed:'Ollama sharing failed · native available',
      unsupported:'Tag unsupported by Ollama',conflict:'Ollama tag already in use',unlinked:'Ollama entry removed'
    }[m.ollamaShare];
    return typeof label==='string'?[label]:[];
  }
  voiceControls(){
    const panel=elem('details');panel.hidden=true;
    panel.append(elem('summary','Voice benchmark settings'));
    const field=(title,tag)=>{
      const label=elem('label',title+' '),control=elem(tag);
      label.append(control);panel.append(label);return control;
    };
    this.voiceAgent=field('Ollama conversation agent','select');
    this.voiceSpeech=field('Wyoming speech','select');
    this.voiceWindow=field('Simulated transcription window (ms)','input');
    Object.assign(this.voiceWindow,{type:'number',min:'0',max:'5000',value:'1000',required:true});
    panel.append(elem('p','Use a fresh prompt and tool definitions for your administrator account. Choose a Wyoming voice to measure audio without playback. Unload the models before starting.'));
    this.voicePanel=panel;
    return panel;
  }
  refreshVoice(){
    const choices=this.doc.voiceChoices;
    this.voicePanel.hidden=!choices;
    if(!choices)return;
    const set=(select,ids,empty)=>{
      const prev=select.value;
      select.replaceChildren();
      if(empty)select.append(new Option(empty,''));
      for(const id of ids||[])select.append(new Option(this._hass.states?.[id]?.attributes?.friendly_name||id,id));
      if(prev && ids?.includes(prev))select.value=prev;
    };
    set(this.voiceAgent,choices.agents,choices.agents?.length?'':'No available Ollama agent');
    set(this.voiceSpeech,choices.speech,'Text timing only');
  }
  voiceJob(model){
    const agent=this.voiceAgent.value,speech=this.voiceSpeech.value;
    if(!agent||!this.voiceWindow.checkValidity()){
      this.voicePanel.open=true;
      this.voicePanel.scrollIntoView({block:'nearest'});
      this.message.textContent='Select an Ollama agent and a window from 0 to 5000 ms.';
      return;
    }
    const engines=this.doc.canCompareBackends?'both local engines':'native llama.cpp';
    const question='Benchmark '+model+' on '+engines+'? This sends the system prompt and tool definitions prepared for your administrator account by '+agent+' to the desktop. '+(speech?'Generated replies go to '+speech+' for synthesis without playback. ':'Only text replies are timed. ')+'No tools run. This occupies the local inference slot for several minutes.';
    if(!confirm(question))return;
    this.run(async()=>{
      await this.ws('voice',{model,agent,speech,overlap_ms:this.voiceWindow.valueAsNumber,confirm:true,wake:this.wake.checked});
      await this.refresh();this.jobs.scrollIntoView({block:'nearest'});
    });
  }
  voiceResults(section,voice,model){
    const ms=n=>Number.isFinite(n)?n.toFixed(1)+' ms':'—';
    const timing=t=>t?.count?ms(t.p50)+' / '+ms(t.p95)+' ('+t.count+')':'—';
    const percent=n=>Number.isFinite(n)?n.toFixed(1)+'%':'—';
    section.append(elem('p',voice.overlapMs+' ms overlap · '+voice.tools+' tools · '+(voice.synthesize?'Wyoming audio':'Text only')));
    for(const [name,engine] of [['Ollama',voice.ollama],['llama.cpp',voice.native]]){
      if(!engine)continue;
      const wrap=elem('div');wrap.className='engine-results';
      const table=elem('table');table.setAttribute('aria-label',name+' voice benchmark');
      const head=elem('tr');
      for(const label of [name,'Model only','Early prompt'])head.append(elem('th',label));
      table.append(head);
      const row=(label,format)=>{
        const tr=elem('tr');tr.append(elem('th',label));
        for(const mode of [engine.baseline,engine.early])tr.append(elem('td',format(mode)));
        table.append(tr);
      };
      row('First reply',m=>ms(m.firstReplyMs?.p50));
      row('All replies',m=>timing(m.replyMs));
      if(voice.synthesize)row('First audio',m=>timing(m.audioMs));
      row('Complete replies',m=>m.replyMs.count+' / '+m.speechTrials);
      row('Early processing',m=>ms(m.primeMs?.p50));
      row('First prompt cached',m=>percent(m.firstCachedPercent));
      row('Later prompts cached',m=>percent(m.laterCachedPercent));
      row('Exact tool calls',m=>m.toolTrials?m.toolPasses+' / '+m.toolTrials:'—');
      wrap.append(table);section.append(wrap);
      const saved=voice.synthesize?engine.firstAudioSavedMs:engine.firstReplySavedMs;
      if(saved?.count) section.append(elem('p',name+' · First-turn '+(voice.synthesize?'audio':'reply')+' arrived '+ms(Math.abs(saved.p50))+(saved.p50<0?' later':' earlier')+' with early processing (median of '+saved.count+' pairs).'));
    }
    section.append(elem('p','All replies and audio show p50 / p95 (samples) from simulated transcript completion. Audio includes synthesis and network time. Missing values show —. Small samples make p95 sensitive to a single slow turn.'));
    const reference=elem('p');
    section.append(this.button('Check recorded Assist timings',()=>this.run(async()=>{
      const data=await this.ws('voice_reference',{model});
      reference.textContent='Recorded local runs for this model across backends, from final transcript · First audio '+timing(data.sttFinalToFirstAudioMs)+' · Playback start '+timing(data.sttFinalToPlaybackMs);
    })),reference);
  }
  compareEngines(model){
    const text='Compare Ollama and llama.cpp on '+model+'? Both engines must be unloaded. This runs local synthetic prompts and three simulated tool requests on each engine. No tools are executed. The benchmark releases each test model and leaves your settings unchanged.';
    if(!confirm(text))return;
    this.run(async()=>{
      await this.ws('job',{kind:'compare',model,confirm:true,wake:this.wake.checked});
      await this.refresh();
      this.jobs.scrollIntoView({block:'nearest'});
    });
  }
  engineResults(section,comparison,model){
    const {ollama,native,context,phase}=comparison;
    section.append(elem('p',phase+' · '+context+' token context'));
    if(comparison.voice)return this.voiceResults(section,comparison.voice,model);
    if(!ollama&&!native)return;
    const wrap=elem('div');wrap.className='engine-results';
    const table=elem('table');table.setAttribute('aria-label','Backend benchmark results');
    const header=elem('tr');
    for(const text of ['Measurement','Ollama','llama.cpp']){
      const th=elem('th',text);th.scope='col';header.append(th);
    }
    table.append(header);
    const row=(title,field,format,direction=0)=>{
      const tr=elem('tr'),label=elem('th',title);label.scope='row';tr.append(label);
      for(const [engine,other] of [[ollama,native],[native,ollama]]){
        const value=engine?.[field],alt=other?.[field];
        const cell=elem('td',Number.isFinite(value)?format(value,engine):'—');
        if(Number.isFinite(value)&&Number.isFinite(alt)&&(value-alt)*direction>0)cell.className='better';
        tr.append(cell);
      }
      table.append(tr);
    };
    const ms=n=>n.toFixed(1)+' ms';
    row('Cold first token','coldFirstMs',ms,-1);
    row('Warm first token','warmFirstMs',ms,-1);
    row('Repeated first token','repeatFirstMs',ms,-1);
    row('Generation','tokensPerSecond',n=>n.toFixed(1)+' tok/s',1);
    row('Fresh prompt','freshPromptMs',ms,-1);
    row('Repeated prompt','repeatPromptMs',ms,-1);
    row('Repeated tokens cached','cachedPercent',n=>n.toFixed(1)+'%',1);
    row('Resident VRAM increase','residentVramDeltaBytes',gb,-1);
    row('Valid tool calls','toolPasses',(n,e)=>e.toolsRejected?'Rejected':n+' / '+e.toolTrials);
    wrap.append(table);section.append(wrap);
    section.append(elem('p','Warm and repeated times are medians of three trials. First token includes reasoning. VRAM is the sampled desktop increase. A dash means no measurement.'));
  }
  renderLocal(){this.refreshVoice();this.local.replaceChildren();const models=this.doc.local||[];const loaded=models.filter(m=>m.running);this.local.append(elem('p',`Active: ${this.doc.activeModel||'None'} · ${this.doc.online?'Desktop reachable':'Desktop offline / last known inventory'}`));if(loaded.length){const bar=elem('section');bar.append(elem('strong',`Loaded in VRAM (${loaded.length})`));const barRow=elem('div');barRow.className='row';for(const m of loaded){const label=m.vramBytes!=null?`Unload ${m.id} (${gb(m.vramBytes)})`:`Unload ${m.id}`;barRow.append(this.button(label,()=>this.unloadModel(m.id)));}if(loaded.length>1)barRow.append(this.button('Unload all',()=>this.unloadModel(null)));bar.append(barRow);this.local.append(bar);}for(const m of models){const section=elem('section');section.append(elem('strong',m.id));this.chips(section,[...this.sharingChips(m),...(m.running?['Loaded',...(m.loadedContext?[`Context ${m.loadedContext}`]:[])]:[]),`${gb(m.bytes)} disk`,m.vramBytes===null||m.vramBytes===undefined?'VRAM unknown / not loaded':`${gb(m.vramBytes)} reported VRAM`,m.parameters||'Parameters unknown',m.quantization||'Quantization unknown',...(m.loadedBytes!=null&&m.vramBytes!=null?[`${gb(Math.max(0,m.loadedBytes-m.vramBytes))} reported non-VRAM memory`]:[]),...this.speedChips(m.id,'local')]);const row=elem('div');row.className='row';if(m.running){row.append(this.button('Unload',()=>this.unloadModel(m.id)));}else{row.append(this.button('Load',()=>this.loadModel(m.id)));}row.append(this.button('Details',()=>this.run(async()=>{const d=await this.ws('detail',{model:m.id});section.append(elem('p',`Context: ${d.context??'Unknown'} · Capabilities: ${(d.capabilities||[]).join(', ')||'Unknown'}`));})),this.button('Select',()=>this.job('select',m.id)),this.button('Benchmark',()=>this.job('benchmark',m.id)),this.button('Calibrate VRAM',()=>this.calibrate(m.id)));if(this.doc.canCompareBackends && (!this.native || m.ollamaShare==='shared' || m.source==='ollama_import')){
      const button=this.button('Compare backends',()=>this.compareEngines(m.id));
      button.disabled=loaded.length>0 || (this.doc.jobs||[]).some(j=>['running','waiting_for_desktop'].includes(j.state));
      button.title=button.disabled?'Unload running models and finish pending jobs first.':'Run the same GGUF on Ollama and llama.cpp';
      row.append(button);
    }
    if(this.doc.voiceChoices && (!this.doc.canCompareBackends || !this.native || m.ollamaShare==='shared' || m.source==='ollama_import')){
      const button=this.button('Voice benchmark',()=>this.voiceJob(m.id));
      button.disabled=loaded.length>0 || (this.doc.jobs||[]).some(j=>['running','waiting_for_desktop'].includes(j.state));
      button.title=button.disabled?'Unload running models and finish pending jobs first.':'Test the Home Assistant prompt and speech latency';
      row.append(button);
    }
    if((!this.native || m.source==='huggingface') && (this.doc.activeModel||'').replace(/:latest$/,'').toLowerCase()!==m.id.replace(/:latest$/,'').toLowerCase())row.append(this.button('Delete download',()=>this.job('delete',m.id)));section.append(row);this.local.append(section);}}
  loadModel(model){if(!model)return;this.run(async()=>{await this.ws('load',{model,confirm:true,wake:this.wake.checked});await this.refresh();});}
  unloadModel(model){this.run(async()=>{await this.ws('unload',{...(model?{model}:{}),confirm:true});await this.refresh();});}
  job(kind,model){if(!model)return;if(!confirm(`${kind} ${model}? ${kind==='delete'?'This removes the entry from the selected backend. A shared model stays available through the other backend and may still occupy disk space.':'Local model work can temporarily occupy the inference slot.'}`))return;this.run(async()=>{await this.ws('job',{kind,model,confirm:true,wake:this.wake.checked,benchmark:kind==='select'&&this.afterBenchmark.checked,scenario:this.scenario.value});await this.refresh();});}
  calibrate(model){
    const context=Number(prompt('Allocated context (tokens, 128–65536)','4096'));
    if(!Number.isInteger(context)||context<128||context>65536)return;
    const budget=Number(prompt('Conservative maximum incremental VRAM budget (MiB). Must fit free VRAM minus headroom.','8192'));
    if(!Number.isInteger(budget)||budget<1||budget>131072)return;
    if(!confirm(`Calibrate ${model} at ${context} tokens with a ${budget} MiB budget? Requires exclusive model management, fresh GPU telemetry and no loaded models. Sampled peaks are estimates, not a hard GPU limit.`))return;
    const apply=confirm('Apply the resulting conservative cold-load plan automatically if validation passes and settings are unchanged? Cancel keeps the result for manual review.');
    this.run(async()=>{await this.ws('job',{kind:'calibrate',model,confirm:true,wake:this.wake.checked,calibration_context:context,calibration_budget_mib:budget,apply_calibration:apply});await this.refresh();});
  }
  renderJobs(){this.jobs.replaceChildren();for(const j of (this.doc.jobs||[]).slice(0,20)){const section=elem('section');section.append(elem('strong',`${j.kind} · ${j.model} · ${j.state}${j.kind==='benchmark'?' · '+j.scenario:''}`));if(j.comparison)this.engineResults(section,j.comparison,j.model);if(j.total>0&&j.state==='running'){const p=elem('progress');p.max=j.total;p.value=j.completed||0;section.append(p,elem('p',`Current blob: ${gb(j.completed)} / ${gb(j.total)}`));}if(j.seconds!=null)this.chips(section,[`Total ${time(j.seconds)}`,`${j.tokensPerSecond?.toFixed(1)??'Unknown'} tok/s`,`Load ${time(j.loadSeconds)}`,`Prompt ${time(j.promptSeconds)}`,...(j.checkPassed==null?[]:[j.checkPassed?'Check passed':'Check failed'])]);if(j.calibrationPlan){this.chips(section,[`Context ${j.calibrationContext}`,`Observed incremental high-water ${gb(j.calibrationSampledPeakBytes)}`,`Resident ${gb(j.calibrationResidentBytes)}`,`${j.calibrationSamples} distinct samples`,`Sample-based recommendation ${j.calibrationRecommendedMiB??"Unknown"} MiB`,`Reservation ${j.calibrationBudgetMiB} MiB`,j.calibrationApplied?'Plan applied':'Plan not applied']);section.append(elem('code',j.calibrationPlan));}if(j.error)section.append(elem('p',j.error));if(['running','waiting_for_desktop'].includes(j.state))section.append(this.button('Cancel',()=>this.run(async()=>{await this.ws('cancel',{job_id:j.id});await this.refresh();})));if(['failed','cancelled','interrupted','installed_not_selected'].includes(j.state)&&j.kind!=='storage')section.append(this.button('Retry',()=>j.kind==='calibrate'?this.calibrate(j.model):j.kind==='compare'?this.compareEngines(j.model):j.kind==='voice'?this.voiceJob(j.model):this.job(j.kind,j.model)));this.jobs.append(section);}if(!this.doc.jobs?.length)this.jobs.append(elem('p','No model jobs yet.'));}
  renderStats(){this.stats.replaceChildren();const metric=this.sort.value;const rows=[...(this.doc.performance||[])].sort((a,b)=>metric==='meanTotalSeconds'?(a[metric]??Infinity)-(b[metric]??Infinity):(b[metric]??-1)-(a[metric]??-1));for(const p of rows){const section=elem('section');section.append(elem('strong',`${p.model} · ${p.provider||p.route||'unknown'}`));this.chips(section,[`${p.samples} accepted requests`,`First byte ${time(p.meanFirstByteSeconds)}`,`Total ${time(p.meanTotalSeconds)}`,...(p.route==='cloud'?[`First content ${time(p.meanCloudFirstContentSeconds)}`,`Observed output ${p.meanObservedCloudTokensPerSecond?.toFixed(1)??'Unknown'} tok/s (estimate)`]:[`Generation ${p.meanTokensPerSecond?.toFixed(1)??'Unknown'} tok/s`,`Local first progress ${time(p.meanLocalFirstProgressSeconds)}`,`Mean prompt cache hit ${p.meanPromptCacheHitPercent?.toFixed(1)??'Unknown'}%`,`Uncached prompt ${p.meanUncachedPromptTokensPerSecond?.toFixed(1)??'Unknown'} tok/s`]),`Effective ${p.meanEffectiveTokensPerSecond?.toFixed(1)??'Unknown'} tok/s`]);this.stats.append(section);}if(!this.doc.performance?.length)this.stats.append(elem('p','No retained successful inference measurements.'));}
}
if(!customElements.get('local-first-ai-gateway-models'))customElements.define('local-first-ai-gateway-models',GatewayModelsCard);
window.customCards=window.customCards||[];if(!window.customCards.some(x=>x.type==='local-first-ai-gateway-models'))window.customCards.push({type:'local-first-ai-gateway-models',name:'AI Gateway Model Library',description:'Discovery, downloads and model performance'});
