/* No third-party dependencies, direct gateway URL, management token or raw HTML injection. */
const DOMAIN = 'local_first_ai_gateway';
const fmtTime = v => typeof v === 'string' && !Number.isNaN(Date.parse(v)) ? new Date(v).toLocaleString() : '—';
const fmtNum = v => typeof v === 'number' && Number.isFinite(v) ? v.toLocaleString(undefined, {maximumFractionDigits: 2}) : '—';
const fmtSec = v => typeof v === 'number' && Number.isFinite(v) ? `${fmtNum(v)} s` : '—';
const fmtCost = (v, currency='USD', rate=1) => typeof v === 'number' && Number.isFinite(v) && typeof rate==='number' && Number.isFinite(rate) && rate>0 ? (currency==='EUR'?'€':'$') + (v*rate).toFixed(6).replace(/0+$/, '').replace(/\.$/, '') : 'Unknown';
const fmtMoney = (v, currency='USD') => {
  if (typeof v !== 'number' || !Number.isFinite(v)) return 'Unknown';
  const c = String(currency || 'USD').toUpperCase();
  const sym = c === 'EUR' ? '€' : c === 'USD' ? '$' : c === 'GBP' ? '£' : `${c} `;
  return `${sym}${v.toFixed(4)}`;
};
const fmtWh = (kwh) => typeof kwh === 'number' && Number.isFinite(kwh) ? `${(kwh * 1000).toFixed(2)} Wh` : '—';
function localCostBreakdownText(elec) {
  if (!elec || typeof elec.totalCost !== 'number') return '';
  const c = elec.currency || 'USD';
  if (elec.attributionMode === 'owned_wake') {
    if (elec.pendingAmortization) {
      return `Active: ${fmtMoney(elec.activeCost, c)} (${fmtWh(elec.activeKwh)}) · Wake & cooldown pending until sleep`;
    }
    return `Active: ${fmtMoney(elec.activeCost, c)} (${fmtWh(elec.activeKwh)}) · Wake & cooldown: ${fmtMoney(elec.wakeCooldownCost, c)} (${fmtWh(elec.wakeCooldownKwh)})`;
  }
  return `Marginal GPU (desktop running): ${fmtMoney(elec.activeCost, c)} (${fmtWh(elec.activeKwh)})`;
}
function buildLocalCostNode(elec) {
  if (!elec || typeof elec.totalCost !== 'number') return null;
  const wrap = element('span', null, 'local-cost-wrap');
  const tip = localCostBreakdownText(elec);
  const label = `⚡ ${fmtMoney(elec.totalCost, elec.currency)}${elec.pendingAmortization ? '*' : ''}`;
  const val = element('span', label, 'local-cost-val muted');
  val.title = tip;
  wrap.append(val);
  const hasBreakdown = elec.attributionMode === 'owned_wake' || elec.wakeCooldownCost > 0;
  if (hasBreakdown) {
    const infoBtn = element('button', 'ⓘ', 'local-cost-info');
    infoBtn.type = 'button';
    infoBtn.title = tip;
    infoBtn.setAttribute('aria-label', tip);
    infoBtn.setAttribute('aria-expanded', 'false');
    const inline = element('span', `(${elec.pendingAmortization ? `active ${fmtMoney(elec.activeCost, elec.currency)}, wake pending` : `active ${fmtMoney(elec.activeCost, elec.currency)} + wake/cooldown ${fmtMoney(elec.wakeCooldownCost, elec.currency)}`})`, 'local-cost-detail muted');
    inline.hidden = true;
    infoBtn.addEventListener('click', (ev) => {
      ev.preventDefault();
      ev.stopPropagation();
      inline.hidden = !inline.hidden;
      infoBtn.setAttribute('aria-expanded', String(!inline.hidden));
    });
    wrap.append(infoBtn, inline);
  }
  return wrap;
}
const fields = [
  ['Request ID','id'], ['Submitted','submittedAt',fmtTime], ['Started','startedAt',fmtTime], ['Completed','completedAt',fmtTime],
  ['Source (caller supplied)','source'], ['Conversation','conversationId'], ['Grouping','conversationAttribution'], ['Endpoint','endpoint'],
  ['Requested model','requestedModel'], ['Profile','profile'], ['Priority','priority'], ['Cloud permitted','cloudAllowed'], ['Provider','provider'], ['Actual model','actualModel'],
  ['Routing reason','reason'], ['Queue wait','queueWaitSeconds',fmtSec], ['Local readiness wait','localReadyWaitSeconds',fmtSec],
  ['Direct upstream availability wait','upstreamWaitSeconds',fmtSec], ['Before final dispatch','preDispatchSeconds',fmtSec], ['First response byte from dispatch','firstByteSeconds',fmtSec],
  ['Final dispatch duration','executionSeconds',fmtSec], ['Total duration','totalSeconds',fmtSec], ['Reported Ollama load','reportedLoadSeconds',fmtSec], ['Reported prompt processing','reportedPromptEvalSeconds',fmtSec], ['Reported generation','reportedEvalSeconds',fmtSec], ['Cached prompt tokens','promptEvalCachedCount',fmtNum], ['Prompt cache hit (%)','promptCacheHitPercent',fmtNum], ['Uncached prompt tok/s','uncachedPromptTokensPerSecond',fmtNum],
  ['Cloud first content','cloudFirstContentSeconds',fmtSec], ['Cloud observed output window','cloudOutputWindowSeconds',fmtSec], ['Provider-reported reasoning tokens','cloudReasoningTokens',fmtNum], ['Voice delivery mode','deliveryMode'], ['Commit route','commitRoute'], ['Commit reason','commitReason'], ['First visible upstream text','firstVisibleUpstreamTextSeconds',fmtSec], ['First downstream text','firstDownstreamTextSeconds',fmtSec], ['First usable tool offer','firstUsableToolOfferSeconds',fmtSec], ['Arbitration wait','arbitrationWaitSeconds',fmtSec], ['Buffering delta','bufferedDelaySeconds',fmtSec], ['Pre-tool preamble suppressed','preambleSuppressed'], ['Unexecuted promise detected','unexecutedPromiseDetected'], ['Read-only nudge attempted','readOnlyNudgeAttempted'], ['Read-only nudge recovered','readOnlyNudgeRecovered'], ['Terminal status','terminalStatus'], ['Post-commit failure','postCommitFailureReason'], ['Cloud dispatches','cloudDispatchCount',fmtNum], ['Input tokens','inputTokens',fmtNum], ['Output tokens','outputTokens',fmtNum], ['Estimated request API cost','estimatedApiCostUsd',fmtCost],
  ['Dispatch attempts','attempts'], ['HTTP status','httpStatus'], ['Upstream HTTP status','upstreamStatus'], ['Gateway failure','failureDetail'], ['Outcome','outcome']
];
function element(tag, text, cls) {
  const node=document.createElement(tag); if(text!==undefined && text!==null) node.textContent=String(text); if(cls) node.className=cls; return node;
}
function appendText(parent, label, value, cls) {
  const block=element('div',null,cls);
  block.append(element('h3',label),element('pre',value));
  parent.append(block);
}
function appendTools(parent, title, entries, valueKey) {
  if(!Array.isArray(entries) || entries.length===0) return;
  const details=element('details',null,'request');
  details.append(element('summary',title));
  for(const entry of entries) {
    appendText(details,entry.name||'Unnamed tool',entry[valueKey]??'Unavailable');
    if(entry.id) details.append(element('div',`Call ID: ${entry.id}`,'muted'));
  }
  parent.append(details);
}
const reasons = {
  first_content_timeout: ['Local inference did not produce usable content within the wait budget.', 'local_fallback_milliseconds'],
  active_progress_ceiling: ['Local generation remained active but did not finish a usable voice response before the active-progress ceiling.', 'voice_active_progress_max_milliseconds'],
  local_queue_timeout: ['No local slot opened before the queue deadline.', 'handover_queue_wait_milliseconds'],
  local_wait_timeout: ['The wait for local availability expired.', 'local_wait_seconds'],
  queue_full: ['The local queue had no room for this request.', 'queue_limit'],
  local_busy: ['Local execution was already busy.', 'local_wait_seconds'],
  generation_stalled: ['Local generation stopped making progress.', 'local_generation_stall_seconds'],
  warmup_failed: ['The model did not warm up successfully. Check Ollama and desktop availability.', 'warmup_timeout_seconds'],
  wake_failed: ['The gateway could not wake the desktop. Check Wake-on-LAN and desktop power.', 'wake_enabled'],
  wake_disabled: ['Automatic wake is disabled. Local work needs an awake desktop.', 'wake_enabled'],
  wake_timeout: ['The desktop did not respond before the wake deadline.', 'wake_timeout_seconds'],
  power_transition: ['The desktop was changing power state.', 'power_transition_seconds'],
  resident_pool_unavailable: ['No model in the local pool was available.', 'local_pool'],
  local_model_unverified: ['The gateway could not verify the local model.', 'local_model'],
  model_not_ready: ['The requested local model was not ready.', 'local_model'],
  runner_context_mismatch: ['The loaded model had the wrong context size for this request.', 'warmup_context_tokens'],
  local_when_ready: ['Local voice model was ready and ran directly without racing cloud.', 'voice_routing_mode'],
  local_when_ready_fallback: ['Local-when-ready voice mode failed over to cloud after local became unavailable or errored.', 'voice_routing_mode'],
  local_error: ['Local inference returned an upstream error; the gateway failed over to cloud.', 'voice_routing_mode'],
  local_affinity: ['An earlier local response gave local inference priority for this conversation.', 'conversation_affinity_enabled'],
  local_affinity_fallback: ['The conversation preferred local inference, but the gateway fell back to cloud.', 'conversation_affinity_enabled'],
  speculative_handover: ['The gateway compared eligible responses using its local preference and timing rules.', 'speculative_handover_enabled'],
  duplicate_utterance_suppressed: ['The same voice request was recently detected. The gateway suppressed the duplicate.', 'voice_duplicate_utterance_window_milliseconds'],
  eventually_deadline: ['The deferred request reached its deadline.', 'eventually_passive_seconds'],
  local_after_preemption: ['The gateway retried local execution after higher-priority work interrupted it.', 'preempt_buffered_for_instant'],
};

function decision(row) {
  const h = row.handover || {};
  const code = [h.fallbackTrigger, h.localFailureDetail, row.failureDetail, row.reason, row.commitReason]
    .find(v => typeof v === 'string' && (Object.hasOwn(reasons, v) || v.startsWith('desktop_')));
  const [why, setting] = reasons[code] || (code?.startsWith('desktop_')
    ? ['Desktop protection restricted local execution (' + code.slice(8).replaceAll('_', ' ') + ').', 'desktop_protection_enabled']
    : []);
  const box = element('div', null, 'decision');
  const route = row.commitRoute || row.route;
  const title = route === 'cloud' ? 'Cloud selected' : route === 'local' ? 'Local selected' : 'Routing decision';
  box.append(element('strong', title + (row.profile ? ' · ' + row.profile : '')));
  const details = [];
  if (why) details.push(why);
  if (code === 'first_content_timeout' && Number.isFinite(h.firstContentBudgetMilliseconds)) {
    details.push(`The wait budget was ${h.firstContentBudgetMilliseconds} ms.`);
  }
  if (row.cloudAllowed === false) details.push('Cloud use was not permitted for this request.');
  if (row.requestedModel && row.actualModel && row.requestedModel !== row.actualModel) {
    details.push(`The gateway resolved ${row.requestedModel} to ${row.actualModel}.`);
  }
  if (row.outcome === 'failed' || row.postCommitFailureReason) {
    const failure = row.postCommitFailureReason || row.failureDetail || row.reason;
    details.push('Request failed' + (failure ? ' — ' + String(failure).replaceAll('_', ' ') : '') + '.');
  } else if (['cancelled', 'disconnected', 'interrupted'].includes(row.outcome)) {
    details.push('Request ' + row.outcome + '.');
  }
  if (!why && row.outcome !== 'failed') {
    details.push(row.reason ? 'Recorded reason · ' + String(row.reason).replaceAll('_', ' ') : 'No routing reason was recorded.');
  }
  box.append(element('div', details.join(' ')));
  const times = [
    ['Queue', h.localQueueSeconds ?? row.queueWaitSeconds], ['Local readiness', row.localReadyWaitSeconds],
    ['Model load', h.localLoadSeconds ?? row.reportedLoadSeconds], ['Local candidate', h.localSeconds],
    ['Cloud candidate', h.cloudSeconds], ['First cloud content', h.cloudFirstContentSeconds ?? row.cloudFirstContentSeconds],
    ['Total', row.totalSeconds],
  ].filter(([,v]) => Number.isFinite(v) && v > 0);
  if (times.length) box.append(element('div', times.map(([k,v]) => k + ' ' + fmtSec(v)).join(' · '), 'muted'));
  if (setting) {
    const link = element('a', 'Review related settings');
    const target = setting === 'local_fallback_milliseconds' && String(row.profile).startsWith('voice')
      ? 'voice_first_content_milliseconds' : setting;
    link.href = 'ai-gateway-configuration?setting=' + target;
    box.append(link);
  }
  return box;
}

const validTime = n => Number.isFinite(n) && n >= 0;
const elapsed = n => n < 1 ? Math.round(n * 1000) + ' ms' : fmtSec(n);

function fmtBackendLabel(code) {
  switch (code) {
    case 'desktop_gpu': return 'Desktop GPU';
    case 'desktop_cpu': return 'Desktop CPU';
    case 'desktop_parakeet_cpu': return 'Desktop Parakeet';
    case 'desktop_canary_cpu': return 'Desktop Canary';
    case 'proxmox_n100': return 'N100';
    case 'proxmox_parakeet_cpu': return 'N100 Parakeet';
    case 'proxmox_canary_cpu': return 'N100 Canary';
    case 'home_assistant_link': return 'Home Assistant Link';
    case 'desktop_gpu_fallback_n100': return 'N100 (GPU fallback)';
    case 'desktop_cpu_fallback_n100': return 'N100 (CPU fallback)';
    case 'disabled': return 'Disabled';
    default: return code || '';
  }
}

function fmtEndpointLabel(reason) {
  switch (reason) {
    case 'smart_turn': return 'Smart Turn';
    case 'smart_turn_max_wait': return 'Smart Turn max wait';
    case 'silero_silence': return 'Silero silence';
    case 'speaker_change': return 'Speaker change';
    case 'ha_cloud_fallback': return 'HA Link fallback';
    case 'max_listen_timeout': return 'Max listen cap';
    case 'upstream_eof': return 'Stream EOF';
    case 'disabled_passthrough': return 'Passthrough';
    default: return reason ? String(reason).replaceAll('_', ' ') : '';
  }
}

