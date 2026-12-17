# Ruby on Rails integration (reference)

These files turn the existing Rails CMS into a **secure gateway** for the PMIJ AI platform. Rails
keeps authentication and authorization; the browser never sees Python service URLs, credentials or
LLM keys.

```
Browser ──(session cookie + CSRF)──> Rails /ai/* ──(signed 60 s JWT assertion)──> PMIJ AI API (internal)
```

| File | Purpose |
|---|---|
| `app/services/pmij_ai_token_service.rb` | Issues short-lived HS256 user assertions (user, roles, permitted sites) |
| `app/services/pmij_ai_service.rb` | Server-side HTTP client with an allowlist of proxied paths; JSON + SSE streaming + downloads |
| `app/controllers/ai_chat_controller.rb` | Chat, SSE stream, cancel, conversations, feedback, widget config |
| `app/controllers/ai_reports_controller.rb` | Report list/create/status/cancel, authorized downloads (streamed through Rails) and inline PDF/HTML previews for the widget's preview pane (`/ai/reports/:id/files/:file_id/preview`; if the host app sets a CSP, its `frame-src` must allow `'self'`) |
| `app/views/shared/_pmij_chat.html.erb` | Widget embed with page context and Turbo support |
| `config/routes.rb` | `/ai/...` routes |

## Installation

1. `Gemfile`: `gem "jwt", "~> 2.9"` then `bundle install`.
2. Copy the files into the CMS (merge `routes.rb`).
3. Copy `chat-widget/dist/pmij-chat-widget.min.js` (built by the `admin-frontend` image, also served at
   `https://<ai-host>/widget/pmij-chat-widget.min.js`) to `app/assets/javascripts/` (Sprockets) or
   `public/assets/` / your JS bundler's vendor directory.
4. Environment variables on the Rails servers:

   | Variable | Example |
   |---|---|
   | `PMIJ_AI_URL` | `http://pmij-ai-api.internal:8000` (internal network only) |
   | `PMIJ_AI_ASSERTION_SECRET` | same value as `RAILS_ASSERTION_SECRET` in the AI `.env` (≥ 32 chars) |
   | `PMIJ_AI_ASSERTION_ISSUER` | `pmij-rails-cms` (must equal `RAILS_ASSERTION_ISSUER`) |
   | `PMIJ_AI_AUDIENCE` | `pmij-ai` |

5. Layout: keep `<%= csrf_meta_tags %>` and `<%= yield :head %>` in `<head>`, then render the partial:
   ```erb
   <%= render "shared/pmij_chat", device_id: @device&.code, site_id: @site&.code %>
   ```
6. Adapt the authorization hooks:
   * `PmijAiTokenService#roles` / `#site_ids` — map your CMS roles and site scopes.
   * `AiChatController#page_context` — calls `current_user.can_view_device?(id)` etc. if defined;
     replace with Pundit/CanCanCan checks.

## Pod action buttons (KNX)

* The widget calls `POST /ai/pod-actions/:id/execute` with `{confirm: true}` and, for a button that
  covers several Pods, the ticked Pods (`pods: ["1A", "3B"]`). `AiChatController#execute_pod_action`
  forwards only those two fields. Rails checks the Pod ids against 1A–3B. The AI service accepts only
  Pods the button was offered for.
* Only users whose CMS role maps to an AI role with `pod:control` see the buttons. By default that is
  `support` (CMS `technician`/`support`) and `admin`. Map store staff who must not restart Pods to
  `operator` or `viewer`.
* The AI stack must run the `knx` profile with `KNX_MCP_ENABLED=true`; otherwise no buttons appear.

## Security model

* **Authentication**: existing Devise/session auth (`authenticate_user!`). The AI backend accepts the
  user only through the signed assertion (60 s lifetime, verified issuer/audience/expiry; max 5 min).
* **Site codes**: there is one location for now, **PMI-GINZA** (`SCENTXP_LOCATION`).
  * `PmijAiTokenService#site_ids` must send `PMI-GINZA` for users of the Ginza store, or `"*"` for all sites.
  * Rails users' sites are overwritten from this token at every sign-in.
  * A user whose sites do not include PMI-GINZA gets no ScentXP session data.
* **Authorization**: Rails checks page context against CMS permissions; the AI backend independently
  enforces roles/permissions and site filtering inside every MCP tool.
* **CSRF**: `protect_from_forgery with: :exception`; the widget sends `X-CSRF-Token` from the meta tag.
* **Downloads**: report files are streamed by `AiReportsController#download`; ownership is enforced by
  the AI backend (other users receive 404).
* **Path allowlist**: `PmijAiService::ALLOWED_PATHS` prevents proxying arbitrary backend endpoints
  (admin and internal APIs are not reachable through Rails).

## Turbo

* The widget is wrapped in `data-turbo-permanent`, so an open conversation survives Turbo Drive visits.
* Page context is published in `<meta name="pmij-context">`; the widget re-reads it on `turbo:load`.
* State (open/closed, conversation id) is kept in `sessionStorage`; `turbo:before-cache` saves it.
* The bundle registers the custom element only once (`customElements.get` guard), so repeated script
  evaluation by Turbo is harmless.

## Streaming (SSE) through Puma, Passenger and NGINX

`AiChatController#stream` uses `ActionController::Live`, which requires a threaded server.

* **Puma**: works out of the box (threads ≥ 2; each open stream occupies one thread for its duration —
  size `max_threads` accordingly, e.g. `threads 8, 16`).
* **Passenger**: disable response buffering for the stream route:
  ```nginx
  location /ai/chat/stream { passenger_enabled on; passenger_buffer_response off; }
  ```
  and use a threaded concurrency model (`passenger_concurrency_model thread; passenger_thread_count 16;`
  — Passenger Enterprise) or dedicate enough processes, as each stream holds one process in the
  default process model.
* **NGINX in front of Rails**:
  ```nginx
  location /ai/chat/stream {
      proxy_pass http://rails_upstream;
      proxy_http_version 1.1;
      proxy_set_header Connection "";
      proxy_buffering off;
      proxy_cache off;
      proxy_read_timeout 600s;
      gzip off;
  }
  ```
  The controller also sends `X-Accel-Buffering: no`.
* Middleware such as `Rack::Deflater` must skip `text/event-stream` responses.

## Checklist

- [ ] `PMIJ_AI_URL` reachable only from Rails servers (firewall / private network)
- [ ] Shared assertion secret ≥ 32 random bytes, stored in your secret manager
- [ ] Rails host added to `CORS_ALLOWED_ORIGINS` only if the widget calls the AI host directly (not needed with the gateway)
- [ ] Role and site mapping verified with a restricted test user
