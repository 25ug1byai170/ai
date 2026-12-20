// Event History: simulation list, filters, search, paging, AI training view, CSV export and
// localized rendering (Requirements 24.1-24.5, 7.x).
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { I18nProvider, translate } from "../i18n";
import type { Language } from "../i18n";
import EventHistoryPage, { buildEventQuery, describeEvent, EMPTY_FILTERS } from "../pages/EventHistory";
import type { EventLogItem } from "../pages/EventHistory";

const item = (id: number, over: Partial<EventLogItem> = {}): EventLogItem => ({
  id, timestamp: "2025-03-01T10:00:00Z", actor: { type: "user", user_id: "u1", username: "alice" },
  simulation_id: "s1", simulation_display_id: "SIM-0001", category: "authentication", severity: "info",
  description_key: "events.login_success", params: { username: "alice" }, previous_value: null, new_value: null,
  result: null, ...over,
});

const sims = [
  { id: "s1", display_id: "SIM-0001", owner_id: "u1", owner_username: "alice", status: "completed", started_at: "2025-03-01T09:00:00Z",
    ended_at: "2025-03-01T09:30:00Z", termination_reason: "user_stop", event_count: 5 },
  { id: "s2", display_id: "SIM-0002", owner_id: "u1", owner_username: "alice", status: "running", started_at: "2025-03-02T09:00:00Z",
    ended_at: null, termination_reason: null, event_count: 2 },
];

let urls: string[];
let pages: (url: URL) => { items: EventLogItem[]; next_cursor: string | null };

function mock() {
  urls = [];
  vi.stubGlobal("fetch", vi.fn(async (url: string) => {
    urls.push(String(url));
    const u = new URL(String(url), "http://localhost");
    if (u.pathname === "/api/v1/simulations") return new Response(JSON.stringify(sims), { status: 200 });
    if (u.pathname === "/api/v1/event-log") return new Response(JSON.stringify(pages(u)), { status: 200 });
    if (u.pathname === "/api/v1/event-log/export.csv") {
      return new Response("a,b\n", { status: 200, headers: { "Content-Disposition": 'attachment; filename="event-log-x.csv"' } });
    }
    return new Response("{}", { status: 404 });
  }));
}

function renderPage(language: Language = "en") {
  return render(<I18nProvider initialLanguage={language}><EventHistoryPage /></I18nProvider>);
}
const lastEventLogUrl = () => new URL([...urls].reverse().find((u) => u.startsWith("/api/v1/event-log?"))!, "http://localhost");

beforeEach(() => {
  pages = () => ({ items: [item(1)], next_cursor: null });
  mock();
});
afterEach(() => { vi.unstubAllGlobals(); window.localStorage.clear(); });

describe("event query building", () => {
  it("repeats user, category and severity and omits empty filters", () => {
    const q = new URLSearchParams(buildEventQuery({
      ...EMPTY_FILTERS, users: ["a", "b"], categories: ["safety", "sensor"], severities: ["critical"], simulation: "SIM-0001", q: " pump ",
    }, { limit: 50 }));
    expect(q.getAll("user")).toEqual(["a", "b"]);
    expect(q.getAll("category")).toEqual(["safety", "sensor"]);
    expect(q.getAll("severity")).toEqual(["critical"]);
    expect(q.get("simulation")).toBe("SIM-0001");
    expect(q.get("q")).toBe("pump");
    expect(q.get("limit")).toBe("50");
    expect(q.has("from")).toBe(false);
  });
});