function fmtSmartTurnProb(prob) {
  return typeof prob === 'number' && Number.isFinite(prob) ? Math.round(prob * 100) + '%' : '';
}

function renderWaterfall(container, title, subtitle, bars, markers, max, legendItems) {
  if (!(max > 0) || !bars.length) return;
  const header = element('div', null, 'tl-hdr');
  header.append(element('strong', title));
  if (subtitle) header.append(element('span', subtitle, 'muted'));
  container.append(header);

  const axis = element('div', null, 'time-axis');
  axis.append(
    element('span', '0 ms'),
    element('span', elapsed(max * 0.25)),
    element('span', elapsed(max * 0.5)),
    element('span', elapsed(max * 0.75)),
    element('span', elapsed(max)),
  );
  container.append(axis);

  for (const b of bars) {
    const line = element('div', null, 'time-line' + (b.indent ? ' indent' : ''));
    const label = element('div', null, 'time-label');
    const leftLbl = element('span', null, 'tl-name');
    leftLbl.append(element('span', b.label));
    if (b.tag) leftLbl.append(element('span', b.tag, 'tl-tag'));
    const durText = b.durationLabel || elapsed(b.end - b.start);
    const rightLbl = element('span', durText, 'tl-dur');
    label.append(leftLbl, rightLbl);

    const track = element('div', null, 'track');
    const fill = element('div', null, 'interval ' + b.kind);
    const leftPct = Math.max(0, Math.min(100, (100 * b.start) / max));
    const widthPct = Math.max(0, Math.min(100 - leftPct, (100 * (b.end - b.start)) / max));
    fill.style.left = leftPct + '%';
    fill.style.width = widthPct + '%';
    fill.title = `${b.label}: ${elapsed(b.start)} – ${elapsed(b.end)} (${durText})${b.note ? ' · ' + b.note : ''}`;
    track.append(fill);

    for (const m of markers) {
      if (!validTime(m.at) || m.at > max + 0.001) continue;
      const marker = element('span', null, 'selection' + (m.cls ? ' ' + m.cls : ''));
      marker.title = `${m.label} at ${elapsed(m.at)}`;
      marker.style.left = Math.min(100, (100 * m.at) / max) + '%';
      track.append(marker);
    }

    line.append(label, track);
    container.append(line);
  }

  if (legendItems?.length) {
    const leg = element('div', null, 'tl-legend');
    for (const item of legendItems) leg.append(element('span', item, 'muted'));
    container.append(leg);
  }
}

function buildVoiceWaterfall(row) {
  const p = row.playback;
  if (!p) return null;
  const ms = v => validTime(v) ? v / 1000 : null;
  const listenToProc = ms(p.listeningToProcessingMs);
  const listenToSpeechStart = ms(p.listeningToSpeechStartMs);
  const audioListen = ms(p.audioListenMs);
  const endpointLat = ms(p.audioEndpointLatencyMs);
  const smartTurn = ms(p.audioSmartTurnMs);
  const speakerGate = ms(p.audioSpeakerGateMs);
  const whisperStt = ms(p.audioUpstreamSttMs);
  const previewStartOff = ms(p.audioPreviewStartOffsetMs);
  const previewElapsed = ms(p.audioPreviewElapsedMs);
  const sttFinalGap = ms(p.speechEndToSttFinalMs);
  const sttToIntent = ms(p.sttFinalToIntentStartMs);
  const haLocal = ms(p.haLocalIntentMs);
  const haIndex = ms(p.haIndexRebuildMs);
  const haCtx = ms(p.haContextBuildMs);
  const haSchema = ms(p.haToolSchemaMs);
  const intentFirst = ms(p.intentFirstProgressMs);
  const intentDur = ms(p.intentDurationMs);
  const procToResp = ms(p.processingToRespondingMs);
  const listenToResp = ms(p.listeningToRespondingMs);
  const ttsToAudio = ms(p.ttsToFirstAudioMs);
  const audioToPlay = ms(p.firstAudioToPlaybackStartMs);
  const playDur = ms(p.playbackDurationMs);
  const gwTotal = validTime(row.totalSeconds) ? row.totalSeconds : null;

  const hasVoiceSpans = [listenToProc, audioListen, whisperStt, intentDur, listenToResp, playDur].some(v => v !== null && v > 0);
  if (!hasVoiceSpans) return null;

  const bars = [];
  const markers = [];
  const addBar = (label, start, end, kind, opts = {}) => {
    if (!validTime(start) || !validTime(end) || end < start) return;
    bars.push({ label, start, end, kind, ...opts });
  };

  // Anchor processing start (when STT finalized and HA Assist started intent processing).
  const audioTotal = (audioListen ?? 0) + (whisperStt ?? 0);
  const procStart = listenToProc ?? (audioTotal > 0 ? audioTotal : 0);

  // 1. Listening & Voice Audio Pipeline (overlaps VoxLock TSE, Speaker Gate, Smart Turn, Whisper STT)
  if (listenToProc !== null && listenToProc > 0) {
    addBar('Listening & capture', 0, listenToProc, 'audio');
  }

  const sttLen = whisperStt ?? sttFinalGap;
  const sttEnd = procStart;
  const sttStart = sttLen !== null ? Math.max(0, sttEnd - sttLen) : sttEnd;

  if (listenToSpeechStart !== null && listenToSpeechStart > 0 && listenToSpeechStart < sttStart) {
    addBar('Pre-speech wait', 0, listenToSpeechStart, 'wait', { indent: true });
  }

  const speechStart = listenToSpeechStart !== null && listenToSpeechStart < sttStart
    ? listenToSpeechStart
    : Math.max(0, sttStart - (audioListen ?? 0));
  const captureEnd = sttStart;

  if (audioListen !== null && audioListen > 0) {
    const capStart = Math.max(0, captureEnd - audioListen);
    addBar('Audio stream capture', capStart, captureEnd, 'audio-sub', { indent: true });

    // Stage 4 VoxLock runs concurrently over the audio stream after the onset anchor (~0.8 s)
    if (p.audioGpuTseUsed === true && captureEnd > capStart + 0.2) {
      const tseStart = Math.min(captureEnd - 0.1, capStart + 0.8);
      addBar('Stage 4 · VoxLock TSE', tseStart, captureEnd, 'tse', {
        indent: true,
        tag: 'CPU · parallel',
        note: 'Runs concurrently with audio capture',
      });
    }

    // Stage 3 Speaker Gate (onset check or continuous CPU check)
    if (speakerGate !== null && speakerGate > 0) {
      const sgStart = Math.min(captureEnd, Math.max(capStart, speechStart));
      addBar('Stage 3 · Speaker gate', sgStart, Math.min(captureEnd, sgStart + speakerGate), 'stage', {
        indent: true,
        tag: 'Proxmox CPU',
        durationLabel: elapsed(speakerGate),
      });
    }

    // Trailing silence / endpointing window + Stage 2 Smart Turn inside it
    if (endpointLat !== null && endpointLat > 0) {
      const epStart = Math.max(capStart, captureEnd - endpointLat);
      addBar('Endpointing (' + (fmtEndpointLabel(p.audioEndpointReason) || 'pause') + ')', epStart, captureEnd, 'wait', { indent: true });
    }
    if (smartTurn !== null && smartTurn > 0) {
      const stStart = Math.max(capStart, captureEnd - smartTurn);
      const stTagParts = [
        fmtBackendLabel(p.audioSmartTurnBackend),
        fmtSmartTurnProb(p.audioSmartTurnProbability),
        p.audioSmartTurnEvaluations > 1 ? `×${p.audioSmartTurnEvaluations}` : '',
      ].filter(Boolean);
      addBar('Stage 2 · Smart Turn', stStart, captureEnd, 'stage', {
        indent: true,
        tag: stTagParts.length ? stTagParts.join(' · ') : undefined,
        durationLabel: elapsed(smartTurn),
      });
    }
    if (previewStartOff !== null) {
      const pStart = Math.min(captureEnd, capStart + previewStartOff);
      const pEnd = p.audioPreviewAttempts > 1
        ? captureEnd
        : (previewElapsed !== null && previewElapsed > 0 ? Math.min(sttEnd, pStart + previewElapsed) : captureEnd);
      const pTags = [
        'Desktop GPU',
        p.audioPreviewReused === true ? 'reused' : (p.audioPreviewAttempts > 1 ? `×${p.audioPreviewAttempts}` : 'preview'),
      ];
      addBar('Whisper STT · early preview', pStart, Math.max(pStart, pEnd), 'stt', {
        indent: true,
        tag: pTags.join(' · '),
        durationLabel: previewElapsed !== null && previewElapsed > 0 ? elapsed(previewElapsed) : undefined,
        note: 'Started while speech was still in progress',
      });
    }
  }

  // STT finalization (right before processingStart)
  if (sttLen !== null && sttLen > 0) {
    const finTags = [
      fmtBackendLabel(p.audioSttBackend),
      p.audioPreviewReused === true ? 'reused' : '',
    ].filter(Boolean);
    const sttBarLabel = p.audioSttBackend === 'home_assistant_link'
      ? 'Home Assistant Link STT'
      : (previewStartOff !== null ? 'STT · finalize' : 'STT');
    addBar(sttBarLabel, sttStart, sttEnd, p.audioSttBackend === 'home_assistant_link' ? 'cloud' : 'stt', {
      tag: finTags.length ? finTags.join(' · ') : undefined,
    });
  }

  // 2. Home Assistant Intent & Prep (overlaps with Gateway LLM!)
  const intentStart = procStart + (sttToIntent ?? 0);
  const haPrepCursorStart = intentStart;
  let prepCursor = haPrepCursorStart;
  const haPrepStages = [
    ['HA local intent', haLocal],
    ['HA entity index rebuild', haIndex],
    ['HA context build', haCtx],
    ['HA tool schema prep', haSchema],
  ].filter(([, d]) => d !== null && d > 0);

  const intentEnd = intentDur !== null ? intentStart + intentDur : (gwTotal !== null ? intentStart + gwTotal : intentStart);
  if (intentDur !== null && intentDur > 0) {
    addBar('HA Assist intent', intentStart, intentEnd, 'ha-intent');
  }
  for (const [name, dur] of haPrepStages) {
    addBar(name, prepCursor, prepCursor + dur, 'ha-prep', { indent: true });
    prepCursor += dur;
  }

  // 3. Gateway LLM Execution (aligned after HA prep inside intent!)
  const gwStart = prepCursor;
  const winner = row.commitRoute || row.route || 'request-time';
  const h = row.handover;
  if (gwTotal !== null && gwTotal > 0) {
    const modelTag = row.actualModel || row.requestedModel || '';
    addBar('Gateway LLM' + (modelTag ? ' · ' + modelTag : ''), gwStart, gwStart + gwTotal, winner);

    const loadDur = validTime(h?.localLoadSeconds ?? row.reportedLoadSeconds) ? (h?.localLoadSeconds ?? row.reportedLoadSeconds) : 0;
    const promptDur = validTime(h?.localPromptSeconds ?? row.reportedPromptEvalSeconds) ? (h?.localPromptSeconds ?? row.reportedPromptEvalSeconds) : 0;
    const evalDur = validTime(h?.localGenerationSeconds ?? row.reportedEvalSeconds) ? (h?.localGenerationSeconds ?? row.reportedEvalSeconds) : 0;
    const qDur = validTime(h?.localQueueSeconds ?? row.queueWaitSeconds) ? (h?.localQueueSeconds ?? row.queueWaitSeconds) : 0;
    const preDispatch = validTime(row.preDispatchSeconds) ? row.preDispatchSeconds : 0;

    if (qDur > 0.005) {
      addBar('Queue wait', gwStart, gwStart + qDur, 'wait', { indent: true });
    }
    let llmCursor = gwStart + Math.max(preDispatch, qDur);
    if (loadDur > 0.005) {
      addBar('Model load', llmCursor, llmCursor + loadDur, 'wait', { indent: true });
      llmCursor += loadDur;
    }
    if (promptDur > 0) {
      addBar('Prompt eval', llmCursor, llmCursor + promptDur, 'llm-prompt', { indent: true });
      llmCursor += promptDur;
    }
    if (evalDur > 0) {
      addBar('Generation', llmCursor, llmCursor + evalDur, winner, { indent: true });
    }
    if (h?.cloudTimeline && validTime(h.cloudTimeline.start)) {
      const cEnd = h.cloudTimeline.end ?? h.cloudTimeline.offer ?? h.cloudTimeline.start;
      if (cEnd > h.cloudTimeline.start) {
        addBar('Cloud race candidate', gwStart + h.cloudTimeline.start, gwStart + cEnd, 'cloud', { indent: true });
      }
    }
    const firstTextOffset = validTime(row.firstDownstreamTextSeconds) ? row.firstDownstreamTextSeconds
      : validTime(h?.localTimeline?.downstream) ? h.localTimeline.downstream
      : validTime(h?.cloudTimeline?.downstream) ? h.cloudTimeline.downstream
      : null;
    if (firstTextOffset !== null) {
      markers.push({ label: 'First response text', at: gwStart + firstTextOffset, cls: 'marker-text' });
    }
  } else if (intentFirst !== null) {
    markers.push({ label: 'Intent first progress', at: intentStart + intentFirst, cls: 'marker-text' });
  }

  // 4. TTS & Satellite Responding / Playback
  const respStart = listenToResp ?? (procToResp !== null ? procStart + procToResp : null);
  let tailEnd = Math.max(0, ...bars.map(b => b.end));
  if (respStart !== null) {
    markers.push({ label: p.ttsObserved ? 'TTS / Responding started' : 'Responding started', at: respStart, cls: 'marker-tts' });
    let cur = respStart;
    if (ttsToAudio !== null && ttsToAudio > 0) {
      addBar('TTS → First audio', cur, cur + ttsToAudio, 'tts');
      cur += ttsToAudio;
    }
    if (audioToPlay !== null && audioToPlay > 0) {
      addBar('Audio buffer → Playback', cur, cur + audioToPlay, 'wait');
      cur += audioToPlay;
    }
    if (playDur !== null && playDur > 0) {
      addBar('Satellite playback', cur, cur + playDur, 'tts');
      cur += playDur;
    } else if (p.ttsObserved || p.respondingObserved) {
      // Show a short marker band so TTS handoff is visually present on the timeline
      const stub = Math.max(0.05, tailEnd * 0.015);
      addBar(p.ttsObserved ? 'TTS streaming to satellite' : 'Satellite responding', cur, cur + stub, 'tts', {
        durationLabel: p.ttsObserved ? 'TTS sent' : 'Responding',
        note: 'Home Assistant does not report speaker playback completion for this satellite',
      });
      cur += stub;
    }
    tailEnd = Math.max(tailEnd, cur);
  }

  const max = Math.max(tailEnd, ...markers.map(m => m.at));
  const legend = [];
  if (markers.some(m => m.cls === 'marker-text')) legend.push('Green line · first text streamed');
  if (markers.some(m => m.cls === 'marker-tts')) legend.push('Pink line · TTS / responding started');
  legend.push('Overlapping bars ran concurrently (not additive).');
  return { bars, markers, max, legend };
}

