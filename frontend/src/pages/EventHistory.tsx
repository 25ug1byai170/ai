// Event History: simulation list + filtered, paged Event_Log timeline + CSV export
// (Requirements 24.1-24.5). Descriptions are rendered from description_key + params in the
// active language; timestamps use the browser's local time zone.
import { useCallback, useEffect, useRef, useState } from "react";
import type { FormEvent } from "react";
import { useLanguage, useT } from "../i18n";
import type { TFunction } from "../i18n";
import { ApiError, get, listSimulations } from "../services/api";
import type { SimulationRecord } from "../services/api";

export const EVENT_CATEGORIES = [
  "authentication", "user_activity", "simulation", "sensor", "parameter_adjustment",
  "ai_training", "ai_prediction", "feedback_control", "safety", "system_error",
] as const;
export const EVENT_SEVERITIES = ["info", "warning", "error", "critical"] as const;
export const PAGE_SIZE = 100;

export interface EventLogItem {
  id: number | string;
  timestamp: string;
  actor: { type: string; user_id: string | null; username: string | null };
  simulation_id: string | null;
  simulation_display_id: string | null;
  category: string;
  severity: string;
  description_key: string;
  params: Record<string, unknown> | null;
  previous_value: string | null;
  new_value: string | null;
  result: string | null;
}

export interface EventLogPage { items: EventLogItem[]; next_cursor: string | null; limit?: number }

export interface EventFilters {
  from: string;
  to: string;
  users: string[];
  categories: string[];
  severities: string[];
  simulation: string;
  q: string;
}

export const EMPTY_FILTERS: EventFilters = { from: "", to: "", users: [], categories: [], severities: [], simulation: "", q: "" };

/** `datetime-local` text (local time) -> ISO instant; empty or invalid -> "". */
function toIso(local: string): string {
  if (!local) return "";
  const d = new Date(local);
  return Number.isNaN(d.getTime()) ? "" : d.toISOString();
}

/** Query string for the list and export endpoints (repeatable user/category/severity). */
export function buildEventQuery(f: EventFilters, extra: Record<string, string | number | undefined> = {}): string {
  const p = new URLSearchParams();
  const from = toIso(f.from);
  const to = toIso(f.to);
  if (from) p.set("from", from);
  if (to) p.set("to", to);
  f.users.forEach((u) => p.append("user", u));
  f.categories.forEach((c) => p.append("category", c));
  f.severities.forEach((s) => p.append("severity", s));
  if (f.simulation) p.set("simulation", f.simulation);
  if (f.q.trim()) p.set("q", f.q.trim());
  Object.entries(extra).forEach(([k, v]) => v !== undefined && v !== "" && p.set(k, String(v)));
  return p.toString();
}

function tr(t: TFunction, key: string, fallback: string): string {
  const text = t(key);
  return text === key ? fallback : text;
}

function paramText(v: unknown): string | number {
  if (typeof v === "string" || typeof v === "number") return v;
  if (v === null || v === undefined) return "";
  return typeof v === "object" ? JSON.stringify(v) : String(v);
}

/** Localized description; falls back to the raw key when no translation exists. */
export function describeEvent(t: TFunction, item: Pick<EventLogItem, "description_key" | "params">): string {
  const params: Record<string, string | number> = {};
  Object.entries(item.params ?? {}).forEach(([k, v]) => { params[k] = paramText(v); });
  return t(item.description_key, params);
}

function severityClass(s: string): string {
  return s === "critical" || s === "error" ? "red" : s === "warning" ? "amber" : "grey";
}