describe("event history page", () => {
  it("lists simulations and events, with severity styling and local timestamps", async () => {
    pages = () => ({ items: [item(1), item(2, { severity: "critical", description_key: "events.emergency_stop", params: { actor: "alice" } })], next_cursor: null });
    renderPage();
    expect(await screen.findByText("alice signed in")).toBeInTheDocument();
    expect(screen.getByText("Emergency stop triggered by alice")).toBeInTheDocument();
    expect(await screen.findByRole("button", { name: "SIM-0002" })).toBeInTheDocument();
    const row = screen.getByText("Emergency stop triggered by alice").closest("tr")!;
    expect(row).toHaveAttribute("data-severity", "critical");
    expect(within(row).getByText("Critical")).toHaveClass("red");
    expect(within(row).getByText(new Date("2025-03-01T10:00:00Z").toLocaleString())).toBeInTheDocument();
  });

  it("opens a simulation timeline when its id is clicked and can clear it", async () => {
    renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "SIM-0001" }));
    await waitFor(() => expect(lastEventLogUrl().searchParams.get("simulation")).toBe("SIM-0001"));
    expect(screen.getByText("Timeline of SIM-0001")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Show all events" }));
    await waitFor(() => expect(lastEventLogUrl().searchParams.has("simulation")).toBe(false));
  });

  it("searches simulations by SIM id", async () => {
    renderPage();
    const user = userEvent.setup();
    await screen.findByRole("button", { name: "SIM-0001" });
    await user.type(screen.getByLabelText("Search by simulation ID (SIM-0001)"), "SIM-0002");
    await waitFor(() => expect(urls.some((u) => u.startsWith("/api/v1/simulations") && u.includes("q=SIM-0002"))).toBe(true));
  });

  it("applies category, severity, user and text filters", async () => {
    renderPage();
    const user = userEvent.setup();
    await screen.findByText("alice signed in");
    await user.click(screen.getByRole("checkbox", { name: "Safety" }));
    await user.click(screen.getByRole("checkbox", { name: "Critical" }));
    await user.type(screen.getByLabelText("Users"), "alice, bob");
    await user.type(screen.getByLabelText("Search text"), "pump{Enter}");
    await waitFor(() => {
      const p = lastEventLogUrl().searchParams;
      expect(p.getAll("category")).toEqual(["safety"]);
      expect(p.getAll("severity")).toEqual(["critical"]);
      expect(p.getAll("user")).toEqual(["alice", "bob"]);
      expect(p.get("q")).toBe("pump");
    });
  });

  it("shows all ten categories and the AI training shortcut filters by ai_training", async () => {
    renderPage();
    const user = userEvent.setup();
    await screen.findByText("alice signed in");
    for (const c of ["authentication", "user_activity", "simulation", "sensor", "parameter_adjustment", "ai_training",
      "ai_prediction", "feedback_control", "safety", "system_error"]) {
      expect(screen.getByRole("checkbox", { name: translate("en", `eventLog.categories.${c}`) })).toBeInTheDocument();
    }
    await user.click(screen.getByRole("button", { name: "AI training history" }));
    await waitFor(() => expect(lastEventLogUrl().searchParams.getAll("category")).toEqual(["ai_training"]));
  });

  it("loads further pages with the cursor and hides the button on the last page", async () => {
    pages = (u) => u.searchParams.get("cursor") === "c1"
      ? { items: [item(2, { description_key: "events.logout", params: { username: "alice" } })], next_cursor: null }
      : { items: [item(1)], next_cursor: "c1" };
    renderPage();
    const user = userEvent.setup();
    await user.click(await screen.findByRole("button", { name: "Load more" }));
    expect(await screen.findByText("alice signed out")).toBeInTheDocument();
    expect(screen.getByText("alice signed in")).toBeInTheDocument();
    expect(lastEventLogUrl().searchParams.get("cursor")).toBe("c1");
    expect(screen.queryByRole("button", { name: "Load more" })).toBeNull();
  });

  it("exports the current filters in the current language", async () => {
    const createObjectURL = vi.fn(() => "blob:x");
    const revoke = vi.fn();
    Object.assign(URL, { createObjectURL, revokeObjectURL: revoke });
    renderPage("hi");
    const user = userEvent.setup();
    await screen.findByText(describeEvent((k, p) => translate("hi", k, p), item(1)));
    await user.click(screen.getByRole("checkbox", { name: translate("hi", "eventLog.categories.safety") }));
    await user.click(screen.getByRole("button", { name: translate("hi", "eventLog.exportCsv") }));
    await waitFor(() => expect(createObjectURL).toHaveBeenCalled());
    const exportUrl = new URL(urls.find((u) => u.includes("export.csv"))!, "http://localhost");
    expect(exportUrl.searchParams.get("lang")).toBe("hi");
    expect(exportUrl.searchParams.getAll("category")).toEqual(["safety"]);
  });

  it("shows an error message when events cannot be loaded", async () => {
    vi.stubGlobal("fetch", vi.fn(async () => new Response("{}", { status: 500 })));
    renderPage();
    expect(await screen.findAllByRole("alert")).not.toHaveLength(0);
  });
});

describe("localized rendering", () => {
  it.each(["en", "te", "hi"] as const)("renders the description in %s", async (lang) => {
    renderPage(lang);
    const expected = translate(lang, "events.login_success", { username: "alice" });
    const row = (await screen.findByText(expected)).closest("tr")!;
    expect(within(row).getByText(translate(lang, "eventLog.categories.authentication"))).toBeInTheDocument();
  });

  it("falls back to the raw key for an unknown description key and keeps params out of the key", () => {
    const t = (k: string, p?: Record<string, string | number>) => translate("en", k, p);
    expect(describeEvent(t, { description_key: "events.not_a_real_key", params: { x: 1 } })).toBe("events.not_a_real_key");
    expect(describeEvent(t, { description_key: "events.adjustment_applied", params: { parameter: "pH", value: 7.2 } }))
      .toBe("pH set to 7.2");
  });
});
