// Login gating, sign-in states, generic errors and the must-change-password flow (Requirements
// 1.1-1.5, 2.6, 25.1, 15.4), plus the simplified navigation.
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { MemoryRouter } from "react-router-dom";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import { I18nProvider, translate } from "../i18n";
import { setCsrfToken } from "../services/api";

const status = {
  system: "Organ-on-Chip", version: "0.1.0", config_name: "demo", config_version_id: 1, demo_only: true,
  simulation_disclaimer: "SIMULATED", data_sources: ["simulated"],
  database: { ok: true, backend: "sqlite", telemetry_rows: 0 }, auth_enabled: true,
  control: { mode: "simulation", state: "SIMULATION", estop: null, fault: null, require_operator_approval: true,
    automatic_control_enabled: false, allowed_modes: ["simulation"], live_control_blockers: [], active_proposal: null,
    active_command: null, verify: null, last_decisions: {}, actuators: [], history: [] },
  devices: {}, alerts: {}, analytics_generated_at: null, server_time: new Date().toISOString(),
};
const admin = { user_id: "u1", username: "alice", email: "a@example.org", role: "admin", must_change_password: false };
const member = { ...admin, user_id: "u2", username: "bob", role: "member" };

type Handler = (init?: RequestInit) => Response | Promise<Response>;
const json = (body: unknown, code = 200) =>
  new Response(JSON.stringify(body), { status: code, headers: { "Content-Type": "application/json" } });

function mockBackend(routes: Record<string, unknown | Handler>) {
  const calls: string[] = [];
  const fn = vi.fn(async (url: string, init?: RequestInit) => {
    const path = String(url).split("?")[0];
    const key = `${init?.method ?? "GET"} ${path}`;
    calls.push(key);
    const r = routes[key] ?? routes[path];
    if (r === undefined) return json({ detail: "not mocked" }, 404);
    return typeof r === "function" ? (r as Handler)(init) : json(r);
  });
  vi.stubGlobal("fetch", fn);
  return calls;
}

function renderApp(path = "/") {
  return render(<I18nProvider initialLanguage="en"><MemoryRouter initialEntries={[path]}><App /></MemoryRouter></I18nProvider>);
}

afterEach(() => {
  vi.unstubAllGlobals();
  window.localStorage.clear();
  setCsrfToken(null);
});

describe("login gate", () => {
  it("shows only the login form when there is no session and requests nothing protected", async () => {
    const calls = mockBackend({ "/api/v1/auth/me": () => json({ detail: "unauthenticated" }, 401) });
    renderApp();
    expect(await screen.findByLabelText("Username or email")).toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "Main navigation" })).toBeNull();
    expect(screen.queryByLabelText("Emergency stop")).toBeNull();
    expect(calls.filter((c) => c.includes("/api/v1/") && !c.includes("/auth/me") && !c.includes("/public/info"))).toEqual([]);
  });

  it("disables the form and shows progress while signing in", async () => {
    let release: (r: Response) => void = () => undefined;
    mockBackend({
      "/api/v1/auth/me": () => json({}, 401),
      "POST /api/v1/auth/login": () => new Promise<Response>((res) => { release = res; }),
    });
    renderApp();
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Username or email"), "alice");
    await user.type(screen.getByLabelText("Password"), "correct horse battery");
    const submit = screen.getByRole("button", { name: "Sign in" });
    expect(submit).toBeEnabled();
    await user.click(submit);
    const busy = await screen.findByRole("button", { name: "Signing in…" });
    expect(busy).toBeDisabled();
    expect(screen.getByLabelText("Username or email")).toBeDisabled();
    release(json({ detail: "bad" }, 401));
    await screen.findByRole("alert");
  });

  it("keeps the submit button disabled until both fields are filled", async () => {
    mockBackend({ "/api/v1/auth/me": () => json({}, 401) });
    renderApp();
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Username or email"), "alice");
    expect(screen.getByRole("button", { name: "Sign in" })).toBeDisabled();
  });

  it("shows the same generic message for an unknown user and a wrong password", async () => {
    mockBackend({
      "/api/v1/auth/me": () => json({}, 401),
      "POST /api/v1/auth/login": () => json({ detail: "Invalid credentials" }, 401),
    });
    renderApp();
    const user = userEvent.setup();
    const messages: string[] = [];
    for (const name of ["nobody", "alice"]) {
      const id = await screen.findByLabelText("Username or email");
      await user.clear(id);
      await user.type(id, name);
      await user.clear(screen.getByLabelText("Password"));
      await user.type(screen.getByLabelText("Password"), "wrong password!");
      await user.click(screen.getByRole("button", { name: "Sign in" }));
      messages.push((await screen.findByRole("alert")).textContent ?? "");
    }
    const generic = translate("en", "login.invalidCredentials");
    expect(messages).toEqual([generic, generic]);
  });

  it("opens the dashboard after a successful sign-in", async () => {
    let signedIn = false;
    mockBackend({
      "/api/v1/auth/me": () => (signedIn ? json(admin) : json({}, 401)),
      "POST /api/v1/auth/login": () => {
        signedIn = true;
        return json({ token_type: "cookie", csrf_token: "c", expires_at: "", user: admin, must_change_password: false });
      },
      "/api/v1/auth/preferences": { language: "en" },
      "/api/v1/system/status": status,
    });
    renderApp();
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Username or email"), "alice");
    await user.type(screen.getByLabelText("Password"), "correct horse battery");
    await user.click(screen.getByRole("button", { name: "Sign in" }));
    expect(await screen.findByText("Welcome, alice")).toBeInTheDocument();
  });
});

