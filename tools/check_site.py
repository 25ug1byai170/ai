"""Check a running dashboard the way a browser loads it.

  backend\\.venv\\Scripts\\python tools\\check_site.py [http://127.0.0.1:8000]

Public checks (always run): page HTML, JavaScript/CSS bundles (and their content types), fonts,
GET /health and GET /api/v1/public/info.

Authenticated checks need an account. Set OOC_CHECK_USERNAME and OOC_CHECK_PASSWORD (a username or
email, and its password) in the environment; the script signs in with POST /api/v1/auth/login and
uses the returned bearer token. Without them the authenticated checks are reported as SKIPPED (not
a failure). The password is never printed.

Authenticated checks: system status, then the simulation. Simulations run in the backend (hosted
engine). When one is active its series must contain fresh simulated points; when none is running
that is reported as INFO, not as a problem. Devices are listed for information (an external
simulator or ESP32 is optional).

Exit code 0 when no PROBLEM was reported.
"""

from __future__ import annotations

import os
import re
import sys
import time
from datetime import datetime, timezone

import httpx

FRESH_WITHIN_S = 30.0   # a running simulation must have produced a point this recently
FRESH_WAIT_S = 10.0     # how long to wait for the first fresh point of a just-started simulation


def parse_ts(value: str) -> datetime:
    """ISO timestamp -> aware UTC datetime (naive values are UTC)."""
    ts = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return ts if ts.tzinfo else ts.replace(tzinfo=timezone.utc)


def newest_point_age_s(series_body: dict, now: datetime | None = None) -> float | None:
    """Age in seconds of the newest simulated point over all parameters; None when there is none."""
    now = now or datetime.now(timezone.utc)
    newest: datetime | None = None
    for param in (series_body.get("parameters") or {}).values():
        points = ((param.get("series") or {}).get("simulated") or {}).get("points") or []
        if points:
            t = parse_ts(points[-1]["t"])
            if newest is None or t > newest:
                newest = t
    return None if newest is None else (now - newest).total_seconds()