export function EventTable({ items }: { items: EventLogItem[] }) {
  const t = useT();
  if (!items.length) return <div className="empty">{t("eventLog.empty")}</div>;
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>{t("eventLog.timestamp")}</th><th>{t("eventLog.severity")}</th><th>{t("eventLog.category")}</th>
            <th>{t("eventLog.actor")}</th><th>{t("eventLog.description")}</th><th>{t("eventLog.result")}</th>
          </tr>
        </thead>
        <tbody>
          {items.map((e) => (
            <tr key={e.id} data-severity={e.severity} className={`ev-row sev-${e.severity}`}>
              <td className="small mono">{new Date(e.timestamp).toLocaleString()}</td>
              <td><span className={`badge ${severityClass(e.severity)}`}>{tr(t, `eventLog.severities.${e.severity}`, e.severity)}</span></td>
              <td className="small">{tr(t, `eventLog.categories.${e.category}`, e.category)}</td>
              <td className="small">{e.actor.username ?? tr(t, `eventLog.actorTypes.${e.actor.type}`, e.actor.type)}</td>
              <td>
                {describeEvent(t, e)}
                {e.simulation_display_id && <div className="small muted mono">{e.simulation_display_id}</div>}
                {(e.previous_value || e.new_value) && (
                  <div className="small muted">{e.previous_value ?? "—"} → {e.new_value ?? "—"}</div>
                )}
              </td>
              <td className="small">{e.result ?? ""}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

type SimRow = SimulationRecord & { event_count?: number };

function SimulationList({ selected, onSelect }: { selected: string; onSelect: (displayId: string) => void }) {
  const t = useT();
  const [search, setSearch] = useState("");
  const [rows, setRows] = useState<SimRow[]>();
  const [error, setError] = useState(false);
  useEffect(() => {
    let live = true;
    listSimulations({ q: search.trim() || undefined, limit: 100 })
      .then((r) => { if (live) { setRows(r as SimRow[]); setError(false); } })
      .catch(() => live && setError(true));
    return () => { live = false; };
  }, [search]);
  return (
    <section className="panel col" aria-label={t("eventLog.simulationsTitle")}>
      <div className="row">
        <h2 style={{ margin: 0 }}>{t("eventLog.simulationsTitle")}</h2>
        <span className="spacer" />
        <input type="search" value={search} onChange={(e) => setSearch(e.target.value)} maxLength={24}
          placeholder={t("eventLog.simulationSearch")} aria-label={t("eventLog.simulationSearch")} />
      </div>
      {error && <div className="banner danger" role="alert">{t("eventLog.loadFailed")}</div>}
      {rows && !rows.length && <div className="empty">{t("eventLog.noSimulations")}</div>}
      {!!rows?.length && (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>{t("eventLog.simId")}</th><th>{t("simulation.owner")}</th><th>{t("live.state")}</th>
                <th>{t("simulation.startedAt")}</th><th>{t("simulation.endedAt")}</th><th>{t("simulation.reason")}</th>
                <th>{t("eventLog.eventCount")}</th>
              </tr>
            </thead>
            <tbody>
              {rows.map((s) => (
                <tr key={s.id} className={s.display_id === selected ? "selected" : ""} aria-selected={s.display_id === selected}>
                  <td>
                    <button type="button" className="link mono" onClick={() => onSelect(s.display_id === selected ? "" : s.display_id)}
                      aria-pressed={s.display_id === selected}>{s.display_id}</button>
                  </td>
                  <td className="small">{s.owner_username ?? ""}</td>
                  <td className="small">{tr(t, `simulation.states.${s.status}`, s.status)}</td>
                  <td className="small mono">{s.started_at ? new Date(s.started_at).toLocaleString() : "—"}</td>
                  <td className="small mono">{s.ended_at ? new Date(s.ended_at).toLocaleString() : "—"}</td>
                  <td className="small">{s.termination_reason ?? ""}</td>
                  <td className="small">{s.event_count ?? 0}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </section>
  );
}

function toggle(list: string[], value: string): string[] {
  return list.includes(value) ? list.filter((x) => x !== value) : [...list, value];
}

export default function EventHistoryPage() {
  const t = useT();
  const { language } = useLanguage();
  const [filters, setFilters] = useState<EventFilters>(EMPTY_FILTERS);
  const [qDraft, setQDraft] = useState("");
  const [userDraft, setUserDraft] = useState("");
  const [items, setItems] = useState<EventLogItem[]>([]);
  const [cursor, setCursor] = useState<string | null>(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string>();
  const [exporting, setExporting] = useState(false);
  const request = useRef(0);
  const query = buildEventQuery(filters);

  const load = useCallback(async (after: string | null) => {
    const id = ++request.current;
    setLoading(true);
    setError(undefined);
    try {
      const page = await get<EventLogPage>(`/api/v1/event-log?${buildEventQuery(filters, { limit: PAGE_SIZE, cursor: after ?? undefined })}`);
      if (id !== request.current) return;
      setItems((prev) => (after ? [...prev, ...page.items] : page.items));
      setCursor(page.next_cursor ?? null);
    } catch (e) {
      if (id !== request.current) return;
      setError(e instanceof ApiError && e.status === 422 ? e.message : t("eventLog.loadFailed"));
    } finally {
      if (id === request.current) setLoading(false);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query, t]);

  // Reload from the first page whenever the filters change.
  useEffect(() => {
    setItems([]);
    setCursor(null);
    load(null);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [query]);

  const patch = (p: Partial<EventFilters>) => setFilters((f) => ({ ...f, ...p }));
  const submitText = (e: FormEvent) => {
    e.preventDefault();
    patch({ q: qDraft, users: userDraft.split(",").map((u) => u.trim()).filter(Boolean) });
  };
  const clear = () => { setFilters(EMPTY_FILTERS); setQDraft(""); setUserDraft(""); };
  const aiOnly = filters.categories.length === 1 && filters.categories[0] === "ai_training";

  const exportCsv = async () => {
    setExporting(true);
    setError(undefined);
    try {
      const r = await fetch(`/api/v1/event-log/export.csv?${buildEventQuery(filters, { lang: language })}`, { credentials: "include" });
      if (!r.ok) throw new Error(String(r.status));
      const blob = await r.blob();
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      const match = /filename="?([^";]+)"?/.exec(r.headers.get("Content-Disposition") ?? "");
      a.href = url;
      a.download = match?.[1] ?? "event-log.csv";
      document.body.appendChild(a);
      a.click();
      a.remove();
      URL.revokeObjectURL(url);
    } catch {
      setError(t("eventLog.exportFailed"));
    } finally {
      setExporting(false);
    }
  };

  return (
    <>
      <h1>{t("eventLog.title")}</h1>
      <SimulationList selected={filters.simulation} onSelect={(simulation) => patch({ simulation })} />
      <section className="panel col" aria-label={t("eventLog.filters")}>
        <div className="row">
          <h2 style={{ margin: 0 }}>
            {filters.simulation ? t("eventLog.timelineOf", { id: filters.simulation }) : t("eventLog.allEvents")}
          </h2>
          <span className="spacer" />
          {filters.simulation && <button type="button" onClick={() => patch({ simulation: "" })}>{t("eventLog.clearSelection")}</button>}
          <button type="button" aria-pressed={aiOnly} className={aiOnly ? "primary" : ""}
            onClick={() => patch({ categories: aiOnly ? [] : ["ai_training"] })}>{t("eventLog.aiTrainingHistory")}</button>
          <button type="button" onClick={exportCsv} disabled={exporting}>{t("eventLog.exportCsv")}</button>
        </div>
        <form className="ev-filters" onSubmit={submitText}>
          <label className="login-field">
            <span>{t("eventLog.from")}</span>
            <input type="datetime-local" value={filters.from} onChange={(e) => patch({ from: e.target.value })} />
          </label>
          <label className="login-field">
            <span>{t("eventLog.to")}</span>
            <input type="datetime-local" value={filters.to} onChange={(e) => patch({ to: e.target.value })} />
          </label>
          <label className="login-field">
            <span>{t("eventLog.users")}</span>
            <input type="text" value={userDraft} onChange={(e) => setUserDraft(e.target.value)} placeholder={t("eventLog.usersHint")} />
          </label>
          <label className="login-field">
            <span>{t("eventLog.searchLabel")}</span>
            <input type="search" value={qDraft} onChange={(e) => setQDraft(e.target.value)} maxLength={100}
              placeholder={t("eventLog.searchPlaceholder")} />
          </label>
          <div className="row" style={{ alignSelf: "end" }}>
            <button type="submit" className="primary">{t("common.search")}</button>
            <button type="button" onClick={clear}>{t("eventLog.clearFilters")}</button>
          </div>
        </form>
        <fieldset className="ev-checks">
          <legend className="small muted">{t("eventLog.category")}</legend>
          {EVENT_CATEGORIES.map((c) => (
            <label key={c} className="row small">
              <input type="checkbox" checked={filters.categories.includes(c)}
                onChange={() => patch({ categories: toggle(filters.categories, c) })} />
              {t(`eventLog.categories.${c}`)}
            </label>
          ))}
        </fieldset>
        <fieldset className="ev-checks">
          <legend className="small muted">{t("eventLog.severity")}</legend>
          {EVENT_SEVERITIES.map((s) => (
            <label key={s} className="row small">
              <input type="checkbox" checked={filters.severities.includes(s)}
                onChange={() => patch({ severities: toggle(filters.severities, s) })} />
              {t(`eventLog.severities.${s}`)}
            </label>
          ))}
        </fieldset>
        {error && <div className="banner danger" role="alert">{error}</div>}
        <EventTable items={items} />
        {loading && <div className="empty" role="status">{t("common.loading")}</div>}
        {cursor && !loading && (
          <button type="button" onClick={() => load(cursor)} style={{ alignSelf: "center" }}>{t("eventLog.loadMore")}</button>
        )}
      </section>
    </>
  );
}
