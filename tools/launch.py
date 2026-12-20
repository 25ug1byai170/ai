"""One-command launcher: prepares everything, starts the backend, opens the dashboard.

Normally started by start.cmd (Windows) or start.sh (macOS/Linux):

  start.cmd                 local only:  http://127.0.0.1:8000. Simulations run inside the backend
                            (hosted engine); start one from "New Simulation" after signing in.
  start.cmd --lan           also reachable from other devices on the same network
                            (a device token is generated; people always sign in with an account)
  start.cmd --external-sim  also start the external simulator process (virtual ESP32 that posts over
                            HTTP), for hardware-parity testing. --no-sim is accepted and is the default.
  start.cmd --port 8100     different port
  start.cmd --rebuild       force a fresh dashboard build

First start: there is no default account. In an interactive console the launcher offers to create the
first administrator (hidden password prompt). Without a console, run from backend/:
  python -m app.cli create-admin --username NAME --email ADDRESS
or set OOC_INITIAL_ADMIN_USERNAME / _EMAIL / _PASSWORD for the first start only.

Before a pending database migration the SQLite file is copied to data/backups/ (last 5 are kept).
Press Ctrl+C in this window to stop everything. Logs: data/logs/.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import secrets
import shutil
import socket
import sqlite3
import subprocess
import sys
import time
import webbrowser
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = ROOT / "backend"
FRONTEND = ROOT / "frontend"
DIST = FRONTEND / "dist" / "index.html"
LOGS = ROOT / "data" / "logs"
PY = sys.executable
REQUIRED_MODULES = ("fastapi", "uvicorn", "sqlalchemy", "alembic", "pydantic_settings", "yaml", "httpx", "numpy",
                    "pandas", "sklearn", "matplotlib", "python_multipart")


def say(msg: str) -> None:
    print(f"[start] {msg}", flush=True)


def fail(msg: str) -> int:
    print(f"\n[start] PROBLEM: {msg}\n", flush=True)
    return 1


# ---- checks -------------------------------------------------------------------------------
def ensure_python_packages() -> bool:
    missing = [m for m in REQUIRED_MODULES if importlib.util.find_spec(m) is None]
    if not missing:
        return True
    say(f"installing backend packages (missing: {', '.join(missing)}); first time takes a few minutes ...")
    r = subprocess.call([PY, "-m", "pip", "install", "--disable-pip-version-check", "-r", str(BACKEND / "requirements.txt")])
    if r != 0:
        print("\n[start] pip install failed. Check the internet connection and run again.", flush=True)
        return False
    return True


def find_npm() -> str | None:
    for name in (("npm.cmd", "npm") if os.name == "nt" else ("npm",)):
        p = shutil.which(name)
        if p:
            return p
    return None


def dashboard_is_stale() -> bool:
    if not DIST.is_file():
        return True
    built = DIST.stat().st_mtime
    sources = [p for p in (FRONTEND / "src").rglob("*") if p.is_file()]
    sources += [FRONTEND / n for n in ("index.html", "package.json", "vite.config.ts") if (FRONTEND / n).is_file()]
    return any(p.stat().st_mtime > built for p in sources)


def ensure_dashboard(force: bool) -> bool:
    if not force and not dashboard_is_stale():
        return True
    npm = find_npm()
    if npm is None:
        if DIST.is_file():
            say("Node.js/npm not found, so the existing (older) dashboard build is used.")
            return True
        print("\n[start] The dashboard is not built and Node.js is not installed.\n"
              "        Install Node.js 20 or newer from https://nodejs.org (LTS), then run start.cmd again.", flush=True)
        return False
    if not (FRONTEND / "node_modules").is_dir():
        say("installing dashboard packages (npm install); first time takes a few minutes ...")
        if subprocess.call([npm, "install", "--no-audit", "--no-fund"], cwd=FRONTEND) != 0:
            print("\n[start] npm install failed. Check the internet connection and run again.", flush=True)
            return False
    say("building the dashboard ...")
    if subprocess.call([npm, "run", "build"], cwd=FRONTEND) != 0 or not DIST.is_file():
        print("\n[start] The dashboard build failed (see the messages above).", flush=True)
        return False
    return True


def validate_config(path: Path) -> bool:
    r = subprocess.run([PY, "-m", "app.config.validate", str(path)], cwd=BACKEND, capture_output=True, text=True)
    if r.returncode != 0:
        print(r.stdout + r.stderr, flush=True)
        print(f"[start] The configuration {path} is invalid (see above).", flush=True)
        return False
    return True


def port_free(host: str, port: int) -> bool:
    # Something already answering on the port (any program) means it is taken.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as c:
        c.settimeout(0.5)
        if c.connect_ex(("127.0.0.1", port)) == 0:
            return False
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        if hasattr(socket, "SO_EXCLUSIVEADDRUSE"):
            s.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        try:
            s.bind((host, port))
            return True
        except OSError:
            return False


def our_backend_on(port: int) -> bool:
    """True when our backend answers GET /health (the unauthenticated liveness endpoint).

    /api/v1/system/status needs a sign-in now, so it cannot be used for detection.
    """
    import httpx

    try:
        r = httpx.get(f"http://127.0.0.1:{port}/health", timeout=2)
        body = r.json() if r.status_code == 200 else {}
    except Exception:
        return False
    return isinstance(body, dict) and body.get("status") == "ok" and "uptime_s" in body and "version" in body


def public_info(port: int) -> dict:
    """GET /api/v1/public/info (no sign-in needed); {} when unavailable."""
    import httpx

    try:
        r = httpx.get(f"http://127.0.0.1:{port}/api/v1/public/info", timeout=3)
        return r.json() if r.status_code == 200 else {}
    except Exception:
        return {}


# ---- database: location, first admin, backup before migration --------------------------------
BACKUP_KEEP = 5


def _dotenv_value(key: str) -> str | None:
    env_file = ROOT / ".env"
    if not env_file.is_file():
        return None
    for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
        k, _, v = line.partition("=")
        if k.strip() == key and v.strip():
            return v.strip().strip("'\"")
    return None


def setting(key: str) -> str | None:
    """A setting from the process environment, else the repository .env file."""
    return os.environ.get(key) or _dotenv_value(key)


def sqlite_path_from_url(url: str | None) -> Path | None:
    """The file behind a ``sqlite:///...`` URL; None for other databases or in-memory."""
    if not url:
        return ROOT / "data" / "organ_on_chip.db"
    prefix = "sqlite:///"
    if not url.startswith(prefix):
        return None
    raw = url[len(prefix):]
    if not raw or raw.startswith(":memory:"):
        return None
    return Path(raw.split("?", 1)[0])