function requestTimeline(row) {
  const box = element('section', null, 'timeline');
  const voiceWf = buildVoiceWaterfall(row);
  if (voiceWf) {
    const vWrap = element('div', null, 'voice-timeline');
    renderWaterfall(vWrap, 'End-to-end voice turn timeline', 'Total ' + elapsed(voiceWf.max), voiceWf.bars, voiceWf.markers, voiceWf.max, voiceWf.legend);
    box.append(vWrap);
  }

  const h = row.handover;
  const total = row.totalSeconds;
  const bars = [];
  const events = [];
  const span = (label, start, end, kind, indent = false) => {
    if (validTime(start) && validTime(end) && end >= start) bars.push({label, start, end, kind, indent});
  };
  const event = (label, at, kind) => {
    if (validTime(at)) events.push({label, at, kind});
  };
  const duration = (label, start, length, kind, indent = false) => {
    if (validTime(length) && validTime(start)) span(label, start, start + length, kind, indent);
  };
  const winner = row.commitRoute || row.route;
  const traced = h?.localTimeline || h?.cloudTimeline;
  span('Request', 0, total, 'request-time');
  duration('Queue', row.queueStartSeconds, row.queueWaitSeconds, 'wait');
  duration('Local readiness', row.readinessStartSeconds, row.localReadyWaitSeconds, 'wait');
  if (traced) {
    for (const [label, kind, trace] of [['Local', 'local', h.localTimeline], ['Cloud', 'cloud', h.cloudTimeline]]) {
      if (!trace) continue;
      const end = trace.end ?? trace.offer ?? trace.dispatch ?? trace.start;
      span(label + (trace.end == null ? ' · partial' : ''), trace.start, end, kind);
      span(label + ' queue', trace.queueStart, trace.queueEnd, 'wait', true);
      if (kind === 'local') {
        let cur = validTime(trace.dispatch) ? trace.dispatch : trace.start;
        const load = h?.localLoadSeconds ?? row.reportedLoadSeconds;
        const prompt = h?.localPromptSeconds ?? row.reportedPromptEvalSeconds;
        const gen = h?.localGenerationSeconds ?? row.reportedEvalSeconds;
        if (validTime(load) && load > 0) { span('Model load', cur, cur + load, 'wait', true); cur += load; }
        if (validTime(prompt) && prompt > 0) { span('Prompt eval', cur, cur + prompt, 'llm-prompt', true); cur += prompt; }
        if (validTime(gen) && gen > 0) { span('Generation', cur, cur + gen, 'local', true); }
      }
      event(label + (kind === 'cloud' && h.fallbackTrigger ? ' fallback started' : ' attempt started'), trace.start, kind);
      event(label + ' dispatch', trace.dispatch, kind);
      event(label + ' usable response', trace.offer, kind);
      event(label + ' cancellation requested', trace.cancel, kind);
      event('First text sent to client', trace.downstream, kind);
      event(label + ' attempt ended', trace.end, kind);
    }
    event(winner === 'local' ? 'Local selected' : winner === 'cloud' ? 'Cloud selected' : 'Route selected', h.selectedAtSeconds, winner);
  } else {
    duration('Final dispatch', row.preDispatchSeconds, row.executionSeconds, winner);
    let cur = validTime(row.preDispatchSeconds) ? row.preDispatchSeconds : 0;
    if (validTime(row.reportedLoadSeconds) && row.reportedLoadSeconds > 0) { span('Model load', cur, cur + row.reportedLoadSeconds, 'wait', true); cur += row.reportedLoadSeconds; }
    if (validTime(row.reportedPromptEvalSeconds) && row.reportedPromptEvalSeconds > 0) { span('Prompt eval', cur, cur + row.reportedPromptEvalSeconds, 'llm-prompt', true); cur += row.reportedPromptEvalSeconds; }
    if (validTime(row.reportedEvalSeconds) && row.reportedEvalSeconds > 0) { span('Generation', cur, cur + row.reportedEvalSeconds, winner || 'local', true); }
    if (validTime(row.preDispatchSeconds)) {
      event('Final dispatch started', row.preDispatchSeconds, winner);
      if (validTime(row.firstByteSeconds)) event('First byte', row.preDispatchSeconds + row.firstByteSeconds, winner);
      if (!h && validTime(row.firstDownstreamTextSeconds)) {
        event('First text sent to client', row.preDispatchSeconds + row.firstDownstreamTextSeconds, winner);
      }
    }
  }
  event(row.outcome === 'completed' ? 'Response completed' : 'Request ended', total, 'request-time');
  const max = Math.max(0, ...bars.map(b => b.end), ...events.map(e => e.at));
  const gwWrap = element('div', null, voiceWf ? 'gw-timeline' : '');
  gwWrap.append(element('strong', voiceWf ? 'Gateway LLM detail (zoomed)' : 'Request timeline'));
  if (max > 0) {
    const axis = element('div', null, 'time-axis');
    axis.append(element('span', 'Start'), element('span', elapsed(max / 2)), element('span', elapsed(max)));
    gwWrap.append(axis);
    for (const b of bars) {
      const line = element('div', null, 'time-line' + (b.indent ? ' indent' : ''));
      const label = element('div', null, 'time-label');
      label.append(element('span', b.label), element('span', elapsed(b.end - b.start)));
      const track = element('div', null, 'track');
      const fill = element('div', null, 'interval ' + b.kind);
      fill.style.left = (100 * b.start / max) + '%';
      fill.style.width = (100 * (b.end - b.start) / max) + '%';
      fill.title = elapsed(b.start) + ' – ' + elapsed(b.end);
      track.append(fill);
      if (validTime(h?.selectedAtSeconds)) {
        const marker = element('span', null, 'selection');
        marker.title = 'Winner selected at ' + elapsed(h.selectedAtSeconds);
        marker.style.left = (100 * h.selectedAtSeconds / max) + '%';
        track.append(marker);
      }
      line.append(label, track);
      gwWrap.append(line);
    }
    if (validTime(h?.selectedAtSeconds)) gwWrap.append(element('p',
      `Vertical line · ${winner || 'winner'} selected at ${elapsed(h.selectedAtSeconds)}. Overlapping times are not additive.`, 'muted'));
    if (validTime(total) && max > total + 0.001) {
      gwWrap.append(element('p', 'Some work continued after the client request ended.', 'muted'));
    }
    const log = element('details');
    log.append(element('summary', 'Event times from request start'));
    for (const e of events.sort((a,b) => a.at - b.at)) {
      const line = element('div', null, 'event');
      line.append(element('span', elapsed(e.at)), element('span', e.label));
      log.append(line);
    }
    gwWrap.append(log);
  } else gwWrap.append(element('p', 'No request-relative timestamps recorded.', 'muted'));

  if (h && !traced) gwWrap.append(element('p', 'This record has no synchronized attempt timestamps. Candidate durations are shown separately when available.', 'muted'));
  box.append(gwWrap);
  return box;
}

function percentile(values, fraction) {
  const sorted = values.filter(v => Number.isFinite(v) && v >= 0).sort((a,b) => a - b);
  return sorted[Math.ceil(sorted.length * fraction) - 1];
}

// Compare like profiles. Candidate durations can have different start times, so
// neither subtract them nor infer when a cancelled answer would have arrived.
function tuningSignals(rows, profile) {
  const signals = [];
  const completed = rows.filter(r => r.outcome === 'completed');
  const cloud = completed.filter(r => r.route === 'cloud');
  const local = completed.filter(r => r.route === 'local');
  const warm = r => r.handover?.localLoadSeconds ?? r.reportedLoadSeconds;
  const wait = r => r.handover?.localQueueSeconds ?? r.queueWaitSeconds;
  const measured = v => Number.isFinite(v) && v >= 0;
  const add = (title, sample, matches, evidence, suggestion, tradeoff, setting) => {
    if (sample.length < 10 || matches.length < 3 || matches.length / sample.length < 0.2) return;
    signals.push({ title, sample, matches, evidence, suggestion, tradeoff, setting,
      confidence: sample.length >= 30 && matches.length >= 8 ? 'Moderate' : 'Limited' });
  };
  const timeouts = cloud.filter(r => r.handover?.fallbackTrigger === 'first_content_timeout');
  const late = timeouts.filter(r => ['discarded_after_first_content','discarded_valid'].includes(r.handover.localOutcome)
    && measured(r.handover.localSeconds));
  const budget = percentile(late.map(r => r.handover.firstContentBudgetMilliseconds), 0.5);
  const target = profile === 'interactive' ? 'balanced' : ['voice', 'instant', 'balanced'].includes(profile) ? profile : '';
  add('Test a longer local wait', cloud, late,
    'cloud completions had a first-content timeout and a usable local candidate that was discarded.' +
      (budget == null ? '' : ` Median recorded wait budget for these cases was ${fmtNum(budget)} ms.`),
    'If reducing cloud use matters, save a snapshot and test a small increase in the first-content wait. Compare cloud share and P95 on similar requests.',
    'Longer waits can delay cloud replies. These traces cannot predict how many calls would switch to local.',
    target ? target + '_local_fallback_milliseconds' : 'local_fallback_milliseconds');
  const loads = local.filter(r => measured(warm(r)) && r.totalSeconds > 0);
  add('Reduce repeated model loads', loads, loads.filter(r => warm(r) >= 1 && warm(r) >= 0.3 * r.totalSeconds),
    'measured local completions spent at least 1 s and 30% of total time loading a model.',
    'Try a longer Ollama keep-alive for closely spaced requests. Compare model load times after the change.',
    'Keeping models resident uses GPU memory for longer.', 'keep_alive_seconds');
  const queued = completed.filter(r => measured(wait(r)) && r.totalSeconds > 0);
  add('Reduce queue delays', queued, queued.filter(r => wait(r) >= 0.5 && wait(r) >= 0.25 * r.totalSeconds),
    'measured completions had a queue wait of at least 0.5 s and 25% of total duration.',
    'Move non-urgent work to deferred jobs and compare queue waits during busy periods.',
    'Deferred work may finish later. Queue time can overlap cloud work.', 'deferred_enabled');
  const protectedRows = cloud.filter(r => String(r.handover?.fallbackTrigger || r.reason).startsWith('desktop_'));
  add('Plan around desktop use', cloud, protectedRows,
    'cloud completions recorded a desktop restriction.',
    'Schedule flexible requests outside heavy desktop workloads. Check GPU protection before changing thresholds.',
    'Reducing protection can slow foreground applications.', 'desktop_protection_enabled');
  return signals;
}

function renderInsights(host, records, profile) {
  const rows = records.filter(r => !profile || r.profile === profile);
  const completed = rows.filter(r => r.outcome === 'completed');
  const times = completed.map(r => r.totalSeconds).filter(v => Number.isFinite(v) && v >= 0);
  const cloud = completed.filter(r => r.route === 'cloud').length;
  const metrics = element('div', null, 'metrics');
  const dates = rows.map(r => Date.parse(r.completedAt)).filter(Number.isFinite);
  const range = dates.length ? ' · ' + new Date(Math.min(...dates)).toLocaleString() + ' – ' + new Date(Math.max(...dates)).toLocaleString() : '';
  host.replaceChildren(element('p', `${rows.length} requests · ${completed.length} completed · ${times.length} timed${range}`, 'muted'), metrics);
  for (const [label, value] of [
    ['Median duration', fmtSec(percentile(times, 0.5))], ['P95 duration', fmtSec(percentile(times, 0.95))],
    ['Cloud share', completed.length ? Math.round(cloud * 100 / completed.length) + '%' : '—'],
    ['Failed requests', rows.filter(r => r.outcome === 'failed').length],
  ]) {
    const tile = element('div');
    tile.append(element('div', label, 'muted'), element('strong', value));
    metrics.append(tile);
  }
  const groups = new Map();
  for (const row of rows) {
    const key = row.profile || 'Unspecified';
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(row);
  }
  let count = 0;
  for (const [name, group] of groups) {
    for (const signal of tuningSignals(group, name)) {
      count++;
      const box = element('section', null, 'decision');
      const { matches, sample } = signal;
      box.append(element('strong', name + ' · ' + signal.title),
        element('div', `${matches.length} of ${sample.length} ${signal.evidence}`),
        element('div', signal.suggestion), element('div', signal.tradeoff, 'muted'),
        element('div', signal.confidence + ' confidence · Observational data', 'muted'));
      const evidence = element('details');
      evidence.append(element('summary', 'Review evidence'));
      for (const r of matches) {
        const h = r.handover || {};
        const facts = [['Total', r.totalSeconds], ['Queue', h.localQueueSeconds ?? r.queueWaitSeconds],
          ['Load', h.localLoadSeconds ?? r.reportedLoadSeconds], ['Local candidate', h.localSeconds]]
          .filter(([,v]) => Number.isFinite(v)).map(([k,v]) => k + ' ' + fmtSec(v));
        if (Number.isFinite(h.firstContentBudgetMilliseconds)) facts.push('Budget ' + h.firstContentBudgetMilliseconds + ' ms');
        evidence.append(element('p', [fmtTime(r.completedAt), r.id, h.fallbackTrigger || r.reason, h.localOutcome, ...facts].filter(Boolean).join(' · ')));
      }
      const link = element('a', 'Review setting');
      link.href = 'ai-gateway-configuration?setting=' + encodeURIComponent(signal.setting);
      box.append(evidence, link);
      host.append(box);
    }
  }
  if (!count) host.append(element('p', 'No repeated pattern meets the evidence threshold. Each suggestion needs at least 10 comparable requests in a profile, with 3 or more matches covering at least 20%.', 'muted'));
  else host.append(element('p', 'Confidence is moderate with at least 30 comparable requests and 8 matches, otherwise limited. Settings may have changed during this sample. No changes are applied automatically.', 'muted'));
}

