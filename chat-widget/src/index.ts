// --------------------------------------------------------------------------------------------
// FILE DEFINITION  (chat-widget/src/index.ts)
//   Purpose   : <pmij-chat> Web Component: UI, SSE over fetch, cancellation, history, citations,
//               report attachments with polling, feedback, Turbo lifecycle and the global PmijChat
//               JS API.
//   Data flow : DF-2 (client side), DF-6 (attachments)
//   Input     : user input, page context, SSE events
//   Output    : API requests, rendered conversation
//   Used by   : CMS pages (via Rails partial), demo page
//   See docs/data-flow.md for the diagrams of each flow.
// --------------------------------------------------------------------------------------------
/**
 * <pmij-chat> - framework-independent PMIJ AI chat widget (Web Component + Shadow DOM).
 *
 *   <script src="/assets/pmij-chat-widget.min.js" defer></script>
 *   <pmij-chat endpoint="/ai/chat" stream-endpoint="/ai/chat/stream" title="PMIJ AI Assistant" streaming="true"></pmij-chat>
 *
 * All other endpoints are derived from `api-base` (default: `endpoint` without the trailing "/chat"):
 *   {base}/conversations, {base}/chat/{requestId}/cancel, {base}/messages/{id}/feedback,
 *   {base}/reports/{id}, {base}/assistant/config
 * In Rails the base is "/ai" and AiChatController/AiReportsController proxy these to the Python API.
 */
import { escapeHtml, renderMarkdown } from "./markdown";
import { styles } from "./styles";

type Json = Record<string, any>;
interface PageContext { page?: string; device_id?: string; site_id?: string; incident_id?: string }
interface Source { ref: number; issue_key?: string; issue_title?: string; document_title?: string; filename?: string; version?: number; section?: string; excerpt?: string }
interface Attachment { kind: string; id?: string; report_id?: string; title?: string; status?: string; progress?: number; progress_message?: string; files?: ReportFileRef[];
  /* pod_action */ pod?: string | null; pods?: string[]; results?: Record<string, { status: string; error?: string | null }>; function?: string; label?: string; wait?: string; repeatable?: boolean; confirm?: boolean; warning?: string; error?: string | null; message?: string | null; executed_at?: string }
interface ReportFileRef { file_id?: string; format: string; filename: string; download_url: string }
/** Formats shown in the preview pane (XLSX is download only); the first one present opens by default. */
const PREVIEW_FORMATS = ["pdf", "html"];
const ALL_PODS = ["1A", "1B", "2A", "2B", "3A", "3B"];
/** "Pod 1A", "Pods 1A, 2B" or "all 6 Pods" (same wording as the backend). */
function podsLabel(pods: string[]): string {
  if (pods.length === 1) return `Pod ${pods[0]}`;
  return pods.join() === ALL_PODS.join() ? "all 6 Pods" : `Pods ${pods.join(", ")}`;
}
interface ChatMessage { id?: string; role: "user" | "assistant"; content: string; sources?: Source[]; attachments?: Attachment[]; activity?: Json[]; status?: string; feedback?: number | null; request?: string }

const ICONS = {
  chat: '<svg width="26" height="26" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/></svg>',
  close: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M18 6 6 18M6 6l12 12"/></svg>',
  expand: '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M15 3h6v6M9 21H3v-6M21 3l-7 7M3 21l7-7"/></svg>',
  plus: '<svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M12 5v14M5 12h14"/></svg>',
  history: '<svg width="17" height="17" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" aria-hidden="true"><path d="M3 3v5h5"/><path d="M3.05 13A9 9 0 1 0 6 5.3L3 8"/><path d="M12 7v5l4 2"/></svg>',
};
const STORAGE_KEY = "pmij-chat-state";

export class PmijChatElement extends HTMLElement {
  static observedAttributes = ["title", "primary-color", "secondary-color", "device-id", "site-id", "incident-id", "page"];
  private root: ShadowRoot;
  private messages: ChatMessage[] = [];
  private conversationId: string | null = null;
  private context: PageContext = {};
  private authToken: string | null = null;
  private busy = false;
  private abort: AbortController | null = null;
  private currentRequest: string | null = null;
  private suggestions: string[] = [];
  private welcome = "Hi! Ask me about devices, incidents, known issues or reports.";
  private pollers = new Map<string, number>();
  private confirming = new Set<string>();
  private runningActions = new Set<string>();
  /** Pods ticked on a several-Pod action (attachment id -> Pods); default: every Pod not done yet. */
  private podChoice = new Map<string, Set<string>>();
  /** Increments on every preview open/close so a slow preview-link answer cannot replace a newer one. */
  private previewSeq = 0;
  private els!: { panel: HTMLElement; body: HTMLElement; input: HTMLTextAreaElement; form: HTMLFormElement; status: HTMLElement;
    launcher: HTMLButtonElement; ctx: HTMLElement; history: HTMLElement; live: HTMLElement; preview: HTMLElement;
    previewFrame: HTMLIFrameElement; previewMsg: HTMLElement; previewTitle: HTMLElement; previewFormats: HTMLElement };

  constructor() {
    super();
    this.root = this.attachShadow({ mode: "open" });
  }

