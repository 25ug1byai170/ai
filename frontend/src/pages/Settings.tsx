// Settings: interface language, account information, change password, and (administrators
// only) user accounts. Members never see the administrator section.
import { useCallback, useEffect, useState } from "react";
import type { FormEvent } from "react";
import { useT } from "../i18n";
import { ApiError, changePassword, get, post } from "../services/api";
import type { Me } from "../services/api";
import { LanguageSelect, PASSWORD_MAX, PASSWORD_MIN } from "./Login";

interface UserRow {
  user_id: string;
  username: string;
  email: string;
  role: "admin" | "member";
  active: boolean;
  must_change_password: boolean;
  last_login_at: string | null;
}

function ChangePasswordForm() {
  const t = useT();
  const [current, setCurrent] = useState("");
  const [next, setNext] = useState("");
  const [confirm, setConfirm] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string>();
  const [done, setDone] = useState(false);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    if (busy) return;
    setDone(false);
    if (next.length < PASSWORD_MIN || next.length > PASSWORD_MAX) {
      setError(t("login.passwordRules", { min: PASSWORD_MIN, max: PASSWORD_MAX }));
      return;
    }
    if (next !== confirm) {
      setError(t("login.passwordMismatch"));
      return;
    }
    setBusy(true);
    setError(undefined);
    try {
      await changePassword(current, next);
      setCurrent(""); setNext(""); setConfirm("");
      setDone(true);
    } catch (err) {
      const status = err instanceof ApiError ? err.status : 0;
      setError(status === 403 ? t("login.wrongCurrentPassword")
        : status === 422 ? t("login.passwordRules", { min: PASSWORD_MIN, max: PASSWORD_MAX })
        : status === 0 ? t("login.networkError") : t("common.error"));
    } finally {
      setBusy(false);
    }
  };

  const field = (id: string, label: string, value: string, set: (v: string) => void, autoComplete: string) => (
    <div className="login-field">
      <label htmlFor={id}>{label}</label>
      <input id={id} type="password" value={value} autoComplete={autoComplete} required disabled={busy}
        maxLength={1024} onChange={(e) => set(e.target.value)} />
    </div>
  );

  return (
    <form className="col" onSubmit={submit} aria-label={t("login.changePasswordTitle")}>
      {field("st-current", t("login.currentPassword"), current, setCurrent, "current-password")}
      {field("st-new", t("login.newPassword"), next, setNext, "new-password")}
      {field("st-confirm", t("login.confirmPassword"), confirm, setConfirm, "new-password")}
      <p className="small muted" style={{ margin: 0 }}>{t("login.passwordRules", { min: PASSWORD_MIN, max: PASSWORD_MAX })}</p>
      {error && <div className="banner danger" role="alert">{error}</div>}
      {done && <div className="banner sim" role="status">{t("login.passwordChanged")}</div>}
      <div className="row">
        <button type="submit" className="primary" disabled={busy || !current || !next || !confirm} aria-busy={busy}>
          {busy ? t("login.changingPassword") : t("login.changePasswordTitle")}
        </button>
      </div>
    </form>
  );
}

function UserAdmin() {
  const t = useT();
  const [users, setUsers] = useState<UserRow[]>();
  const [error, setError] = useState<string>();
  const [created, setCreated] = useState<string>();
  const [form, setForm] = useState({ username: "", email: "", role: "member", password: "" });

  const load = useCallback(() => {
    get<UserRow[]>("/api/v1/auth/users").then(setUsers).catch(() => setError(t("common.error")));
  }, [t]);
  useEffect(load, [load]);

  const create = async (e: FormEvent) => {
    e.preventDefault();
    setError(undefined);
    setCreated(undefined);
    try {
      await post("/api/v1/auth/users", { ...form, must_change_password: true });
      setCreated(form.username);
      setForm({ username: "", email: "", role: "member", password: "" });
      load();
    } catch (err) {
      setError(err instanceof ApiError && err.status < 500 && err.status > 0 ? err.message : t("common.error"));
    }
  };
  const set = (k: keyof typeof form) => (e: { target: { value: string } }) => setForm((f) => ({ ...f, [k]: e.target.value }));

  return (
    <section className="card col" aria-label={t("settings.users")} data-testid="admin-users">
      <h2 style={{ margin: 0 }}>{t("settings.users")}</h2>
      {users && (
        <div className="table-wrap">
          <table>
            <thead>
              <tr><th>{t("settings.username")}</th><th>{t("settings.email")}</th><th>{t("settings.role")}</th>
                <th>{t("settings.active")}</th><th>{t("settings.lastLogin")}</th></tr>
            </thead>
            <tbody>
              {users.map((u) => (
                <tr key={u.user_id}>
                  <td>{u.username}</td><td className="small">{u.email}</td><td>{t(`roles.${u.role}`)}</td>
                  <td>{u.active ? t("common.yes") : t("common.no")}</td>
                  <td className="small mono">{u.last_login_at ? new Date(u.last_login_at).toLocaleString() : t("settings.never")}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      <form className="ev-filters" onSubmit={create}>
        <label className="login-field"><span>{t("settings.username")}</span>
          <input value={form.username} onChange={set("username")} required maxLength={64} autoComplete="off" /></label>
        <label className="login-field"><span>{t("settings.email")}</span>
          <input type="email" value={form.email} onChange={set("email")} required maxLength={254} autoComplete="off" /></label>
        <label className="login-field"><span>{t("settings.role")}</span>
          <select value={form.role} onChange={set("role")}>
            <option value="member">{t("roles.member")}</option>
            <option value="admin">{t("roles.admin")}</option>
          </select></label>
        <label className="login-field"><span>{t("settings.temporaryPassword")}</span>
          <input type="password" value={form.password} onChange={set("password")} required minLength={PASSWORD_MIN}
            maxLength={PASSWORD_MAX} autoComplete="new-password" /></label>
        <div className="row" style={{ alignSelf: "end" }}>
          <button type="submit" className="primary">{t("settings.createUser")}</button>
        </div>
      </form>
      {error && <div className="banner danger" role="alert">{error}</div>}
      {created && <div className="banner sim" role="status">{t("settings.userCreated", { username: created })}</div>}
    </section>
  );
}

export default function SettingsPage({ user }: { user: Me }) {
  const t = useT();
  return (
    <>
      <h1>{t("settings.title")}</h1>
      <div className="grid wide">
        <section className="card col" aria-label={t("settings.language")}>
          <h2 style={{ margin: 0 }}>{t("settings.language")}</h2>
          <p className="card-sub">{t("settings.languageHelp")}</p>
          <LanguageSelect />
        </section>
        <section className="card col" aria-label={t("settings.account")}>
          <h2 style={{ margin: 0 }}>{t("settings.account")}</h2>
          <dl className="kv">
            <dt>{t("settings.username")}</dt><dd data-testid="settings-username">{user.username}</dd>
            <dt>{t("settings.email")}</dt><dd>{user.email}</dd>
            <dt>{t("settings.role")}</dt><dd>{t(`roles.${user.role}`)}</dd>
          </dl>
        </section>
        <section className="card col" aria-label={t("login.changePasswordTitle")}>
          <h2 style={{ margin: 0 }}>{t("login.changePasswordTitle")}</h2>
          <ChangePasswordForm />
        </section>
      </div>
      {user.role === "admin" && <UserAdmin />}
    </>
  );
}
