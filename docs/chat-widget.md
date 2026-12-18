# Chat widget (`<pmij-chat>`)

A framework-independent Web Component with Shadow DOM (isolated styles), compiled to a single
bundle: `chat-widget/dist/pmij-chat-widget.min.js` (~11 KB gzipped-equivalent, no runtime
dependencies). Served by the stack at `/widget/pmij-chat-widget.min.js`.

## Getting the bundle

`pmij-chat-widget.min.js` is not committed: `/widget/pmij-chat-widget.min.js` is a URL of the running stack,
and `chat-widget/dist/` exists only after a build. Get the file one of two ways:

* **Download it from a running stack** (the version that stack serves):
  ```bash
  curl -fo pmij-chat-widget.min.js http://localhost:8080/widget/pmij-chat-widget.min.js   # local stack
  curl -fo pmij-chat-widget.min.js https://<ai-host>/widget/pmij-chat-widget.min.js       # production
  ```
* **Build it from source** (Node 22):
  ```bash
  cd chat-widget && npm ci && npm run build   # writes dist/pmij-chat-widget.min.js
  ```

```html
<script src="/assets/pmij-chat-widget.min.js" defer></script>

<pmij-chat
    endpoint="/ai/chat"
    stream-endpoint="/ai/chat/stream"
    title="PMIJ AI Assistant"
    streaming="true">
</pmij-chat>
```

## Attributes

| Attribute | Default | Description |
|---|---|---|
| `endpoint` | `/ai/chat` | blocking chat endpoint |
| `stream-endpoint` | `{endpoint}/stream` | SSE endpoint |
| `api-base` | `endpoint` minus `/chat` (→ `/ai`) | base for conversations, cancel, feedback, reports, config |
| `title` | `PMIJ AI Assistant` | header and accessible name |
| `streaming` | `true` | `false` uses the blocking endpoint |
| `primary-color` / `secondary-color` / `background-color` | `#0F766E` / `#132B40` / `#F8FAFC` | branding |
| `position` | right | `left` moves launcher and panel |
| `device-id`, `site-id`, `incident-id`, `page` | — | page context (validated server-side) |
| `csrf-token` | from `<meta name="csrf-token">` | sent as `X-CSRF-Token` |

## JavaScript API

```js
PmijChat.open(); PmijChat.close(); PmijChat.toggle();
PmijChat.newConversation();
PmijChat.setPageContext({ device_id: "DEV-0006", site_id: "SITE-01", page: "/devices/DEV-0006" });
PmijChat.sendMessage("Why is this device offline?");
PmijChat.setAuthToken(token);   // only for bearer-token integrations (demo); Rails uses the session
// or on the element: document.querySelector("pmij-chat").open()
```

Events: `pmij:open`, `pmij:close` (bubble, composed).

## Features

Floating launcher; expand/collapse; full-screen toggle (automatic on small screens); streaming with
typing/processing indicators and live tool activity ("get offline devices — 7 record(s)"); stop
generation (server-side cancel + abort); conversation history and new conversation; sanitised
Markdown with tables, code blocks and clickable `[S#]` citations; collapsible source list (file,
version, section, excerpt); report attachments with progress bar and download buttons (polls
`{api-base}/reports/{id}`); suggested questions and welcome text from `/assistant/config`; copy,
retry and 👍/👎 feedback; keyboard support (Enter to send, Shift+Enter newline, Esc closes, visible
focus rings), ARIA roles (`dialog`, `log`, `status`, live regions), reduced-motion support.

## Security

* Markdown is rendered by an **escape-first** renderer (`src/markdown.ts`): all text is HTML-escaped
  before a fixed set of constructs is converted; links allow only `http(s)`, `mailto` and same-origin
  paths. No `innerHTML` of untrusted content anywhere else. Covered by unit tests and a Playwright
  XSS test.
* Requests use `credentials: "same-origin"` and the Rails CSRF token; no secrets in the bundle.
* Report downloads go through the gateway (`/api/v1/...` URLs are rewritten to `{api-base}/...`).

## Rails Turbo

Wrap the element in `data-turbo-permanent` (see `integrations/ruby-on-rails/app/views/shared/_pmij_chat.html.erb`).
On `turbo:load` the widget re-reads `<meta name="pmij-context">`, so the context follows navigation;
open state and conversation id persist in `sessionStorage`; the element registers only once.

## Building

`npm ci && npm run typecheck && npm run build && npm test` (done in the `admin-frontend` image build).
