import * as vscode from "vscode";
import { Config } from "./config";
import { GatewayClient, GatewayError } from "./client";
import { ChatMessage, ModelInfo } from "./types";

export class ChatViewProvider implements vscode.WebviewViewProvider {
  public static readonly viewType = "agentworkbench.chat";

  private view?: vscode.WebviewView;
  private models: ModelInfo[] = [];
  private messages: ChatMessage[] = [];
  private currentModel: string;
  private abort?: AbortController;
  private lastAssistantText = "";

  constructor(
    private readonly context: vscode.ExtensionContext,
    private readonly config: Config,
    private readonly getContextBlock?: () => Promise<string>
  ) {
    this.currentModel = config.defaultModel;
  }

  resolveWebviewView(view: vscode.WebviewView): void {
    this.view = view;
    view.webview.options = { enableScripts: true, localResourceRoots: [this.context.extensionUri] };
    view.webview.html = this.html(view.webview);
    view.webview.onDidReceiveMessage(async (msg: any) => {
      try {
        await this.onMessage(msg);
      } catch (err) {
        this.post({ type: "error", message: (err as Error).message });
      }
    });
    void this.refreshState();
  }

  private async onMessage(msg: any): Promise<void> {
    switch (msg?.type) {
      case "ready":
        await this.refreshState();
        break;
      case "login":
        await vscode.commands.executeCommand("agentworkbench.login");
        break;
      case "logout":
        await this.config.clearApiKey();
        await this.refreshState();
        break;
      case "newChat":
        this.newChat();
        break;
      case "selectModel":
        this.currentModel = String(msg.model || this.currentModel);
        await this.config.setDefaultModel(this.currentModel);
        await this.refreshState();
        break;
      case "refreshUsage":
        await this.pushUsage();
        break;
      case "stop":
        this.abort?.abort();
        break;
      case "send":
        await this.handleSend(String(msg.text ?? ""));
        break;
      default:
        break;
    }
  }

  private post(message: Record<string, unknown>): void {
    void this.view?.webview.postMessage(message);
  }

  public getLastAssistant(): string {
    return this.lastAssistantText;
  }

  public newChat(): void {
    this.messages = [];
    this.lastAssistantText = "";
    this.post({ type: "clear" });
  }

  public setModel(model: string): void {
    this.currentModel = model;
    this.post({
      type: "state",
      authenticated: true,
      baseUrl: this.config.baseUrl,
      model,
      models: this.models.map((m) => ({ id: m.id, owned_by: m.owned_by ?? "" })),
      streaming: this.config.stream,
    });
  }

  public async refreshState(): Promise<void> {
    const key = await this.config.getApiKey();
    const authenticated = Boolean(key);
    if (authenticated) {
      try {
        this.models = await new GatewayClient(this.config.baseUrl, key as string).listModels();
      } catch (err) {
        this.models = [];
        this.post({ type: "error", message: `Gagal memuat model: ${(err as Error).message}` });
      }
    } else {
      this.models = [];
    }
    if (this.models.length && !this.models.some((m) => m.id === this.currentModel)) {
      this.currentModel = this.models[0].id;
    }
    this.post({
      type: "state",
      authenticated,
      baseUrl: this.config.baseUrl,
      model: this.currentModel,
      models: this.models.map((m) => ({ id: m.id, owned_by: m.owned_by ?? "" })),
      streaming: this.config.stream,
    });
    if (authenticated) {
      await this.pushUsage();
    }
  }

  public async pushUsage(): Promise<void> {
    const key = await this.config.getApiKey();
    if (!key) {
      return;
    }
    try {
      const usage = await new GatewayClient(this.config.baseUrl, key).usage(this.config.usageWindowHours);
      this.post({ type: "usage", usage });
    } catch {
      // diamkan kegagalan usage agar chat tidak terganggu
    }
  }

  private async handleSend(text: string): Promise<void> {
    const trimmed = text.trim();
    if (!trimmed) {
      return;
    }
    const key = await this.config.getApiKey();
    if (!key) {
      this.post({ type: "error", message: "Belum login. Klik Login untuk menyimpan API key." });
      return;
    }
    this.messages.push({ role: "user", content: trimmed });
    this.post({ type: "user", text: trimmed });
    this.post({ type: "assistant_start" });
    const client = new GatewayClient(this.config.baseUrl, key);
    this.abort = new AbortController();
    let outgoing: ChatMessage[] = this.messages.slice();
    if (this.config.includeWorkspaceContext && this.getContextBlock) {
      try {
        const contextBlock = await this.getContextBlock();
        if (contextBlock) {
          outgoing = [{ role: "system", content: contextBlock }, ...outgoing];
        }
      } catch {
        // abaikan kegagalan context
      }
    }
    let content = "";
    try {
      if (this.config.stream) {
        for await (const delta of client.streamChat(
          this.currentModel,
          outgoing,
          this.config.maxTokens,
          this.abort.signal
        )) {
          content += delta;
          this.post({ type: "delta", text: delta });
        }
      } else {
        content = await client.chat(this.currentModel, outgoing, this.config.maxTokens);
        this.post({ type: "delta", text: content });
      }
      this.lastAssistantText = content;
      this.messages.push({ role: "assistant", content });
      this.post({ type: "assistant_end", text: content });
    } catch (err) {
      const e = err as Error;
      if (e.name === "AbortError") {
        if (content) {
          this.messages.push({ role: "assistant", content });
        }
        this.post({ type: "assistant_end", text: content, aborted: true });
      } else {
        const message = err instanceof GatewayError ? err.message : e.message;
        this.post({ type: "error", message });
      }
    } finally {
      this.abort = undefined;
      await this.pushUsage();
    }
  }