def database_file() -> Path | None:
    return sqlite_path_from_url(setting("OOC_DATABASE_URL"))


def head_revision() -> str | None:
    """The newest Alembic revision shipped with the backend (None when it cannot be read)."""
    try:
        from alembic.config import Config
        from alembic.script import ScriptDirectory

        cfg = Config(str(BACKEND / "alembic.ini"))
        cfg.set_main_option("script_location", str(BACKEND / "migrations"))
        return ScriptDirectory.from_config(cfg).get_current_head()
    except Exception:
        return None


def current_revision(db_file: Path) -> str | None:
    """The Alembic revision recorded in the database; None when there is none (new/unmigrated)."""
    try:
        con = sqlite3.connect(str(db_file), timeout=5)
        try:
            row = con.execute("SELECT version_num FROM alembic_version").fetchone()
        finally:
            con.close()
        return row[0] if row else None
    except sqlite3.Error:
        return None


def count_users(db_file: Path) -> int:
    """Number of user rows; 0 when the file, the table or the database does not exist yet."""
    if not db_file.is_file() or db_file.stat().st_size == 0:
        return 0
    try:
        con = sqlite3.connect(str(db_file), timeout=5)
        try:
            return int(con.execute("SELECT COUNT(*) FROM users").fetchone()[0])
        finally:
            con.close()
    except sqlite3.Error:
        return 0


def migration_pending(db_file: Path, head: str | None) -> bool:
    """True when the database holds data that a migration is about to change.

    A missing or empty file is a fresh install (nothing to protect). When the head revision
    cannot be determined the answer is True, so a backup is made rather than skipped.
    """
    if not db_file.is_file() or db_file.stat().st_size == 0:
        return False
    if head is None:
        return True
    return current_revision(db_file) != head


def rotate_backups(backup_dir: Path, stem: str, keep: int = BACKUP_KEEP) -> list[Path]:
    """Delete all but the newest ``keep`` backups of ``stem``; returns the deleted files.

    Names are ``<stem>-YYYYmmdd-HHMMSS[-rev].db`` so a name sort is a time sort.
    """
    files = sorted(backup_dir.glob(f"{stem}-*.db"), key=lambda p: p.name, reverse=True)
    removed = []
    for old in files[max(keep, 0):]:
        try:
            old.unlink()
            removed.append(old)
        except OSError:
            pass
    return removed


