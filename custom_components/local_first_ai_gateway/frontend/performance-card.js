// Standalone Lovelace card, also opened on demand by the existing History card.
(() => {
  const name = 'local-first-ai-gateway-performance';
  const dimensions = {release:'Gateway version',revision:'Configuration revision',integration:'Integration',
    agent:'Windows agent',schema:'Entity API',profile:'Profile',model:'Model',digest:'Model digest',
    satellite:'Satellite',load:'Model load',kind:'Request type',tools:'Tools supplied',
    stt:'Transcription',turn:'Smart Turn backend',route:'Answer route'};
  const timings = {
    lastSpeechToPlaybackStart:'Last voiced frame → playback start',
    lastSpeechToFirstAudio:'Last voiced frame → first audio',
    lastSpeechToDeviceAction:'Last voiced frame → verified device change',
    speechToAudio:'Detected end → first audio',endpoint:'End detection',smartTurn:'Smart Turn',
    stt:'Transcription',context:'Entity context',tts:'TTS → first audio',total:'Completed requests',
    toolOffer:'First usable tool offer',budget:'Local first content budget',offerLag:'Local offer after cloud dispatch',
    firstText:'First streamed text',queue:'Queue',load:'Model loading'};
  function el(tag, text, cls) {
    const node = document.createElement(tag);
    if (text != null) node.textContent = text;
    if (cls) node.className = cls;
    return node;
  }
  function button(label, fn) {
    const b = el('button',label);
    b.onclick = fn;
    return b;
  }
  function select(label, options, selected, change) {
    const box = el('label',label);
    const input = el('select');
    input.setAttribute('aria-label',label);
    for (const [value,text] of options) input.add(new Option(text,value));
    input.value = selected;
    input.onchange = () => change(input.value);
    box.append(input);
    return box;
  }
  const format = (n,unit='') => Number.isFinite(n)
    ? n.toLocaleString(undefined,{maximumFractionDigits:unit===' USD'?4:1})+unit : '—';
  const css = `
  :host{display:block;color:var(--primary-text-color)}
  ha-card{display:block;padding:18px;margin:12px 0}
  header,.controls{display:flex;align-items:center;flex-wrap:wrap;gap:12px}
  header{justify-content:space-between}
  h2,h3{font-weight:550;margin:.45em 0} h2{font-size:1.28rem} h3{font-size:1.05rem}
  p,label,summary{line-height:1.55;color:var(--secondary-text-color);font-size:.89rem}
  button,select{font:inherit;background:var(--card-background-color);border:1px solid var(--divider-color,#aaa);
    color:inherit;border-radius:8px;cursor:pointer;padding:7px;max-width:210px}
  select{display:block;color:var(--primary-text-color);margin-top:3px}
  button,summary{cursor:pointer;color:var(--primary-color);font-weight:550}
  details{margin:12px 0}summary{padding:6px 0}
  section{overflow:auto}table{border-collapse:collapse;width:100%;font-size:.91rem;font-variant-numeric:tabular-nums}
  td,th{padding:10px 6px;border-bottom:1px solid var(--divider-color,#ddd);text-align:right;white-space:nowrap}
  th{max-width:190px;text-overflow:ellipsis;overflow:hidden}
  td:first-child,th:first-child{text-align:left}
  .good{color:var(--success-color,#238354)} .bad{color:var(--warning-color,#bc6216)}
  .note{border-left:3px solid var(--primary-color);padding:4px 12px}
  article{padding:14px 0;border-top:1px solid var(--divider-color)}
  `;
  class PerformanceCard extends HTMLElement {
    constructor() {super(); this.attachShadow({mode:'open'}); this.seq=0;}
    setConfig(cfg) {
      this.cfg=cfg;
      this.query={groupBy:'release',filters:{}};
      this.loaded=false;
      this.start();
    }
    connectedCallback() {this.start();}
    disconnectedCallback() {this.loaded=false; this.seq++;}
    set hass(value) {
      if (value?.user?.id!==this._hass?.user?.id || value?.user?.is_admin!==this._hass?.user?.is_admin) {
        this.seq++; this.loaded=false; this.shadowRoot.replaceChildren();
      }
      this._hass=value;
      this.start();
    }
    start() {
      if (!this.isConnected || !this.cfg || !this._hass || this.loaded) return;
      this.loaded=true;
      if (!this._hass.user?.is_admin) { this.shadowRoot.replaceChildren(el('p','Administrator access required.')); return; }
      this.refresh();
    }
    async refresh() {
      const seq=++this.seq;
      const card=el('ha-card'), header=el('header');
      header.append(el('h2','Performance'),button('Refresh',()=>this.refresh()));
      const status=el('p','Reading local measurements…');
      status.setAttribute('role','status');
      card.append(header,status);
      this.shadowRoot.replaceChildren(el('style',css),card);
      try {
        const data={query:this.query};
        if(this.cfg.config_entry_id) data.config_entry_id=this.cfg.config_entry_id;
        const result=await this._hass.callWS({type:'call_service',domain:'local_first_ai_gateway',
          service:'performance_report',service_data:data,return_response:true});
        if(seq!==this.seq) return;
        const report=result.response;
        this.controls(card, report);
        if(Number.isInteger(report.retentionDays)) {
          const info=el('p', report.retentionDays ? 'Performance summaries · '+report.retentionDays+' days. ' :
            'Performance archive disabled. ');
          const link=el('a','Configure retention and recommendations');
          link.href='ai-gateway-configuration?setting=performance_retention_days';
          info.append('Raw history and audio have separate limits. ',link);
          card.append(info);
        }
        this.renderSession(card,report);
        if (report.recordings) {
          const {saved,pending,dropped,failed,cancelled}=report.recordings;
          card.append(el('p', 'Diagnostic recordings since startup · '+saved+' saved · '+pending+' pending · '+
            dropped+' dropped · '+failed+' failed · '+cancelled+' canceled'));
        }
        status.textContent='Requests and voice runs are counted separately. Missing measurements are excluded.';
        if(!report.after) {card.append(el('p','No matching measurements. Clear filters or collect more requests.'));return;}
        this.renderTable(card,report);
        if(report.controls?.performance_advice_enabled!==false) this.renderSuggestions(card,report);
      } catch {
        if(seq===this.seq) status.textContent='Performance unavailable. Check gateway and integration versions, then refresh.';
      }
    }
    renderSuggestions(card,report) {
      const area=el('div'), hidden=new Set();
      const scope=[this.cfg.config_entry_id||'default',report.active?.release,report.active?.revision].join('.');
      const key='lfag.dismissed.'+scope;
      try { for(const value of JSON.parse(localStorage.getItem(key)||'[]')) hidden.add(value); } catch {}
      const save=()=>{try {localStorage.setItem(key,JSON.stringify([...hidden]));} catch {}};
      const render=()=>{
        area.replaceChildren(el('h3','Suggested trials'),
          el('p','Read-only advice for the current configuration. Change one setting manually, then compare revisions. Ratings only describe requests you reviewed.'));
        let shown=0;
        for(const tip of report.suggestions||[]) {
          if(hidden.has(tip.setting)) continue;
          shown++;
          const item=el('article');
          item.append(el('strong',tip.title),el('p',tip.scope+' · '+tip.confidence+' confidence'),
            el('p',tip.evidence+' '+tip.benefit),el('strong',tip.current+' → '+tip.trial),
            el('p',tip.tradeoff+' '+tip.verify));
          const controls=el('div',null,'controls'), link=el('a','Open setting');
          link.href='ai-gateway-configuration?setting='+encodeURIComponent(tip.setting);
          controls.append(link,button('Dismiss',()=>{hidden.add(tip.setting);save();render();}));
          item.append(controls);area.append(item);
        }
        if(!shown) {
          const c=report.controls||{};
          area.append(el('p','No active suggestion. Minimum evidence · '+(c.performance_advice_min_samples??10)+
            ' observations · '+(c.performance_advice_min_matches??3)+' matches · '+(c.performance_advice_min_percent??20)+'% match rate.'));
        }
        if(hidden.size) area.append(button('Restore dismissed suggestions',()=>{hidden.clear();save();render();}));
      };
      render();card.append(area);
    }
    controls(card,r) {
      const q=this.query, controls=el('div',null,'controls');
      const days=r.controls?.performance_report_days??90;
      const windows=[['','Default ('+days+' days)'],...[1,7,14,30,90,180,365,730].map(d=>[d,d+' days'])];
      const reset=()=>{delete q.current; delete q.previous; this.refresh();};
      controls.append(select('Compare by',Object.entries(dimensions),q.groupBy,v=>{
        q.groupBy=v; delete q.filters[v]; reset();
      }),select('Window',windows,q.days??'',v=>{if(v) q.days=Number(v);else delete q.days;reset();}));
      const choices=r.choices.map(v=>[v,r.labels?.[v]||v]);
      if(choices.length) {
        controls.append(select('Current',choices,r.current,v=>{q.current=v;delete q.previous;this.refresh();}));
        controls.append(select('Baseline',[['','Automatic'],...choices.filter(([v])=>v!==r.current)],r.previous||'',v=>{
          if(v) q.previous=v; else delete q.previous;
          this.refresh();
        }));
      }
      const filters=el('details'), group=el('div',null,'controls');
      filters.open=Object.keys(q.filters).length>0;
      filters.append(el('summary','Filter comparable workloads'),group);
      for(const [key,title] of Object.entries(dimensions)) {
        const options=r.options[key]||[];
        if(q.groupBy===key || (!options.length && !q.filters[key])) continue;
        group.append(select(title,[['','All'],...options.sort().map(v=>[v,r.labels?.[v]||v])],q.filters[key]||'',v=>{
          if(v) q.filters[key]=v; else delete q.filters[key];
          reset();
        }));
      }
      group.append(button('Clear filters',()=>{q.filters={};reset();}));
      card.append(controls,filters);
    }
    renderSession(card,r) {
      if (!r.pairs?.length && !r.entities && !r.corrections?.length) return;
      const area=el('details');
      area.append(el('summary','Satellite decisions and Assist tools'));
      const label=key=>r.labels?.[key]||key;
      for(const row of r.corrections||[]) {
        area.append(el('p','Rated wrong satellite · '+label(row.actual)+' → '+label(row.intended)+' · '+row.count+
          ' in the selected group (retained requests only)'));
      }
      area.append(el('p','The following observations cover this Home Assistant session. Comparison filters do not apply.'));
      if (r.pairs?.length) {
        area.append(el('h3','Recent competing satellites'));
        for(const pair of r.pairs) {
          const item=el('article'), d=pair.latest;
          item.append(el('strong',label(pair.left)+' vs '+label(pair.right)+(pair.observed?' · dry run':'')),
            el('p',pair.shared+' competitions · '+pair.leftWins+' vs '+pair.rightWins+' wins · '+
              pair.comparable+' with comparable audio'),
            el('p',Object.entries(pair.reasons).map(([k,n])=>k.replaceAll('_',' ')+' × '+n).join(' · ')));
          const details=['Last winner '+label(d.winner),d.reason.replaceAll('_',' '),
            'other candidate waited '+format(d.waitMs,' ms')];
          if (d.winnerArrivalDeltaMs!=null) details.push('winner arrived '+format(Math.abs(d.winnerArrivalDeltaMs),' ms')+
            (d.winnerArrivalDeltaMs>0?' later':d.winnerArrivalDeltaMs<0?' earlier':' apart'));
          if (d.kind) details.push(d.kind+' · winner '+format(d.winnerScore)+' vs '+format(d.otherScore));
          if (d.skip) details.push('audio skipped · '+d.skip.replaceAll('_',' '));
          item.append(el('p',details.join(' · ')));
          area.append(item);
        }
      }
      if (r.entities) {
        const c=r.entities.counters, t=r.entities.latency_ms;
        area.append(el('h3','Assist entity API'),
          el('p',c.tool_invocations+' tool calls · '+c.errors+' errors · '+c.truncated_responses+' truncated results'),
          el('p',c.ambiguous_matches+' ambiguous searches · '+c.no_matches+' empty searches · '+
            c.ambiguous_targets+' ambiguous targets · search P95 '+format(t.search_p95,' ms')),
          el('p',c.reference_errors+' failed calls among '+c.references+' using a reference to a previous selection'),
          el('p',c.accepted_targets+' targets accepted · '+c.verified_targets+' state changes verified · '+
            c.failed_targets+' failed · '+c.unknown_targets+' unknown outcomes'),
          el('p','Service acceptance alone does not confirm the requested state. Replayed results are excluded from target counts.'));
      }
      card.append(area);
    }
    renderTable(card,r) {
      const minimum=r.controls?.performance_comparison_min_samples??30;
      const before=r.before, after=r.after, table=el('table'), head=el('tr');
      for(const h of ['Metric',r.labels?.[r.previous]||r.previous||'Baseline',r.labels?.[r.current]||r.current,'Change']) head.append(el('th',h));
      table.append(head);
      const add=(label,get,unit='',direction=0,sample=null)=>{
        const tr=el('tr'), a=before?get(before):null, b=get(after);
        const delta=Number.isFinite(a)&&Number.isFinite(b)?b-a:null;
        const count=side=>sample&&side?' · n='+sample(side):'';
        const enough=before&&sample&&sample(before)>=minimum&&sample(after)>=minimum;
        tr.append(el('td',label),el('td',format(a,unit)+count(before)),el('td',format(b,unit)+count(after)),
          el('td',(delta>0?'+':'')+format(delta,unit==='%'?' pp':unit),
            enough&&delta&&direction?(direction*delta>0?'good':'bad'):''));
        table.append(tr);
      };
      const requests=s=>s.counts.requests||0, runs=s=>s.counts.runs||0;
      const rate=(key,den)=>s=>den(s)?100*(s.counts[key]||0)/den(s):null;
      add('Requests',requests); add('Voice runs',runs);
      add('Local answers',rate('local',s=>s.counts.completed),'%',1,s=>s.counts.completed||0);
      add('Cloud contacted',rate('dispatched',requests),'%',0,requests);
      add('Failed requests',rate('failed',requests),'%',-1,requests);
      add('Rated requests',s=>s.counts.rated||0);
      add('Unrated requests',s=>requests(s)-(s.counts.rated||0));
      add('Correct among rated',rate('rating_correct',s=>s.counts.rated),'%',1,s=>s.counts.rated||0);
      for(const key of new Set([...Object.keys(before?.counts||{}),...Object.keys(after.counts)])) {
        if(key.startsWith('rating_') && key!=='rating_correct') add('Reported · '+key.slice(7).replaceAll('_',' '),s=>s.counts[key]||0);
      }
      add('Duplicate requests suppressed',s=>s.counts.suppressed||0);
      const extras={localOnly:'Cloud disallowed',continued:'Conversation continuations',races:'Both routes attempted',
        localAfterDispatch:'Local answers after cloud contact',waitExpired:'Local first content timeouts',
        queueExpired:'Local queue timeouts',stalled:'Generation stalls',lateLocal:'Late local candidates',
        nearMiss:'Usable local offer within 100 ms of dispatch',toolFollowup:'Requests with tool results',
        repeatedTools:'Requests after multiple tool rounds',nudged:'Read-only retries',recovered:'Read-only recoveries',
        pauseRuns:'Runs with pause diagnostics',held:'Held for possible continuation',resumed:'Speech resumed after hold',
        heldRecheck:'Rechecked without resumption',maxWait:'Maximum wait reached',turnTimeout:'Smart Turn timeout',
        desktopMiss:'Desktop turn check unavailable',speakerChanges:'Stopped on speaker change',isolated:'Speaker isolation used'};
      for(const [key,label] of Object.entries(extras)) {
        if(before?.counts[key] || after.counts[key]) add(label,s=>s.counts[key]||0);
      }
      add('Estimated cost / 100 requests',s=>requests(s)&&!s.counts.unknownCost?100*s.costUsd/requests(s):null,' USD',-1,requests);
      for (const [key,label] of Object.entries(timings)) {
        if(!after.times[key]&&!before?.times[key]) continue;
        for (const p of ['p50','p95']) add(label+' · '+p,s=>s.times[key]?.[p],' ms',-1,s=>s.times[key]?.n||0);
      }
      const wrap=el('section');wrap.append(table);
      card.append(el('p',before?'Compare similar workloads. Changes with fewer than '+minimum+' samples per side are uncolored.':'Collect a second version or choose another comparison. Older records may have unknown versions.','note'),wrap,
        el('p','Durations are rounded to 10 ms. P50 is the median. P95 covers 95% of timed events. Cost is omitted if cloud pricing is incomplete.'));
    }
  }
  if(!customElements.get(name)) customElements.define(name,PerformanceCard);
  window.customCards=window.customCards||[];
  if(!window.customCards.some(c=>c.type===name))window.customCards.push({type:name,name:'AI Gateway performance',description:'Compare versions and workloads'});
})();