describe("must change password", () => {
  it("shows only the change-password form, without navigation or emergency stop", async () => {
    mockBackend({ "/api/v1/auth/me": { ...admin, must_change_password: true }, "/api/v1/system/status": status });
    renderApp();
    expect(await screen.findByRole("heading", { name: "Change password" })).toBeInTheDocument();
    expect(screen.getByLabelText("Current password")).toBeInTheDocument();
    expect(screen.getByLabelText("New password")).toBeInTheDocument();
    expect(screen.getByLabelText("Confirm new password")).toBeInTheDocument();
    expect(screen.queryByRole("navigation", { name: "Main navigation" })).toBeNull();
    expect(screen.queryByLabelText("Emergency stop")).toBeNull();
    expect(screen.queryByText(/Welcome/)).toBeNull();
  });

  it("rejects a mismatched confirmation before calling the server", async () => {
    const calls = mockBackend({ "/api/v1/auth/me": { ...admin, must_change_password: true } });
    renderApp();
    const user = userEvent.setup();
    await user.type(await screen.findByLabelText("Current password"), "old password 1");
    await user.type(screen.getByLabelText("New password"), "brand new password");
    await user.type(screen.getByLabelText("Confirm new password"), "another password");
    await user.click(screen.getByRole("button", { name: "Change password" }));
    expect(await screen.findByRole("alert")).toHaveTextContent(translate("en", "login.passwordMismatch"));
    expect(calls.some((c) => c.includes("change-password"))).toBe(false);
  });
});

describe("simplified navigation", () => {
  const signedIn = (me: typeof admin) => ({
    "/api/v1/auth/me": me,
    "/api/v1/auth/preferences": { language: "en" },
    "/api/v1/system/status": status,
  });

  it("has exactly seven entries and keeps the emergency stop visible on every page", async () => {
    mockBackend(signedIn(admin));
    renderApp("/settings");
    const nav = await screen.findByRole("navigation", { name: "Main navigation" });
    const labels = [...within(nav).getAllByRole("link"), ...within(nav).getAllByRole("button")].map((e) => e.textContent?.trim());
    expect(labels).toEqual(["Dashboard", "New Simulation", "Live Monitoring", "AI Model", "Event History", "Settings", "Logout"]);
    expect(screen.getByLabelText("Emergency stop")).toBeInTheDocument();
  });

  it("redirects an old route to the tab that now holds it", async () => {
    mockBackend(signedIn(admin));
    renderApp("/training");
    expect(await screen.findByRole("heading", { name: "AI Model" })).toBeInTheDocument();
    expect(screen.getByRole("link", { name: "Dataset training" })).toHaveClass("active");
  });

  it("shows user administration to administrators only", async () => {
    mockBackend({ ...signedIn(admin), "/api/v1/auth/users": [] });
    const first = renderApp("/settings");
    expect(await screen.findByTestId("admin-users")).toBeInTheDocument();
    first.unmount();
    mockBackend(signedIn(member));
    renderApp("/settings");
    expect(await screen.findByTestId("settings-username")).toHaveTextContent("bob");
    await waitFor(() => expect(screen.queryByTestId("admin-users")).toBeNull());
  });
});
