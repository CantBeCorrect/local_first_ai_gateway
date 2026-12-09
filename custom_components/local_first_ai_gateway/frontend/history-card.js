/* No third-party dependencies, direct gateway URL, management token or raw HTML injection. */
const DOMAIN = 'local_first_ai_gateway';
const fmtTime = v => typeof v === 'string' && !Number.isNaN(Date.parse(v)) ? new Date(v).toLocaleString() : '—';
const fmtNum = v => typeof v === 'number' && Number.isFinite(v) ? v.toLocaleString(undefined, {maximumFractionDigits: 2}) : '—';
const fmtSec = v => typeof v === 'number' && Number.isFinite(v) ? `${fmtNum(v)} s` : '—';
const fmtCost = (v, currency='USD', rate=1) => typeof v === 'number' && Number.isFinite(v) && typeof rate==='number' && Number.isFinite(rate) && rate>0 ? (currency==='EUR'?'€':'$') + (v*rate).toFixed(6).replace(/0+$/, '').replace(/\.$/, '') : 'Unknown';
const fields = [
  ['Request ID','id'], ['Submitted','submittedAt',fmtTime], ['Started','startedAt',fmtTime], ['Completed','completedAt',fmtTime],
  ['Source (caller supplied)','source'], ['Conversation','conversationId'], ['Grouping','conversationAttribution'], ['Endpoint','endpoint'],
  ['Requested model','requestedModel'], ['Profile','profile'], ['Priority','priority'], ['Cloud permitted','cloudAllowed'], ['Provider','provider'], ['Actual model','actualModel'],
  ['Routing reason','reason'], ['Queue wait','queueWaitSeconds',fmtSec], ['Local readiness wait','localReadyWaitSeconds',fmtSec],
  ['Direct upstream availability wait','upstreamWaitSeconds',fmtSec], ['Before final dispatch','preDispatchSeconds',fmtSec], ['First response byte from dispatch','firstByteSeconds',fmtSec],
  ['Final dispatch duration','executionSeconds',fmtSec], ['Total duration','totalSeconds',fmtSec], ['Reported Ollama load','reportedLoadSeconds',fmtSec], ['Reported prompt processing','reportedPromptEvalSeconds',fmtSec], ['Reported generation','reportedEvalSeconds',fmtSec], ['Cached prompt tokens','promptEvalCachedCount',fmtNum], ['Prompt cache hit (%)','promptCacheHitPercent',fmtNum], ['Uncached prompt tok/s','uncachedPromptTokensPerSecond',fmtNum],
  ['Cloud first content','cloudFirstContentSeconds',fmtSec], ['Cloud observed output window','cloudOutputWindowSeconds',fmtSec], ['Provider-reported reasoning tokens','cloudReasoningTokens',fmtNum], ['Voice delivery mode','deliveryMode'], ['Commit route','commitRoute'], ['Commit reason','commitReason'], ['First visible upstream text','firstVisibleUpstreamTextSeconds',fmtSec], ['First downstream text','firstDownstreamTextSeconds',fmtSec], ['First usable tool offer','firstUsableToolOfferSeconds',fmtSec], ['Arbitration wait','arbitrationWaitSeconds',fmtSec], ['Buffering delta','bufferedDelaySeconds',fmtSec], ['Terminal status','terminalStatus'], ['Post-commit failure','postCommitFailureReason'], ['Cloud dispatches','cloudDispatchCount',fmtNum], ['Input tokens','inputTokens',fmtNum], ['Output tokens','outputTokens',fmtNum], ['Estimated request API cost','estimatedApiCostUsd',fmtCost],
  ['Dispatch attempts','attempts'], ['HTTP status','httpStatus'], ['Upstream HTTP status','upstreamStatus'], ['Gateway failure','failureDetail'], ['Outcome','outcome']
];
function element(tag, text, cls) {
  const node=document.createElement(tag); if(text!==undefined && text!==null) node.textContent=String(text); if(cls) node.className=cls; return node;
}
function groups(rows, grouped) {
  const result=new Map();
  for(const row of rows) {
    // Unassigned rows must never become one fictitious conversation. Explicit IDs are caller supplied.
    const id=grouped && row.conversationId ? JSON.stringify([row.conversationAttribution || 'explicit',row.source || '',row.conversationId]) : `request:${row.id}`;
    if(!result.has(id)) result.set(id,[]); result.get(id).push(row);
  }
  return [...result.values()];
}
class GatewayHistoryCard extends HTMLElement {
  constructor() {
    super(); this.attachShadow({mode:'open'}); this.config={page_size:30}; this.filters={}; this.offset=0; this.rows=[]; this.next=null; this.grouped=true; this.requestSeq=0; this.loading=false; this.initialized=false; this.currency="USD"; this.usdToDisplay=1; this.exchangeRateDate=null;
  }
  setConfig(config) {
    const size=config.page_size??30; if(!Number.isInteger(size)||size<1||size>100) throw Error('page_size must be 1–100');
    this.config={...config,page_size:size}; this.offset=0; this.rows=[]; this.initialized=false; this.requestSeq++; this.loading=false; if(this.isConnected && this._hass) this.initialize();
  }
  set hass(value) {
    const previous=this._hass?.user; this._hass=value;
    if(previous && (previous.id!==value?.user?.id || previous.is_admin!==value?.user?.is_admin)) { this.rows=[]; this.initialized=false; this.requestSeq++; this.loading=false; }
    if(this.isConnected && !this.initialized) this.initialize();
  }
  connectedCallback() { if(this._hass && !this.initialized) this.initialize(); }
  disconnectedCallback() { this.requestSeq++; this.initialized=false; this.loading=false; this.rows=[]; this.shadowRoot.replaceChildren(); }
  getCardSize() { return 7; }
  static getStubConfig() { return {title:'Request history',page_size:30}; }
  async service(name, data) {
    if(!this._hass?.user?.is_admin) throw Error('Administrator access required.');
    const result=await this._hass.callWS({type:'call_service',domain:DOMAIN,service:name,service_data:{...data,...(this.config.config_entry_id?{config_entry_id:this.config.config_entry_id}:{})},return_response:true});
    if(!result || typeof result.response!=='object' || result.response===null) throw Error('Unexpected Home Assistant action response.');
    return result.response;
  }
  initialize() {
    this.initialized=true;
    const style=element('style',`ha-card{padding:16px;box-sizing:border-box}h2{font-size:1.15rem;margin:0 0 12px}h3{font-size:1rem;margin:0}.toolbar{display:flex;flex-wrap:wrap;gap:8px;align-items:end;margin:8px 0}.toolbar label{display:flex;flex-direction:column;gap:4px;flex:1;min-width:110px;font-size:.82rem;color:var(--secondary-text-color)}input,select,button{font:inherit;color:var(--primary-text-color);background:var(--card-background-color);border:1px solid var(--divider-color);border-radius:8px;padding:8px;min-width:0;box-sizing:border-box}button{cursor:pointer}button:disabled{opacity:.5;cursor:default}button:focus-visible,input:focus-visible,select:focus-visible{outline:2px solid var(--primary-color)}.muted{color:var(--secondary-text-color);font-size:.84rem;overflow-wrap:anywhere}.error{color:var(--error-color,#c33)}.group{border:1px solid var(--divider-color);border-radius:12px;padding:10px;margin:10px 0}.request{border-top:1px solid var(--divider-color);margin-top:8px;padding:8px 0 0}summary{cursor:pointer;overflow-wrap:anywhere}.kv{display:grid;grid-template-columns:minmax(0,1fr) minmax(0,1fr);gap:4px 10px;font-size:.84rem;margin:8px 0}.kv span{overflow-wrap:anywhere}.kv span:nth-child(odd){color:var(--secondary-text-color)}.danger{color:var(--error-color,#c33)}.status{margin-top:8px;min-height:1.3em}.page{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:12px}.page .muted{flex:1}label.check{flex-direction:row;align-items:center;min-width:0;flex:0 1 auto}`);
    this.card=element('ha-card'); this.shadowRoot.replaceChildren(style,this.card);
    this.card.append(element('h2',this.config.title||'Request history'));
    if(!this._hass?.user?.is_admin) { this.card.append(element('p','Request history is available only to Home Assistant administrators.','muted')); return; }
    const filters=element('div',null,'toolbar'); this.card.append(filters);
    this.controls={};
    const select=(key,label,options)=>{const wrapper=element('label',label);const control=element('select');for(const [v,t] of options){const o=element('option',t);o.value=v;control.append(o);}control.value=this.filters[key]||'';wrapper.append(control);filters.append(wrapper);this.controls[key]=control;};
    const input=(key,label)=>{const wrapper=element('label',label);const control=element('input');control.type='text';control.maxLength=128;control.value=this.filters[key]||'';wrapper.append(control);filters.append(wrapper);this.controls[key]=control;};
    select('route','Route',[['','All routes'],['local','Local'],['cloud','Cloud']]);
    select('outcome','Outcome',[['','All outcomes'],['completed','Completed'],['failed','Failed'],['cancelled','Cancelled'],['disconnected','Disconnected'],['interrupted','Interrupted']]);
    input('conversation','Conversation ID');input('source','Source ID');
    const actions=element('div',null,'toolbar');this.card.append(actions);
    const apply=this.button('Apply filters',()=>{this.filters={};for(const [key,control] of Object.entries(this.controls)) if(control.value.trim()) this.filters[key]=control.value.trim();this.offset=0;this.load();});
    const refresh=this.button('Refresh',()=>{this.offset=0;this.load();});
    const groupLabel=element('label',null,'check');const check=element('input');check.type='checkbox';check.checked=this.grouped;check.addEventListener('change',()=>{this.grouped=check.checked;this.renderRows();});groupLabel.append(check,element('span','Group conversations'));actions.append(apply,refresh,groupLabel);
    this.exportButton=this.button('Export displayed JSON',()=>this.exportPage()); actions.append(this.exportButton);
    this.card.append(element('p','Lists and exports are metadata only. Retained text (if enabled at execution time) is fetched separately on demand. Inferred groups are estimates and may split on retries, unsupported or modified tool calls, history trimming or restarts. Totals and groups below describe this page only.','muted'));
    this.status=element('div',null,'status muted'); this.status.setAttribute('role','status'); this.status.setAttribute('aria-live','polite');
    this.results=element('div');this.pager=element('div',null,'page');this.card.append(this.status,this.results,this.pager);this.load();
  }
  button(label, fn, cls) { const button=element('button',label,cls);button.type='button';button.addEventListener('click',fn);return button; }
  async load() {
    if(!this.isConnected || !this._hass?.user?.is_admin) return;
    const seq=++this.requestSeq;this.loading=true;this.rows=[];this.next=null;this.status.textContent='Loading history…';this.status.className='status muted';this.renderRows();
    try {
      const result=await this.service('list_history',{limit:this.config.page_size,offset:this.offset,...this.filters});
      if(seq!==this.requestSeq || !this.isConnected) return;
      if(!Array.isArray(result.requests)) throw Error('Invalid history response.');
      this.currency=result.displayCurrency==='EUR'?'EUR':'USD'; this.usdToDisplay=this.currency==='USD'?1:(typeof result.usdToDisplay==='number'&&Number.isFinite(result.usdToDisplay)&&result.usdToDisplay>0?result.usdToDisplay:null); this.exchangeRateDate=result.exchangeRateDate??null;
      this.rows=result.requests.filter(r=>r && typeof r.id==='string');this.next=Number.isInteger(result.nextOffset)?result.nextOffset:null;
      this.status.textContent=`${this.rows.length} requests on this page`;
    } catch(error) { if(seq===this.requestSeq) {this.status.textContent='History unavailable. '+(error.message||'Check the integration and gateway.');this.status.className='status error';} }
    finally {if(seq===this.requestSeq){this.loading=false;this.renderRows();}}
  }
  cost(v) { return fmtCost(v,this.currency,this.usdToDisplay); }
  renderRows() {
    if(!this.results) return;this.results.replaceChildren();this.pager.replaceChildren();
    this.exportButton.disabled=this.loading || this.rows.length===0;
    if(!this.loading && !this.rows.length) this.results.append(element('p','No requests to display.','muted'));
    if(this.rows.length && this.currency==='EUR')this.results.append(element('p',this.usdToDisplay===null?'EUR exchange rate unavailable; costs unknown.':`EUR estimates at ${this.exchangeRateDate||'configured'} exchange rate (USD ledger retained).`,'muted'));
    for(const rows of groups(this.rows,this.grouped)) {
      const first=rows[0]; const grouped=this.grouped && !!first.conversationId;
      const section=element('div',null,'group');
      section.append(element('h3',grouped?(first.source||'Conversation'):'Individual request'));
      const known=rows.filter(r=>typeof r.estimatedApiCostUsd==='number');const total=known.reduce((sum,r)=>sum+r.estimatedApiCostUsd,0);
      section.append(element('div',`${rows.length} request(s) · known API cost ${this.cost(total)}${known.length<rows.length?' + unknown costs':''}${grouped?' · '+(first.conversationAttribution||'explicit'):''}`,'muted'));
      if(grouped){section.append(element('div',first.conversationId,'muted'));section.append(this.button('Filter this conversation',()=>{this.controls.conversation.value=first.conversationId;this.controls.source.value=first.source||'';this.filters={...this.filters,conversation:first.conversationId};if(first.source)this.filters.source=first.source;else delete this.filters.source;this.offset=0;this.load();}));}
      for(const row of rows) {
        const detail=element('details',null,'request');detail.append(element('summary',`${fmtTime(row.completedAt)} · ${row.route||'Not dispatched'} · ${row.actualModel||row.requestedModel||'Unknown model'} · ${row.outcome||'Unknown'} · ${fmtSec(row.totalSeconds)} · ${this.cost(row.estimatedApiCostUsd)}`));
        const kv=element('div',null,'kv');
        const add=(name,value)=>kv.append(element('span',name),element('span',value===null||value===undefined?'—':String(value)));
        for(const [name,key,format] of fields) add(name,format===fmtCost?this.cost(row[key]):format?format(row[key]):row[key]);
        const warm=row.sharedWarmup;if(warm && typeof warm==='object'){add('Shared warm-up ID',warm.id);add('Stage at completion',warm.stage);add('Shared gate wait',fmtSec(warm.gateWaitSeconds));add('Shared upstream wait',fmtSec(warm.upstreamWaitSeconds));add('Shared model load',fmtSec(warm.loadSeconds));add('Shared elapsed',fmtSec(warm.elapsedSeconds));add('Shared warm-up finished',warm.finished);}
        if(row.totalSeconds>0 && typeof row.outputTokens==='number')add('Effective end-to-end throughput',(row.outputTokens/row.totalSeconds).toFixed(1)+' tok/s');if(row.cloudOutputWindowSeconds>0 && typeof row.outputTokens==='number')add('Cloud observed output rate (estimate)',(row.outputTokens/row.cloudOutputWindowSeconds).toFixed(1)+' tok/s');const handover=row.handover;if(handover && typeof handover==='object'){add('Handover mode',handover.mode);add('Winner selection basis',handover.winnerSelectionBasis);add('Local candidate latency',fmtSec(handover.localSeconds));add('Cloud candidate latency',fmtSec(handover.cloudSeconds));add('Cloud penalty',typeof handover.cloudPenaltyPercent==='number'?handover.cloudPenaltyPercent+'%':null);add('Local affinity before',handover.localAffinityBefore);add('Local affinity after',handover.localAffinityAfter);add('Local dispatched',handover.localAttempted);add('Cloud dispatched',handover.cloudAttempted);add('Cloud attempt cost',this.cost(handover.cloudCostUsd));add('Cloud outcome',handover.cloudOutcome);add('Local background warm-up',handover.localBackgroundWarmup);add('Local outcome',handover.localOutcome);add('Local upstream failure',handover.localFailureDetail);add('Local cancellation reason',handover.localCancellationReason);add('Local prepared before',handover.localPreparedBefore);add('Local prepared after',handover.localPreparedAfter);add('Fallback trigger',handover.fallbackTrigger);add('Affinity decision',handover.affinityDecision);add('Consecutive local failures',handover.consecutiveLocalFailures);add('Local first progress',fmtSec(handover.localFirstProgressSeconds));add('Local prompt processing',fmtSec(handover.localPromptSeconds));add('Local cached prompt tokens',handover.localCachedPromptTokens);add('Local prompt tokens',handover.localInputTokens);add('First-content budget (ms)',handover.firstContentBudgetMilliseconds);add('Adaptive latency samples',handover.firstContentSampleCount);add('Local generation',fmtSec(handover.localGenerationSeconds));add('Local output tokens',handover.localOutputTokens);add('Cloud first progress',fmtSec(handover.cloudFirstProgressSeconds));add('Local queue wait',fmtSec(handover.localQueueSeconds));add('Local model load',fmtSec(handover.localLoadSeconds));add('Local first response byte',fmtSec(handover.localFirstByteSeconds));add('Local upstream HTTP status',handover.localHttpStatus);add('Cloud first response byte',fmtSec(handover.cloudFirstByteSeconds));add('Cloud output tokens',handover.cloudOutputTokens);add('Cloud first content',fmtSec(handover.cloudFirstContentSeconds));add('Cloud observed output window',fmtSec(handover.cloudOutputWindowSeconds));add('Cloud reasoning tokens',handover.cloudReasoningTokens);if(handover.cloudOutputWindowSeconds>0 && typeof handover.cloudOutputTokens==='number')add('Cloud observed output rate (estimate)',(handover.cloudOutputTokens/handover.cloudOutputWindowSeconds).toFixed(1)+' tok/s');if(typeof handover.localGenerationSeconds==='number' && handover.localGenerationSeconds>0 && typeof handover.localOutputTokens==='number')add('Local generation speed',(handover.localOutputTokens/handover.localGenerationSeconds).toFixed(1)+' tok/s');}
        detail.append(kv);if(warm) detail.append(element('p','Shared warm-up timings can overlap between requests; they are not additive. Incomplete phases are unknown.','muted'));
        if(row.hasContent===true){
          const box=element('div');let revealed=false;
          const show=this.button('Show retained text',async()=>{
            if(revealed){box.replaceChildren();revealed=false;show.textContent='Show retained text';return;}
            if(!window.confirm('Reveal potentially sensitive retained conversation text?'))return;
            const seq=this.requestSeq;show.disabled=true;
            try {
              const content=await this.service('get_history_content',{request_id:row.id,confirm:true});
              if(seq!==this.requestSeq || !box.isConnected || !this._hass?.user?.is_admin)return;
              box.replaceChildren();
              for(const [label,key] of [['Latest user text','promptText'],['Assistant text','responseText']]){
                box.append(element('h3',label));const pre=element('pre',content[key]??'Not retained');pre.style.whiteSpace='pre-wrap';pre.style.overflowWrap='anywhere';box.append(pre);
              }
              revealed=true;show.textContent='Hide retained text';
            }catch(error){if(box.isConnected)box.replaceChildren(element('p','Retained text unavailable.','error'));}
            finally{show.disabled=false;}
          });detail.append(show,box);
        }
        detail.append(this.button('Delete request',async()=>{if(!window.confirm('Delete this history record? Usage totals are retained.'))return;await this.remove(row.id);},'danger'));section.append(detail);
      }
      this.results.append(section);
    }
    const prev=this.button('Previous',()=>{this.offset=Math.max(0,this.offset-this.config.page_size);this.load();});prev.disabled=this.loading||this.offset===0;
    const next=this.button('Next',()=>{if(this.next!==null){this.offset=this.next;this.load();}});next.disabled=this.loading||this.next===null;
    const clear=this.button('Delete all history',async()=>{if(window.confirm('Permanently delete ALL history records, not just this page? Usage totals are retained.'))await this.remove();},'danger');clear.disabled=this.loading;
    this.pager.append(prev,element('span',`Page ${Math.floor(this.offset/this.config.page_size)+1}`,'muted'),next,clear);
  }
  async remove(id) {
    try {await this.service('delete_history',{confirm:true,...(id?{request_id:id}:{})});this.offset=0;await this.load();}
    catch(error){if(this.status){this.status.textContent='Delete failed. '+(error.message||'Check gateway.');this.status.className='status error';}}
  }
  exportPage() {
    // Export only what was already delivered to this administrator; no silent bulk fetch.
    const url=URL.createObjectURL(new Blob([JSON.stringify({filters:this.filters,offset:this.offset,displayCurrency:this.currency,usdToDisplay:this.usdToDisplay,exchangeRateDate:this.exchangeRateDate,requests:this.rows},null,2)],{type:'application/json'}));
    const a=element('a');a.href=url;a.download='gateway-request-history-page.json';a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
  }
}
if(!customElements.get('local-first-ai-gateway-history'))customElements.define('local-first-ai-gateway-history',GatewayHistoryCard);
window.customCards=window.customCards||[];
if(!window.customCards.some(card=>card.type==='local-first-ai-gateway-history'))window.customCards.push({type:'local-first-ai-gateway-history',name:'AI Gateway request history',description:'Authenticated, paged request history and conversation groups'});
