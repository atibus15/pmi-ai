// --------------------------------------------------------------------------------------------
// FILE DEFINITION  (admin-frontend/src/pages/Users.tsx)
//   Purpose   : User management (roles, sites, status, passwords) and role-permission editing.
//   Data flow : DF-1, DF-8
//   Input     : user edits
//   Output    : saved users/roles
//   Used by   : App.tsx
//   See docs/data-flow.md for the diagrams of each flow.
// --------------------------------------------------------------------------------------------
import { useState } from "react";
import { api, fmt } from "../api";
import { Badge, ErrorBox, Modal, Notice, PageHeader, useAsync } from "../ui";

export function UsersPage() {
  const [q, setQ] = useState("");
  const users = useAsync(() => api<any[]>(`/api/v1/admin/users${q ? `?q=${encodeURIComponent(q)}` : ""}`), [q]);
  const roles = useAsync(() => api("/api/v1/admin/roles"));
  const [form, setForm] = useState<any | null>(null);
  const [roleEdit, setRoleEdit] = useState<any | null>(null);
  const [err, setErr] = useState<string | null>(null);
  const [notice, setNotice] = useState<string | null>(null);

  const save = async () => {
    setErr(null);
    const body: any = { display_name: form.display_name, roles: form.roles, site_ids: form.sites.split(",").map((s: string) => s.trim()).filter(Boolean),
      all_sites: form.all_sites, is_active: form.is_active };
    if (form.password) body.password = form.password;
    try {
      if (form.id) await api(`/api/v1/admin/users/${form.id}`, { method: "PATCH", json: body });
      else await api("/api/v1/admin/users", { method: "POST", json: { ...body, email: form.email } });
      setForm(null);
      setNotice("User saved.");
      void users.reload();
    } catch (ex) { setErr((ex as Error).message); }
  };

  const saveRole = async () => {
    try {
      await api(`/api/v1/admin/roles/${roleEdit.name}`, { method: "PUT", json: { permissions: roleEdit.permissions } });
      setRoleEdit(null);
      void roles.reload();
    } catch (ex) { setErr((ex as Error).message); }
  };

  const allRoles: any[] = roles.data?.roles ?? [];
  return (
    <>
      <PageHeader title="Users & roles" subtitle="Role-based permissions and site-level access. Rails users are synchronised from signed user assertions."
        actions={<button className="btn-primary" onClick={() => setForm({ email: "", display_name: "", password: "", roles: ["viewer"], sites: "", all_sites: false, is_active: true })}>Add local user</button>} />
      <ErrorBox error={users.error || err} />
      <Notice text={notice} onClose={() => setNotice(null)} />
      <input className="input mb-3 max-w-xs" placeholder="Search users…" value={q} onChange={(e) => setQ(e.target.value)} aria-label="Search users" />
      <div className="card mb-8 overflow-x-auto p-0">
        <table className="table">
          <thead><tr><th>User</th><th>Source</th><th>Roles</th><th>Sites</th><th>Status</th><th>Last login</th><th /></tr></thead>
          <tbody>{(users.data ?? []).map((u) => (
            <tr key={u.id}>
              <td><div className="font-medium">{u.display_name || u.email}</div><div className="text-xs text-slate-500">{u.email}</div></td>
              <td><Badge value={u.auth_source} /></td>
              <td className="text-xs">{u.roles.join(", ")}</td>
              <td className="text-xs">{u.all_sites || u.roles.includes("admin") ? "All sites" : u.site_ids.join(", ") || "None"}</td>
              <td><Badge value={u.is_active ? "active" : "disabled"} /></td>
              <td className="text-xs">{fmt.date(u.last_login_at)}</td>
              <td><button className="text-xs text-brand hover:underline" onClick={() => setForm({ ...u, password: "", sites: u.site_ids.join(", ") })}>Edit</button></td>
            </tr>
          ))}</tbody>
        </table>
      </div>
      <h2 className="mb-2 font-semibold text-navy">Roles & permissions</h2>
      <div className="grid gap-4 md:grid-cols-2">
        {allRoles.map((r) => (
          <div key={r.id} className="card">
            <div className="mb-1 flex items-center justify-between"><b className="text-navy">{r.name}</b>{r.name !== "admin" && <button className="text-xs text-brand hover:underline" onClick={() => setRoleEdit({ ...r })}>Edit</button>}</div>
            <p className="mb-2 text-xs text-slate-500">{r.description}</p>
            <div className="flex flex-wrap gap-1">{r.permissions.map((p: string) => <span key={p} className="rounded bg-teal-50 px-1.5 py-0.5 font-mono text-[11px] text-teal-800">{p}</span>)}</div>
          </div>
        ))}
      </div>
      {form && (
        <Modal title={form.id ? `Edit ${form.email}` : "Add local user"} onClose={() => setForm(null)}>
          <ErrorBox error={err} />
          <div className="grid gap-3 sm:grid-cols-2">
            {!form.id && <div><label className="label" htmlFor="uemail">Email</label><input id="uemail" className="input" value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })} /></div>}
            <div><label className="label" htmlFor="uname">Display name</label><input id="uname" className="input" value={form.display_name} onChange={(e) => setForm({ ...form, display_name: e.target.value })} /></div>
            {(form.auth_source ?? "local") === "local" && <div><label className="label" htmlFor="upw">{form.id ? "New password (optional)" : "Password"}</label><input id="upw" type="password" className="input" value={form.password} onChange={(e) => setForm({ ...form, password: e.target.value })} /></div>}
            <div><label className="label" htmlFor="usites">Site IDs (comma separated)</label><input id="usites" className="input" value={form.sites} onChange={(e) => setForm({ ...form, sites: e.target.value })} /></div>
            <fieldset className="sm:col-span-2"><legend className="label">Roles</legend>
              <div className="flex flex-wrap gap-3 text-sm">{allRoles.map((r) => (
                <label key={r.name} className="flex items-center gap-1"><input type="checkbox" checked={form.roles.includes(r.name)} onChange={(e) => setForm({ ...form, roles: e.target.checked ? [...form.roles, r.name] : form.roles.filter((x: string) => x !== r.name) })} />{r.name}</label>
              ))}</div>
            </fieldset>
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={form.all_sites} onChange={(e) => setForm({ ...form, all_sites: e.target.checked })} /> Access to all sites</label>
            <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={form.is_active} onChange={(e) => setForm({ ...form, is_active: e.target.checked })} /> Active</label>
          </div>
          {form.auth_source === "rails" && <p className="mt-3 text-xs text-amber-700">Rails users are re-synchronised from the CMS on their next request; edits here are temporary.</p>}
          <div className="mt-4 flex justify-end gap-2"><button className="btn-secondary" onClick={() => setForm(null)}>Cancel</button><button className="btn-primary" onClick={() => void save()}>Save</button></div>
        </Modal>
      )}
      {roleEdit && (
        <Modal title={`Role: ${roleEdit.name}`} onClose={() => setRoleEdit(null)}>
          <div className="grid gap-2 sm:grid-cols-2">
            {(roles.data?.permissions ?? []).map((p: any) => (
              <label key={p.code} className="flex items-start gap-2 text-sm">
                <input type="checkbox" className="mt-1" checked={roleEdit.permissions.includes(p.code)}
                  onChange={(e) => setRoleEdit({ ...roleEdit, permissions: e.target.checked ? [...roleEdit.permissions, p.code] : roleEdit.permissions.filter((x: string) => x !== p.code) })} />
                <span><span className="font-mono text-xs">{p.code}</span><br /><span className="text-xs text-slate-500">{p.description}</span></span>
              </label>
            ))}
          </div>
          <div className="mt-4 flex justify-end gap-2"><button className="btn-secondary" onClick={() => setRoleEdit(null)}>Cancel</button><button className="btn-primary" onClick={() => void saveRole()}>Save</button></div>
        </Modal>
      )}
    </>
  );
}