  private html(webview: vscode.Webview): string {
    const nonce = makeNonce();
    const csp = `default-src 'none'; style-src ${webview.cspSource} 'unsafe-inline'; script-src 'nonce-${nonce}';`;
    return `<!DOCTYPE html>
<html lang="id">
<head>
<meta charset="UTF-8" />
<meta http-equiv="Content-Security-Policy" content="${csp}" />
<meta name="viewport" content="width=device-width, initial-scale=1.0" />
<style>${CHAT_CSS}</style>
</head>
<body>
${CHAT_BODY}
<script nonce="${nonce}">${CHAT_SCRIPT}</script>
</body>
</html>`;
  }
}

function makeNonce(): string {
  const chars = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";
  let out = "";
  for (let i = 0; i < 24; i++) {
    out += chars.charAt(Math.floor(Math.random() * chars.length));
  }
  return out;
}

const CHAT_CSS = `
  :root { color-scheme: light dark; }
  body { margin:0; padding:0; font-family: var(--vscode-font-family); font-size: var(--vscode-font-size); color: var(--vscode-foreground); background: var(--vscode-sideBar-background); }
  #app { display:flex; flex-direction:column; height:100vh; }
  header { display:flex; gap:6px; align-items:center; padding:8px; border-bottom:1px solid var(--vscode-panel-border); }
  .dot { width:8px; height:8px; border-radius:50%; flex:0 0 auto; }
  .dot.on { background:#3fb950; } .dot.off { background:#d29922; }
  #model { flex:1; min-width:0; background:var(--vscode-dropdown-background); color:var(--vscode-dropdown-foreground); border:1px solid var(--vscode-dropdown-border); border-radius:4px; padding:4px; }
  .btn { background:var(--vscode-button-secondaryBackground); color:var(--vscode-button-secondaryForeground); border:none; border-radius:4px; padding:4px 8px; cursor:pointer; }
  .btn.primary { background:var(--vscode-button-background); color:var(--vscode-button-foreground); }
  .btn:disabled { opacity:.5; cursor:default; }
  .hidden { display:none !important; }
  #messages { flex:1; overflow-y:auto; padding:10px; display:flex; flex-direction:column; gap:10px; }
  .empty { color:var(--vscode-descriptionForeground); text-align:center; margin-top:24px; line-height:1.5; }
  .msg { display:flex; flex-direction:column; gap:2px; }
  .msg .label { font-size:10px; text-transform:uppercase; letter-spacing:.5px; color:var(--vscode-descriptionForeground); }
  .msg .body { white-space:pre-wrap; word-break:break-word; padding:6px 8px; border-radius:6px; background:var(--vscode-editorWidget-background); }
  .msg.user .body { background:var(--vscode-input-background); }
  .msg.error { color:var(--vscode-errorForeground); font-size:12px; }
  .usage { padding:4px 10px; font-size:11px; color:var(--vscode-descriptionForeground); border-top:1px solid var(--vscode-panel-border); }
  #composer { display:flex; flex-direction:column; gap:6px; padding:8px; border-top:1px solid var(--vscode-panel-border); }
  #input { resize:vertical; min-height:44px; max-height:160px; background:var(--vscode-input-background); color:var(--vscode-input-foreground); border:1px solid var(--vscode-input-border); border-radius:4px; padding:6px; font-family:inherit; }
  .actions { display:flex; justify-content:flex-end; gap:6px; }
`;

const CHAT_BODY = `
<div id="app">
  <header>
    <span id="dot" class="dot off"></span>
    <select id="model" title="Model"></select>
    <button id="login" class="btn">Login</button>
    <button id="logout" class="btn hidden">Logout</button>
    <button id="newchat" class="btn" title="Chat baru">+</button>
  </header>
  <main id="messages"><div class="empty" id="empty">Belum ada pesan.<br/>Login lalu mulai chat.</div></main>
  <div id="usage" class="usage">usage: -</div>
  <div id="composer">
    <textarea id="input" rows="2" placeholder="Tulis pesan (Enter kirim, Shift+Enter baris baru)"></textarea>
    <div class="actions">
      <button id="stop" class="btn hidden">Stop</button>
      <button id="send" class="btn primary">Kirim</button>
    </div>
  </div>
</div>
`;

