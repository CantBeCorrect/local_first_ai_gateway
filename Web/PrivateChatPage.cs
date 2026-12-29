using System.Text;

namespace LocalFirstAiGateway.Web;

// Standalone LAN-only zero-log private chat UI served directly by the gateway.
// No external assets, no browser storage, no HA tools, and strict zero-log + local-only headers.
public static class PrivateChatPage
{
    private const string Csp =
        "default-src 'none'; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; img-src 'self' data:; form-action 'none'; frame-ancestors 'none'; base-uri 'none'";

    private static readonly byte[] HtmlBytes = Encoding.UTF8.GetBytes(Html);

    public static Task WriteAsync(HttpContext ctx)
    {
        var headers = ctx.Response.Headers;
        headers.CacheControl = "no-store, no-cache, must-revalidate, max-age=0";
        headers.Pragma = "no-cache";
        headers["Referrer-Policy"] = "no-referrer";
        headers["X-Content-Type-Options"] = "nosniff";
        headers["X-Frame-Options"] = "DENY";
        headers["Permissions-Policy"] = "camera=(), microphone=(), geolocation=()";
        headers["Content-Security-Policy"] = Csp;
        ctx.Response.ContentType = "text/html; charset=utf-8";
        ctx.Response.ContentLength = HtmlBytes.Length;
        return ctx.Response.Body.WriteAsync(HtmlBytes, ctx.RequestAborted).AsTask();
    }

