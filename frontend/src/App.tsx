import { useCallback, useEffect, useRef, useState } from "react";
import { Navigate, NavLink, Route, Routes } from "react-router-dom";
import { EmergencyStopButton } from "./components/EmergencyStop";
import { Icon, type IconName } from "./components/Icon";
import { ErrorBox } from "./components/States";
import { isLanguage, useLanguage, useT } from "./i18n";
import type { Language } from "./i18n";
import { deviceTone, loopChip, shortAge, ageSeconds } from "./monitor/status";
import LoginPage, { ChangePasswordPage } from "./pages/Login";
import AnalyticsPage from "./pages/Analytics";
import ConfigPage from "./pages/Config";
import ControlPage from "./pages/Control";
import DashboardPage from "./pages/Dashboard";
import EventHistoryPage from "./pages/EventHistory";
import EventsPage from "./pages/Events";
import LiveMonitoringPage from "./pages/LiveMonitoring";
import MonitorPage from "./pages/Monitor";
import NewSimulationPage from "./pages/NewSimulation";
import OverviewPage from "./pages/Overview";
import SensorsPage from "./pages/Sensors";
import SettingsPage from "./pages/Settings";
import SimulatorPage from "./pages/Simulator";
import TrainingPage from "./pages/Training";
import TrendsPage from "./pages/Trends";
import { ApiError, get, getMe, getPreferences, logout, onUnauthorized, post, savePreferences } from "./services/api";
import type { Me } from "./services/api";
import { usePoll } from "./services/usePoll";
import { SystemContext } from "./state/SystemContext";
import type { ProfileInfo, SystemStatus } from "./types";

/** The seven top-level entries (Requirement 25.1): six pages plus Logout (rendered as a button). */
const NAV: [string, string, IconName][] = [
  ["/", "nav.dashboard", "dashboard"],
  ["/simulation/new", "nav.newSimulation", "add"],
  ["/simulation/live", "nav.liveMonitoring", "show_chart"],
  ["/ai-model", "nav.aiModel", "model_training"],
  ["/event-history", "nav.eventHistory", "receipt_long"],
  ["/settings", "nav.settings", "settings"],
];

/** Pre-existing pages kept reachable as tabs under the page that now holds them. */
const LIVE_TABS: [string, string][] = [
  ["/simulation/live", "tabs.live"],
  ["/simulation/live/monitor", "tabs.monitor"],
  ["/simulation/live/simulator", "tabs.simulator"],
  ["/simulation/live/sensors", "tabs.sensors"],
  ["/simulation/live/trends", "tabs.trends"],
  ["/simulation/live/analytics", "tabs.analytics"],
  ["/simulation/live/control", "tabs.control"],
];
const AI_TABS: [string, string][] = [["/ai-model", "tabs.aiOverview"], ["/ai-model/training", "tabs.training"]];
const EVENT_TABS: [string, string][] = [["/event-history", "tabs.history"], ["/event-history/alerts", "tabs.alerts"]];
const SETTINGS_TABS: [string, string][] = [
  ["/settings", "tabs.preferences"], ["/settings/config", "tabs.config"], ["/settings/health", "tabs.health"],
];

/** Old routes -> the page or tab that now holds the feature. */
export const LEGACY_REDIRECTS: [string, string][] = [
  ["/monitor", "/simulation/live/monitor"],
  ["/simulator", "/simulation/live/simulator"],
  ["/sensors", "/simulation/live/sensors"],
  ["/trends", "/simulation/live/trends"],
  ["/analytics", "/simulation/live/analytics"],
  ["/control", "/simulation/live/control"],
  ["/training", "/ai-model/training"],
  ["/config", "/settings/config"],
  ["/overview", "/settings/health"],
  ["/events", "/event-history/alerts"],
];

function SubTabs({ items }: { items: [string, string][] }) {
  const t = useT();
  return (
    <nav className="tabs" aria-label={t("nav.sections")}>
      {items.map(([to, key]) => <NavLink key={to} to={to} end>{t(key)}</NavLink>)}
    </nav>
  );
}

function AiModelShell() {
  const t = useT();
  return (
    <>
      <h1>{t("nav.aiModel")}</h1>
      <SubTabs items={AI_TABS} />
      <Routes>
        {/* The AI transparency page replaces this placeholder (task 17). */}
        <Route index element={<div className="panel empty" data-testid="ai-model-placeholder">{t("aiModel.placeholder")}</div>} />
        <Route path="training" element={<TrainingPage />} />
        <Route path="*" element={<Navigate to="/ai-model" replace />} />
      </Routes>
    </>
  );
}
export function ProfilePills({ s, onDone }: { s: SystemStatus; onDone: () => void }) {
  const [error, setError] = useState<string>();
  const active = s.profile;
  const list: ProfileInfo[] = [...(s.profile_presets ?? [])];
  if (active && !list.some((p) => p.profile_id === active.profile_id)) list.unshift(active);
  if (!list.length) return null;
  const select = async (p: ProfileInfo) => {
    if (p.profile_id === active?.profile_id) return;
    if (!window.confirm(`Switch the active experiment profile to "${p.name}"? Open proposals are cancelled and the change is recorded in the audit log.`)) return;
    setError(undefined);
    try { await post("/api/v1/config/profile", { profile_id: p.profile_id }); }
    catch (e) { setError((e as ApiError).message); }
    onDone();
  };
  return (
    <div className="col" style={{ gap: 2, alignItems: "center" }}>
      <nav aria-label="Experiment profiles" className="pills">
        {list.map((p) => (
          <button key={p.profile_id} type="button" className={`pill ${p.profile_id === active?.profile_id ? "active" : ""}`}
            aria-pressed={p.profile_id === active?.profile_id} disabled={list.length === 1} onClick={() => select(p)}>
            {p.name}
          </button>
        ))}
      </nav>
      {error && <span className="error small">{error}</span>}
    </div>
  );
}