def backup_database(db_file: Path, backup_dir: Path, revision: str | None = None,
                    now: datetime | None = None, keep: int = BACKUP_KEEP) -> Path:
    """Copy the SQLite database to ``backup_dir`` (consistent even in WAL mode), then rotate."""
    backup_dir.mkdir(parents=True, exist_ok=True)
    stamp = (now or datetime.now()).strftime("%Y%m%d-%H%M%S")
    target = backup_dir / f"{db_file.stem}-{stamp}{'-' + revision if revision else ''}.db"
    try:
        src = sqlite3.connect(str(db_file), timeout=10)
        try:
            dst = sqlite3.connect(str(target))
            try:
                src.backup(dst)
            finally:
                dst.close()
        finally:
            src.close()
    except sqlite3.Error:
        target.unlink(missing_ok=True)
        shutil.copy2(db_file, target)
    rotate_backups(backup_dir, db_file.stem, keep)
    return target


def backup_before_migration() -> bool:
    """Back up the database when a migration is pending. False only when the backup failed."""
    db_file = database_file()
    if db_file is None or not migration_pending(db_file, head_revision()):
        return True
    try:
        target = backup_database(db_file, ROOT / "data" / "backups", revision=current_revision(db_file) or "none")
    except OSError as exc:
        print(f"\n[start] PROBLEM: could not back up the database before the migration: {exc}", flush=True)
        return False
    say(f"database migration pending; backup saved to {target} (last {BACKUP_KEEP} are kept).")
    return True


def env_bootstrap_configured() -> bool:
    return all(setting(k) for k in ("OOC_INITIAL_ADMIN_USERNAME", "OOC_INITIAL_ADMIN_EMAIL",
                                    "OOC_INITIAL_ADMIN_PASSWORD"))


def interactive_console() -> bool:
    try:
        return sys.stdin.isatty() and sys.stdout.isatty()
    except (AttributeError, ValueError):
        return False


def create_admin_hint() -> str:
    return ("python -m app.cli create-admin --username NAME --email ADDRESS   (run in the backend folder, "
            "with the backend\\.venv Python; it asks for the password)")


def offer_first_admin(env: dict) -> None:
    """When no user exists and a person is at the console, offer to create the first admin.

    The password is only ever typed into the hidden prompt of ``app.cli`` (never passed on a
    command line or through the environment by this launcher).
    """
    db_file = database_file()
    if db_file is None or count_users(db_file) > 0 or env_bootstrap_configured():
        return
    say("no user account exists yet, so nobody can sign in.")
    if not interactive_console():
        say(f"create the first administrator with:  {create_admin_hint()}")
        return
    try:
        answer = input("[start] Create the first administrator now? [Y/n] ").strip().lower()
        if answer not in ("", "y", "yes"):
            say(f"skipped. Later:  {create_admin_hint()}")
            return
        username = input("[start] Administrator username: ").strip()
        email = input("[start] Administrator email: ").strip()
    except (EOFError, KeyboardInterrupt):
        print("", flush=True)
        say("skipped.")
        return
    if not username or not email:
        say(f"username and email are required; skipped. Later:  {create_admin_hint()}")
        return
    code = subprocess.call([PY, "-m", "app.cli", "create-admin", "--username", username, "--email", email],
                           cwd=BACKEND, env=env)
    if code != 0:
        say(f"the administrator was not created (exit {code}). Try again with:  {create_admin_hint()}")


VIRTUAL_ADAPTER_HINTS = ("vmware", "virtualbox", "vbox", "vethernet", "hyper-v", "loopback", "docker", "wsl",
                         "tailscale", "zerotier", "tap", "tun", "vpn", "bluetooth", "npcap")


def lan_addresses() -> list[tuple[str, str]]:
    """(interface, IPv4) pairs other devices could use; Wi-Fi/Ethernet first, virtual/VPN adapters last."""
    found: list[tuple[str, str]] = []
    try:
        import psutil

        stats = psutil.net_if_stats()
        for name, addrs in psutil.net_if_addrs().items():
            if name in stats and not stats[name].isup:
                continue
            for a in addrs:
                if a.family == socket.AF_INET and not a.address.startswith(("127.", "169.254.")):
                    found.append((name, a.address))
    except Exception:
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
                s.connect(("8.8.8.8", 80))   # selects a route; sends nothing
                found.append(("default route", s.getsockname()[0]))
        except OSError:
            pass

    def rank(item: tuple[str, str]) -> tuple[int, str]:
        n = item[0].lower()
        if any(h in n for h in VIRTUAL_ADAPTER_HINTS):
            return (2, n)
        if "wi-fi" in n or "wifi" in n or "wlan" in n or "wireless" in n or n.startswith(("ethernet", "en", "eth")):
            return (0, n)
        return (1, n)

    return sorted(found, key=rank)