    private const string Html = """
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>Private Chat — Local First AI Gateway</title>
<style>
  :root {
    color-scheme: dark;
    --bg: #0f1115;
    --surface: #171a21;
    --surface-2: #1f242f;
    --border: #2b3242;
    --text: #e6eaf2;
    --muted: #98a2b3;
    --accent: #4f8cff;
    --accent-hover: #6aa0ff;
    --green: #3ddc97;
    --amber: #f5b942;
    --red: #ff6b6b;
    --user-bg: #1e3358;
    --user-border: #2c4a80;
    --assistant-bg: #171a21;
    --code-bg: #0b0d11;
    --radius: 12px;
    --font: -apple-system, BlinkMacSystemFont, "Segoe UI", Roboto, Inter, Helvetica, Arial, sans-serif;
    --mono: ui-monospace, SFMono-Regular, Menlo, Monaco, Consolas, "Liberation Mono", monospace;
  }
  * { box-sizing: border-box; }
  html, body {
    margin: 0;
    padding: 0;
    height: 100%;
    background: var(--bg);
    color: var(--text);
    font-family: var(--font);
    font-size: 15px;
    line-height: 1.5;
  }
  .app {
    display: flex;
    flex-direction: column;
    height: 100dvh;
    max-width: 920px;
    margin: 0 auto;
  }
  header {
    padding: 14px 18px;
    border-bottom: 1px solid var(--border);
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    justify-content: space-between;
    gap: 10px;
    background: var(--bg);
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 10px;
    min-width: 0;
  }
  .lock-icon {
    width: 30px;
    height: 30px;
    border-radius: 8px;
    background: rgba(61, 220, 151, 0.14);
    border: 1px solid rgba(61, 220, 151, 0.35);
    color: var(--green);
    display: grid;
    place-items: center;
    flex-shrink: 0;
  }
  .title-wrap h1 {
    margin: 0;
    font-size: 16px;
    font-weight: 600;
    letter-spacing: -0.01em;
  }
  .badges {
    display: flex;
    flex-wrap: wrap;
    gap: 6px;
    margin-top: 2px;
  }
  .badge {
    font-size: 11px;
    font-weight: 600;
    padding: 1px 7px;
    border-radius: 999px;
    border: 1px solid var(--border);
    color: var(--muted);
    background: var(--surface);
  }
  .badge.ok { color: var(--green); border-color: rgba(61, 220, 151, 0.35); background: rgba(61, 220, 151, 0.08); }
  .badge.warn { color: var(--amber); border-color: rgba(245, 185, 66, 0.35); background: rgba(245, 185, 66, 0.08); }
  .badge.err { color: var(--red); border-color: rgba(255, 107, 107, 0.35); background: rgba(255, 107, 107, 0.08); }
  .controls {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }
  select, button, input, textarea {
    font-family: inherit;
    font-size: 14px;
    color: var(--text);
  }
  select {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 6px 10px;
    max-width: 240px;
    outline: none;
  }
  select:focus, input:focus, textarea:focus {
    border-color: var(--accent);
  }
  .btn {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 6px 11px;
    cursor: pointer;
    font-weight: 500;
    transition: background 0.12s ease, border-color 0.12s ease;
  }
  .btn:hover:not(:disabled) {
    background: var(--surface-2);
    border-color: #3d475e;
  }
  .btn:disabled {
    opacity: 0.45;
    cursor: not-allowed;
  }
  .btn-primary {
    background: var(--accent);
    border-color: var(--accent);
    color: #fff;
  }
  .btn-primary:hover:not(:disabled) {
    background: var(--accent-hover);
    border-color: var(--accent-hover);
  }
  .btn-danger {
    color: var(--red);
    border-color: rgba(255, 107, 107, 0.35);
  }
  .btn-danger:hover:not(:disabled) {
    background: rgba(255, 107, 107, 0.12);
    border-color: rgba(255, 107, 107, 0.6);
  }
  .bar {
    padding: 10px 18px;
    border-bottom: 1px solid var(--border);
    background: var(--surface);
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
    font-size: 13px;
  }
  .bar.hidden { display: none; }
  .bar input {
    flex: 1;
    min-width: 220px;
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 6px 10px;
  }
  .system-panel {
    padding: 10px 18px;
    border-bottom: 1px solid var(--border);
    background: var(--surface);
  }
  .system-panel.hidden { display: none; }
  .system-panel label {
    display: block;
    font-size: 12px;
    color: var(--muted);
    margin-bottom: 6px;
  }
  .system-panel textarea {
    width: 100%;
    min-height: 64px;
    resize: vertical;
    background: var(--bg);
    border: 1px solid var(--border);
    border-radius: 8px;
    padding: 8px 10px;
    font-size: 13px;
  }
  main {
    flex: 1;
    overflow-y: auto;
    padding: 18px;
    display: flex;
    flex-direction: column;
    gap: 14px;
  }
  .empty-state {
    margin: auto;
    max-width: 520px;
    text-align: center;
    color: var(--muted);
    padding: 24px 16px;
  }
  .empty-state h2 {
    color: var(--text);
    font-size: 18px;
    margin: 0 0 8px 0;
  }
  .empty-state p {
    margin: 6px 0;
    font-size: 14px;
  }
  .guarantees {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(150px, 1fr));
    gap: 8px;
    margin-top: 16px;
    text-align: left;
  }
  .guarantee {
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 10px 12px;
    font-size: 12.5px;
  }
  .guarantee strong {
    display: block;
    color: var(--text);
    margin-bottom: 2px;
  }
  .msg {
    display: flex;
    flex-direction: column;
    max-width: 84%;
    gap: 4px;
  }
  .msg.user {
    align-self: flex-end;
  }
  .msg.assistant {
    align-self: flex-start;
    max-width: 92%;
  }
  .msg-role {
    font-size: 11px;
    color: var(--muted);
    padding: 0 4px;
  }
  .msg.user .msg-role { text-align: right; }
  .bubble {
    padding: 11px 14px;
    border-radius: var(--radius);
    border: 1px solid var(--border);
    background: var(--assistant-bg);
    overflow-wrap: anywhere;
  }
  .msg.user .bubble {
    background: var(--user-bg);
    border-color: var(--user-border);
    white-space: pre-wrap;
  }
  .msg.error .bubble {
    border-color: rgba(255, 107, 107, 0.45);
    background: rgba(255, 107, 107, 0.08);
    color: #ffd0d0;
  }
  .bubble p { margin: 0 0 10px 0; }
  .bubble p:last-child { margin-bottom: 0; }
  .bubble ul, .bubble ol { margin: 6px 0 10px 20px; padding: 0; }
  .bubble li { margin: 3px 0; }
  .bubble code {
    font-family: var(--mono);
    font-size: 13px;
    background: var(--code-bg);
    padding: 1px 5px;
    border-radius: 5px;
  }
  .code-block {
    margin: 8px 0;
    border: 1px solid var(--border);
    border-radius: 8px;
    overflow: hidden;
    background: var(--code-bg);
  }
  .code-header {
    display: flex;
    justify-content: space-between;
    align-items: center;
    padding: 4px 10px;
    font-size: 11px;
    color: var(--muted);
    background: #13161d;
    border-bottom: 1px solid var(--border);
  }
  .code-block pre {
    margin: 0;
    padding: 10px 12px;
    overflow-x: auto;
    font-family: var(--mono);
    font-size: 13px;
    line-height: 1.45;
  }
  .code-block pre code {
    background: transparent;
    padding: 0;
  }
  details.thinking {
    margin-bottom: 10px;
    border: 1px solid var(--border);
    border-radius: 8px;
    background: #12151c;
    padding: 6px 10px;
    font-size: 13px;
    color: var(--muted);
  }
  details.thinking summary {
    cursor: pointer;
    font-weight: 500;
    user-select: none;
  }
  details.thinking .thinking-body {
    margin-top: 8px;
    white-space: pre-wrap;
    font-size: 12.5px;
    border-top: 1px solid var(--border);
    padding-top: 8px;
  }
  .cursor::after {
    content: "▋";
    display: inline-block;
    margin-left: 2px;
    color: var(--accent);
    animation: blink 1s steps(1) infinite;
  }
  @keyframes blink { 50% { opacity: 0; } }
  footer {
    padding: 12px 18px 16px;
    border-top: 1px solid var(--border);
    background: var(--bg);
  }
  .composer {
    display: flex;
    gap: 8px;
    align-items: flex-end;
  }
  .composer textarea {
    flex: 1;
    min-height: 46px;
    max-height: 180px;
    resize: none;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 10px;
    padding: 11px 13px;
    outline: none;
    line-height: 1.45;
  }
  .hint {
    margin-top: 6px;
    font-size: 11.5px;
    color: var(--muted);
    display: flex;
    justify-content: space-between;
    gap: 10px;
    flex-wrap: wrap;
  }
</style>
</head>
<body>
<div class="app">
  <header>
    <div class="brand">
      <div class="lock-icon" aria-hidden="true">
        <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round">
          <rect x="3" y="11" width="18" height="11" rx="2" ry="2"></rect>
          <path d="M7 11V7a5 5 0 0 1 10 0v4"></path>
        </svg>
      </div>
      <div class="title-wrap">
        <h1>Private Local Chat</h1>
        <div class="badges">
          <span class="badge ok">Local-Only</span>
          <span class="badge ok">Zero-Log</span>
          <span id="statusBadge" class="badge">Checking gateway…</span>
        </div>
      </div>
    </div>
    <div class="controls">
      <select id="modelSelect" aria-label="Local model" title="Select local model"></select>
      <select id="reasoningSelect" aria-label="Reasoning" title="Enable or disable model reasoning">
        <option value="default">Reasoning: Default</option>
        <option value="on">Reasoning: On</option>
        <option value="off">Reasoning: Off</option>
      </select>
      <button id="systemBtn" class="btn" type="button" title="Optional in-memory system instructions">System</button>
      <button id="wipeBtn" class="btn btn-danger" type="button" title="Immediately wipe conversation from memory">Wipe</button>
    </div>
  </header>

  <div id="authBar" class="bar hidden">
    <span>Inference token required (kept in tab RAM only):</span>
    <input id="tokenInput" type="password" autocomplete="off" spellcheck="false" placeholder="Paste Inference.Token">
    <button id="tokenApplyBtn" class="btn btn-primary" type="button">Connect</button>
  </div>

  <div id="systemPanel" class="system-panel hidden">
    <label for="systemInput">System prompt (optional, kept in memory only, never logged)</label>
    <textarea id="systemInput" autocomplete="off" placeholder="Example: Be concise, direct, and answer in English."></textarea>
  </div>

  <main id="chat" aria-live="polite">
    <div id="emptyState" class="empty-state">
      <h2>Truly private local conversation</h2>
      <p>Messages are sent directly to your local model over LAN with strict zero-log enforcement.</p>
      <div class="guarantees">
        <div class="guarantee"><strong>Never hits cloud</strong>Cloud fallback is hard-blocked on every turn.</div>
        <div class="guarantee"><strong>No logs anywhere</strong>Skipped from request history, logs, and conversation tracking.</div>
        <div class="guarantee"><strong>Pure LLM chat</strong>No Home Assistant tools, recorder, or Assist traces.</div>
        <div class="guarantee"><strong>RAM-only tab</strong>Closing or wiping this tab erases the chat completely.</div>
      </div>
    </div>
  </main>

  <footer>
    <div class="composer">
      <textarea id="promptInput" rows="1" autocomplete="off" placeholder="Write a private message… (Enter to send, Shift+Enter for newline)"></textarea>
      <button id="stopBtn" class="btn btn-danger" type="button" style="display:none">Stop</button>
      <button id="sendBtn" class="btn btn-primary" type="button">Send</button>
    </div>
    <div class="hint">
      <span>Anonymous daily local usage/electricity totals still count; zero prompts, replies, or per-request logs are stored.</span>
      <span id="turnMeta"></span>
    </div>
  </footer>
</div>

<script>
(() => {
  "use strict";

  const chatEl = document.getElementById("chat");
  const emptyStateEl = document.getElementById("emptyState");
  const modelSelect = document.getElementById("modelSelect");
  const reasoningSelect = document.getElementById("reasoningSelect");
  const statusBadge = document.getElementById("statusBadge");
  const authBar = document.getElementById("authBar");
  const tokenInput = document.getElementById("tokenInput");
  const tokenApplyBtn = document.getElementById("tokenApplyBtn");
  const systemBtn = document.getElementById("systemBtn");
  const systemPanel = document.getElementById("systemPanel");
  const systemInput = document.getElementById("systemInput");
  const wipeBtn = document.getElementById("wipeBtn");
  const promptInput = document.getElementById("promptInput");
  const sendBtn = document.getElementById("sendBtn");
  const stopBtn = document.getElementById("stopBtn");
  const turnMeta = document.getElementById("turnMeta");

  // Volatile RAM-only state. Never written to any browser storage.
  let inferenceToken = "";
  let messages = [];
  let activeController = null;
  let sending = false;

  function authHeaders(extra) {
    const h = Object.assign({}, extra || {});
    if (inferenceToken) h["Authorization"] = "Bearer " + inferenceToken;
    return h;
  }

  function setStatus(text, kind) {
    statusBadge.textContent = text;
    statusBadge.className = "badge" + (kind ? " " + kind : "");
  }

  function autoResize() {
    promptInput.style.height = "auto";
    promptInput.style.height = Math.min(promptInput.scrollHeight, 180) + "px";
  }

  function scrollToBottom() {
    chatEl.scrollTop = chatEl.scrollHeight;
  }

  function renderInline(parent, text) {
    const tokenRe = /(`[^`]+`|\*\*[^*]+\*\*|\*[^*]+\*)/g;
    let last = 0;
    let m;
    while ((m = tokenRe.exec(text)) !== null) {
      if (m.index > last) parent.appendChild(document.createTextNode(text.slice(last, m.index)));
      const tok = m[0];
      if (tok.startsWith("`")) {
        const code = document.createElement("code");
        code.textContent = tok.slice(1, -1);
        parent.appendChild(code);
      } else if (tok.startsWith("**")) {
        const strong = document.createElement("strong");
        strong.textContent = tok.slice(2, -2);
        parent.appendChild(strong);
      } else if (tok.startsWith("*")) {
        const em = document.createElement("em");
        em.textContent = tok.slice(1, -1);
        parent.appendChild(em);
      }
      last = tokenRe.lastIndex;
    }
    if (last < text.length) parent.appendChild(document.createTextNode(text.slice(last)));
  }

  function renderMarkdown(container, text) {
    container.textContent = "";
    if (!text) return;
    const segments = text.split(/(```[\s\S]*?```)/g);
    for (const seg of segments) {
      if (!seg) continue;
      if (seg.startsWith("```") && seg.endsWith("```") && seg.length >= 6) {
        const inner = seg.slice(3, -3);
        const nl = inner.indexOf("\n");
        const lang = nl >= 0 ? inner.slice(0, nl).trim() : "";
        const codeText = nl >= 0 ? inner.slice(nl + 1) : inner;
        const wrap = document.createElement("div");
        wrap.className = "code-block";
        const hdr = document.createElement("div");
        hdr.className = "code-header";
        const langSpan = document.createElement("span");
        langSpan.textContent = lang || "code";
        const copyBtn = document.createElement("button");
        copyBtn.type = "button";
        copyBtn.className = "btn";
        copyBtn.style.padding = "2px 8px";
        copyBtn.style.fontSize = "11px";
        copyBtn.textContent = "Copy";
        copyBtn.addEventListener("click", () => {
          if (navigator.clipboard && navigator.clipboard.writeText) {
            navigator.clipboard.writeText(codeText).then(() => {
              copyBtn.textContent = "Copied";
              setTimeout(() => { copyBtn.textContent = "Copy"; }, 1200);
            }).catch(() => {});
          }
        });
        hdr.appendChild(langSpan);
        hdr.appendChild(copyBtn);
        const pre = document.createElement("pre");
        const code = document.createElement("code");
        code.textContent = codeText;
        pre.appendChild(code);
        wrap.appendChild(hdr);
        wrap.appendChild(pre);
        container.appendChild(wrap);
        continue;
      }

      const blocks = seg.trim().split(/\n{2,}/);
      for (const block of blocks) {
        if (!block.trim()) continue;
        const lines = block.split("\n");
        if (lines.every(l => /^\s*[-*]\s+/.test(l))) {
          const ul = document.createElement("ul");
          for (const l of lines) {
            const li = document.createElement("li");
            renderInline(li, l.replace(/^\s*[-*]\s+/, ""));
            ul.appendChild(li);
          }
          container.appendChild(ul);
        } else if (lines.every(l => /^\s*\d+\.\s+/.test(l))) {
          const ol = document.createElement("ol");
          for (const l of lines) {
            const li = document.createElement("li");
            renderInline(li, l.replace(/^\s*\d+\.\s+/, ""));
            ol.appendChild(li);
          }
          container.appendChild(ol);
        } else {
          const p = document.createElement("p");
          lines.forEach((l, i) => {
            if (i > 0) p.appendChild(document.createElement("br"));
            renderInline(p, l);
          });
          container.appendChild(p);
        }
      }
    }
  }

  function appendMessage(role, content, isError) {
    emptyStateEl.style.display = "none";
    const wrap = document.createElement("div");
    wrap.className = "msg " + role + (isError ? " error" : "");
    const label = document.createElement("div");
    label.className = "msg-role";
    label.textContent = role === "user" ? "You" : (isError ? "Gateway" : "Assistant (local)");
    const bubble = document.createElement("div");
    bubble.className = "bubble";

    let thinkingDetails = null;
    let thinkingBody = null;
    const contentDiv = document.createElement("div");

    if (role === "user" || isError) {
      contentDiv.textContent = content;
    } else {
      renderMarkdown(contentDiv, content);
    }

    bubble.appendChild(contentDiv);
    wrap.appendChild(label);
    wrap.appendChild(bubble);
    chatEl.appendChild(wrap);
    scrollToBottom();

    return {
      wrap,
      bubble,
      contentDiv,
      setThinking(text) {
        if (!text) return;
        if (!thinkingDetails) {
          thinkingDetails = document.createElement("details");
          thinkingDetails.className = "thinking";
          const summary = document.createElement("summary");
          summary.textContent = "Reasoning";
          thinkingBody = document.createElement("div");
          thinkingBody.className = "thinking-body";
          thinkingDetails.appendChild(summary);
          thinkingDetails.appendChild(thinkingBody);
          bubble.insertBefore(thinkingDetails, contentDiv);
        }
        thinkingBody.textContent = text;
        scrollToBottom();
      },
      setContent(text, streaming) {
        renderMarkdown(contentDiv, text);
        contentDiv.classList.toggle("cursor", !!streaming);
        scrollToBottom();
      },
      setError(text) {
        wrap.classList.add("error");
        label.textContent = "Gateway";
        contentDiv.classList.remove("cursor");
        contentDiv.textContent = text;
        scrollToBottom();
      }
    };
  }

  function wipeConversation() {
    if (activeController) {
      activeController.abort();
      activeController = null;
    }
    sending = false;
    messages = [];
    turnMeta.textContent = "";
    sendBtn.disabled = false;
    stopBtn.style.display = "none";
    while (chatEl.firstChild) chatEl.removeChild(chatEl.firstChild);
    emptyStateEl.style.display = "";
    chatEl.appendChild(emptyStateEl);
    promptInput.value = "";
    autoResize();
    promptInput.focus();
  }

  async function refreshStatusAndModels() {
    try {
      const res = await fetch("/gateway/status", { cache: "no-store" });
      if (res.ok) {
        const st = await res.json();
        if (st.inferenceAuthRequired && !inferenceToken) {
          authBar.classList.remove("hidden");
        }
        if (st.desktopProtection && st.desktopProtection.blockLocal) {
          setStatus("Desktop protected (" + (st.desktopProtection.state || "busy") + ")", "warn");
        } else if (st.localModelReady) {
          setStatus("Local model ready", "ok");
        } else if (st.ollamaReachable) {
          setStatus("Desktop awake", "ok");
        } else {
          setStatus("Desktop sleeping (wakes on send)", "warn");
        }
      } else {
        setStatus("Gateway status HTTP " + res.status, "warn");
      }
    } catch {
      setStatus("Gateway unreachable", "err");
    }

    try {
      const res = await fetch("/api/tags", {
        cache: "no-store",
        headers: authHeaders({ "Accept": "application/json" })
      });
      if (res.status === 401) {
        authBar.classList.remove("hidden");
        setStatus("Inference token required", "warn");
        return;
      }
      if (!res.ok) return;
      authBar.classList.add("hidden");
      const data = await res.json();
      const allModels = Array.isArray(data.models) ? data.models : [];
      const hasPrivateProfile = allModels.some(m => m && m.name === "gateway-private-interactive:latest");
      const localModels = allModels
        .map(m => m && m.name)
        .filter(name => typeof name === "string" && name.length > 0 && !name.startsWith("gateway-"));

      const prev = modelSelect.value;
      modelSelect.textContent = "";
      if (hasPrivateProfile) {
        const opt = document.createElement("option");
        opt.value = "gateway-private-interactive:latest";
        opt.textContent = "Default Local Model (Private)";
        modelSelect.appendChild(opt);
      }
      for (const name of localModels) {
        const opt = document.createElement("option");
        opt.value = name;
        opt.textContent = name;
        modelSelect.appendChild(opt);
      }
      if (modelSelect.options.length === 0) {
        const opt = document.createElement("option");
        opt.value = "";
        opt.textContent = "No local models cached";
        modelSelect.appendChild(opt);
      } else if (prev && Array.from(modelSelect.options).some(o => o.value === prev)) {
        modelSelect.value = prev;
      }
    } catch {
      // Status badge already reflects reachability.
    }
  }

  async function sendMessage() {
    if (sending) return;
    const text = promptInput.value.trim();
    if (!text) return;
    const model = modelSelect.value;
    if (!model) {
      appendMessage("assistant", "No local model is available yet. Wake the desktop or configure a local model first.", true);
      return;
    }

    sending = true;
    sendBtn.disabled = true;
    stopBtn.style.display = "";
    turnMeta.textContent = "Waiting for local model…";

    promptInput.value = "";
    autoResize();
    appendMessage("user", text, false);

    const payloadMessages = [];
    const sys = systemInput.value.trim();
    if (sys) payloadMessages.push({ role: "system", content: sys });
    for (const m of messages) payloadMessages.push(m);
    payloadMessages.push({ role: "user", content: text });

    const assistantView = appendMessage("assistant", "", false);
    assistantView.contentDiv.classList.add("cursor");

    activeController = new AbortController();
    const startedAt = performance.now();
    let replyText = "";
    let thinkingText = "";

    try {
      const requestBody = {
        model,
        messages: payloadMessages,
        stream: true
      };
      if (reasoningSelect.value === "on") requestBody.think = true;
      else if (reasoningSelect.value === "off") requestBody.think = false;

      const response = await fetch("/api/chat", {
        method: "POST",
        cache: "no-store",
        signal: activeController.signal,
        headers: authHeaders({
          "Content-Type": "application/json",
          "Accept": "application/x-ndjson",
          "X-Gateway-Privacy": "zero-log",
          "X-Gateway-Priority": "interactive"
        }),
        body: JSON.stringify(requestBody)
      });

      if (response.status === 401) {
        authBar.classList.remove("hidden");
        assistantView.setError("Inference authentication required. Enter your Inference.Token above.");
        return;
      }

      const privacyScope = response.headers.get("X-Gateway-Privacy-Scope");
      if (privacyScope !== "zero-log") {
        assistantView.setError("Aborted: gateway did not confirm zero-log privacy scope.");
        return;
      }

      if (!response.ok) {
        let msg = "Local request failed (HTTP " + response.status + ").";
        try {
          const errJson = await response.json();
          if (errJson && typeof errJson.error === "string") msg = errJson.error;
        } catch {}
        assistantView.setError(msg);
        return;
      }

      if (!response.body) {
        const data = await response.json();
        replyText = (data && data.message && data.message.content) || "";
        thinkingText = (data && data.message && data.message.thinking) || "";
        if (thinkingText) assistantView.setThinking(thinkingText);
        assistantView.setContent(replyText, false);
      } else {
        const reader = response.body.getReader();
        const decoder = new TextDecoder();
        let buffered = "";

        while (true) {
          const { value, done } = await reader.read();
          if (done) break;
          buffered += decoder.decode(value, { stream: true });
          const lines = buffered.split("\n");
          buffered = lines.pop() || "";
          for (const line of lines) {
            const trimmed = line.trim();
            if (!trimmed) continue;
            let frame;
            try { frame = JSON.parse(trimmed); } catch { continue; }
            if (frame.error) {
              throw new Error(String(frame.error));
            }
            const msg = frame.message;
            if (msg) {
              const deltaThought =
                (typeof msg.thinking === "string" && msg.thinking.length > 0 ? msg.thinking : "") +
                (typeof msg.reasoning_content === "string" && msg.reasoning_content.length > 0 ? msg.reasoning_content : "");
              if (deltaThought) {
                thinkingText += deltaThought;
                assistantView.setThinking(thinkingText);
              }
              if (typeof msg.content === "string" && msg.content.length > 0) {
                replyText += msg.content;
                assistantView.setContent(replyText, !frame.done);
              }
            }
            if (frame.done) {
              assistantView.setContent(replyText, false);
            }
          }
        }
        if (buffered.trim()) {
          try {
            const frame = JSON.parse(buffered.trim());
            if (frame.message && typeof frame.message.content === "string") {
              replyText += frame.message.content;
            }
          } catch {}
        }
        assistantView.setContent(replyText, false);
      }

      if (replyText) {
        messages.push({ role: "user", content: text });
        messages.push({ role: "assistant", content: replyText });
      }
      const secs = ((performance.now() - startedAt) / 1000).toFixed(1);
      turnMeta.textContent = "Local · Zero-Log · " + secs + "s";
      setStatus("Local model ready", "ok");
    } catch (err) {
      if (err && err.name === "AbortError") {
        assistantView.setContent(replyText || "(Stopped)", false);
        turnMeta.textContent = "Stopped";
      } else {
        assistantView.setError((err && err.message) ? err.message : "Local request failed.");
        turnMeta.textContent = "";
      }
    } finally {
      activeController = null;
      sending = false;
      sendBtn.disabled = false;
      stopBtn.style.display = "none";
      promptInput.focus();
    }
  }

  sendBtn.addEventListener("click", sendMessage);
  stopBtn.addEventListener("click", () => {
    if (activeController) activeController.abort();
  });
  wipeBtn.addEventListener("click", wipeConversation);
  systemBtn.addEventListener("click", () => {
    systemPanel.classList.toggle("hidden");
    if (!systemPanel.classList.contains("hidden")) systemInput.focus();
  });
  tokenApplyBtn.addEventListener("click", () => {
    inferenceToken = tokenInput.value.trim();
    tokenInput.value = "";
    refreshStatusAndModels();
  });
  tokenInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter") {
      e.preventDefault();
      tokenApplyBtn.click();
    }
  });
  promptInput.addEventListener("input", autoResize);
  promptInput.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) {
      e.preventDefault();
      sendMessage();
    }
  });
  window.addEventListener("beforeunload", () => {
    messages = [];
    inferenceToken = "";
    chatEl.textContent = "";
  });

  refreshStatusAndModels();
  promptInput.focus();
})();
</script>
</body>
</html>
""";
}
