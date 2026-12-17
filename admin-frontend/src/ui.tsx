// --------------------------------------------------------------------------------------------
// FILE DEFINITION  (admin-frontend/src/ui.tsx)
//   Purpose   : Shared UI components (cards, badges, tables helpers, modal, bars) and the useAsync
//               hook.
//   Data flow : DF-8
//   Input     : -
//   Output    : React components
//   Used by   : all pages
//   See docs/data-flow.md for the diagrams of each flow.
// --------------------------------------------------------------------------------------------
import { Component, useCallback, useEffect, useRef, useState, type ErrorInfo, type ReactNode } from "react";
import { renderMarkdown as renderMarkdownStrict } from "../../chat-widget/src/markdown";

/** Null-safe wrapper: stored messages (e.g. cancelled replies) can have null content. */
export const renderMarkdown = (source: string | null | undefined) => renderMarkdownStrict(source ?? "");

/**
 * Catches errors in a page so one failure doesn't unmount the whole app (blank screen).
 *
 * Deliberately NOT remounted per route (no `key`): an error thrown while the previous page is being
 * torn down must still find a mounted boundary. Instead `resetKey` (the pathname) clears the error
 * when the user navigates. `fullPage` is the last-resort boundary around the whole app in main.tsx.
 */
export class PageErrorBoundary extends Component<
  { children: ReactNode; resetKey?: string; fullPage?: boolean },
  { error: Error | null }
> {
  state = { error: null as Error | null };
  static getDerivedStateFromError(error: Error) {
    return { error };
  }
  componentDidCatch(error: Error, info: ErrorInfo) {
    console.error("Render error caught by boundary", error, info.componentStack);
  }
  componentDidUpdate(prev: { resetKey?: string }) {
    if (this.state.error && prev.resetKey !== this.props.resetKey) this.setState({ error: null });
  }
  render() {
    const { error } = this.state;
    if (!error) return this.props.children;
    return (
      <div className={this.props.fullPage ? "grid min-h-screen place-items-center p-6" : ""}>
        <div className="max-w-2xl rounded-lg border border-red-200 bg-red-50 p-4 text-sm text-red-700" role="alert">
          <p className="font-semibold">{this.props.fullPage ? "The dashboard hit an error." : "This page failed to render."}</p>
          <p className="mt-1 break-words font-mono text-xs">{error.name}: {error.message}</p>
          <div className="mt-3 flex gap-2">
            <button className="btn-secondary" onClick={() => this.setState({ error: null })}>Try again</button>
            {this.props.fullPage && <button className="btn-secondary" onClick={() => window.location.reload()}>Reload</button>}
          </div>
        </div>
      </div>
    );
  }
}