function HeaderStatus({ s }: { s?: SystemStatus }) {
  const device = s ? Object.values(s.devices)[0] : undefined;
  const age = ageSeconds(device?.last_seen_at, s?.server_time);
  const tone = deviceTone(device);
  const loop = loopChip(s?.control);
  return (
    <div className="header-status">
      {device && (
        <span className="chip neutral" role="status" aria-label={`${device.display_name} ${device.status}`} title={device.display_name}>
          <span className={`dot ${tone}`} />
          <span className="mono">{device.simulated ? "VIRTUAL " : ""}MCU {device.status === "never_seen" ? "never seen" : `${shortAge(age)} ago`}</span>
        </span>
      )}
      <span className={`chip ${loop.tone}`} role="status" data-testid="loop-chip"><span className={`dot ${loop.tone}`} />{loop.text}</span>
    </div>
  );
}

type AuthState =
  | { status: "checking" }
  | { status: "signed_out"; message?: string }
  | { status: "signed_in"; user: Me };

/** Sync the interface language with the signed-in user's stored preference (Req 7.3).
 *
 * On sign-in the stored language wins over the login-screen choice; when the user has no
 * stored preference the current (login-screen) language is saved. Afterwards every change
 * of language is saved. Only the language is synced: units, identifiers and stored values
 * never depend on it (Req 8.1, 8.2).
 */
export function usePreferenceSync(userId: string | null) {
  const { language, setLanguage } = useLanguage();
  const latest = useRef(language);
  latest.current = language;
  const [syncedFor, setSyncedFor] = useState<string | null>(null);
  const saved = useRef<Language | null>(null);

  useEffect(() => {
    setSyncedFor(null);
    saved.current = null;
    if (!userId) return;
    let live = true;
    getPreferences()
      .then((prefs) => {
        if (!live) return;
        if (isLanguage(prefs.language)) {
          saved.current = prefs.language;
          setLanguage(prefs.language);
        } else {
          saved.current = latest.current;
          savePreferences({ language: latest.current }).catch(() => undefined);
        }
      })
      .catch(() => {
        // Preferences unavailable: keep the current language; later changes are still saved.
        if (live) saved.current = latest.current;
      })
      .finally(() => live && setSyncedFor(userId));
    return () => {
      live = false;
    };
  }, [userId, setLanguage]);

  useEffect(() => {
    if (!userId || syncedFor !== userId || language === saved.current) return;
    saved.current = language;
    savePreferences({ language }).catch(() => undefined);
  }, [language, userId, syncedFor]);
}

/** Login gate: nothing but the Login page is rendered until `/auth/me` confirms a session. */
export default function App() {
  const [auth, setAuth] = useState<AuthState>({ status: "checking" });
  usePreferenceSync(auth.status === "signed_in" ? auth.user.user_id : null);

  useEffect(() => {
    let live = true;
    getMe()
      .then((user) => live && setAuth({ status: "signed_in", user }))
      .catch((e) => {
        if (!live) return;
        const unreachable = !(e instanceof ApiError) || e.status === 0 || e.status >= 500;
        setAuth({ status: "signed_out", message: unreachable ? "login.networkError" : undefined });
      });
    // Any later 401 (expired or revoked session) returns to the login screen.
    const off = onUnauthorized(() =>
      setAuth((a) => (a.status === "signed_in" ? { status: "signed_out", message: "login.sessionExpired" } : a)));
    return () => {
      live = false;
      off();
    };
  }, []);

  const signOut = useCallback(async () => {
    try {
      await logout();
    } catch {
      // The session is dropped locally either way.
    }
    setAuth({ status: "signed_out" });
  }, []);

  if (auth.status === "checking") return null;
  if (auth.status === "signed_out") {
    return <LoginPage initialMessage={auth.message} onSignedIn={(user) => setAuth({ status: "signed_in", user })} />;
  }
  if (auth.user.must_change_password) {
    return <ChangePasswordPage user={auth.user} onLogout={signOut}
      onChanged={(user) => setAuth({ status: "signed_in", user: { ...user, must_change_password: false } })} />;
  }
  return <AppShell user={auth.user} onLogout={signOut} />;
}