function satelliteLabel(row) {
  const identity = row.satelliteEntityId || (row.satelliteKey && 'Satellite ' + row.satelliteKey.slice(0,12));
  if (!identity) return '';
  return identity + (row.voiceCorrelationQuality === 'inferred_unique' ? ' (inferred)' : '');
}

function voiceSummary(row) {
  const parts = [satelliteLabel(row)];
  if (row.reason === 'duplicate_utterance_suppressed') {
    parts.push('Duplicate suppressed');
    if (row.duplicateDelayMs != null) parts.push(fmtNum(row.duplicateDelayMs) + ' ms');
  }
  const p = row.playback;
  if (p) {
    if (p.listeningToProcessingMs != null) parts.push('Listen ' + fmtSec(p.listeningToProcessingMs/1000));
    if (p.audioEndpointReason) {
      const ep = fmtEndpointLabel(p.audioEndpointReason);
      const isSmartTurn = p.audioEndpointReason === 'smart_turn' || p.audioEndpointReason === 'smart_turn_max_wait';
      const stDetails = isSmartTurn
        ? [fmtBackendLabel(p.audioSmartTurnBackend), fmtSmartTurnProb(p.audioSmartTurnProbability)].filter(Boolean).join(' · ')
        : '';
      parts.push(ep + (stDetails ? ' (' + stDetails + ')' : ''));
    }
    if (p.audioGpuTseUsed === true) parts.push('VoxLock TSE');
    else if (p.audioGpuTseSkipReason) parts.push('VoxLock skipped (' + p.audioGpuTseSkipReason + ')');
    if (p.audioUpstreamSttMs != null || p.audioSttBackend) {
      const sttLbl = fmtBackendLabel(p.audioSttBackend);
      const sttPrefix = p.audioSttBackend === 'home_assistant_link' ? 'STT ' : 'STT' + (sttLbl ? ' ' : '');
      parts.push((sttLbl ? sttPrefix + sttLbl : 'STT') + (p.audioUpstreamSttMs != null ? ' ' + fmtSec(p.audioUpstreamSttMs/1000) : ''));
    }
    if (p.speechEndToSttFinalMs != null) parts.push('STT tail ' + fmtSec(p.speechEndToSttFinalMs/1000));
    if (p.endToEndSpeechEndToAudioMs != null) parts.push('End→Audio ' + fmtSec(p.endToEndSpeechEndToAudioMs/1000));
    else if (p.speechEndToRespondingMs != null) parts.push('End→Resp ' + fmtSec(p.speechEndToRespondingMs/1000));
    if (p.errorStage) parts.push('Error at ' + p.errorStage);
    if (p.playbackStartObserved) {
      parts.push(p.playbackDurationMs != null ? 'Playback ' + fmtSec(p.playbackDurationMs/1000) : 'Playback started');
    } else if (p.firstAudioObserved) {
      parts.push('Audio sent');
    } else if (p.ttsObserved) {
      parts.push('TTS sent');
    } else if (p.respondingObserved) {
      parts.push('Responded');
    } else if (p.phase && p.phase !== 'listening' && p.phase !== 'processing') {
      parts.push('No TTS');
    }
  }
  return parts.filter(Boolean).join(' · ');
}

function buildTurnSummary(row, costText) {
  const sum = element('summary', null, 'turn-summary');
  const top = element('div', null, 'turn-top');
  const left = element('div', null, 'turn-head-left');
  left.append(element('span', fmtTime(row.completedAt), 'turn-time'));

  const route = row.route || null;
  const model = row.actualModel || row.requestedModel || '';
  const outcome = row.outcome || 'unknown';
  const routeKind = outcome === 'failed' ? 'err'
    : (outcome === 'disconnected' || outcome === 'cancelled' || outcome === 'interrupted') ? 'warn'
    : route === 'local' ? 'local'
    : route === 'cloud' ? 'cloud'
    : 'muted-chip';
  const routeLabel = route ? (route === 'local' ? 'Local' : route === 'cloud' ? 'Cloud' : route) : 'Not dispatched';
  left.append(element('span', model ? `${routeLabel} · ${model}` : routeLabel, 'chip ' + routeKind));
  if (outcome !== 'completed') {
    left.append(element('span', outcome, 'chip ' + (outcome === 'failed' ? 'err' : 'warn')));
  }

  const right = element('div', null, 'turn-head-right');
  if (validTime(row.totalSeconds)) right.append(element('span', fmtSec(row.totalSeconds), 'turn-dur'));
  const localNode = buildLocalCostNode(row.localElectricityCost);
  if (localNode) right.append(localNode);
  if (costText && costText !== 'Unknown' && !(localNode && row.route === 'local' && row.estimatedApiCostUsd === 0)) {
    right.append(element('span', costText, 'muted'));
  }

  top.append(left, right);
  sum.append(top);

  const sat = satelliteLabel(row);
  const p = row.playback;
  if (sat || p || row.reason === 'duplicate_utterance_suppressed') {
    const meta = element('div', null, 'turn-voice');
    if (sat) meta.append(element('span', sat, 'turn-sat'));
    const pills = element('div', null, 'turn-pills');
    const addPill = (text, cls = '', tip = '') => {
      const chip = element('span', text, 'chip ' + cls);
      if (tip) chip.title = tip;
      pills.append(chip);
    };

    if (row.route === 'local' && row.cloudDispatchCount > 0) {
      addPill('Cloud also contacted', 'warn', 'The gateway sent a cloud request before selecting the local answer.');
    }
    if (row.toolRounds > 0) addPill('Tool rounds · ' + row.toolRounds, 'stage');
    if (row.reason === 'duplicate_utterance_suppressed') {
      addPill('Duplicate suppressed' + (row.duplicateDelayMs != null ? ` (${fmtNum(row.duplicateDelayMs)} ms)` : ''), 'warn');
    }
    if (p) {
      if (p.listeningToProcessingMs != null) {
        addPill('Listen ' + fmtSec(p.listeningToProcessingMs / 1000), 'audio');
      }
      if (p.pauses?.holds) addPill('Pause holds · '+p.pauses.holds+' · Resumed · '+p.pauses.resumes, 'stage');
      if (p.pauses?.timeouts) addPill('Smart Turn timeout · '+p.pauses.timeouts, 'warn');
      if (p.pauses?.desktopMisses) addPill('Desktop turn check unavailable · '+p.pauses.desktopMisses, 'warn');
      if (p.audioEndpointReason) {
        const ep = fmtEndpointLabel(p.audioEndpointReason);
        const isSmartTurn = p.audioEndpointReason === 'smart_turn' || p.audioEndpointReason === 'smart_turn_max_wait';
        const stMeta = isSmartTurn ? [
          fmtBackendLabel(p.audioSmartTurnBackend),
          p.audioSmartTurnMs != null ? `${Math.round(p.audioSmartTurnMs)} ms` : '',
          fmtSmartTurnProb(p.audioSmartTurnProbability),
          p.audioSmartTurnEvaluations > 1 ? `×${p.audioSmartTurnEvaluations}` : '',
        ].filter(Boolean).join(' · ') : '';
        const epCls = p.audioEndpointReason === 'smart_turn_max_wait' ? 'warn' : 'stage';
        const epTip = p.audioEndpointReason === 'smart_turn_max_wait'
          ? 'Smart Turn judged the pause incomplete and held the mic until audio_smart_turn_max_wait_ms expired.'
          : '';
        addPill(ep + (stMeta ? ` (${stMeta})` : ''), epCls, epTip);
      }
      if (p.audioGpuTseUsed === true) {
        addPill('VoxLock TSE', 'tse', 'Stage 4 VoxLock 16 kHz causal speaker isolation (Windows CPU INT8)');
      } else if (p.audioGpuTseSkipReason) {
        addPill('VoxLock skipped: ' + p.audioGpuTseSkipReason, 'muted-chip');
      }
      if (p.audioUpstreamSttMs != null || p.audioSttBackend) {
        const sttLbl = fmtBackendLabel(p.audioSttBackend);
        const sttDur = p.audioUpstreamSttMs != null ? ' · ' + fmtSec(p.audioUpstreamSttMs / 1000) : '';
        const sttReused = p.audioPreviewReused === true ? ' · reused' : '';
        const sttCls = p.audioSttBackend === 'desktop_gpu'
          ? 'stt-gpu'
          : (p.audioSttBackend === 'home_assistant_link' ? 'cloud' : 'stt');
        addPill('STT' + (sttLbl ? ' ' + sttLbl : '') + sttDur + sttReused, sttCls);
      }
      if (p.speechEndToSttFinalMs != null) {
        addPill('STT tail ' + fmtSec(p.speechEndToSttFinalMs / 1000), 'muted-chip');
      }
      if (p.endToEndSpeechEndToAudioMs != null) {
        addPill('End→Audio ' + fmtSec(p.endToEndSpeechEndToAudioMs / 1000), 'muted-chip');
      } else if (p.speechEndToRespondingMs != null) {
        addPill('End→Resp ' + fmtSec(p.speechEndToRespondingMs / 1000), 'muted-chip');
      }
      if (p.errorStage) {
        addPill('Error: ' + p.errorStage, 'err');
      }
      if (p.playbackStartObserved) {
        addPill(p.playbackDurationMs != null ? 'Playback ' + fmtSec(p.playbackDurationMs / 1000) : 'Playback started', 'tts');
      } else if (p.firstAudioObserved) {
        addPill('Audio sent', 'tts');
      } else if (p.ttsObserved) {
        addPill('TTS sent', 'tts', 'TTS audio generated and handed to satellite (Home Assistant does not expose speaker playback confirmation for this satellite)');
      } else if (p.respondingObserved) {
        addPill('Responded', 'tts');
      } else if (outcome !== 'completed') {
        addPill('No TTS', 'warn');
      }
    }
    if (pills.childElementCount) meta.append(pills);
    sum.append(meta);
  }
  return sum;
}

function conversationKey(row) {
  // Unassigned requests must never become one fictitious conversation.
  return row.conversationId
    ? JSON.stringify([row.conversationAttribution || 'explicit', row.source || '', row.conversationId])
    : `request:${row.id}`;
}

const exportFields = [
  {label:'User messages', keys:['promptText'], content:true, selected:true},
  {label:'Assistant messages', keys:['responseText'], content:true, selected:true},
  {label:'Tool calls and arguments', keys:['toolCalls'], content:true, selected:true},
  {label:'Tool results', keys:['toolResults'], content:true, selected:true},
  {label:'Profile and model', keys:['profile','requestedModel','actualModel','provider'], selected:true},
  {label:'Routing', keys:['endpoint','route','reason','cloudAllowed','commitRoute','commitReason'], selected:true},
  {label:'Outcome and errors', keys:['outcome','httpStatus','upstreamStatus','failureDetail','postCommitFailureReason','hasContent'], selected:true},
  {label:'Timing (seconds)', keys:['totalSeconds','queueWaitSeconds','firstByteSeconds','executionSeconds','reportedPromptEvalSeconds','reportedEvalSeconds','firstVisibleUpstreamTextSeconds','firstDownstreamTextSeconds','firstUsableToolOfferSeconds','bufferedDelaySeconds'], selected:true},
  {label:'Voice narration and delivery', keys:['deliveryMode','preambleSuppressed','unexecutedPromiseDetected','readOnlyNudgeAttempted','readOnlyNudgeRecovered'], selected:true},
  {label:'Tokens and context', keys:['inputTokens','outputTokens','effectiveContext','promptEvalCachedCount']},
  {label:'Estimated cost (USD)', keys:['estimatedApiCostUsd']},
  {label:'Timestamps', keys:['submittedAt','startedAt','completedAt']},
  {label:'Request and conversation IDs', keys:['id','conversationId','conversationAttribution','duplicateOf']},
  {label:'Satellite identity', keys:['satelliteEntityId','satelliteKey','voiceCorrelationQuality']},
  {label:'Playback and deduplication', keys:['playback','duplicateDelayMs'], selected:true},
  {label:'Source ID', keys:['source']},
  {label:'Dispatch and handover details', keys:['attempts','handover','sharedWarmup']}
];

function downloadJson(data, filename) {
  const url=URL.createObjectURL(new Blob([JSON.stringify(data,null,2)],{type:'application/json'}));
  const link=element('a');
  link.href=url;
  link.download=filename;
  link.click();
  setTimeout(()=>URL.revokeObjectURL(url),1000);
}

