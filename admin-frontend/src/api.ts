// --------------------------------------------------------------------------------------------
// FILE DEFINITION  (admin-frontend/src/api.ts)
//   Purpose   : Fetch client with bearer token, SSE stream parser, authorized downloads, request
//               ids and formatters.
//   Data flow : DF-1, DF-2, DF-6, DF-8
//   Input     : API responses
//   Output    : typed data / events
//   Used by   : all pages
//   See docs/data-flow.md for the diagrams of each flow.
// --------------------------------------------------------------------------------------------
/** Thin API client. The admin dashboard authenticates with a bearer token (local login) that lasts 2 days
 *  from the last user activity. It is kept in localStorage, so the session survives closing the browser and
 *  is shared by all tabs. */

const TOKEN_KEY = "pmij-admin-token";

export class ApiError extends Error {
  constructor(message: string, public status: number, public details?: unknown) {
    super(message);
  }
}

export const auth = {
  get token(): string | null {
    return localStorage.getItem(TOKEN_KEY);
  },
  set(token: string | null) {
    if (token) localStorage.setItem(TOKEN_KEY, token);
    else localStorage.removeItem(TOKEN_KEY);
  },
};

function headers(json = true): Record<string, string> {
  const h: Record<string, string> = {};
  if (json) h["Content-Type"] = "application/json";
  if (auth.token) h.Authorization = `Bearer ${auth.token}`;
  return h;
}

export async function api<T = any>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<T> {
  const { json, ...rest } = init;
  const isForm = rest.body instanceof FormData;
  const resp = await fetch(path, {
    ...rest,
    body: json !== undefined ? JSON.stringify(json) : rest.body,
    headers: { ...headers(!isForm), ...(rest.headers as Record<string, string> | undefined) },
  });
  if (resp.status === 401) {
    auth.set(null);
    window.dispatchEvent(new Event("pmij:logout"));
  }
  if (resp.status === 204) return undefined as T;
  const text = await resp.text().catch(() => "");
  let data: any = undefined;
  let parsed = true;
  if (text) {
    try { data = JSON.parse(text); } catch { parsed = false; }
  }
  if (!resp.ok) {
    const detail = data?.error?.details ? ` ${JSON.stringify(data.error.details)}` : "";
    throw new ApiError((data?.error?.message || `HTTP ${resp.status}`) + detail, resp.status, data?.error?.details);
  }
  // A 2xx that isn't JSON (e.g. an HTML page from a misrouted proxy) would otherwise reach pages as
  // `{}` and crash list rendering; surface it as an error instead.
  if (!parsed) throw new ApiError(`Unexpected non-JSON response (HTTP ${resp.status})`, resp.status);
  return data as T;
}

const RENEW_EVERY_MS = 60_000;
let lastRenewal = 0;

/** Restart the 2-day session period (at most one request per minute). */
async function renewSession(): Promise<void> {
  const current = auth.token;
  if (!current || Date.now() - lastRenewal < RENEW_EVERY_MS) return;
  lastRenewal = Date.now();
  try {
    const r = await api<{ access_token: string }>("/api/v1/auth/refresh", { method: "POST" });
    // Signed out, or signed in as someone else, while the request was running: keep that result.
    if (auth.token === current) auth.set(r.access_token);
  } catch {
    /* An expired session (401) is handled by api(); anything else is retried on later activity. */
  }
}

/** User id in a token, only to notice that another tab signed in or out (the API verifies tokens). */
function tokenUser(token: string | null): string | null {
  try {
    return token ? JSON.parse(atob(token.split(".")[1].replace(/-/g, "+").replace(/_/g, "/"))).sub : null;
  } catch {
    return null;
  }
}

/** Keep the session alive while the user is active. Background polling does not count as activity.
 *  Returns the cleanup function. */
export function watchSession(): () => void {
  const onActivity = () => void renewSession();
  const onStorage = (e: StorageEvent) => {
    // key is null when the whole storage was cleared. A renewal in another tab keeps the same user.
    if (e.key === null || (e.key === TOKEN_KEY && tokenUser(e.oldValue) !== tokenUser(e.newValue))) {
      window.location.reload();
    }
  };
  const events = ["pointerdown", "keydown", "wheel"] as const;
  events.forEach((name) => window.addEventListener(name, onActivity, { passive: true, capture: true }));
  window.addEventListener("storage", onStorage);
  onActivity(); // opening the dashboard is activity too
  return () => {
    events.forEach((name) => window.removeEventListener(name, onActivity, { capture: true }));
    window.removeEventListener("storage", onStorage);
  };
}

export async function download(url: string, filename: string): Promise<void> {
  const resp = await fetch(url, { headers: headers(false) });
  if (!resp.ok) throw new ApiError(`Download failed (HTTP ${resp.status})`, resp.status);
  const blob = await resp.blob();
  const a = document.createElement("a");
  a.href = URL.createObjectURL(blob);
  a.download = filename;
  a.click();
  setTimeout(() => URL.revokeObjectURL(a.href), 5000);
}

export interface StreamHandlers {
  onEvent: (event: string, data: any) => void;
  signal?: AbortSignal;
}

/** POST + Server-Sent Events over fetch (EventSource cannot send a body or auth header). */
export async function streamChat(body: unknown, { onEvent, signal }: StreamHandlers): Promise<void> {
  const resp = await fetch("/api/v1/chat/stream", { method: "POST", headers: headers(), body: JSON.stringify(body), signal });
  if (!resp.ok || !resp.body) {
    const data = await resp.json().catch(() => ({}));
    throw new ApiError(data?.error?.message || `HTTP ${resp.status}`, resp.status);
  }
  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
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
      if (ev && raw) {
        try {
          onEvent(ev, JSON.parse(raw));
        } catch {
          /* ignore malformed event */
        }
      }
    }
  }
}

/** Random request id. crypto.randomUUID() only exists in secure contexts (HTTPS/localhost);
 *  getRandomValues() works on plain-HTTP intranet hosts too. */
export function newRequestId(): string {
  const bytes = crypto.getRandomValues(new Uint8Array(16));
  return Array.from(bytes, (b) => b.toString(16).padStart(2, "0")).join("");
}

export const fmt = {
  date: (v?: string | null) => (v ? new Date(v).toLocaleString() : "—"),
  num: (v?: number | null, digits = 0) => (v === null || v === undefined ? "—" : v.toLocaleString(undefined, { maximumFractionDigits: digits })),
  bytes: (n: number) => (n > 1e6 ? `${(n / 1e6).toFixed(1)} MB` : `${Math.max(1, Math.round(n / 1e3))} KB`),
};
