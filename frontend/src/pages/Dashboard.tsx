// Landing page after sign-in (Requirement 25.2): who is signed in, system and AI status,
// the last simulation, and the ten most recent events.
import { Link } from "react-router-dom";
import { Icon } from "../components/Icon";
import { useLanguage, useT } from "../i18n";
import { get, getActiveSimulation, listMlModels, listSimulations } from "../services/api";
import type { Me } from "../services/api";
import { usePoll } from "../services/usePoll";
import { useSystem } from "../state/SystemContext";
import { EventTable } from "./EventHistory";
import type { EventLogPage } from "./EventHistory";

export const TOTAL_LIMIT = 1000;

export default function DashboardPage({ user }: { user: Me }) {
  const t = useT();
  const { language } = useLanguage();
  const system = useSystem();
  const sims = usePoll(() => listSimulations({ limit: TOTAL_LIMIT }), 5000);
  const active = usePoll(() => getActiveSimulation(), 5000);
  const models = usePoll(() => listMlModels(), 10000);
  const events = usePoll(() => get<EventLogPage>("/api/v1/event-log?limit=10"), 5000);

  const s = system.data;
  const last = sims.data?.[0];
  const total = sims.data?.length ?? 0;
  const deployed = models.data?.find((m) => m.deployment_status === "active");
  const backendOk = !!s && !system.error;
  const estop = !!s?.control.estop;

  return (
    <>
      <div className="col" style={{ gap: 2 }}>
        <h1 style={{ margin: 0 }}>{t("dashboard.welcome", { username: user.username })}</h1>
        <p className="card-sub">{t("dashboard.subtitle")}</p>
      </div>

      <div className="row">
        <Link to="/simulation/new" className="btn-link big-start" data-testid="start-new-simulation">
          <Icon name="add" className="lg" />{t("dashboard.startNew")}
        </Link>
        {active.data?.active && (
          <Link to="/simulation/live" className="btn-link">
            {t("dashboard.activeSimulation", {
              id: active.data.active.display_id,
              status: t(`simulation.states.${active.data.active.status}`),
            })}
          </Link>
        )}
      </div>

      <div className="grid">
        <section className="card col" aria-label={t("dashboard.account")}>
          <h2 style={{ margin: 0 }}>{t("dashboard.account")}</h2>
          <dl className="kv">
            <dt>{t("settings.username")}</dt><dd data-testid="dash-user">{user.username}</dd>
            <dt>{t("settings.role")}</dt><dd>{t(`roles.${user.role}`)}</dd>
            <dt>{t("language.label")}</dt><dd data-testid="dash-language">{t(`language.${language}`)}</dd>
          </dl>
        </section>

        <section className="card col" aria-label={t("dashboard.systemStatus")}>
          <h2 style={{ margin: 0 }}>{t("dashboard.systemStatus")}</h2>
          <div className="row">
            <span className={`dot ${backendOk ? "success" : "error"}`} />
            <strong>{backendOk ? t("dashboard.backendOnline") : t("dashboard.backendOffline")}</strong>
          </div>
          {estop && <span className="badge red">{t("safety.emergencyStopActive")}</span>}
          {s?.control.state && <span className="small muted">{t("dashboard.controlState", { state: s.control.state })}</span>}
        </section>

        <section className="card col" aria-label={t("dashboard.aiModel")}>
          <h2 style={{ margin: 0 }}>{t("dashboard.aiModel")}</h2>
          <strong data-testid="dash-ai">
            {deployed ? t("dashboard.aiDeployed", { model: `${deployed.name} v${deployed.version}` }) : t("dashboard.aiNone")}
          </strong>
          {!!models.data && <span className="small muted">{t("dashboard.aiTrained", { count: models.data.length })}</span>}
          <Link to="/ai-model" className="small">{t("nav.aiModel")}</Link>
        </section>

        <section className="card col" aria-label={t("dashboard.lastSimulation")}>
          <h2 style={{ margin: 0 }}>{t("dashboard.lastSimulation")}</h2>
          {last ? (
            <>
              <strong className="mono" data-testid="dash-last-sim">{last.display_id}</strong>
              <span className="small muted">
                {t(`simulation.states.${last.status}`)}
                {last.started_at ? ` · ${new Date(last.started_at).toLocaleString()}` : ""}
              </span>
            </>
          ) : <span className="muted">{t("dashboard.noSimulations")}</span>}
          <span className="small" data-testid="dash-total">{t("dashboard.totalSimulations", { count: total })}</span>
        </section>
      </div>

      <section className="panel col" aria-label={t("dashboard.recentEvents")}>
        <div className="row">
          <h2 style={{ margin: 0 }}>{t("dashboard.recentEvents")}</h2>
          <span className="spacer" />
          <Link to="/event-history">{t("dashboard.viewAllEvents")}</Link>
        </div>
        <EventTable items={events.data?.items ?? []} />
      </section>

      <p className="small muted" data-testid="medical-notice">{t("app.notice")}</p>
    </>
  );
}