function groups(rows, grouped) {
  const result=new Map();
  for(const row of rows) {
    const id=grouped ? conversationKey(row) : row.id;
    if(!result.has(id)) result.set(id,[]); result.get(id).push(row);
  }
  return [...result.values()];
}
class GatewayHistoryCard extends HTMLElement {
  constructor() {
    super(); this.attachShadow({mode:'open'}); this.config={page_size:30}; this.filters={}; this.offset=0; this.rows=[]; this.next=null; this.grouped=true; this.view='technical'; this.requestSeq=0; this.loading=false; this.initialized=false; this.currency="USD"; this.usdToDisplay=1; this.exchangeRateDate=null; this._audioUrls=new Set();
  }
  setConfig(config) {
    const size=config.page_size??30; if(!Number.isInteger(size)||size<1||size>100) throw Error('page_size must be 1–100');
    this.config={...config,page_size:size}; this.view='technical'; this.offset=0; this.rows=[]; this.initialized=false; this.requestSeq++; this.loading=false; if(this.isConnected && this._hass) this.initialize();
  }
  set hass(value) {
    const previous=this._hass?.user; this._hass=value;
    if(previous && (previous.id!==value?.user?.id || previous.is_admin!==value?.user?.is_admin)) { this.rows=[]; this.initialized=false; this.requestSeq++; this.loading=false; }
    if(this.isConnected && !this.initialized) this.initialize();
  }
  connectedCallback() { if(this._hass && !this.initialized) this.initialize(); }
  _revokeAudioUrls() {
    for (const url of this._audioUrls) { try { URL.revokeObjectURL(url); } catch {} }
    this._audioUrls.clear();
  }
  _feedback(row) {
    const form=element('div',null,'toolbar feedback');
    const choices={correct:'Correct',wrong_satellite:'Wrong satellite',cut_off:'Speech cut off',
      transcription:'Incorrect transcription',wrong_entity:'Wrong entity',wrong_action:'Incorrect action',
      wrong_answer:'Incorrect answer',slow:'Too slow',duplicate:'Duplicate response',other:'Other'};
    const select=element('select');
    select.setAttribute('aria-label','Rate this request');
    select.add(new Option('Unrated','clear'));
    for (const [value,text] of Object.entries(choices)) select.add(new Option(text,value));
    select.value=row.rating||'clear';
    const target=element('input');
    target.placeholder='Intended entity ID (optional)';
    target.setAttribute('aria-label','Intended entity or satellite');
    const status=element('span',row.intendedKey?'Target recorded':'','muted');
    status.setAttribute('role','status');
    const update=()=>{target.hidden=!['wrong_entity','wrong_satellite'].includes(select.value);};
    select.onchange=()=>{target.value='';status.textContent='';update();};
    update();
    const save=this.button('Save feedback',async()=>{
      const rating=select.value;
      const intended=target.hidden?'':target.value.trim();
      save.disabled=select.disabled=target.disabled=true;
      try {
        const response=await this.service('rate_request',{request_id:row.id,rating,...(intended?{intended}:{})});
        if(!response.saved) throw Error();
        row.rating=rating==='clear'?null:rating;
        delete row.intendedKey;
        this.dashboard?.firstElementChild?.refresh();
        target.value='';
        status.textContent=rating==='clear'?'Feedback cleared':intended?'Saved with target':'Feedback saved';
      } catch { status.textContent='Could not save. Check the target and request history.'; }
      finally {save.disabled=select.disabled=target.disabled=false;}
    });
    form.append(select,target,save,status);
    return form;
  }
  _audioControls(row) {
    const p = row.playback;
    if (!p || (!p.audioHasUnprocessedClip && !p.audioHasProcessedClip)) return null;
    const wrap = element('div', null, 'audio-playback');
    const bar = element('div', null, 'toolbar');
    const status = element('span', '', 'muted');
    const player = document.createElement('audio');
    player.controls = true;
    player.preload = 'none';
    player.hidden = true;
    const cache = new Map();
    const playVariant = async (variant, label, btn) => {
      const seq = this.requestSeq;
      btn.disabled = true;
      status.textContent = `Loading ${label}…`;
      try {
        let url = cache.get(variant);
        if (!url) {
          const res = await this.service('get_history_audio', { request_id: row.id, variant, confirm: true });
          if (seq !== this.requestSeq || !wrap.isConnected || !this._hass?.user?.is_admin) return;
          if (!res || typeof res.audioBase64 !== 'string' || !res.audioBase64) throw Error('Audio clip unavailable.');
          const bin = atob(res.audioBase64);
          const bytes = new Uint8Array(bin.length);
          for (let i = 0; i < bin.length; i++) bytes[i] = bin.charCodeAt(i);
          url = URL.createObjectURL(new Blob([bytes], { type: res.contentType || 'audio/wav' }));
          this._audioUrls.add(url);
          cache.set(variant, url);
        }
        player.src = url;
        player.hidden = false;
        status.textContent = label;
        const playPromise = player.play();
        if (playPromise && typeof playPromise.catch === 'function') playPromise.catch(() => {});
      } catch (error) {
        if (wrap.isConnected) status.textContent = `${label} unavailable.`;
      } finally {
        if (btn.isConnected) btn.disabled = false;
      }
    };
    if (p.audioHasUnprocessedClip) {
      const origBtn = this.button('Play original audio (Stages 1–3)', () => playVariant('unprocessed', 'Original audio (Stages 1–3)', origBtn));
      bar.append(origBtn);
    }
    if (p.audioHasProcessedClip) {
      const procBtn = this.button('Play Stage 4 audio', () => playVariant('processed', 'Stage 4 processed audio', procBtn));
      bar.append(procBtn);
    }
    wrap.append(bar, status, player);
    return wrap;
  }
  disconnectedCallback() { this.requestSeq++; this.initialized=false; this.loading=false; this.rows=[]; this._revokeAudioUrls(); this.shadowRoot.replaceChildren(); }
  getCardSize() { return 7; }
  getGridOptions() { return { columns: 'full', rows: 'auto' }; }
  static getStubConfig() { return {title:'Request history',page_size:30}; }
  async service(name, data) {
    if(!this._hass?.user?.is_admin) throw Error('Administrator access required.');
    const result=await this._hass.callWS({type:'call_service',domain:DOMAIN,service:name,service_data:{...data,...(this.config.config_entry_id?{config_entry_id:this.config.config_entry_id}:{})},return_response:true});
    if(!result || typeof result.response!=='object' || result.response===null) throw Error('Unexpected Home Assistant action response.');
    return result.response;
  }
  _insightPanel() {
    const panel = element('details', null, 'insights');
    const summary = element('summary');
    summary.append(element('span', 'Performance insights'), element('span', 'Latest 100 requests', 'chip muted-chip'));
    const note = element('p', 'Analyzes the latest 100 requests across all history pages, independent of the filters below. Durations and cloud share use completed requests only. P95 is the time within which 95% finished.', 'muted');
    const controls = element('div', null, 'toolbar');
    const results = element('div');
    const status = element('div', '', 'muted');
    status.setAttribute('role', 'status');
    const select = document.createElement('select');
    select.setAttribute('aria-label', 'Insights profile');
    let records = [];
    const update = () => renderInsights(results, records, select.value);
    const load = async () => {
      refresh.disabled = select.disabled = true;
      status.textContent = 'Analyzing recent requests…';
      results.replaceChildren();
      try {
        const data = await this.service('list_history', {limit:100, offset:0});
        if (!panel.isConnected || !this._hass?.user?.is_admin) return;
        if (!Array.isArray(data.requests)) throw Error('Missing request data.');
        records = data.requests.filter(r => r && typeof r.id === 'string').slice(0,100);
        const previous = select.value;
        const profiles = new Set(records.map(r => r.profile).filter(p => typeof p === 'string' && p));
        select.replaceChildren(new Option('All profiles', ''));
        for (const profile of [...profiles].sort()) select.append(new Option(profile, profile));
        if (profiles.has(previous)) select.value = previous;
        status.textContent = records.length ? '' : 'No history available for analysis.';
        select.disabled = !records.length;
        update();
      } catch (e) {
        status.textContent = 'Analysis failed. ' + (e?.message || 'Try refreshing insights.');
      } finally {
        refresh.disabled = false;
      }
    };
    const refresh = this.button('Refresh insights', load);
    select.addEventListener('change', update);
    controls.append(select, refresh);
    panel.append(summary, note, controls, status, results);
    panel.addEventListener('toggle', () => { if (panel.open && !refresh.disabled) load(); });
    return panel;
  }

