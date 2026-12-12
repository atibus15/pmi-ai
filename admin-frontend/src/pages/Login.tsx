// --------------------------------------------------------------------------------------------
// FILE DEFINITION  (admin-frontend/src/pages/Login.tsx)
//   Purpose   : Local admin sign-in form.
//   Data flow : DF-1
//   Input     : email/password
//   Output    : access token in sessionStorage
//   Used by   : App.tsx
//   See docs/data-flow.md for the diagrams of each flow.
// --------------------------------------------------------------------------------------------
import { useState, type FormEvent } from "react";
import { api, auth } from "../api";

export default function Login({ onLogin }: { onLogin: () => void }) {
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    setError(null);
    try {
      const r = await api<{ access_token: string }>("/api/v1/auth/login", { method: "POST", json: { email, password } });
      auth.set(r.access_token);
      onLogin();
    } catch (err) {
      setError((err as Error).message.includes("Invalid") ? "Invalid email or password." : (err as Error).message);
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="grid min-h-screen place-items-center bg-navy p-4">
      <form onSubmit={submit} className="w-full max-w-sm rounded-2xl bg-white p-8 shadow-2xl" aria-label="Sign in">
        <div className="mb-6 flex items-center gap-3">
          <div className="grid h-11 w-11 place-items-center rounded-xl bg-brand text-lg font-bold text-white">AI</div>
          <div>
            <h1 className="text-lg font-semibold text-navy">PMIJ AI Administration</h1>
            <p className="text-xs text-slate-500">Support & Report Generator</p>
          </div>
        </div>
        {error && <div className="mb-4 rounded-lg bg-red-50 px-3 py-2 text-sm text-red-700" role="alert">{error}</div>}
        <label className="label" htmlFor="email">Email</label>
        <input id="email" className="input mb-4" type="email" autoComplete="username" value={email} onChange={(e) => setEmail(e.target.value)} required />
        <label className="label" htmlFor="password">Password</label>
        <input id="password" className="input mb-6" type="password" autoComplete="current-password" value={password} onChange={(e) => setPassword(e.target.value)} required />
        <button className="btn-primary w-full justify-center py-2" disabled={busy}>{busy ? "Signing in…" : "Sign in"}</button>
        <p className="mt-4 text-center text-xs text-slate-400">CMS users access the assistant through the Rails CMS.</p>
      </form>
    </div>
  );
}