/** Live Monitoring page: the live view plus the pre-existing monitor, simulator, sensors, trends,
 * analytics and control pages as tabs. The live view itself is rendered unchanged. */
function LiveShell() {
  return (
    <>
      <SubTabs items={LIVE_TABS} />
      <Routes>
        <Route index element={<LiveMonitoringPage />} />
        <Route path="monitor" element={<MonitorPage />} />
        <Route path="simulator" element={<SimulatorPage />} />
        <Route path="sensors" element={<SensorsPage />} />
        <Route path="trends" element={<TrendsPage />} />
        <Route path="analytics" element={<AnalyticsPage />} />
        <Route path="control" element={<ControlPage />} />
        <Route path="*" element={<Navigate to="/simulation/live" replace />} />
      </Routes>
    </>
  );
}

function SettingsShell({ user }: { user: Me }) {
  return (
    <>
      <SubTabs items={SETTINGS_TABS} />
      <Routes>
        <Route index element={<SettingsPage user={user} />} />
        <Route path="config" element={<ConfigPage />} />
        <Route path="health" element={<OverviewPage />} />
        <Route path="*" element={<Navigate to="/settings" replace />} />
      </Routes>
    </>
  );
}

function EventShell() {
  return (
    <>
      <SubTabs items={EVENT_TABS} />
      <Routes>
        <Route index element={<EventHistoryPage />} />
        <Route path="alerts" element={<EventsPage />} />
        <Route path="*" element={<Navigate to="/event-history" replace />} />
      </Routes>
    </>
  );
}

function AppShell({ user, onLogout }: { user: Me; onLogout: () => void }) {
  const t = useT();
  const system = usePoll(() => get<SystemStatus>("/api/v1/system/status"), 2000);
  const s = system.data;
  const simulated = s?.data_sources.some((x) => x !== "live") || s?.demo_only;
  const deviceId = s ? Object.keys(s.devices)[0] : undefined;
  return (
    <SystemContext.Provider value={system}>
      <div className="app">
        <header className="app-header">
          <div className="inner">
            <div className="brand">
              <div className="brand-mark"><Icon name="biotech" className="lg" /></div>
              <div className="col" style={{ gap: 0 }}>
                <span className="brand-title">FluidLife Organ-on-Chip</span>
                <span className="brand-sub">Closed-loop microfluidic platform{deviceId ? ` · ${deviceId}` : ""}</span>
              </div>
            </div>
            {s && <ProfilePills s={s} onDone={system.refresh} />}
            <div className="row">
              <HeaderStatus s={s} />
              <span className="small muted" data-testid="signed-in-as">{t("nav.signedInAs", { username: user.username })}</span>
              {/* Always visible on every page while signed in (Requirement 15.4). */}
              <EmergencyStopButton compact active={!!s?.control.estop} onDone={system.refresh} />
            </div>
          </div>
        </header>
        <nav className="app-nav" aria-label={t("nav.main")}>
          <div className="inner">
            {NAV.map(([to, key, icon]) => (
              <NavLink key={to} to={to} end={to === "/"}><Icon name={icon} />{t(key)}</NavLink>
            ))}
            <span className="spacer" />
            <button type="button" className="nav-logout" onClick={onLogout}>{t("nav.logout")}</button>
          </div>
        </nav>
        <main className="main">
          <ErrorBox error={system.error} />
          {simulated && (
            <div className="strip sim" data-testid="sim-banner">
              <Icon name="science" />
              <span><strong>SIMULATED / DEMO DATA.</strong> {s?.simulation_disclaimer ?? "Not a biological measurement."} Targets
                and limits in this profile are placeholders.</span>
            </div>
          )}
          {s?.control.estop && (
            <div className="strip danger" role="alert"><Icon name="emergency_home" />
              <span>EMERGENCY STOP active ({s.control.estop.reason}, by {s.control.estop.by}). All actuation is blocked. Reset it on
                the Control page. A software E-stop does not replace a verified hardware safety mechanism.</span></div>
          )}
          {s?.control.fault && (
            <div className="strip danger" role="alert"><span>FAULT: {s.control.fault.reason}. Automatic actions are blocked until an operator resets the fault on the Control page.</span></div>
          )}
          <Routes>
            <Route path="/" element={<DashboardPage user={user} />} />
            <Route path="/simulation/new" element={<NewSimulationPage liveRoute="/simulation/live" />} />
            <Route path="/simulation/live/*" element={<LiveShell />} />
            <Route path="/ai-model/*" element={<AiModelShell />} />
            <Route path="/event-history/*" element={<EventShell />} />
            <Route path="/settings/*" element={<SettingsShell user={user} />} />
            {LEGACY_REDIRECTS.map(([from, to]) => <Route key={from} path={from} element={<Navigate to={to} replace />} />)}
            <Route path="*" element={<Navigate to="/" replace />} />
          </Routes>
        </main>
      </div>
    </SystemContext.Provider>
  );
}
