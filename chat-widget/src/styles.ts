// --------------------------------------------------------------------------------------------
// FILE DEFINITION  (chat-widget/src/styles.ts)
//   Purpose   : Shadow-DOM stylesheet with configurable navy/teal branding, responsive and
//               reduced-motion rules.
//   Data flow : DF-2 (presentation)
//   Input     : brand colours
//   Output    : CSS text
//   Used by   : chat-widget/src/index.ts
//   See docs/data-flow.md for the diagrams of each flow.
// --------------------------------------------------------------------------------------------
export const styles = (primary: string, secondary: string, background: string): string => `
:host { all: initial; --p: ${primary}; --s: ${secondary}; --bg: ${background}; --muted: #64748b; --border: #e2e8f0;
  --radius: 14px; font-family: Inter, "Segoe UI", system-ui, -apple-system, Roboto, Arial, sans-serif; color: #0f172a; }
*, *::before, *::after { box-sizing: border-box; }
button { font: inherit; cursor: pointer; }
.launcher { position: fixed; right: 24px; bottom: 24px; z-index: 2147483000; width: 58px; height: 58px; border-radius: 50%;
  border: none; background: var(--p); color: #fff; box-shadow: 0 10px 25px rgba(15,23,42,.25); display: grid; place-items: center;
  transition: transform .15s ease; }
.launcher:hover { transform: scale(1.05); }
.launcher:focus-visible, button:focus-visible, textarea:focus-visible, a:focus-visible { outline: 3px solid #5eead4; outline-offset: 2px; }
:host([position="left"]) .launcher, :host([position="left"]) .panel { left: 24px; right: auto; }
.panel { position: fixed; right: 24px; bottom: 96px; z-index: 2147483001; width: min(420px, calc(100vw - 32px));
  height: min(680px, calc(100vh - 120px)); background: var(--bg); border-radius: var(--radius); display: none; flex-direction: column;
  box-shadow: 0 20px 50px rgba(15,23,42,.3); overflow: hidden; border: 1px solid var(--border); }
.panel.open { display: flex; }
.panel.fullscreen { inset: 0; width: 100vw; height: 100vh; border-radius: 0; right: 0; bottom: 0; }
@media (max-width: 520px) { .panel { inset: 0; width: 100vw; height: 100vh; border-radius: 0; right: 0; bottom: 0; } }
header { background: var(--s); color: #fff; padding: 12px 14px; display: flex; align-items: center; gap: 8px; }
header .title { font-weight: 650; font-size: 15px; flex: 1; display: flex; align-items: center; gap: 8px; }
header .dot { width: 8px; height: 8px; border-radius: 50%; background: #5eead4; }
header button { background: transparent; border: none; color: #cbd5e1; width: 32px; height: 32px; border-radius: 8px; display: grid; place-items: center; }
header button:hover { background: rgba(255,255,255,.1); color: #fff; }
.ctx { background: #ecfeff; color: #155e75; font-size: 12px; padding: 6px 14px; border-bottom: 1px solid var(--border); }
.body { flex: 1; overflow-y: auto; padding: 14px; display: flex; flex-direction: column; gap: 12px; scroll-behavior: smooth; }
.history { flex: 1; overflow-y: auto; padding: 8px; display: none; }
.history.show { display: block; }
.history button { display: block; width: 100%; text-align: left; border: none; background: #fff; border: 1px solid var(--border);
  border-radius: 10px; padding: 10px; margin-bottom: 6px; font-size: 13px; }
.history button:hover { border-color: var(--p); }
.history small { color: var(--muted); display: block; margin-top: 2px; }
.msg { max-width: 92%; font-size: 14px; line-height: 1.5; }
.msg.user { align-self: flex-end; background: var(--p); color: #fff; padding: 9px 13px; border-radius: 14px 14px 4px 14px; white-space: pre-wrap; word-wrap: break-word; }
.msg.assistant { align-self: flex-start; background: #fff; border: 1px solid var(--border); padding: 10px 14px; border-radius: 14px 14px 14px 4px; width: 92%; }
.msg.assistant.error { border-color: #fecaca; background: #fef2f2; }
.content p { margin: 0 0 8px; } .content p:last-child { margin-bottom: 0; }
.content h3, .content h4, .content h5, .content h6 { margin: 10px 0 6px; font-size: 14px; color: var(--s); }
.content ul, .content ol { margin: 4px 0 8px; padding-left: 20px; } .content li { margin: 2px 0; }
.content code { background: #f1f5f9; padding: 1px 5px; border-radius: 4px; font-family: ui-monospace, Consolas, monospace; font-size: 12.5px; }
.content pre { background: #0f172a; color: #e2e8f0; padding: 10px; border-radius: 8px; overflow-x: auto; }
.content pre code { background: none; color: inherit; padding: 0; }
.content blockquote { border-left: 3px solid var(--p); margin: 6px 0; padding: 2px 10px; color: #334155; }
.content a { color: var(--p); }
.table-wrap { overflow-x: auto; margin: 6px 0; }
.content table { border-collapse: collapse; font-size: 12.5px; min-width: 100%; }
.content th { background: var(--s); color: #fff; text-align: left; padding: 5px 7px; white-space: nowrap; }
.content td { border-bottom: 1px solid var(--border); padding: 4px 7px; }
.cite { color: var(--p); font-weight: 600; cursor: pointer; font-size: 11px; }
.activity { font-size: 12px; color: var(--muted); margin-bottom: 6px; display: flex; flex-direction: column; gap: 3px; }
.activity .tool::before { content: "⚙ "; } .activity .ok { color: #047857; } .activity .err { color: #b91c1c; }
.typing { display: inline-flex; gap: 4px; padding: 4px 0; }
.typing span { width: 6px; height: 6px; background: #94a3b8; border-radius: 50%; animation: b 1.2s infinite ease-in-out; }
.typing span:nth-child(2) { animation-delay: .15s; } .typing span:nth-child(3) { animation-delay: .3s; }
@keyframes b { 0%, 80%, 100% { transform: scale(.6); opacity: .5; } 40% { transform: scale(1); opacity: 1; } }
@media (prefers-reduced-motion: reduce) { .typing span { animation: none; } .launcher { transition: none; } .body { scroll-behavior: auto; } }
details.sources { margin-top: 8px; border-top: 1px dashed var(--border); padding-top: 6px; font-size: 12.5px; }
details.sources summary { cursor: pointer; color: var(--s); font-weight: 600; }
.source { margin: 6px 0; padding: 6px 8px; background: #f0fdfa; border-left: 3px solid var(--p); border-radius: 4px; }
.source .meta { color: var(--muted); font-size: 11.5px; }
.source .excerpt { margin-top: 3px; color: #334155; white-space: pre-wrap; max-height: 90px; overflow: hidden; }
.attachment { margin-top: 8px; padding: 8px 10px; border: 1px solid var(--border); border-radius: 10px; background: #f8fafc; font-size: 13px; }
.attachment .bar { height: 6px; background: #e2e8f0; border-radius: 3px; overflow: hidden; margin: 6px 0; }
.attachment .bar > div { height: 100%; background: var(--p); transition: width .3s; }
.attachment a { display: inline-block; margin: 4px 6px 0 0; padding: 4px 10px; border-radius: 6px; background: var(--p); color: #fff; text-decoration: none; font-size: 12px; }
.attachment .preview-btn { margin: 4px 6px 0 0; padding: 3px 10px; border-radius: 6px; border: 1px solid var(--p); background: #fff;
  color: var(--p); font-size: 12px; font-weight: 600; }
.attachment .preview-btn:hover { background: #f0fdfa; }
/* Report preview: docked beside the chat panel on wide screens; covers the screen on narrow ones or when the
   chat itself is full screen. */
.preview { position: fixed; z-index: 2147483001; bottom: 96px; right: calc(36px + min(420px, calc(100vw - 32px)));
  width: min(820px, calc(100vw - 492px)); height: min(680px, calc(100vh - 120px)); background: #fff; border-radius: var(--radius);
  display: none; flex-direction: column; box-shadow: 0 20px 50px rgba(15,23,42,.3); overflow: hidden; border: 1px solid var(--border); }
:host([position="left"]) .preview { left: calc(36px + min(420px, calc(100vw - 32px))); right: auto; }
.preview.open { display: flex; }
.preview .pv-title { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; display: block; }
.preview .pv-formats { display: flex; gap: 4px; }
.preview .pv-formats button { width: auto; height: 26px; padding: 0 8px; font-size: 11.5px; font-weight: 600; border: 1px solid rgba(255,255,255,.3); }
.preview .pv-formats button[aria-pressed="true"] { background: #fff; color: var(--s); }
.preview .pv-msg { padding: 16px; color: var(--muted); font-size: 13px; }
.preview iframe { flex: 1; width: 100%; border: 0; background: #fff; }
.panel.fullscreen ~ .preview { inset: 0; width: 100vw; height: 100vh; border-radius: 0; z-index: 2147483002; }
@media (max-width: 1100px) { .preview, :host([position="left"]) .preview { inset: 0; width: 100vw; height: 100vh;
  border-radius: 0; z-index: 2147483002; } }
.pod-action { background: #fffbeb; border-color: #fcd34d; }
.pod-action .pa-note { margin-top: 4px; color: #334155; font-size: 12.5px; } .pod-action .pa-note.err { color: #b91c1c; }
.pod-action .pa-confirm { margin-top: 6px; color: #92400e; font-weight: 600; font-size: 12.5px; }
.pod-action .pa-buttons { display: flex; gap: 6px; margin-top: 6px; }
.pod-action button { border-radius: 6px; padding: 4px 12px; font-size: 12.5px; font-weight: 600; cursor: pointer; }
.pod-action .pa-run { border: none; background: var(--p); color: #fff; } .pod-action .pa-run:disabled { opacity: .6; cursor: wait; }
.pod-action .pa-cancel { border: 1px solid var(--border); background: #fff; color: var(--s); }
.pod-action .pa-pods { display: flex; flex-wrap: wrap; gap: 4px 10px; margin-top: 6px; font-size: 12.5px; }
.pod-action .pa-pods label { display: inline-flex; align-items: center; gap: 3px; cursor: pointer; }
.pod-action .pa-pods .ok { color: #047857; } .pod-action .pa-pods .bad { color: #b91c1c; }
.actions { display: flex; gap: 4px; margin-top: 6px; }
.actions button { border: none; background: transparent; color: var(--muted); font-size: 12px; padding: 3px 6px; border-radius: 6px; }
.actions button:hover { background: #f1f5f9; color: var(--s); } .actions button[aria-pressed="true"] { color: var(--p); font-weight: 700; }
.suggestions { display: flex; flex-wrap: wrap; gap: 6px; }
.suggestions button { border: 1px solid var(--p); color: var(--p); background: #fff; border-radius: 999px; padding: 5px 11px; font-size: 12.5px; }
.suggestions button:hover { background: var(--p); color: #fff; }
.welcome { color: #334155; font-size: 14px; }
.status { font-size: 12px; color: var(--muted); padding: 0 14px 6px; min-height: 18px; }
form { display: flex; gap: 8px; padding: 10px 12px 12px; border-top: 1px solid var(--border); background: #fff; align-items: flex-end; }
textarea { flex: 1; resize: none; border: 1px solid var(--border); border-radius: 10px; padding: 9px 11px; font: inherit; font-size: 14px;
  max-height: 140px; min-height: 40px; color: inherit; background: #fff; }
.send, .stop { border: none; border-radius: 10px; height: 40px; padding: 0 14px; font-weight: 600; color: #fff; background: var(--p); }
.stop { background: #b91c1c; } .send:disabled { opacity: .5; cursor: not-allowed; }
.sr-only { position: absolute; width: 1px; height: 1px; overflow: hidden; clip: rect(0 0 0 0); white-space: nowrap; }
.footer-note { font-size: 10.5px; color: var(--muted); text-align: center; padding: 0 10px 8px; background: #fff; }
`;