  // ------------------------------------------------------------------ configuration
  private attr(name: string, fallback = ""): string { return this.getAttribute(name) ?? fallback; }
  get apiBase(): string {
    const explicit = this.getAttribute("api-base");
    if (explicit) return explicit.replace(/\/$/, "");
    return this.attr("endpoint", "/ai/chat").replace(/\/chat\/?$/, "");
  }
  private get chatUrl(): string { return this.attr("endpoint", `${this.apiBase}/chat`); }
  private get streamUrl(): string { return this.attr("stream-endpoint", `${this.chatUrl}/stream`); }
  private get streaming(): boolean { return this.attr("streaming", "true") !== "false"; }

  private csrfToken(): string | null {
    return this.getAttribute("csrf-token") || document.querySelector<HTMLMetaElement>('meta[name="csrf-token"]')?.content || null;
  }

  private headers(json = true): HeadersInit {
    const h: Record<string, string> = { Accept: json ? "application/json" : "text/event-stream" };
    if (json) h["Content-Type"] = "application/json";
    const csrf = this.csrfToken();
    if (csrf) h["X-CSRF-Token"] = csrf;
    if (this.authToken) h.Authorization = `Bearer ${this.authToken}`;
    return h;
  }

  /** Rewrites API download URLs (/api/v1/...) to this widget's gateway base (e.g. /ai/...). */
  private gatewayUrl(url: string): string {
    return url.startsWith("/api/v1/") ? `${this.apiBase}/${url.slice("/api/v1/".length)}` : url;
  }