const CHAT_SCRIPT = `
const vscode = acquireVsCodeApi();
const $ = (id) => document.getElementById(id);
const messagesEl = $('messages');
let streaming = false;
let currentAssistant = null;
function setStatus(auth, baseUrl) {
  const dot = $('dot');
  dot.className = 'dot ' + (auth ? 'on' : 'off');
  dot.title = (auth ? 'Terhubung' : 'Belum login') + ' - ' + baseUrl;
  $('login').classList.toggle('hidden', auth);
  $('logout').classList.toggle('hidden', !auth);
}
function scrollDown() { messagesEl.scrollTop = messagesEl.scrollHeight; }
function addMessage(role, text) {
  const wrap = document.createElement('div');
  wrap.className = 'msg ' + role;
  const label = document.createElement('div');
  label.className = 'label';
  label.textContent = role === 'user' ? 'Anda' : 'Agent';
  const body = document.createElement('div');
  body.className = 'body';
  body.textContent = text || '';
  wrap.appendChild(label);
  wrap.appendChild(body);
  messagesEl.appendChild(wrap);
  scrollDown();
  return body;
}
function setStreaming(v) {
  streaming = v;
  $('stop').classList.toggle('hidden', !v);
  $('send').disabled = v;
}
function formatUsage(u) {
  if (!u) { return 'usage: -'; }
  const b = (u.budget && typeof u.budget.remaining === 'number' && u.budget.remaining >= 0)
    ? ' | sisa ' + u.budget.remaining.toLocaleString() : '';
  return 'usage: ' + (u.total_tokens || 0).toLocaleString() + ' tok | ' + (u.requests || 0) +
    ' req | ' + (u.cache_hits || 0) + ' cache | $' + (u.cost_usd || 0) + b;
}
window.addEventListener('message', (event) => {
  const msg = event.data || {};
  switch (msg.type) {
    case 'state': {
      setStatus(Boolean(msg.authenticated), msg.baseUrl || '');
      const sel = $('model');
      sel.innerHTML = '';
      const list = msg.models || [];
      list.forEach((m) => {
        const o = document.createElement('option');
        o.value = m.id;
        o.textContent = m.id;
        sel.appendChild(o);
      });
      if (!list.length) {
        const o = document.createElement('option');
        o.value = msg.model || 'fast';
        o.textContent = msg.model || 'fast';
        sel.appendChild(o);
      }
      if (msg.model) { sel.value = msg.model; }
      break;
    }
    case 'user': {
      const empty = $('empty');
      if (empty) { empty.remove(); }
      addMessage('user', msg.text);
      break;
    }
    case 'assistant_start': {
      const empty = $('empty');
      if (empty) { empty.remove(); }
      currentAssistant = addMessage('assistant', '');
      break;
    }
    case 'delta':
      if (!currentAssistant) { currentAssistant = addMessage('assistant', ''); }
      currentAssistant.textContent += msg.text;
      scrollDown();
      break;
    case 'assistant_end':
      currentAssistant = null;
      setStreaming(false);
      break;
    case 'error': {
      currentAssistant = null;
      setStreaming(false);
      const e = document.createElement('div');
      e.className = 'msg error';
      e.textContent = '! ' + (msg.message || 'error');
      messagesEl.appendChild(e);
      scrollDown();
      break;
    }
    case 'usage':
      $('usage').textContent = formatUsage(msg.usage);
      break;
    case 'clear': {
      messagesEl.innerHTML = '';
      const p = document.createElement('div');
      p.className = 'empty';
      p.id = 'empty';
      p.textContent = 'Chat baru.';
      messagesEl.appendChild(p);
      break;
    }
  }
});
function send() {
  const input = $('input');
  const text = input.value.trim();
  if (!text || streaming) { return; }
  input.value = '';
  setStreaming(true);
  vscode.postMessage({ type: 'send', text: text });
}
$('send').addEventListener('click', send);
$('input').addEventListener('keydown', (ev) => {
  if (ev.key === 'Enter' && !ev.shiftKey) { ev.preventDefault(); send(); }
});
$('stop').addEventListener('click', () => vscode.postMessage({ type: 'stop' }));
$('login').addEventListener('click', () => vscode.postMessage({ type: 'login' }));
$('logout').addEventListener('click', () => vscode.postMessage({ type: 'logout' }));
$('newchat').addEventListener('click', () => vscode.postMessage({ type: 'newChat' }));
$('model').addEventListener('change', (ev) => vscode.postMessage({ type: 'selectModel', model: ev.target.value }));
setInterval(() => vscode.postMessage({ type: 'refreshUsage' }), 60000);
vscode.postMessage({ type: 'ready' });
`;