export function useAsync<T>(fn: () => Promise<T>, deps: unknown[] = []) {
  const [data, setData] = useState<T | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  // Only the latest request may write state: typing in a search box or switching a filter fires
  // overlapping requests, and an older response arriving last must not overwrite a newer one.
  const latest = useRef(0);
  const reload = useCallback(async () => {
    const seq = ++latest.current;
    setLoading(true);
    setError(null);
    try {
      const result = await fn();
      if (seq === latest.current) setData(result);
    } catch (e) {
      if (seq === latest.current) setError((e as Error).message);
    } finally {
      if (seq === latest.current) setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, deps);
  useEffect(() => {
    void reload();
    return () => {
      latest.current++; // ignore responses that arrive after unmount or a deps change
    };
  }, [reload]);
  return { data, error, loading, reload, setData };
}

/** Runs an async click handler and routes failures to an error setter instead of an unhandled rejection. */
export function attempt(fn: () => Promise<unknown>, onError: (message: string) => void) {
  return () => {
    fn().catch((e) => onError((e as Error).message));
  };
}

export function PageHeader({ title, subtitle, actions }: { title: string; subtitle?: string; actions?: ReactNode }) {
  return (
    <div className="mb-6 flex flex-wrap items-end justify-between gap-3">
      <div>
        <h1 className="text-2xl font-semibold text-navy">{title}</h1>
        {subtitle && <p className="mt-1 text-sm text-slate-500">{subtitle}</p>}
      </div>
      <div className="flex gap-2">{actions}</div>
    </div>
  );
}

export function ErrorBox({ error }: { error: string | null }) {
  if (!error) return null;
  return <div className="mb-4 rounded-lg border border-red-200 bg-red-50 px-4 py-2 text-sm text-red-700" role="alert">{error}</div>;
}

export function Notice({ text, onClose }: { text: string | null; onClose: () => void }) {
  if (!text) return null;
  return (
    <div className="mb-4 flex items-center justify-between rounded-lg border border-teal-200 bg-teal-50 px-4 py-2 text-sm text-teal-800" role="status">
      <span>{text}</span>
      <button className="text-teal-700" onClick={onClose} aria-label="Dismiss">×</button>
    </div>
  );
}

const BADGE: Record<string, string> = {
  ok: "bg-emerald-100 text-emerald-800", success: "bg-emerald-100 text-emerald-800", completed: "bg-emerald-100 text-emerald-800",
  indexed: "bg-emerald-100 text-emerald-800", complete: "bg-emerald-100 text-emerald-800", online: "bg-emerald-100 text-emerald-800",
  running: "bg-sky-100 text-sky-800", queued: "bg-slate-100 text-slate-700", pending: "bg-slate-100 text-slate-700",
  indexing: "bg-sky-100 text-sky-800", degraded: "bg-amber-100 text-amber-800", cancelled: "bg-amber-100 text-amber-800",
  error: "bg-red-100 text-red-800", failed: "bg-red-100 text-red-800", denied: "bg-red-100 text-red-800",
  timeout: "bg-red-100 text-red-800", invalid: "bg-red-100 text-red-800", flagged: "bg-red-100 text-red-800",
  failure: "bg-red-100 text-red-800", rejected: "bg-red-100 text-red-800",
  open: "bg-sky-100 text-sky-800", linked: "bg-emerald-100 text-emerald-800", closed: "bg-emerald-100 text-emerald-800", off: "bg-slate-100 text-slate-500",
  incident: "bg-red-100 text-red-800", likely_incident: "bg-amber-100 text-amber-800", P1: "bg-red-100 text-red-800",
  P2: "bg-amber-100 text-amber-800",
};

export function Badge({ value }: { value?: string | null }) {
  const v = value ?? "—";
  return <span className={`inline-block rounded-full px-2 py-0.5 text-xs font-semibold ${BADGE[v] ?? "bg-slate-100 text-slate-700"}`}>{v}</span>;
}

export function Stat({ label, value, hint }: { label: string; value: ReactNode; hint?: string }) {
  return (
    <div className="card border-l-4 border-l-brand">
      <div className="text-xs font-semibold uppercase tracking-wide text-slate-500">{label}</div>
      <div className="mt-1 text-2xl font-semibold text-navy">{value}</div>
      {hint && <div className="mt-1 text-xs text-slate-500">{hint}</div>}
    </div>
  );
}

export function Empty({ text }: { text: string }) {
  return <div className="py-8 text-center text-sm text-slate-500">{text}</div>;
}

export function Json({ value }: { value: unknown }) {
  return <pre className="max-h-96 overflow-auto rounded-lg bg-slate-900 p-3 text-xs text-slate-100">{JSON.stringify(value, null, 2)}</pre>;
}

export function Modal({ title, onClose, children }: { title: string; onClose: () => void; children: ReactNode }) {
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => e.key === "Escape" && onClose();
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);
  return (
    <div className="fixed inset-0 z-50 flex items-start justify-center overflow-y-auto bg-slate-900/40 p-6" role="dialog" aria-modal="true" aria-label={title}>
      <div className="w-full max-w-3xl rounded-xl bg-white shadow-xl">
        <div className="flex items-center justify-between border-b border-slate-200 px-5 py-3">
          <h2 className="font-semibold text-navy">{title}</h2>
          <button className="text-xl text-slate-400 hover:text-slate-700" onClick={onClose} aria-label="Close">×</button>
        </div>
        <div className="p-5">{children}</div>
      </div>
    </div>
  );
}

export function Bar({ value, max, label }: { value: number; max: number; label?: string }) {
  const pct = max > 0 ? Math.max(2, (value / max) * 100) : 0;
  return (
    <div className="flex items-center gap-2" title={label}>
      <div className="h-2 flex-1 overflow-hidden rounded bg-slate-100">
        <div className="h-full rounded bg-brand" style={{ width: `${pct}%` }} />
      </div>
      <span className="w-20 text-right text-xs tabular-nums text-slate-600">{value.toLocaleString()}</span>
    </div>
  );
}