def wait_healthy(port: int, proc: subprocess.Popen, timeout: float = 90) -> bool:
    import httpx

    t0 = time.time()
    while time.time() - t0 < timeout:
        if proc.poll() is not None:
            return False
        try:
            if httpx.get(f"http://127.0.0.1:{port}/health", timeout=1).status_code == 200:
                return True
        except Exception:
            pass
        time.sleep(0.5)
    return False


def tail(path: Path, n: int = 25) -> str:
    try:
        return "\n".join(path.read_text(encoding="utf-8", errors="replace").splitlines()[-n:])
    except OSError:
        return ""


# ---- main -------------------------------------------------------------------------------------
def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--port", type=int, default=8000)
    p.add_argument("--lan", action="store_true", help="listen on all network interfaces")
    p.add_argument("--external-sim", action="store_true",
                   help="also start the external simulator process (virtual ESP32 over HTTP) for hardware-parity "
                        "testing; by default simulations run inside the backend (hosted engine)")
    p.add_argument("--no-sim", action="store_true",
                   help="accepted for compatibility; the external simulator is off by default, so this changes nothing")
    p.add_argument("--no-browser", action="store_true")
    p.add_argument("--rebuild", action="store_true", help="rebuild the dashboard even if it looks up to date")
    p.add_argument("--config", default=os.environ.get("OOC_CONFIG_PATH", str(ROOT / "config" / "demo.yaml")))
    a = p.parse_args(argv)
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")

    say(f"project: {ROOT}")
    say(f"python:  {PY} ({sys.version.split()[0]})")
    if sys.version_info < (3, 10):
        return fail("Python 3.10 or newer is required.")
    if not ensure_python_packages():
        return 1
    if not ensure_dashboard(a.rebuild):
        return 1
    config = Path(a.config).resolve()
    if not validate_config(config):
        return 1

    # Only one instance per project folder: two backends would run two control loops on one database.
    running = running_instance()
    if running is not None:
        url = f"http://127.0.0.1:{running['port']}"
        say(f"the system is already running (started {running.get('started', '?')}, port {running['port']}).")
        say(f"opening {url}. To restart it, close the other start window (or press Ctrl+C there) first.")
        if not a.no_browser:
            webbrowser.open(url)
        return 0
    url_local = f"http://127.0.0.1:{a.port}"
    if our_backend_on(a.port):
        say(f"an Organ-on-Chip backend (answers /health) is already running on port {a.port}; opening it.")
        if not a.no_browser:
            webbrowser.open(url_local)
        return 0
    host = "0.0.0.0" if a.lan else "127.0.0.1"
    if not port_free(host, a.port):
        alt = next((q for q in range(a.port + 1, a.port + 20) if port_free(host, q)), None)
        if alt is None:
            return fail(f"port {a.port} is used by another program and no free port was found nearby.")
        say(f"port {a.port} is used by another program; using port {alt} instead.")
        a.port = alt
        url_local = f"http://127.0.0.1:{a.port}"

    env = {**os.environ, "PYTHONUNBUFFERED": "1", "PYTHONIOENCODING": "utf-8", "OOC_CONFIG_PATH": str(config),
           "OOC_LOG_JSON": os.environ.get("OOC_LOG_JSON", "false")}
    if setting("OOC_OPERATOR_TOKENS"):
        say("WARNING: OOC_OPERATOR_TOKENS is set but ignored. People sign in with user accounts now; "
            "OOC_DEVICE_TOKENS (for devices) still works.")
    if a.lan:
        # People always sign in with an account. Devices on the network need a device token.
        if not os.environ.get("OOC_DEVICE_TOKENS") and not _env_file_has("OOC_DEVICE_TOKENS"):
            device_token = secrets.token_urlsafe(12)
            env["OOC_DEVICE_TOKENS"] = f"*:{device_token}"
            env["OOC_SIM_DEVICE_TOKEN"] = device_token

    # Database safety and first-run account, before anything migrates the database.
    if not backup_before_migration():
        return 1
    offer_first_admin(env)

    LOGS.mkdir(parents=True, exist_ok=True)
    backend_log, sim_log = LOGS / "backend.log", LOGS / "simulator.log"
    for log in (backend_log, sim_log):   # keep the previous run's log for troubleshooting
        if log.exists():
            log.replace(log.with_suffix(".previous.log"))
    say(f"starting backend on {host}:{a.port} (log: {backend_log})")
    be = subprocess.Popen([PY, "-m", "uvicorn", "app.main:app", "--host", host, "--port", str(a.port)],
                          cwd=BACKEND, env=env, stdout=open(backend_log, "w", encoding="utf-8"), stderr=subprocess.STDOUT)
    sim = None
    try:
        if not wait_healthy(a.port, be):
            print(tail(backend_log), flush=True)
            return fail(f"the backend did not start (last lines of {backend_log} above).")
        write_instance(a.port, be.pid)
        if a.external_sim:
            say(f"starting the external simulator (virtual ESP32, SIMULATED data; log: {sim_log})")
            sim = subprocess.Popen([PY, "-m", "simulator.sensor_simulator.simulator", "--api", url_local, "--config", str(config)],
                                   cwd=ROOT, env=env, stdout=open(sim_log, "w", encoding="utf-8"), stderr=subprocess.STDOUT)
        print("\n" + "=" * 70, flush=True)
        print(f"  Dashboard:  {url_local}", flush=True)
        if a.lan:
            addrs = lan_addresses()
            if not addrs:
                print("  Other devices: no network address found (is Wi-Fi/Ethernet connected?)", flush=True)
            for i, (name, ip) in enumerate(addrs):
                label = "Other devices on the same network" if i == 0 else "  or (other adapter)"
                print(f"  {label}:  http://{ip}:{a.port}   [{name}]", flush=True)
            print("  Other devices sign in with their own account; there is no shared network token.", flush=True)
            print("  If other devices cannot connect: set this PC's Wi-Fi to 'Private' (Settings > Network >", flush=True)
            print("  Wi-Fi > network properties) and allow Python when the Windows Firewall asks.", flush=True)
        print(f"  API docs:   {url_local}/docs", flush=True)
        if public_info(a.port).get("bootstrap_required"):
            print("  Sign in:    no account exists yet. Create the first administrator in another window:", flush=True)
            print(f"              {create_admin_hint()}", flush=True)
        else:
            print("  Sign in:    open the dashboard and enter your username (or email) and password.", flush=True)
            print("              Forgot it? An administrator can reset it (POST /api/v1/auth/users/{id}/reset-password).", flush=True)
        print("  Simulation: " + ("hosted engine in the backend (default); external simulator also running"
                                  if a.external_sim else "hosted engine in the backend (start one from New Simulation)"),
              flush=True)
        print("  Notice:     research prototype, not a medical device. Simulated data are labelled.", flush=True)
        print("  Stop:       press Ctrl+C in this window", flush=True)
        print("=" * 70 + "\n", flush=True)
        if not a.no_browser:
            webbrowser.open(url_local)
        while True:
            time.sleep(1)
            if be.poll() is not None:
                print(tail(backend_log), flush=True)
                return fail("the backend stopped unexpectedly (log above).")
            if sim is not None and sim.poll() is not None:
                say(f"the simulator stopped (exit {sim.returncode}); last lines:\n{tail(sim_log, 10)}")
                sim = None
    except KeyboardInterrupt:
        say("stopping ...")
        return 0
    finally:
        for proc in (sim, be):
            if proc is not None and proc.poll() is None:
                proc.terminate()
                try:
                    proc.wait(10)
                except subprocess.TimeoutExpired:
                    proc.kill()
        INSTANCE.unlink(missing_ok=True)
        say("stopped.")


INSTANCE = LOGS / "running.json"


def write_instance(port: int, pid: int) -> None:
    import json

    INSTANCE.write_text(json.dumps({"port": port, "pid": pid, "launcher_pid": os.getpid(),
                                    "started": time.strftime("%Y-%m-%d %H:%M:%S")}))


def running_instance() -> dict | None:
    """The instance recorded in running.json, if it is really still answering."""
    import json

    try:
        info = json.loads(INSTANCE.read_text())
    except (OSError, ValueError):
        return None
    if our_backend_on(int(info.get("port", 0))):
        return info
    INSTANCE.unlink(missing_ok=True)   # stale (window closed, PC restarted ...)
    return None


def _env_file_has(key: str) -> bool:
    env_file = ROOT / ".env"
    if not env_file.is_file():
        return False
    for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
        k, _, v = line.partition("=")
        if k.strip() == key and v.strip():
            return True
    return False


if __name__ == "__main__":
    sys.exit(main())