  private async api(path: string, init: RequestInit = {}): Promise<any> {
    const resp = await fetch(path.startsWith("http") || path.startsWith("/") ? path : `${this.apiBase}/${path}`, {
      credentials: "same-origin", ...init, headers: { ...this.headers(), ...(init.headers || {}) },
    });
    if (resp.status === 204) return null;
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) throw Object.assign(new Error(data?.error?.message || `HTTP ${resp.status}`), { status: resp.status });
    return data;
  }

  // ------------------------------------------------------------------ lifecycle
  connectedCallback(): void {
    if (this.els) return; // re-attached (e.g. Turbo permanent element)
    this.render();
    this.readContextFromAttributes();
    this.restoreState();
    document.addEventListener("turbo:load", this.onTurboLoad);
    document.addEventListener("turbo:before-cache", this.onTurboBeforeCache);
    document.addEventListener("keydown", this.onKeydown);
  }

  disconnectedCallback(): void {
    // Turbo may detach/re-attach permanent elements; keep state, stop network activity.
    this.saveState();
    document.removeEventListener("turbo:load", this.onTurboLoad);
    document.removeEventListener("turbo:before-cache", this.onTurboBeforeCache);
    document.removeEventListener("keydown", this.onKeydown);
    this.pollers.forEach((id) => window.clearTimeout(id));
    this.pollers.clear();
  }

  attributeChangedCallback(name: string): void {
    if (!this.els) return;
    if (["device-id", "site-id", "incident-id", "page"].includes(name)) this.readContextFromAttributes();
    if (name === "title") this.root.querySelector(".title-text")!.textContent = this.attr("title", "PMIJ AI Assistant");
  }

  private onTurboLoad = (): void => {
    // Page changed: pick up the new page's context from <meta name="pmij-context" content='{"device_id":"..."}'>.
    const meta = document.querySelector<HTMLMetaElement>('meta[name="pmij-context"]');
    if (meta?.content) {
      try { this.setPageContext(JSON.parse(meta.content)); } catch { /* ignore malformed context */ }
    } else {
      this.readContextFromAttributes();
    }
  };

  private onTurboBeforeCache = (): void => { this.saveState(); };

  private onKeydown = (e: KeyboardEvent): void => {
    if (e.key === "Escape" && this.els.panel.classList.contains("open")) {
      const path = e.composedPath();
      if (!path.includes(this)) return;
      // Escape closes the report preview first, then the assistant.
      if (this.els.preview.classList.contains("open")) { this.closePreview(); return; }
      this.close(); this.els.launcher.focus();
    }
  };

  private readContextFromAttributes(): void {
    const ctx: PageContext = {};
    const page = this.getAttribute("page") || window.location.pathname;
    if (page) ctx.page = page.slice(0, 120);
    for (const [attr, key] of [["device-id", "device_id"], ["site-id", "site_id"], ["incident-id", "incident_id"]] as const) {
      const v = this.getAttribute(attr);
      if (v) ctx[key] = v;
    }
    this.setPageContext(ctx);
  }

  private saveState(): void {
    try {
      sessionStorage.setItem(STORAGE_KEY, JSON.stringify({
        open: this.els?.panel.classList.contains("open"), conversationId: this.conversationId,
        fullscreen: this.els?.panel.classList.contains("fullscreen"),
      }));
    } catch { /* storage unavailable */ }
  }

  private restoreState(): void {
    try {
      const s = JSON.parse(sessionStorage.getItem(STORAGE_KEY) || "{}");
      if (s.fullscreen) this.els.panel.classList.add("fullscreen");
      if (s.conversationId) void this.loadConversation(s.conversationId, false);
      if (s.open) this.open();
    } catch { /* ignore */ }
  }

  // ------------------------------------------------------------------ public JS API
  open(): void {
    this.els.panel.classList.add("open");
    this.els.launcher.setAttribute("aria-expanded", "true");
    if (!this.suggestions.length) void this.loadConfig();
    if (!this.messages.length) this.renderMessages();
    setTimeout(() => this.els.input.focus(), 30);
    this.saveState();
    this.dispatchEvent(new CustomEvent("pmij:open", { bubbles: true, composed: true }));
  }

  close(): void {
    this.closePreview(false);
    this.els.panel.classList.remove("open");
    this.els.launcher.setAttribute("aria-expanded", "false");
    this.saveState();
    this.dispatchEvent(new CustomEvent("pmij:close", { bubbles: true, composed: true }));
  }

  toggle(): void { this.els.panel.classList.contains("open") ? this.close() : this.open(); }

  setPageContext(ctx: PageContext): void {
    const clean: PageContext = {};
    const idRe = /^[A-Za-z0-9_.:\-]{1,64}$/;
    if (ctx.page) clean.page = String(ctx.page).replace(/[^A-Za-z0-9_./:#?=&\- ]/g, "").slice(0, 120);
    for (const k of ["device_id", "site_id", "incident_id"] as const) if (ctx[k] && idRe.test(String(ctx[k]))) clean[k] = String(ctx[k]);
    this.context = clean;
    const parts = [clean.device_id && `Device ${clean.device_id}`, clean.site_id && `Site ${clean.site_id}`, clean.incident_id && `Incident ${clean.incident_id}`].filter(Boolean);
    this.els.ctx.textContent = parts.length ? `Context: ${parts.join(" · ")}` : "";
    this.els.ctx.hidden = !parts.length;
  }

  setAuthToken(token: string | null): void { this.authToken = token; }

  async sendMessage(text: string): Promise<void> {
    const message = text.trim();
    if (!message || this.busy) return;
    if (!this.els.panel.classList.contains("open")) this.open();
    this.messages.push({ role: "user", content: message });
    const reply: ChatMessage = { role: "assistant", content: "", activity: [], sources: [], attachments: [], status: "pending", request: message };
    this.messages.push(reply);
    this.renderMessages();
    this.setBusy(true);
    try {
      if (this.streaming) await this.stream(message, reply);
      else await this.blocking(message, reply);
    } catch (err: any) {
      if (err?.name === "AbortError") { reply.status = "cancelled"; reply.content += "\n\n_Generation stopped._"; }
      else { reply.status = "error"; reply.content = this.errorText(err); }
    } finally {
      this.setBusy(false);
      this.renderMessages();
      this.saveState();
    }
  }

  newConversation(): void {
    this.abort?.abort();
    this.conversationId = null;
    this.messages = [];
    this.renderMessages();
    this.saveState();
    this.els.input.focus();
  }

  // ------------------------------------------------------------------ network
  private errorText(err: any): string {
    if (err?.status === 401) return "Your session has expired. Please reload the page and sign in again.";
    if (err?.status === 403) return "You don't have access to this information.";
    if (err?.status === 429) return "Too many requests. Please wait a moment and try again.";
    return "Sorry, the assistant is unavailable right now. Please try again.";
  }

  private body(message: string): string {
    // getRandomValues works in insecure (plain-HTTP intranet) contexts, unlike crypto.randomUUID.
    const requestId = Array.from(crypto.getRandomValues(new Uint8Array(16)), (b) => b.toString(16).padStart(2, "0")).join("");
    this.currentRequest = requestId;
    const payload: Json = { message, request_id: requestId };
    if (this.conversationId) payload.conversation_id = this.conversationId;
    if (Object.keys(this.context).length) payload.context = this.context;
    return JSON.stringify(payload);
  }

  private async blocking(message: string, reply: ChatMessage): Promise<void> {
    this.abort = new AbortController();
    this.setStatus("Thinking…");
    const data = await this.api(this.chatUrl, { method: "POST", body: this.body(message), signal: this.abort.signal });
    this.conversationId = data.conversation_id;
    this.applyFinal(reply, data.message);
  }

  private async stream(message: string, reply: ChatMessage): Promise<void> {
    this.abort = new AbortController();
    const resp = await fetch(this.streamUrl, {
      method: "POST", credentials: "same-origin", headers: this.headers(), body: this.body(message), signal: this.abort.signal,
    });
    if (!resp.ok || !resp.body) {
      const data = await resp.json().catch(() => ({}));
      throw Object.assign(new Error(data?.error?.message || "stream failed"), { status: resp.status });
    }
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = "";
    let renderPending = false;
    const scheduleRender = (): void => {
      if (renderPending) return;
      renderPending = true;
      requestAnimationFrame(() => { renderPending = false; this.renderMessages(); });
    };
    for (;;) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let idx: number;
      while ((idx = buffer.indexOf("\n\n")) >= 0) {
        const block = buffer.slice(0, idx);
        buffer = buffer.slice(idx + 2);
        const ev = /^event: (.+)$/m.exec(block)?.[1];
        const raw = /^data: (.+)$/m.exec(block)?.[1];
        if (!ev || !raw) continue;
        let data: Json;
        try { data = JSON.parse(raw); } catch { continue; }
        this.handleEvent(ev, data, reply);
        scheduleRender();
      }
    }
  }

  private handleEvent(ev: string, data: Json, reply: ChatMessage): void {
    switch (ev) {
      case "status":
        if (data.conversation_id) this.conversationId = data.conversation_id;
        this.setStatus(data.message || "");
        break;
      case "tool_start":
        reply.activity!.push({ tool: data.tool, id: data.id, status: "running" });
        this.setStatus(`Retrieving data: ${String(data.tool).replace(/_/g, " ")}…`);
        break;
      case "tool_complete": {
        const a = reply.activity!.find((x) => x.id === data.id);
        if (a) Object.assign(a, { status: data.status, summary: data.summary });
        break;
      }
      case "message_delta":
        reply.content += data.delta || "";
        reply.status = "streaming";
        this.setStatus("");
        break;
      case "sources":
        reply.sources = data.sources || [];
        break;
      case "report_queued":
      case "attachment":
        this.upsertAttachment(reply, { kind: "report", ...data } as Attachment);
        break;
      case "error":
        reply.status = "error";
        if (!reply.content) reply.content = "Sorry, something went wrong while processing your request.";
        break;
      case "done":
        if (data.message) this.applyFinal(reply, data.message);
        else reply.status = data.status || "complete";
        this.setStatus("");
        break;
    }
  }

  private applyFinal(reply: ChatMessage, msg: Json): void {
    reply.id = msg.id;
    reply.content = msg.content;
    reply.status = msg.status;
    reply.sources = msg.sources || reply.sources;
    reply.activity = (msg.tool_activity || []).map((t: Json) => ({ tool: t.tool, status: t.status, summary: t.summary }));
    reply.feedback = msg.feedback ?? null;
    for (const a of msg.attachments || []) this.upsertAttachment(reply, { ...a.meta, kind: a.kind, id: a.id, report_id: a.report_id, title: a.name });
  }

  private upsertAttachment(reply: ChatMessage, att: Attachment): void {
    const isAction = att.kind === "pod_action";
    const key = isAction ? att.id : att.report_id;
    if (!key) return;
    reply.attachments = reply.attachments || [];
    const existing = reply.attachments.find((a) => (isAction ? a.kind === "pod_action" && a.id === key : a.report_id === key));
    if (existing) Object.assign(existing, att);
    else reply.attachments.push(att);
    const current = existing || att;
    if (isAction) return;
    if (current.status !== "completed" && current.status !== "failed" && current.status !== "cancelled") this.pollReport(current);
  }

  private pollReport(att: Attachment, delay = 1500): void {
    if (!att.report_id || this.pollers.has(att.report_id)) return;
    const tick = async (): Promise<void> => {
      try {
        const r = await this.api(`${this.apiBase}/reports/${encodeURIComponent(att.report_id!)}`);
        Object.assign(att, { status: r.status, progress: r.progress, progress_message: r.progress_message, files: r.files });
        this.renderMessages();
        if (["completed", "failed", "cancelled"].includes(r.status)) { this.pollers.delete(att.report_id!); return; }
      } catch { /* transient */ }
      this.pollers.set(att.report_id!, window.setTimeout(tick, Math.min(delay * 1.3, 6000)));
    };
    this.pollers.set(att.report_id, window.setTimeout(tick, delay));
  }

  private async stop(): Promise<void> {
    const id = this.currentRequest;
    if (id) {
      try { await this.api(`${this.apiBase}/chat/${encodeURIComponent(id)}/cancel`, { method: "POST" }); } catch { /* fall back to abort */ }
    }
    window.setTimeout(() => this.abort?.abort(), 1500);
  }

  private async loadConfig(): Promise<void> {
    try {
      const cfg = await this.api(`${this.apiBase}/assistant/config`);
      this.suggestions = cfg.suggested_questions || [];
      this.welcome = cfg.welcome_message || this.welcome;
      if (!this.messages.length) this.renderMessages();
    } catch { /* optional */ }
  }

  private async loadConversation(id: string, focus = true): Promise<void> {
    try {
      const conv = await this.api(`${this.apiBase}/conversations/${encodeURIComponent(id)}`);
      this.conversationId = conv.id;
      this.messages = conv.messages.map((m: Json) => {
        const msg: ChatMessage = { id: m.id, role: m.role, content: m.content, status: m.status, feedback: m.feedback };
        if (m.role === "assistant") this.applyFinal(Object.assign(msg, { attachments: [] }), m);
        return msg;
      });
      this.showHistory(false);
      this.renderMessages();
      if (focus) this.els.input.focus();
    } catch { this.conversationId = null; }
  }

  private async showHistory(show = true): Promise<void> {
    this.els.history.classList.toggle("show", show);
    this.els.body.hidden = show;
    if (!show) return;
    this.els.history.innerHTML = '<div class="status">Loading…</div>';
    try {
      const list: Json[] = await this.api(`${this.apiBase}/conversations?limit=30`);
      this.els.history.innerHTML = list.length ? "" : '<div class="status">No previous conversations.</div>';
      for (const c of list) {
        const b = document.createElement("button");
        b.innerHTML = `${escapeHtml(c.title)}<small>${escapeHtml(new Date(c.updated_at).toLocaleString())}</small>`;
        b.addEventListener("click", () => void this.loadConversation(c.id));
        this.els.history.appendChild(b);
      }
    } catch (err) { this.els.history.innerHTML = `<div class="status">${escapeHtml(this.errorText(err))}</div>`; }
  }

  private async feedback(msg: ChatMessage, rating: 1 | -1): Promise<void> {
    if (!msg.id) return;
    msg.feedback = rating;
    this.renderMessages();
    try { await this.api(`${this.apiBase}/messages/${encodeURIComponent(msg.id)}/feedback`, { method: "POST", body: JSON.stringify({ rating }) }); }
    catch { /* non-critical */ }
  }

  // ------------------------------------------------------------------ rendering
  private setBusy(busy: boolean): void {
    this.busy = busy;
    const btn = this.root.querySelector<HTMLButtonElement>(".action-btn")!;
    btn.className = `action-btn ${busy ? "stop" : "send"}`;
    btn.textContent = busy ? "Stop" : "Send";
    btn.setAttribute("aria-label", busy ? "Stop generating" : "Send message");
    btn.type = busy ? "button" : "submit";
    if (!busy) this.setStatus("");
  }

  private setStatus(text: string): void {
    this.els.status.textContent = text;
  }

  private render(): void {
    const title = escapeHtml(this.attr("title", "PMIJ AI Assistant"));
    this.root.innerHTML = `
      <style>${styles(this.attr("primary-color", "#0F766E"), this.attr("secondary-color", "#132B40"), this.attr("background-color", "#F8FAFC"))}</style>
      <button class="launcher" part="launcher" aria-label="Open ${title}" aria-expanded="false" aria-controls="pmij-panel">${ICONS.chat}</button>
      <section class="panel" id="pmij-panel" role="dialog" aria-modal="false" aria-label="${title}">
        <header>
          <div class="title"><span class="dot" aria-hidden="true"></span><span class="title-text">${title}</span></div>
          <button class="btn-history" aria-label="Conversation history" title="History">${ICONS.history}</button>
          <button class="btn-new" aria-label="New conversation" title="New conversation">${ICONS.plus}</button>
          <button class="btn-full" aria-label="Toggle full screen" title="Full screen">${ICONS.expand}</button>
          <button class="btn-close" aria-label="Close assistant" title="Close">${ICONS.close}</button>
        </header>
        <div class="ctx" hidden></div>
        <div class="history" role="list" aria-label="Previous conversations"></div>
        <div class="body" role="log" aria-live="polite" aria-relevant="additions"></div>
        <div class="status" role="status" aria-live="polite"></div>
        <form>
          <label class="sr-only" for="pmij-input">Message</label>
          <textarea id="pmij-input" rows="1" placeholder="Ask about devices, incidents, errors or reports…" maxlength="8000"></textarea>
          <button class="action-btn send" type="submit" aria-label="Send message">Send</button>
        </form>
        <div class="footer-note">AI answers may be incomplete. Documented procedures are cited; verify before acting.</div>
        <div class="sr-only" aria-live="assertive"></div>
      </section>
      <section class="preview" role="dialog" aria-modal="false" aria-label="Report preview">
        <header>
          <div class="title pv-title"></div>
          <span class="pv-formats"></span>
          <button class="pv-close" aria-label="Close preview" title="Close preview">${ICONS.close}</button>
        </header>
        <div class="pv-msg" role="status" aria-live="polite"></div>
        <iframe class="pv-frame" title="Report preview" referrerpolicy="no-referrer" hidden></iframe>
      </section>`;
    const $ = <T extends Element>(s: string): T => this.root.querySelector<T>(s)!;
    this.els = { panel: $(".panel"), body: $(".body"), input: $("textarea"), form: $("form"), status: $(".status"),
      launcher: $(".launcher"), ctx: $(".ctx"), history: $(".history"), live: $(".sr-only[aria-live=assertive]"),
      preview: $(".preview"), previewFrame: $(".pv-frame"), previewMsg: $(".pv-msg"), previewTitle: $(".pv-title"),
      previewFormats: $(".pv-formats") };
    $(".pv-close").addEventListener("click", () => this.closePreview());
    this.els.launcher.addEventListener("click", () => this.toggle());
    $(".btn-close").addEventListener("click", () => this.close());
    $(".btn-new").addEventListener("click", () => this.newConversation());
    $(".btn-history").addEventListener("click", () => void this.showHistory(!this.els.history.classList.contains("show")));
    $(".btn-full").addEventListener("click", () => { this.els.panel.classList.toggle("fullscreen"); this.saveState(); });
    this.els.form.addEventListener("submit", (e) => { e.preventDefault(); this.submit(); });
    this.root.querySelector(".action-btn")!.addEventListener("click", (e) => { if (this.busy) { e.preventDefault(); void this.stop(); } });
    this.els.input.addEventListener("keydown", (e) => { if (e.key === "Enter" && !e.shiftKey && !e.isComposing) { e.preventDefault(); this.submit(); } });
    this.els.input.addEventListener("input", () => {
      this.els.input.style.height = "auto";
      this.els.input.style.height = `${Math.min(this.els.input.scrollHeight, 140)}px`;
    });
  }

  private submit(): void {
    if (this.busy) return;
    const text = this.els.input.value;
    this.els.input.value = "";
    this.els.input.style.height = "auto";
    void this.sendMessage(text);
  }

  private renderMessages(): void {
    const body = this.els.body;
    const nearBottom = body.scrollHeight - body.scrollTop - body.clientHeight < 80;
    body.innerHTML = "";
    if (!this.messages.length) {
      const w = document.createElement("div");
      w.className = "welcome";
      w.innerHTML = `<p>${escapeHtml(this.welcome)}</p>`;
      if (this.suggestions.length) {
        const s = document.createElement("div");
        s.className = "suggestions";
        s.setAttribute("aria-label", "Suggested questions");
        for (const q of this.suggestions) {
          const b = document.createElement("button");
          b.textContent = q;
          b.addEventListener("click", () => void this.sendMessage(q));
          s.appendChild(b);
        }
        w.appendChild(s);
      }
      body.appendChild(w);
      return;
    }
    for (const m of this.messages) body.appendChild(this.renderMessage(m));
    if (nearBottom || this.busy) body.scrollTop = body.scrollHeight;
  }

  private renderMessage(m: ChatMessage): HTMLElement {
    const el = document.createElement("div");
    el.className = `msg ${m.role}${m.status === "error" ? " error" : ""}`;
    if (m.role === "user") { el.textContent = m.content; return el; }
    if (m.activity?.length) {
      const act = document.createElement("div");
      act.className = "activity";
      act.setAttribute("aria-label", "Tool activity");
      for (const a of m.activity) {
        const row = document.createElement("div");
        row.className = `tool ${a.status === "success" ? "ok" : a.status === "running" ? "" : "err"}`;
        row.textContent = `${String(a.tool).replace(/_/g, " ")} — ${a.status === "running" ? "running…" : a.summary || a.status}`;
        act.appendChild(row);
      }
      el.appendChild(act);
    }
    const content = document.createElement("div");
    content.className = "content";
    if (!m.content && (m.status === "pending" || m.status === "streaming")) {
      content.innerHTML = '<span class="typing" aria-label="Assistant is typing"><span></span><span></span><span></span></span>';
    } else {
      content.innerHTML = renderMarkdown(m.content);
    }
    el.appendChild(content);
    if (m.sources?.length) {
      const d = document.createElement("details");
      d.className = "sources";
      d.innerHTML = `<summary>Sources (${m.sources.length})</summary>`;
      for (const s of m.sources) {
        const div = document.createElement("div");
        div.className = "source";
        div.id = `src-${s.ref}`;
        div.innerHTML = `<strong>[S${s.ref}] ${escapeHtml(s.issue_key || "")} ${escapeHtml(s.issue_title || s.document_title || "")}</strong>
          <div class="meta">${escapeHtml(s.filename || "")}${s.version ? ` · v${s.version}` : ""}${s.section ? ` · ${escapeHtml(s.section)}` : ""}</div>
          ${s.excerpt ? `<div class="excerpt">${escapeHtml(s.excerpt)}</div>` : ""}`;
        d.appendChild(div);
      }
      el.appendChild(d);
      content.querySelectorAll<HTMLElement>(".cite").forEach((c) => c.addEventListener("click", () => {
        d.open = true;
        d.querySelector(`#src-${c.dataset.ref?.slice(1)}`)?.scrollIntoView({ block: "nearest" });
      }));
    }
    for (const a of m.attachments || []) el.appendChild(this.renderAttachment(a));
    if (m.status !== "pending" && m.status !== "streaming") {
      const actions = document.createElement("div");
      actions.className = "actions";
      const mk = (label: string, aria: string, fn: () => void, pressed?: boolean): void => {
        const b = document.createElement("button");
        b.textContent = label;
        b.setAttribute("aria-label", aria);
        if (pressed !== undefined) b.setAttribute("aria-pressed", String(pressed));
        b.addEventListener("click", fn);
        actions.appendChild(b);
      };
      mk("Copy", "Copy answer", () => { void navigator.clipboard?.writeText(m.content); this.els.live.textContent = "Copied"; });
      if (m.request) mk("Retry", "Retry this question", () => void this.sendMessage(m.request!));
      if (m.id) {
        mk("👍", "Helpful", () => void this.feedback(m, 1), m.feedback === 1);
        mk("👎", "Not helpful", () => void this.feedback(m, -1), m.feedback === -1);
      }
      el.appendChild(actions);
    }
    return el;
  }

  private renderAttachment(a: Attachment): HTMLElement {
    if (a.kind === "pod_action") return this.renderPodAction(a);
    const box = document.createElement("div");
    box.className = "attachment";
    const pct = a.status === "completed" ? 100 : Math.max(0, Math.min(100, a.progress ?? 5));
    const label = a.status === "completed" ? "Ready" : a.status === "failed" ? "Failed" : a.status === "cancelled" ? "Cancelled" : (a.progress_message || "Queued");
    box.innerHTML = `<div><strong>📄 ${escapeHtml(a.title || "Report")}</strong> — ${escapeHtml(label)}</div>
      ${a.status !== "completed" && a.status !== "failed" ? `<div class="bar" role="progressbar" aria-valuenow="${pct}" aria-valuemin="0" aria-valuemax="100"><div style="width:${pct}%"></div></div>` : ""}`;
    const previewable = this.previewableFiles(a);
    if (previewable.length) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "preview-btn";
      btn.textContent = "Preview";
      btn.setAttribute("aria-label", `Preview ${a.title || "report"}`);
      btn.addEventListener("click", () => void this.openPreview(a, previewable[0]));
      box.appendChild(btn);
    }
    for (const f of a.files || []) {
      const link = document.createElement("a");
      link.href = this.gatewayUrl(f.download_url);
      link.textContent = `Download ${f.format.toUpperCase()}`;
      link.setAttribute("download", f.filename);
      if (this.authToken) {
        // Bearer-token mode (dev/demo): fetch with the header instead of navigating.
        link.addEventListener("click", (e) => { e.preventDefault(); void this.download(link.href, f.filename); });
      }
      box.appendChild(link);
    }
    return box;
  }

  /** Pod action button: click -> inline confirmation -> POST /pod-actions/{id}/execute {confirm: true}.
   *  Volume buttons (confirm: false) skip the inline confirmation: the click sends one step. */
  private renderPodAction(a: Attachment): HTMLElement {
    const id = a.id || "";
    const box = document.createElement("div");
    box.className = "attachment pod-action";
    const multi = (a.pods?.length || 0) > 1;
    const where = multi ? podsLabel(a.pods || []) : `Pod ${a.pod}`;
    const title = a.title || `${a.label || a.function} on ${where}`;
    const head = document.createElement("div");
    head.innerHTML = `<strong>⚙️ ${escapeHtml(title)}</strong>`;
    box.appendChild(head);
    const note = document.createElement("div");
    note.className = "pa-note";
    // Volume buttons change one step per press and stay usable; other actions are single-use (per Pod).
    const isDone = (s?: string) => s === "sent" || s === "dry_run";
    const pending = multi ? (a.pods || []).filter((p) => a.repeatable || !isDone(a.results?.[p]?.status)) : [];
    const done = multi ? pending.length === 0 : isDone(a.status) && !a.repeatable;
    if (a.status === "sent") note.textContent = `Sent${a.executed_at ? ` at ${new Date(a.executed_at).toLocaleTimeString()}` : ""}.${a.wait ? ` Allow ${a.wait}, then retest.` : ""}`;
    else if (a.status === "dry_run") note.textContent = a.message || "Dry run: nothing was sent to the KNX API.";
    else if (a.status === "partial") note.textContent = `Sent to some Pods.${a.error ? ` ${a.error}` : ""}`;
    else if (a.status === "failed") { note.textContent = a.error || "The action failed."; note.classList.add("err"); }
    if (note.textContent) box.appendChild(note);
    let chosen = new Set<string>();
    if (multi) {
      if (!this.podChoice.has(id)) this.podChoice.set(id, new Set(pending));
      chosen = this.podChoice.get(id)!;
      const list = document.createElement("div");
      list.className = "pa-pods";
      for (const p of a.pods || []) {
        const r = a.results?.[p];
        const label = document.createElement("label");
        const cb = document.createElement("input");
        cb.type = "checkbox";
        cb.checked = chosen.has(p) && pending.includes(p);
        cb.disabled = !pending.includes(p) || this.runningActions.has(id);
        cb.setAttribute("aria-label", `Pod ${p}`);
        cb.addEventListener("change", () => { if (cb.checked) chosen.add(p); else chosen.delete(p); this.renderMessages(); });
        label.appendChild(cb);
        const text = document.createElement("span");
        text.textContent = `${p}${r ? (isDone(r.status) ? " ✓" : r.status === "failed" ? " ✗" : "") : ""}`;
        if (r) text.className = isDone(r.status) ? "ok" : r.status === "failed" ? "bad" : "";
        if (r?.error) text.title = r.error;
        label.appendChild(text);
        list.appendChild(label);
      }
      box.appendChild(list);
    }
    if (done) return box;
    const targets = multi ? pending.filter((p) => chosen.has(p)) : [];
    const targetText = multi ? (targets.length === (a.pods || []).length ? podsLabel(targets) : `Pod${targets.length === 1 ? "" : "s"} ${targets.join(", ")}`) : where;

    const row = document.createElement("div");
    row.className = "pa-buttons";
    const button = (label: string, cls: string, fn: () => void, disabled = false): void => {
      const b = document.createElement("button");
      b.type = "button";
      b.className = cls;
      b.textContent = label;
      b.disabled = disabled;
      b.addEventListener("click", fn);
      row.appendChild(b);
    };
    if (this.runningActions.has(id)) {
      button("Sending…", "pa-run", () => undefined, true);
    } else if (this.confirming.has(id)) {
      const q = document.createElement("div");
      q.className = "pa-confirm";
      q.setAttribute("role", "alert");
      q.textContent = `${a.label || a.function} on ${targetText}? This affects the live station${multi ? "s" : ""}${a.function === "restart_pc" ? " and interrupts " + (multi ? "them" : "it") + " for about 5 minutes" : ""}.${a.warning ? ` ${a.warning}` : ""}`;
      box.appendChild(q);
      button("Confirm", "pa-run", () => void this.runPodAction(a, multi ? targets : undefined), multi && targets.length === 0);
      button("Cancel", "pa-cancel", () => { this.confirming.delete(id); this.renderMessages(); });
    } else {
      const again = (a.status === "failed" || a.status === "partial") && !a.repeatable;
      // Volume buttons (confirm: false) send one step on click; every other action asks first.
      const direct = a.confirm === false;
      button(again ? "Try again" : (a.label || "Run"), "pa-run",
        direct ? () => void this.runPodAction(a, multi ? targets : undefined) : () => { this.confirming.add(id); this.renderMessages(); },
        multi && targets.length === 0);
    }
    box.appendChild(row);
    return box;
  }

  private async runPodAction(a: Attachment, pods?: string[]): Promise<void> {
    const id = a.id;
    if (!id || this.runningActions.has(id)) return;
    this.confirming.delete(id);
    this.runningActions.add(id);
    this.renderMessages();
    try {
      const body = pods ? { confirm: true, pods } : { confirm: true };
      const r = await this.api(`${this.apiBase}/pod-actions/${encodeURIComponent(id)}/execute`, { method: "POST", body: JSON.stringify(body) });
      Object.assign(a, r);
      this.podChoice.delete(id);
      this.els.live.textContent = a.status === "failed" ? `${a.label} failed` : `${a.label} sent to ${pods ? podsLabel(pods) : `Pod ${a.pod}`}`;
    } catch (err: any) {
      const specific = [403, 404, 409, 429].includes(err?.status) && err?.message;
      Object.assign(a, { status: "failed", error: specific ? err.message : this.errorText(err) });
    } finally {
      this.runningActions.delete(id);
      this.saveState();
      this.renderMessages();
    }
  }

  // ------------------------------------------------------------------ report preview
  private previewableFiles(a: Attachment): ReportFileRef[] {
    if (a.status !== "completed" || !a.report_id) return [];
    const files = (a.files || []).filter((f) => f.file_id && PREVIEW_FORMATS.includes(f.format));
    return files.sort((x, y) => PREVIEW_FORMATS.indexOf(x.format) - PREVIEW_FORMATS.indexOf(y.format));
  }

  /** Shows a PDF/HTML report in the pane beside the chat. In the Rails gateway the session cookie
   *  authenticates the iframe; in bearer-token mode a short-lived preview link is requested first. */
  private async openPreview(a: Attachment, f: ReportFileRef): Promise<void> {
    const seq = ++this.previewSeq;
    const { preview, previewFrame: frame, previewMsg: msg, previewTitle: title, previewFormats: formats } = this.els;
    title.textContent = a.title || "Report";
    formats.innerHTML = "";
    const options = this.previewableFiles(a);
    if (options.length > 1) {
      for (const o of options) {
        const b = document.createElement("button");
        b.type = "button";
        b.textContent = o.format.toUpperCase();
        b.setAttribute("aria-pressed", String(o === f));
        b.addEventListener("click", () => { if (o !== f) void this.openPreview(a, o); });
        formats.appendChild(b);
      }
    }
    frame.hidden = true;
    frame.src = "about:blank";
    msg.hidden = false;
    msg.textContent = "Loading preview…";
    preview.classList.add("open");
    const base = `${this.apiBase}/reports/${encodeURIComponent(a.report_id!)}/files/${encodeURIComponent(f.file_id!)}`;
    let src = `${base}/preview`;
    if (this.authToken) {
      try {
        const link = await this.api(`${base}/preview-link`, { method: "POST" });
        src = this.gatewayUrl(String(link?.url || ""));
      } catch (err) {
        if (seq === this.previewSeq) msg.textContent = `Preview unavailable: ${(err as Error).message}`;
        return;
      }
    }
    if (seq !== this.previewSeq || !src.startsWith("/")) return;
    // HTML reports run their own chart script: sandboxed without same-origin access. The browser's PDF
    // viewer does not work in a sandboxed frame; the PDF response itself carries no script.
    if (f.format === "html") frame.setAttribute("sandbox", "allow-scripts");
    else frame.removeAttribute("sandbox");
    frame.title = `${a.title || "Report"} (${f.format.toUpperCase()} preview)`;
    frame.src = src;
    msg.hidden = true;
    frame.hidden = false;
    this.root.querySelector<HTMLButtonElement>(".pv-close")?.focus();
  }

  private closePreview(focusChat = true): void {
    this.previewSeq++;
    if (!this.els.preview.classList.contains("open")) return;
    this.els.preview.classList.remove("open");
    this.els.previewFrame.src = "about:blank";
    this.els.previewFrame.hidden = true;
    if (focusChat) this.els.input.focus();
  }

  private async download(url: string, filename: string): Promise<void> {
    const resp = await fetch(url, { headers: this.headers(false), credentials: "same-origin" });
    if (!resp.ok) return;
    const blob = await resp.blob();
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = filename;
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 5000);
  }
}

if (!customElements.get("pmij-chat")) customElements.define("pmij-chat", PmijChatElement);

/** Global convenience API: window.PmijChat.open(), .sendMessage("..."), .setPageContext({...}) */
const first = (): PmijChatElement | null => document.querySelector("pmij-chat") as PmijChatElement | null;
const api = {
  open: () => first()?.open(),
  close: () => first()?.close(),
  toggle: () => first()?.toggle(),
  newConversation: () => first()?.newConversation(),
  setPageContext: (ctx: PageContext) => first()?.setPageContext(ctx),
  sendMessage: (text: string) => first()?.sendMessage(text),
  setAuthToken: (token: string | null) => first()?.setAuthToken(token),
};
(window as any).PmijChat = Object.assign((window as any).PmijChat || {}, api);
export default api;