def main() -> int:
    base = (sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000").rstrip("/")
    problems = 0

    def report(ok: bool, what: str, detail: str = "") -> None:
        nonlocal problems
        problems += 0 if ok else 1
        print(f"[{'OK' if ok else 'PROBLEM'}] {what}" + (f" - {detail}" if detail else ""), flush=True)

    def note(tag: str, what: str, detail: str = "") -> None:
        print(f"[{tag}] {what}" + (f" - {detail}" if detail else ""), flush=True)

    c = httpx.Client(base_url=base, timeout=10, follow_redirects=True)
    try:
        r = c.get("/")
    except httpx.HTTPError as exc:
        report(False, f"connect to {base}", f"{type(exc).__name__}: {exc}. Is the backend running?")
        return 1
    report(r.status_code == 200 and 'id="root"' in r.text, "dashboard page", f"HTTP {r.status_code}")
    if r.status_code != 200:
        print(r.text[:400])
        return 1
    scripts = re.findall(r'<script[^>]+src="([^"]+)"', r.text)
    styles = re.findall(r'<link[^>]+href="([^"]+\.css)"', r.text)
    report(bool(scripts), "page references a JavaScript bundle", ", ".join(scripts))
    for src in scripts:
        js = c.get(src)
        ctype = js.headers.get("content-type", "")
        report(js.status_code == 200 and "javascript" in ctype and len(js.content) > 1000,
               f"JavaScript {src}", f"HTTP {js.status_code}, {ctype}, {len(js.content)} bytes")
    for href in styles:
        css = c.get(href)
        ctype = css.headers.get("content-type", "")
        report(css.status_code == 200 and "text/css" in ctype, f"stylesheet {href}", f"HTTP {css.status_code}, {ctype}")
        fonts = re.findall(r"url\((/assets/[^)]+\.woff2)\)", css.text)
        if fonts:
            f = c.get(fonts[0])
            report(f.status_code == 200, "font file", f"{fonts[0]} HTTP {f.status_code}")

    # ---- public API ----
    health = c.get("/health")
    report(health.status_code == 200 and health.json().get("status") == "ok", "GET /health", f"HTTP {health.status_code}")
    info = c.get("/api/v1/public/info")
    info_body = info.json() if info.status_code == 200 else {}
    report(info.status_code == 200 and "Organ-on-Chip" in str(info_body.get("system", "")),
           "GET /api/v1/public/info", f"HTTP {info.status_code}, languages={info_body.get('languages')}")
    unauth = c.get("/api/v1/system/status")
    report(unauth.status_code == 401, "protected API refuses a request without a session",
           f"HTTP {unauth.status_code} (expected 401)")
    if info_body.get("bootstrap_required"):
        note("INFO", "no user account exists yet",
             "create the first administrator: python -m app.cli create-admin --username NAME --email ADDRESS")

    # ---- sign in ----
    username = os.environ.get("OOC_CHECK_USERNAME", "").strip()
    password = os.environ.get("OOC_CHECK_PASSWORD", "")
    if not username or not password:
        note("SKIPPED", "authenticated checks",
             "set OOC_CHECK_USERNAME and OOC_CHECK_PASSWORD to run them (system status, simulation series)")
        print(f"\n{'Public checks passed' if problems == 0 else f'{problems} problem(s)'} for {base} "
              "(authenticated checks skipped)")
        return 0 if problems == 0 else 1
    login = c.post("/api/v1/auth/login", json={"identifier": username, "password": password})
    if login.status_code != 200:
        report(False, "sign in", f"HTTP {login.status_code} {login.json().get('code', '') if login.content else ''}"
               " (check OOC_CHECK_USERNAME / OOC_CHECK_PASSWORD; the account may be locked)")
        print(f"\n{problems} problem(s) for {base}")
        return 1
    body = login.json()
    c.cookies.clear()   # use only the bearer token, like a tool would
    c.headers["Authorization"] = f"Bearer {body['token']}"
    report(True, "sign in", f"as {body['user']['username']} ({body['user']['role']})")
    if body.get("must_change_password"):
        note("INFO", "this account is flagged must-change-password",
             "the dashboard asks for a new password at sign-in; a dedicated check account should clear the flag")

    try:
        me = c.get("/api/v1/auth/me")
        report(me.status_code == 200, "GET /api/v1/auth/me", f"HTTP {me.status_code}")
        st = c.get("/api/v1/system/status")
        report(st.status_code == 200, "API /api/v1/system/status", f"HTTP {st.status_code}")
        if st.status_code == 200:
            sources = ", ".join(st.json().get("data_sources") or []) or "none yet"
            note("INFO", "data sources seen", sources)
            devices = c.get("/api/v1/devices")
            if devices.status_code == 200:
                note("INFO", "devices (optional; the hosted engine needs none)",
                     ", ".join(f"{d['device_id']}={d['status']}" for d in devices.json()) or "none")

        act = c.get("/api/v1/simulation/active")
        report(act.status_code == 200, "GET /api/v1/simulation/active", f"HTTP {act.status_code}")
        active = (act.json() or {}).get("active") if act.status_code == 200 else None
        if not active:
            note("INFO", "no simulation is running", "start one from New Simulation to check live series")
        else:
            sim_id, label = active["id"], active.get("display_id", active["id"])
            if active.get("status") == "paused":
                note("INFO", f"{label} is paused", "fresh points are not expected while paused")
            else:
                age = None
                deadline = time.time() + FRESH_WAIT_S
                while True:
                    sr = c.get(f"/api/v1/simulation/{sim_id}/series", params={"max_points": 200})
                    if sr.status_code != 200:
                        report(False, f"series of {label}", f"HTTP {sr.status_code}")
                        break
                    age = newest_point_age_s(sr.json())
                    if (age is not None and age <= FRESH_WITHIN_S) or time.time() > deadline:
                        report(age is not None and age <= FRESH_WITHIN_S, f"series of {label} has fresh points",
                               "no points yet" if age is None else f"newest point is {age:.0f} s old")
                        break
                    time.sleep(1)
    except httpx.HTTPError as exc:
        report(False, "authenticated request", f"{type(exc).__name__}: {exc}")
    finally:
        try:
            c.post("/api/v1/auth/logout")
        except httpx.HTTPError:
            pass
    print(f"\n{'All checks passed' if problems == 0 else f'{problems} problem(s)'} for {base}")
    return 0 if problems == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