  initialize() {
    this.initialized=true;
    const style=element('style',`:host{display:block;width:100%;color:var(--primary-text-color)}
      dialog { width:min(600px,94vw); max-height:86dvh; box-sizing:border-box; border:1px solid var(--divider-color); border-radius:16px;
        padding:18px 20px; background:var(--ha-card-background,var(--card-background-color,#fff)); color:var(--primary-text-color); }
      dialog::backdrop { background:rgba(0,0,0,.5); }
      dialog label { display:flex; gap:9px; align-items:center; padding:8px 6px; cursor:pointer; font-size:.86rem; overflow-wrap:anywhere; border-radius:6px; }
      dialog input { flex:none; width:17px; height:17px; min-height:auto; padding:0; accent-color:var(--primary-color); }
      dialog .choices { margin:10px 0; max-height:36dvh; overflow:auto; border:1px solid color-mix(in srgb,var(--divider-color) 75%,transparent); border-radius:10px; }
      dialog .choice-row { display:flex; align-items:center; gap:8px; border-top:1px solid color-mix(in srgb,var(--divider-color) 75%,transparent); padding:2px 6px; }
      dialog .choice-row:first-child { border-top:none; }
      dialog .choice-row label { flex:1; }
      dialog .choice-debug { flex:none; padding:5px 9px; min-height:30px; font-size:.77rem; }
      dialog label:hover { background:var(--secondary-background-color); }
      dialog .field-options { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(205px,100%),1fr)); }
      dialog .toolbar:last-child { justify-content:flex-end; margin-bottom:0; padding-top:10px; border-top:1px solid color-mix(in srgb,var(--divider-color) 75%,transparent); }
      dialog .toolbar:last-child button:last-child { background:var(--primary-color); color:var(--text-primary-color,#fff); border-color:var(--primary-color); }
      .hdr { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:10px 14px; margin-bottom:10px; }
      .hdr-tools { display:flex; flex-wrap:wrap; align-items:center; gap:8px; }
      .seg { display:inline-flex; gap:3px; padding:3px; border-radius:10px; background:var(--secondary-background-color); border:1px solid color-mix(in srgb,var(--divider-color) 75%,transparent); }
      .seg button { border:none; background:transparent; padding:6px 12px; min-height:32px; border-radius:7px; color:var(--secondary-text-color); font-weight:500; }
      .seg button:hover:not(:disabled) { color:var(--primary-text-color); }
      .seg button[aria-pressed="true"] { background:var(--ha-card-background,var(--card-background-color,#fff)); color:var(--primary-color); font-weight:600; box-shadow:0 1px 3px rgba(0,0,0,.14); }
      .insights { border:1px solid color-mix(in srgb,var(--divider-color) 85%,transparent); border-radius:12px; margin:10px 0; padding:11px 14px; background:color-mix(in srgb,var(--secondary-background-color) 28%,transparent); }
      .insights > summary { cursor:pointer; font-weight:600; font-size:.87rem; display:flex; align-items:center; justify-content:space-between; gap:8px; flex-wrap:wrap; list-style:none; }
      .insights > summary::-webkit-details-marker { display:none; }
      .metrics { display:grid; gap:8px; grid-template-columns:repeat(auto-fit,minmax(min(130px,100%),1fr)); margin:8px 0; }
      .metrics > div { background:var(--ha-card-background,var(--card-background-color,#fff)); border:1px solid color-mix(in srgb,var(--divider-color) 75%,transparent); padding:10px 12px; border-radius:10px; }
      .metrics strong { display:block; font-size:1.12rem; margin-top:3px; font-variant-numeric:tabular-nums; }
      .timeline { margin:12px 0; padding:14px; border:1px solid color-mix(in srgb,var(--divider-color) 85%,transparent); border-radius:12px; font-size:.84rem; font-variant-numeric:tabular-nums; display:grid; gap:14px; background:var(--ha-card-background,var(--card-background-color,#fff)); }
      .voice-timeline { padding-bottom:12px; border-bottom:1px solid var(--divider-color); }
      .tl-hdr { display:flex; justify-content:space-between; align-items:baseline; gap:8px; flex-wrap:wrap; }
      .time-axis, .time-label { display:flex; justify-content:space-between; margin:7px 0 3px; gap:6px; align-items:center; }
      .time-line.indent { padding-inline-start:12px; }
      .time-line.indent .time-label { font-size:.79rem; color:var(--secondary-text-color); }
      .tl-name { display:inline-flex; align-items:center; gap:6px; flex-wrap:wrap; min-width:0; }
      .tl-tag { font-size:.72rem; padding:1px 6px; border-radius:999px; background:var(--secondary-background-color); color:var(--secondary-text-color); border:1px solid var(--divider-color); }
      .tl-dur { flex:none; font-size:.79rem; color:var(--secondary-text-color); }
      .time-axis { font-size:.74rem; color:var(--secondary-text-color); }
      .track { height:10px; background:var(--secondary-background-color,#eee); position:relative; border-radius:4px; overflow:hidden; }
      .interval { position:absolute; height:100%; min-width:3px; background:var(--primary-color,#168acf); border-radius:4px; }
      .interval.local { background:var(--success-color,#329464); }
      .interval.cloud { background:#9167de; }
      .interval.wait { background:var(--warning-color,#ec9c2c); }
      .interval.audio { background:#2a8f9d; }
      .interval.audio-sub { background:#45a8b5; }
      .interval.tse { background:#0ea5e9; }
      .interval.stage { background:#14b8a6; }
      .interval.stt { background:#3b82f6; }
      .interval.ha-intent { background:#d97706; }
      .interval.ha-prep { background:#f59e0b; }
      .interval.llm-prompt { background:#65a30d; }
      .interval.tts { background:#db2777; }
      .selection { position:absolute; top:-2px; height:14px; border-inline-start:2px solid var(--primary-text-color,#333); }
      .selection.marker-text { border-inline-start-color:var(--success-color,#329464); }
      .selection.marker-tts { border-inline-start-color:#db2777; }
      .tl-legend { display:flex; flex-wrap:wrap; gap:10px; margin-top:8px; }
      .timeline details { margin-top:8px; }
      .event { display:grid; grid-template-columns:80px 1fr; gap:8px; padding:4px 0; }
      .turn-summary { list-style:none; cursor:pointer; display:grid; gap:6px; padding:5px 0; }
      .turn-summary::-webkit-details-marker { display:none; }
      .turn-top { display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap; }
      .turn-head-left { display:flex; align-items:center; gap:6px; flex-wrap:wrap; min-width:0; }
      .turn-head-left::before { content:'▸'; font-size:.82rem; color:var(--secondary-text-color); transition:transform .12s; }
      details[open] > .turn-summary .turn-head-left::before { transform:rotate(90deg); }
      .turn-head-right { display:flex; align-items:center; flex-wrap:wrap; justify-content:flex-end; gap:8px; flex:none; font-variant-numeric:tabular-nums; }
      .local-cost-wrap { display:inline-flex; align-items:center; gap:4px; flex-wrap:wrap; }
      .local-cost-info { border:none; background:transparent; color:var(--secondary-text-color); cursor:pointer; padding:0 2px; font-size:.82rem; line-height:1; border-radius:4px; }
      .local-cost-info:hover, .local-cost-info:focus-visible { color:var(--primary-color); outline:none; }
      .local-cost-detail { font-size:.76rem; }
      .turn-time { font-weight:600; font-size:.87rem; }
      .turn-dur { font-weight:600; font-size:.87rem; }
      .turn-voice { display:grid; gap:5px; padding-inline-start:14px; }
      .turn-sat { font-size:.75rem; color:var(--secondary-text-color); overflow:hidden; text-overflow:ellipsis; white-space:nowrap; }
      .turn-pills { display:flex; flex-wrap:wrap; gap:5px; }
      .chip { display:inline-flex; align-items:center; padding:2px 8px; border-radius:999px; font-size:.75rem; line-height:1.35; font-weight:500; background:var(--secondary-background-color); color:var(--primary-text-color); border:1px solid var(--divider-color); }
      .chip.local { background:color-mix(in srgb,var(--success-color,#329464) 15%,transparent); border-color:color-mix(in srgb,var(--success-color,#329464) 40%,transparent); color:var(--success-color,#329464); }
      .chip.cloud { background:color-mix(in srgb,#9167de 15%,transparent); border-color:color-mix(in srgb,#9167de 40%,transparent); color:#9167de; }
      .chip.warn { background:color-mix(in srgb,var(--warning-color,#ec9c2c) 16%,transparent); border-color:color-mix(in srgb,var(--warning-color,#ec9c2c) 45%,transparent); color:var(--warning-color,#ec9c2c); }
      .chip.err { background:color-mix(in srgb,var(--error-color,#c33) 15%,transparent); border-color:color-mix(in srgb,var(--error-color,#c33) 45%,transparent); color:var(--error-color,#c33); }
      .chip.audio { background:color-mix(in srgb,#2a8f9d 14%,transparent); border-color:color-mix(in srgb,#2a8f9d 35%,transparent); }
      .chip.tse { background:color-mix(in srgb,#0ea5e9 14%,transparent); border-color:color-mix(in srgb,#0ea5e9 38%,transparent); }
      .chip.stage { background:color-mix(in srgb,#14b8a6 14%,transparent); border-color:color-mix(in srgb,#14b8a6 38%,transparent); }
      .chip.stt-gpu { background:color-mix(in srgb,#3b82f6 16%,transparent); border-color:color-mix(in srgb,#3b82f6 42%,transparent); }
      .chip.stt { background:color-mix(in srgb,#64748b 14%,transparent); border-color:color-mix(in srgb,#64748b 35%,transparent); }
      .chip.tts { background:color-mix(in srgb,#db2777 12%,transparent); border-color:color-mix(in srgb,#db2777 35%,transparent); }
      .chip.muted-chip { color:var(--secondary-text-color); }
      .decision { display:grid; gap:6px; margin:10px 0; padding:12px 14px; line-height:1.45; overflow-wrap:anywhere;
        background:color-mix(in srgb,var(--secondary-background-color) 65%,transparent); border-inline-start:3px solid var(--primary-color); border-radius:8px; }
      .decision a { color:var(--primary-color); font-weight:500; text-decoration:none; }
      .decision a:hover { text-decoration:underline; }
      .filters-grid { display:grid; grid-template-columns:repeat(auto-fit,minmax(min(100%,160px),1fr)); gap:8px; margin:8px 0; }
      .filters-grid label { display:flex; flex-direction:column; gap:4px; font-size:.8rem; color:var(--secondary-text-color); min-width:0; }
      .filters-grid input, .filters-grid select { width:100%; }
      .req-actions { display:flex; flex-wrap:wrap; align-items:center; justify-content:space-between; gap:8px; margin-top:10px; padding-top:8px; border-top:1px solid color-mix(in srgb,var(--divider-color) 55%,transparent); }
      ha-card{display:block;padding:18px 20px;box-sizing:border-box;border-radius:var(--ha-card-border-radius,14px);background:var(--ha-card-background,var(--card-background-color,#fff))}
      h2{font-size:1.12rem;font-weight:600;letter-spacing:-0.01em;margin:0}h3{font-size:.96rem;font-weight:600;margin:0}
      .toolbar{display:flex;flex-wrap:wrap;gap:8px;align-items:center;margin:8px 0}
      .toolbar label{display:flex;flex-direction:column;gap:4px;flex:1;min-width:120px;font-size:.82rem;color:var(--secondary-text-color)}
      input,select,button{font:inherit;font-size:.84rem;color:var(--primary-text-color);background:var(--card-background-color,var(--ha-card-background));border:1px solid var(--divider-color);border-radius:8px;padding:7px 10px;min-height:35px;min-width:0;box-sizing:border-box;transition:border-color .15s ease,background .15s ease}
      button{cursor:pointer;background:var(--secondary-background-color);font-weight:500}
      button:hover:not(:disabled){border-color:var(--primary-color)}
      button[aria-pressed="true"]{border-color:var(--primary-color);background:color-mix(in srgb,var(--primary-color) 14%,transparent);color:var(--primary-color);font-weight:600}
      button:disabled{opacity:.45;cursor:default}
      button:focus-visible,input:focus-visible,select:focus-visible,summary:focus-visible{outline:2px solid var(--primary-color);outline-offset:2px}
      .muted{color:var(--secondary-text-color);font-size:.82rem;overflow-wrap:anywhere;line-height:1.45}
      .error{color:var(--error-color,#c33)}
      .group{border:1px solid color-mix(in srgb,var(--divider-color) 85%,transparent);border-radius:12px;padding:13px 14px;margin:10px 0;background:color-mix(in srgb,var(--secondary-background-color) 28%,var(--ha-card-background,var(--card-background-color,#fff)))}
      .request{border-top:1px solid color-mix(in srgb,var(--divider-color) 75%,transparent);margin-top:8px;padding:8px 0 0}
      summary{cursor:pointer;overflow-wrap:anywhere;user-select:none}
      .kv{display:grid;grid-template-columns:minmax(0,1.25fr) minmax(0,1fr);gap:0 12px;font-size:.82rem;margin:8px 0;font-variant-numeric:tabular-nums}
      .kv span{overflow-wrap:anywhere;padding:5px 4px;border-bottom:1px solid color-mix(in srgb,var(--divider-color) 45%,transparent)}
      .kv span:nth-child(odd){color:var(--secondary-text-color)}
      .kv span:nth-child(even){text-align:right;font-family:var(--code-font-family,monospace);font-size:.78rem}
      .danger{color:var(--error-color,#c33);border-color:color-mix(in srgb,var(--error-color,#c33) 40%,transparent)}
      .danger:hover:not(:disabled){border-color:var(--error-color,#c33);background:color-mix(in srgb,var(--error-color,#c33) 10%,transparent)}
      .status{margin-top:8px;min-height:1.2em}
      .page{display:flex;gap:8px;flex-wrap:wrap;align-items:center;margin-top:12px}
      .page .muted{flex:1}
      pre{white-space:pre-wrap;overflow-wrap:anywhere;font:inherit;margin:4px 0 12px}
      .transcript{margin-top:12px}
      .message{width:fit-content;max-width:90%;border:1px solid var(--divider-color);border-radius:12px;padding:8px 12px;margin:8px 0}
      .message.user{margin-left:auto;background:var(--secondary-background-color)}
      .message pre{margin-bottom:0}
      label.check{flex-direction:row;align-items:center;gap:6px;min-width:0;flex:0 1 auto;cursor:pointer;font-size:.83rem;color:var(--primary-text-color)}
      label.check input{width:17px;height:17px;min-height:auto;padding:0;accent-color:var(--primary-color)}
      .audio-playback{margin:8px 0}
      .audio-playback audio{display:block;width:100%;max-width:420px;margin-top:6px}
      @media (max-width:600px){
        ha-card{padding:14px}
        .group{padding:11px 12px}
        input,select,button{min-height:40px}
        .seg{width:100%}.seg button{flex:1}
        .turn-voice{padding-inline-start:0}
        .kv{grid-template-columns:minmax(0,1fr) minmax(0,.9fr)}
        .feedback select,.feedback input{width:100%;flex:1 1 100%}
      }
      @media (prefers-reduced-motion:reduce){input,select,button,.turn-head-left::before{transition:none}}`);
    this.card=element('ha-card'); this.shadowRoot.replaceChildren(style,this.card);
    const hdr=element('div',null,'hdr');
    hdr.append(element('h2',this.config.title||'Request history'));
    if(!this._hass?.user?.is_admin) { this.card.append(hdr,element('p','Request history is available only to Home Assistant administrators.','muted')); return; }
    const route = new URLSearchParams(location.search).get('route');
    if (['local', 'cloud'].includes(route)) this.filters.route = route;
    const hdrTools=element('div',null,'hdr-tools');
    const modeSeg=element('div',null,'seg');
    this.technicalMode=this.button('Technical history',()=>this.switchView('technical'));
    this.conversationMode=this.button('Conversation log',()=>this.switchView('conversation'));
    modeSeg.append(this.technicalMode,this.conversationMode);
    this.insights = this._insightPanel();
    const dashboard = this.dashboard = element('div');
    const syncToolButtons = () => {
      const tag = dashboard.firstElementChild?.tagName || '';
      perfBtn.setAttribute('aria-pressed', String(tag === 'LOCAL-FIRST-AI-GATEWAY-PERFORMANCE'));
      learnedBtn.setAttribute('aria-pressed', String(tag === 'LOCAL-FIRST-AI-GATEWAY-LEARNED-SENTENCES'));
    };
    const perfBtn = this.button('Performance', () => {
      if (dashboard.firstElementChild?.tagName === 'LOCAL-FIRST-AI-GATEWAY-PERFORMANCE') { dashboard.replaceChildren(); syncToolButtons(); return; }
      dashboard.replaceChildren();
      const panel = element('local-first-ai-gateway-performance');
      if (!panel.setConfig) { this.status.textContent = 'Reload Home Assistant to load the Performance card.'; syncToolButtons(); return; }
      panel.setConfig({config_entry_id:this.config.config_entry_id});
      panel.hass = this._hass;
      dashboard.append(panel);
      syncToolButtons();
    });
    const learnedBtn = this.button('Learned sentences', () => {
      if (dashboard.firstElementChild?.tagName === 'LOCAL-FIRST-AI-GATEWAY-LEARNED-SENTENCES') { dashboard.replaceChildren(); syncToolButtons(); return; }
      dashboard.replaceChildren();
      const panel = element('local-first-ai-gateway-learned-sentences');
      if (!panel.setConfig) { this.status.textContent = 'Reload Home Assistant to load the Learned sentences card.'; syncToolButtons(); return; }
      panel.setConfig({config_entry_id:this.config.config_entry_id});
      panel.hass = this._hass;
      dashboard.append(panel);
      syncToolButtons();
    });
    perfBtn.setAttribute('aria-pressed', 'false');
    learnedBtn.setAttribute('aria-pressed', 'false');
    hdrTools.append(modeSeg, perfBtn, learnedBtn);
    hdr.append(hdrTools);
    this.card.append(hdr, dashboard, this.insights);
    const filters=element('div',null,'filters-grid'); this.card.append(filters);
    this.controls={};
    const applyFilters=()=>{this.filters={};for(const [key,control] of Object.entries(this.controls)) if(control.value.trim()) this.filters[key]=control.value.trim();this.offset=0;this.load();};
    const select=(key,label,options)=>{const wrapper=element('label',label);const control=element('select');for(const [v,t] of options){const o=element('option',t);o.value=v;control.append(o);}control.value=this.filters[key]||'';control.addEventListener('change',applyFilters);wrapper.append(control);filters.append(wrapper);this.controls[key]=control;};
    const input=(key,label)=>{const wrapper=element('label',label);const control=element('input');control.type='text';control.maxLength=128;control.value=this.filters[key]||'';control.addEventListener('keydown',(ev)=>{if(ev.key==='Enter'){ev.preventDefault();applyFilters();}});wrapper.append(control);filters.append(wrapper);this.controls[key]=control;};
    select('route','Route',[['','All routes'],['local','Local'],['cloud','Cloud']]);
    select('outcome','Outcome',[['','All outcomes'],['completed','Completed'],['failed','Failed'],['cancelled','Cancelled'],['disconnected','Disconnected'],['interrupted','Interrupted']]);
    input('conversation','Conversation ID');input('source','Source ID');
    const actions=element('div',null,'toolbar');this.card.append(actions);
    const apply=this.button('Apply filters',applyFilters);
    const refresh=this.button('Refresh',()=>{this.offset=0;this.load();});
    const groupLabel=element('label',null,'check');const check=element('input');check.type='checkbox';check.checked=this.grouped;check.addEventListener('change',()=>{this.grouped=check.checked;this.renderRows();});groupLabel.append(check,element('span','Group conversations'));actions.append(apply,refresh,groupLabel);
    this.exportButton=this.button('Export displayed JSON',()=>this.exportPage()); actions.append(this.exportButton);
    this.conversationExport=this.button('Export conversations',()=>this.openConversationExport());
    actions.append(this.conversationExport);
    this.technicalHelp=element('p','Technical history lists and page exports contain metadata. Retained text and tool details are fetched on demand. Inferred groups can split on retries, tool calls, history trimming or restarts. Totals and groups describe this page.','muted');
    this.card.append(this.technicalHelp);
    this.technicalControls=[groupLabel,this.exportButton,this.technicalHelp,this.controls.route.parentElement,this.controls.outcome.parentElement];
    this.updateViewControls();
    this.status=element('div',null,'status muted'); this.status.setAttribute('role','status'); this.status.setAttribute('aria-live','polite');
    this.results=element('div');this.pager=element('div',null,'page');this.card.append(this.status,this.results,this.pager);this.load();
  }
  switchView(view) {
    if(this.view===view) return;
    this.view=view;
    this.updateViewControls();
    // Refresh the page when switching modes so hidden route/outcome filters never affect the log.
    this.filters={};
    for(const [key,control] of Object.entries(this.controls)) {
      if(view==='conversation' && (key==='route' || key==='outcome')) control.value='';
      if(control.value.trim()) this.filters[key]=control.value.trim();
    }
    this.offset=0;
    this.load();
  }
  updateViewControls() {
    const technical=this.view==='technical';
    this.technicalMode.setAttribute('aria-pressed',String(technical));
    this.conversationMode.setAttribute('aria-pressed',String(!technical));
    this.insights.hidden = !technical;
    this.conversationExport.hidden=technical;
    for(const control of this.technicalControls) control.style.display=technical?'':'none';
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
      this.status.textContent=this.view==='technical' ? `${this.rows.length} requests on this page`:'';
    } catch(error) { if(seq===this.requestSeq) {this.status.textContent='History unavailable. '+(error.message||'Check the integration and gateway.');this.status.className='status error';} }
    finally {if(seq===this.requestSeq){this.loading=false;this.renderRows();}}
  }
  cost(v) { return fmtCost(v,this.currency,this.usdToDisplay); }
  renderRows() {
    this._revokeAudioUrls();
    if(!this.results) return;this.results.replaceChildren();this.pager.replaceChildren();
    this.exportButton.disabled=this.loading || this.rows.length===0;
    if(this.view==='conversation') this.renderConversationLog();
    else this.renderTechnicalHistory();
    this.renderPager();
  }
  renderConversationLog() {
    if(this.loading) return;
    const retained=this.rows.filter(row=>row.hasContent===true);
    const metadata = this.rows.filter(row=>!row.hasContent && voiceSummary(row));
    if(metadata.length) {
      const runs=element('details',null,'request');
      runs.append(element('summary',`Voice requests without retained text (${metadata.length})`));
      for(const row of metadata) {
        runs.append(element('p',fmtTime(row.completedAt)+' · '+voiceSummary(row),'muted voice'));
      }
      this.results.append(runs);
    }
    if(!retained.length) {
      this.results.append(element('p','No retained conversation text on this page. Enable History content to capture future messages.','muted'));
      return;
    }
    const transcript=element('div',null,'transcript');
    let revealed=false;
    const show=this.button('Show conversations',async()=>{
      if(revealed) {
        transcript.replaceChildren();
        revealed=false;
        show.textContent='Show conversations';
        return;
      }
      const seq=this.requestSeq;
      show.disabled=true;
      transcript.textContent='Loading conversations…';
      const conversations=groups(retained,true);
      const content=new Map();
      let unavailable=0;
      // Use the existing confirmed per-request service without flooding Home Assistant.
      for(const row of retained) {
        try {
          const result=await this.service('get_history_content',{request_id:row.id,confirm:true});
          content.set(row.id,result);
        } catch { unavailable++; }
        if(seq!==this.requestSeq || !transcript.isConnected) return;
      }
      transcript.replaceChildren();
      for(const rows of conversations) {
        const section=element('section',null,'group');
        let lastVoice;
        for(const row of [...rows].reverse()) {
          const message=content.get(row.id);
          const voice=voiceSummary(row);
          if(voice && voice!==lastVoice) section.append(element('div',voice,'muted voice'));
          lastVoice=voice;
          const convAudio=this._audioControls(row);
          if(convAudio) section.append(convAudio);
          if(message?.promptText) appendText(section,'You',message.promptText,'message user');
          if(message?.responseText) appendText(section,'Assistant',message.responseText,'message');
          if(message) section.append(this._feedback(row));
        }
        if(!section.childElementCount) continue;
        const header=element('div',null,'toolbar');
        header.append(element('div',fmtTime(rows[0].completedAt),'muted'));
        const debugBtn=this.button('Export debug bundle',()=>this.exportGroupDebug(rows,debugBtn));
        header.append(debugBtn);
        section.prepend(header);
        transcript.append(section);
      }
      if(!transcript.childElementCount) transcript.append(element('p','No conversation messages available on this page.','muted'));
      if(unavailable) transcript.append(element('p','Some retained messages could not be loaded.','error'));
      revealed=true;
      show.textContent='Hide conversations';
      show.disabled=false;
    });
    this.results.append(show,transcript);
  }
  renderTechnicalHistory() {
    if(!this.loading && !this.rows.length) this.results.append(element('p','No requests to display.','muted'));
    if(this.rows.length && this.currency==='EUR')this.results.append(element('p',this.usdToDisplay===null?'EUR exchange rate unavailable; costs unknown.':`EUR estimates at ${this.exchangeRateDate||'configured'} exchange rate (USD ledger retained).`,'muted'));
    for(const rows of groups(this.rows,this.grouped)) {
      const first=rows[0]; const grouped=this.grouped && !!first.conversationId;
      const section=element('div',null,'group');
      section.append(element('h3',grouped?(first.source||'Conversation'):'Individual request'));
      const known=rows.filter(r=>typeof r.estimatedApiCostUsd==='number');const total=known.reduce((sum,r)=>sum+r.estimatedApiCostUsd,0);
      const localElecRows=rows.filter(r=>typeof r.localElectricityCost?.totalCost==='number');
      const localElecTotal=localElecRows.reduce((sum,r)=>sum+r.localElectricityCost.totalCost,0);
      const localElecCurrency=localElecRows[0]?.localElectricityCost?.currency||this.currency;
      const localSummary=localElecRows.length?` · local electricity ${fmtMoney(localElecTotal,localElecCurrency)}`:'';
      section.append(element('div',`${rows.length} request${rows.length===1?'':'s'} · known API cost ${this.cost(total)}${known.length<rows.length?' + unknown costs':''}${localSummary}${grouped?' · '+(first.conversationAttribution||'explicit'):''}`,'muted'));
      if(grouped){section.append(element('div',first.conversationId,'muted'));}
      const groupActions=element('div',null,'toolbar');
      if(grouped){groupActions.append(this.button('Filter this conversation',()=>{this.controls.conversation.value=first.conversationId;this.controls.source.value=first.source||'';this.filters={...this.filters,conversation:first.conversationId};if(first.source)this.filters.source=first.source;else delete this.filters.source;this.offset=0;this.load();}));}
      const debugBtn=this.button('Export debug bundle',()=>this.exportGroupDebug(rows,debugBtn));
      groupActions.append(debugBtn);
      section.append(groupActions);
      for(const row of rows) {
        const detail=element('details',null,'request');
        detail.append(buildTurnSummary(row, this.cost(row.estimatedApiCostUsd)));
        detail.append(decision(row),this._feedback(row));
        if (row.playback?.listeningToProcessingMs != null) {
          detail.append(element('p','Listening includes your speech and transcription. Stage 4 VoxLock and Stage 2 Smart Turn overlap audio capture; HA intent overlaps the gateway LLM request.','muted'));
        }
        detail.addEventListener('toggle', () => {
          if (detail.open && !detail.querySelector('.timeline')) detail.querySelector('.decision').after(requestTimeline(row));
        });
        const kv=element('div',null,'kv');
        const add=(name,value)=>kv.append(element('span',name),element('span',value===null||value===undefined?'—':String(value)));
        for(const [name,key,format] of fields) add(name,format===fmtCost?this.cost(row[key]):format?format(row[key]):row[key]);
        if(row.localElectricityCost) {
          const e=row.localElectricityCost;
          add('Local electricity total',`${fmtMoney(e.totalCost,e.currency)} (${fmtWh(e.totalKwh)})${e.pendingAmortization?' · wake amortization pending':''}`);
          add('Local active inference',`${fmtMoney(e.activeCost,e.currency)} (${fmtWh(e.activeKwh)})`);
          add('Local wake & cooldown',e.pendingAmortization?'Pending until desktop sleeps':`${fmtMoney(e.wakeCooldownCost,e.currency)} (${fmtWh(e.wakeCooldownKwh)})`);
          add('Local electricity mode',e.attributionMode==='owned_wake'?'Gateway-owned wake (amortized)':'Marginal GPU (desktop already running)');
        }
        if(row.voiceCorrelationQuality) add('Satellite match',row.voiceCorrelationQuality);
        if(row.duplicateOf) add('Original request',row.duplicateOf);
        if(row.duplicateDelayMs!=null) add('Duplicate delay (ms)',row.duplicateDelayMs);
        if(row.playback) {
          const p=row.playback;
          const stageVal=(val, key)=>val!=null ? fmtNum(val) : (p.stageAvailability?.[key]==='unavailable' ? 'Unavailable' : '—');
          add('Voice event quality',p.quality);
          add('Arbitration',p.arbitrationOutcome);
          add('Voice event reason',p.reason);
          const timing=(label,value)=>add(label+' (ms)',value==null?'Unavailable':fmtNum(value));
          timing('Listening to responding',p.listeningToRespondingMs);
          timing('Listening to processing',p.listeningToProcessingMs);
          timing('Listening to detected speech start',p.listeningToSpeechStartMs);
          timing('Elapsed between speech detection events',p.vadEventSpanMs ?? p.speechDurationMs);
          timing('Audio between detected positions',p.vadAudioSpanMs);
          timing('Elapsed minus audio',p.vadEventMinusAudioMs);
          timing('Listening to detected end',p.listeningToSpeechEndMs);
          timing('Configured silence target',p.vadSilenceTargetMs);
          timing('Last voiced frame to detected end',p.endOfUtteranceDetectionMs);
          timing('Detected end to final transcript',p.speechEndToSttFinalMs);
          timing('Final transcript to intent start',p.sttFinalToIntentStartMs);
          timing('Intent start to first progress',p.intentFirstProgressMs);
          timing('Intent duration',p.intentDurationMs);
          timing('Processing to responding',p.processingToRespondingMs);
          timing('Detected end to responding',p.speechEndToRespondingMs);
          timing('Last voiced frame to verified device change',p.lastSpeechToDeviceActionMs);
          timing('Last voiced frame to first audio',p.lastSpeechToFirstAudioMs);
          timing('Last voiced frame to playback start',p.lastSpeechToPlaybackStartMs);
          timing('Detected end to first audio',p.endToEndSpeechEndToAudioMs);
          add('HA local intent matching (ms)',stageVal(p.haLocalIntentMs,'haLocalIntent'));
          add('Entity index rebuild (ms)',stageVal(p.haIndexRebuildMs,'entityIndexRebuild'));
          add('Initial context build (ms)',stageVal(p.haContextBuildMs,'initialContextBuild'));
          add('Tool schema preparation (ms)',stageVal(p.haToolSchemaMs,'toolSchemaPrep'));
          add('TTS to first audio (ms)',stageVal(p.ttsToFirstAudioMs,'phononFirstAudio'));
          add('First audio to playback (ms)',stageVal(p.firstAudioToPlaybackStartMs,'satellitePlayback'));
          add('Playback duration (ms)',stageVal(p.playbackDurationMs,'satellitePlayback'));
          if(p.audioEndpointReason!=null || p.audioListenMs!=null || p.audioGpuTseUsed!=null) {
            add('Audio endpoint reason',p.audioEndpointReason);
            timing('Audio listen duration',p.audioListenMs);
            timing('Audio endpoint latency',p.audioEndpointLatencyMs);
            timing('Smart Turn inference',p.audioSmartTurnMs);
            add('Smart Turn backend',p.audioSmartTurnBackend);
            if(typeof p.audioSmartTurnProbability==='number' && Number.isFinite(p.audioSmartTurnProbability)) {
              add('Smart Turn probability',`${(p.audioSmartTurnProbability*100).toFixed(1)}% (${p.audioSmartTurnProbability.toFixed(4)})`);
            }
            add('Smart Turn evaluations',p.audioSmartTurnEvaluations);
            timing('Speaker gate inference',p.audioSpeakerGateMs);
            add('Stage 4 VoxLock TSE used',p.audioGpuTseUsed===true?'Yes':p.audioGpuTseUsed===false?'No':'—');
            add('Stage 4 VoxLock TSE skip reason',p.audioGpuTseSkipReason);
            add('STT backend',p.audioSttBackend);
            timing('Whisper STT',p.audioUpstreamSttMs);
            if (p.audioPreviewStartOffsetMs != null || p.audioPreviewAttempts != null || p.audioPreviewReused != null || p.audioPreviewReason != null) {
              timing('Early STT preview start offset', p.audioPreviewStartOffsetMs);
              timing('Early STT preview decode', p.audioPreviewElapsedMs);
              add('Early STT preview attempts', p.audioPreviewAttempts);
              if (p.audioPreviewReused != null) add('Early STT preview reused', p.audioPreviewReused ? 'Yes' : 'No');
              add('Early STT preview status', p.audioPreviewReason);
            }
            const selection = p.audioSttSelection;
            if (selection) {
              add('STT selection',selection.reason?.replaceAll('_',' '));
              add('Desktop Whisper ready at start',selection.desktopReady ? 'Yes' : 'No');
              add('Desktop Whisper attempted',selection.desktopAttempted ? 'Yes' : 'No');
              timing('Wyoming finalization',selection.wyomingElapsedMs);
              timing('Usable backup held',selection.backupHeldMs);
              timing('Desktop Whisper elapsed',selection.desktopElapsedMs);
              timing('Desktop Whisper grace period',selection.graceMs);
            }
          }
        }
        const warm=row.sharedWarmup;if(warm && typeof warm==='object'){add('Shared warm-up ID',warm.id);add('Stage at completion',warm.stage);add('Shared gate wait',fmtSec(warm.gateWaitSeconds));add('Shared upstream wait',fmtSec(warm.upstreamWaitSeconds));add('Shared model load',fmtSec(warm.loadSeconds));add('Shared elapsed',fmtSec(warm.elapsedSeconds));add('Shared warm-up finished',warm.finished);}
        if(row.totalSeconds>0 && typeof row.outputTokens==='number')add('Effective end-to-end throughput',(row.outputTokens/row.totalSeconds).toFixed(1)+' tok/s');if(row.cloudOutputWindowSeconds>0 && typeof row.outputTokens==='number')add('Cloud observed output rate (estimate)',(row.outputTokens/row.cloudOutputWindowSeconds).toFixed(1)+' tok/s');const handover=row.handover;if(handover && typeof handover==='object'){add('Handover mode',handover.mode);add('Winner selection basis',handover.winnerSelectionBasis);add('Local candidate latency',fmtSec(handover.localSeconds));add('Cloud candidate latency',fmtSec(handover.cloudSeconds));add('Cloud penalty',typeof handover.cloudPenaltyPercent==='number'?handover.cloudPenaltyPercent+'%':null);add('Local affinity before',handover.localAffinityBefore);add('Local affinity after',handover.localAffinityAfter);add('Local dispatched',handover.localAttempted);add('Cloud dispatched',handover.cloudAttempted);add('Cloud attempt cost',this.cost(handover.cloudCostUsd));add('Cloud outcome',handover.cloudOutcome);add('Local background warm-up',handover.localBackgroundWarmup);add('Local outcome',handover.localOutcome);add('Local upstream failure',handover.localFailureDetail);add('Local cancellation reason',handover.localCancellationReason);add('Local prepared before',handover.localPreparedBefore);add('Local prepared after',handover.localPreparedAfter);add('Fallback trigger',handover.fallbackTrigger);add('Affinity decision',handover.affinityDecision);add('Consecutive local failures',handover.consecutiveLocalFailures);add('Local first progress',fmtSec(handover.localFirstProgressSeconds));add('Local prompt processing',fmtSec(handover.localPromptSeconds));add('Local cached prompt tokens',handover.localCachedPromptTokens);add('Local prompt tokens',handover.localInputTokens);add('First-content budget (ms)',handover.firstContentBudgetMilliseconds);add('Adaptive latency samples',handover.firstContentSampleCount);add('Local generation',fmtSec(handover.localGenerationSeconds));add('Local output tokens',handover.localOutputTokens);add('Cloud first progress',fmtSec(handover.cloudFirstProgressSeconds));add('Local queue wait',fmtSec(handover.localQueueSeconds));add('Local model load',fmtSec(handover.localLoadSeconds));add('Local first response byte',fmtSec(handover.localFirstByteSeconds));add('Local upstream HTTP status',handover.localHttpStatus);add('Cloud first response byte',fmtSec(handover.cloudFirstByteSeconds));add('Cloud output tokens',handover.cloudOutputTokens);add('Cloud first content',fmtSec(handover.cloudFirstContentSeconds));add('Cloud observed output window',fmtSec(handover.cloudOutputWindowSeconds));add('Cloud reasoning tokens',handover.cloudReasoningTokens);if(handover.cloudOutputWindowSeconds>0 && typeof handover.cloudOutputTokens==='number')add('Cloud observed output rate (estimate)',(handover.cloudOutputTokens/handover.cloudOutputWindowSeconds).toFixed(1)+' tok/s');if(typeof handover.localGenerationSeconds==='number' && handover.localGenerationSeconds>0 && typeof handover.localOutputTokens==='number')add('Local generation speed',(handover.localOutputTokens/handover.localGenerationSeconds).toFixed(1)+' tok/s');}
        const technical=element('details');
        technical.append(element('summary','All timings and technical details'),kv);
        detail.append(technical);if(warm) detail.append(element('p','Shared warm-up timings can overlap between requests; they are not additive. Incomplete phases are unknown.','muted'));
        const audioControls=this._audioControls(row);
        if(audioControls) detail.append(audioControls);
        const reqActions=element('div',null,'req-actions');
        let contentBox=null;
        if(row.hasContent===true){
          const box=contentBox=element('div');let revealed=false;
          const show=this.button('Show retained text',async()=>{
            if(revealed){box.replaceChildren();revealed=false;show.textContent='Show retained text';return;}
            const seq=this.requestSeq;show.disabled=true;
            try {
              const content=await this.service('get_history_content',{request_id:row.id,confirm:true});
              if(seq!==this.requestSeq || !box.isConnected || !this._hass?.user?.is_admin)return;
              box.replaceChildren();
              if(content.promptText) appendText(box,'Latest user text',content.promptText);
              appendTools(box,'Tool results received',content.toolResults,'content');
              if(content.responseText) appendText(box,'Assistant text',content.responseText);
              appendTools(box,'Tool calls returned',content.toolCalls,'arguments');
              if(!box.childElementCount) box.append(element('p','Retained content unavailable.','muted'));
              revealed=true;show.textContent='Hide retained text';
            }catch(error){if(box.isConnected)box.replaceChildren(element('p','Retained text unavailable.','error'));}
            finally{show.disabled=false;}
          });reqActions.append(show);
        }
        reqActions.append(this.button('Delete request',async()=>{if(!window.confirm('Delete this history record? Usage totals are retained.'))return;await this.remove(row.id);},'danger'));
        detail.append(reqActions);
        if(contentBox) detail.append(contentBox);
        section.append(detail);
      }
      this.results.append(section);
    }
  }
  renderPager() {
    const prev=this.button('Previous',()=>{this.offset=Math.max(0,this.offset-this.config.page_size);this.load();});prev.disabled=this.loading||this.offset===0;
    const next=this.button('Next',()=>{if(this.next!==null){this.offset=this.next;this.load();}});next.disabled=this.loading||this.next===null;
    const clear=this.button('Delete all history',async()=>{if(window.confirm('Permanently delete ALL history records, not just this page? Usage totals are retained.'))await this.remove();},'danger');clear.disabled=this.loading;
    this.pager.append(prev,element('span',`Page ${Math.floor(this.offset/this.config.page_size)+1}`,'muted'),next);
    if(this.view==='technical') this.pager.append(clear);
  }
  async remove(id) {
    try {await this.service('delete_history',{confirm:true,...(id?{request_id:id}:{})});
      this.dashboard?.replaceChildren();
      this.insights.open = false;
      const next = this._insightPanel();
      this.insights.replaceWith(next);
      this.insights = next;
      this.offset=0;await this.load();}
    catch(error){if(this.status){this.status.textContent='Delete failed. '+(error.message||'Check gateway.');this.status.className='status error';}}
  }
  async *historyPages(filters, active) {
    let offset=0;
    while(active()) {
      const {requests,nextOffset}=await this.service('list_history',{...filters,limit:200,offset});
      if(!active()) return;
      if(!Array.isArray(requests) || requests.some(row=>!row?.id) ||
         (nextOffset!=null && (!Number.isInteger(nextOffset) || nextOffset<=offset))) {
        throw Error('Invalid history page.');
      }
      yield {requests,nextOffset};
      if(nextOffset==null) return;
      offset=nextOffset;
    }
  }

  async *exportGroups(active) {
    const seen=new Set();
    for await(const {requests,nextOffset} of this.historyPages(this.filters,active)) {
      const pending=groups(requests,true).filter(rows=>!seen.has(conversationKey(rows[0])));
      for(const rows of pending) {
        const first=rows[0], key=conversationKey(first);
        seen.add(key);
        // Older pages may contain more turns, including private ones. Resolve only
        // the conversations being offered, without scanning the entire database.
        if(first.conversationId && nextOffset!=null) {
          const complete=new Map();
          const filters={conversation:first.conversationId};
          if(first.source) filters.source=first.source;
          for await(const page of this.historyPages(filters,active)) {
            for(const row of page.requests) {
              if(conversationKey(row)===key) complete.set(row.id,row);
            }
          }
          if(!active()) return;
          if(!complete.has(first.id)) throw Error('History changed. Reopen the export dialog.');
          yield {rows:[...complete.values()],last:false};
        } else {
          yield {rows,last:nextOffset==null && rows===pending.at(-1)};
        }
      }
    }
  }

  async fetchDebugBundles(groupsList, onProgress, isActive = () => this.isConnected && this._hass?.user?.is_admin) {
    const conversations = [];
    let schemaVersion = 1;
    let exportedAt = new Date().toISOString();
    let gatewayIntegrationVersion = null;
    for (let i = 0; i < groupsList.length; i++) {
      const rows = groupsList[i];
      if (onProgress) onProgress(i + 1, groupsList.length);
      const first = rows[0];
      const payload = {
        include_content: true,
        include_ha_debug: true,
        confirm: true,
        ...(first.source ? { source: first.source } : {}),
        ...(first.conversationId
          ? { conversation_id: first.conversationId }
          : { request_ids: rows.map(r => r.id) }),
      };
      const bundle = await this.service('export_conversation_debug', payload);
      if (!isActive()) return null;
      if (bundle.schemaVersion != null) schemaVersion = bundle.schemaVersion;
      if (bundle.exportedAt) exportedAt = bundle.exportedAt;
      if (bundle.gatewayIntegrationVersion != null) gatewayIntegrationVersion = bundle.gatewayIntegrationVersion;
      if (Array.isArray(bundle.conversations)) {
        conversations.push(...bundle.conversations);
      }
    }
    const slug = groupsList.length === 1
      ? String(groupsList[0][0].conversationId || groupsList[0][0].id).replace(/[^A-Za-z0-9._-]+/g, '-').slice(0, 64)
      : 'bundle';
    return {
      data: { schemaVersion, exportedAt, ...(gatewayIntegrationVersion != null ? { gatewayIntegrationVersion } : {}), conversations },
      filename: groupsList.length === 1 ? `gateway-debug-${slug}.json` : 'gateway-debug-bundle.json',
    };
  }

  async exportGroupDebug(rows, triggerButton) {
    if (!this.isConnected || !this._hass?.user?.is_admin) return;
    if (triggerButton) triggerButton.disabled = true;
    if (this.status) {
      this.status.textContent = 'Collecting gateway and Home Assistant debug data…';
      this.status.className = 'status muted';
    }
    try {
      const result = await this.fetchDebugBundles([rows]);
      if (!result) return;
      downloadJson(result.data, result.filename);
      if (this.status) {
        this.status.textContent = `Downloaded ${result.filename}`;
        this.status.className = 'status muted';
      }
    } catch (error) {
      if (this.status) {
        this.status.textContent = 'Debug export failed. ' + (error?.message || 'Check the integration and gateway.');
        this.status.className = 'status error';
      }
    } finally {
      if (triggerButton && triggerButton.isConnected) triggerButton.disabled = false;
    }
  }

  openConversationExport() {
    const dialog=element('dialog');
    dialog.setAttribute('aria-label','Export conversations');
    const active=()=>dialog.open && dialog.isConnected && this._hass?.user?.is_admin;
    const listTools=element('div',null,'toolbar');
    const list=element('div',null,'choices');
    const options=element('details');
    const tools=element('div',null,'toolbar');
    const fieldsBox=element('div',null,'field-options');
    options.append(element('summary','Options'),tools,fieldsBox);
    const status=element('div',null,'status muted');
    status.setAttribute('role','status');
    const footer=element('div',null,'toolbar');
    const choices=[];
    let busy=false;
    const update=()=>{
      const count=choices.filter(item=>item.check.checked).length;
      submit.textContent=`Download JSON (${count})`;
      submit.disabled=busy || !count || !fields.some(item=>item.check.checked);
      debugSubmit.textContent=`Download full debug (${count})`;
      debugSubmit.disabled=busy || !count;
      more.disabled=busy;
    };
    const checkbox=(parent,label,checked)=>{
      const wrapper=element('label');
      const check=element('input');
      check.type='checkbox';
      check.checked=checked;
      check.addEventListener('change',update);
      wrapper.append(check,element('span',label));
      parent.append(wrapper);
      return check;
    };
    const fields=exportFields.map(field=>({...field,check:checkbox(fieldsBox,field.label,!!field.selected)}));
    for(const [label,value] of [['Select all',true],['Deselect all',false],['Restore default',null]]) {
      tools.append(this.button(label,()=>{
        for(const field of fields) field.check.checked=value ?? !!field.selected;
        update();
      }));
    }
    listTools.append(
      this.button('Select none',()=>{ for(const item of choices) item.check.checked=false; update(); }),
      this.button('Non-private only',()=>{ for(const item of choices) item.check.checked=!item.isPrivate; update(); })
    );

    const cancelBtn=this.button('Cancel',()=>dialog.close());
    const runDebugExport=async(selectedGroups)=>{
      if(!active() || busy || !selectedGroups.length) return;
      busy=true;
      update();
      const controls=[...dialog.querySelectorAll('input, button')].filter(el=>el!==cancelBtn);
      for(const control of controls) control.disabled=true;
      try {
        const result=await this.fetchDebugBundles(
          selectedGroups,
          (idx,total)=>{ status.textContent=`Collecting debug data (${idx} of ${total})…`; },
          active
        );
        if(!result) return;
        downloadJson(result.data,result.filename);
        dialog.close();
      } catch(error) {
        status.textContent='Debug export failed. '+error.message;
        for(const control of controls) control.disabled=false;
        busy=false;
        update();
      }
    };

    const iterator=this.exportGroups(active);
    const more=this.button('Select 20 more',async()=>{
      busy=true;
      update();
      status.textContent='Loading conversations…';
      try {
        for(let i=0;i<20;i++) {
          const {value,done}=await iterator.next();
          if(!active()) return;
          if(done) { more.hidden=true; break; }
          const {rows,last}=value;
          const first=rows[0];
          const profiles=[...new Set(rows.map(r=>r.profile).filter(Boolean))];
          // Match RuntimeSettings.IsPrivateProfile, including the voice alias.
          const isPrivate=profiles.some(profile=>/^private/i.test(profile) || profile==='voice-private');
          const label=[isPrivate?'Private':null,fmtTime(first.completedAt),profiles.join(', '),
            satelliteLabel(first),first.source,first.conversationId || first.id,`${rows.length} request${rows.length===1?'':'s'}`,
            rows.some(r=>r.hasContent)?null:'Metadata only'].filter(Boolean).join(' · ');
          const rowBox=element('div',null,'choice-row');
          const check=checkbox(rowBox,label,!isPrivate);
          rowBox.append(this.button('Debug',()=>runDebugExport([rows]),'choice-debug'));
          list.append(rowBox);
          choices.push({rows,isPrivate,check});
          if(last) { more.hidden=true; break; }
        }
        status.textContent=choices.length?'':'No conversations match the current filters.';
      } catch(error) {
        more.hidden=true;
        status.textContent='Could not load more conversations. '+error.message;
      } finally {
        busy=false;
        update();
      }
    });
    const submit=this.button('Download JSON',async()=>{
      const selected=choices.filter(item=>item.check.checked);
      const included=fields.filter(field=>field.check.checked);
      if(!active() || busy || !selected.length || !included.length) return;
      busy=true;
      update();
      const controls=[...dialog.querySelectorAll('input, button')].filter(el=>el!==cancelBtn);
      for(const control of controls) control.disabled=true;
      try {
        const conversations=[];
        const needsContent=included.some(field=>field.content);
        for(const {rows} of selected) {
          status.textContent=`Preparing conversation ${conversations.length+1} of ${selected.length}…`;
          const requests=[];
          for(const row of [...rows].reverse()) {
            let content={};
            if(needsContent && row.hasContent) {
              content=await this.service('get_history_content',{request_id:row.id,confirm:true});
              if(!active()) return;
              if(!content.hasContent || content.id!==row.id) throw Error('Retained content unavailable.');
            }
            const request={};
            for(const field of included) {
              const data=field.content?content:row;
              for(const key of field.keys) if(data[key]!=null) request[key]=data[key];
            }
            requests.push(request);
          }
          conversations.push({requests});
        }
        downloadJson({conversations},'gateway-conversations.json');
        dialog.close();
      } catch(error) {
        status.textContent='Export failed. '+error.message;
        for(const control of controls) control.disabled=false;
        busy=false;
        update();
      }
    });
    const debugSubmit=this.button('Download full debug',()=>runDebugExport(choices.filter(item=>item.check.checked).map(item=>item.rows)));
    footer.append(cancelBtn,submit,debugSubmit);
    dialog.append(element('h2','Export conversations'),
      element('p','Newest first, using current filters. Private conversations start unchecked. Full debug bundles also include all gateway timings, voice telemetry, and Home Assistant Assist debug runs. Review the file before sharing.','muted'),
      options,listTools,list,more,status,footer);
    dialog.addEventListener('close',()=>dialog.remove(),{once:true});
    this.card.append(dialog);
    dialog.showModal();
    more.click();
  }

  exportPage() {
    // Export only what was already delivered to this administrator; no silent bulk fetch.
    downloadJson({filters:this.filters,offset:this.offset,displayCurrency:this.currency,usdToDisplay:this.usdToDisplay,
      exchangeRateDate:this.exchangeRateDate,requests:this.rows},'gateway-request-history-page.json');
  }
}
if(!customElements.get('local-first-ai-gateway-history'))customElements.define('local-first-ai-gateway-history',GatewayHistoryCard);
window.customCards=window.customCards||[];
if(!window.customCards.some(card=>card.type==='local-first-ai-gateway-history'))window.customCards.push({type:'local-first-ai-gateway-history',name:'AI Gateway request history',description:'Authenticated, paged request history and conversation groups'});
