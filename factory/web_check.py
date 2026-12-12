"""Testing in a real browser: start the app, click through it like a person, take screenshots.

The browser work is done by browser/driver.mjs (Node + Playwright). This module installs it on first use, works out
how to start the app and where it answers, runs the driver, and stops the app again. Nothing here raises into the
pipeline: every failure comes back as a message, so a broken browser never stops a run.
"""
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import tempfile
import time
import urllib.error
import urllib.request
from .redact import project_env

HERE = os.path.dirname(os.path.abspath(__file__))
DRIVER_DIR = os.path.join(HERE, "browser")
ANSI_RE = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")
URL_RE = re.compile(r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1?\])(?::\d+)?[^\s'\"\x1b]*")


def ensure_driver():
    """Install Playwright for the driver once (into factory/browser/node_modules). Returns an error message or None."""
    if not shutil.which("node") or not shutil.which("npm"):
        return "node and npm are needed for browser checks"
    if os.path.isdir(os.path.join(DRIVER_DIR, "node_modules", "playwright-core")):
        return None
    try:
        r = subprocess.run(["npm", "install", "--no-audit", "--no-fund", "--loglevel=error"], cwd=DRIVER_DIR,
                           capture_output=True, text=True, timeout=300)
    except (OSError, subprocess.TimeoutExpired) as e:
        return "installing the browser driver failed: %r" % e
    if r.returncode:
        return "installing the browser driver failed: " + (r.stderr or r.stdout)[-300:]
    return None


def free_port(start=4310):
    for port in range(start, start + 200):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", port)):
                return port
    return start


def detect_app(repo, cfg=None):
    """How to start the web app: {"command", "url" or None}. None when the project has no web UI to click through.
    cfg["app"] = {"command": "...{port}...", "url": "http://localhost:{port}"} overrides the guess."""
    app = dict((cfg or {}).get("app") or {})
    if app.get("command"):
        return app
    has = lambda p: os.path.exists(os.path.join(repo, p))
    if has("package.json"):
        try:
            scripts = json.load(open(os.path.join(repo, "package.json"))).get("scripts", {})
        except (OSError, ValueError):
            scripts = {}
        pm = "pnpm" if has("pnpm-lock.yaml") or has("pnpm-workspace.yaml") else "yarn" if has("yarn.lock") else "npm"
        for k in ("dev", "start", "serve", "preview"):
            if k in scripts:
                return {"command": "%s run %s" % (pm, k), "url": None}
        return None
    if has("app/server.py"):   # the Python web starter: python3 -m app.server <port>
        return {"command": "python3 -m app.server {port}", "url": "http://localhost:{port}"}
    if has("manage.py"):
        return {"command": "python3 manage.py runserver {port}", "url": "http://localhost:{port}"}
    return None


def _is_html(url):
    try:
        req = urllib.request.Request(url, headers={"Accept": "text/html", "User-Agent": "software-factory/1.0"})
        with urllib.request.urlopen(req, timeout=3) as r:
            return "html" in (r.headers.get("Content-Type") or "")
    except Exception as e:   # an HTTP error page can still be the web app (e.g. a 404 at / from an API)
        return "html" in str(getattr(e, "headers", {}) and e.headers.get("Content-Type") or "")


def start_app(repo, app, log_path, wait_s=150):
    """Start the app in its own process group. Returns (process, url); raises RuntimeError with the log's tail."""
    port = free_port()
    cmd = app["command"].replace("{port}", str(port))
    env = project_env(PORT=os.environ.get("PORT") or str(port), BROWSER="none", CI="1", FORCE_COLOR="0")
    log = open(log_path, "w")
    p = subprocess.Popen(cmd, shell=True, cwd=repo, stdout=log, stderr=subprocess.STDOUT, start_new_session=True, env=env)
    fixed = (app.get("url") or "").replace("{port}", str(port)) or None
    end = time.time() + wait_s
    while time.time() < end:
        time.sleep(1)
        if p.poll() is not None:
            break
        if fixed:
            if _answers(fixed):
                return p, fixed
            continue
        try:
            out = ANSI_RE.sub("", open(log_path, errors="replace").read())   # dev servers colour the port
        except OSError:
            out = ""
        urls = []
        for u in URL_RE.findall(out):   # dev servers print where they listen; the web app is the one serving HTML
            u = re.sub(r"(https?://)(0\.0\.0\.0|\[::1?\])", r"\1localhost", u).rstrip("/.,;)")
            root = re.match(r"https?://[^/]+", u).group(0)
            if root not in urls:
                urls.append(root)
        for u in urls:
            if _is_html(u):
                return p, u
    tail = ""
    try:
        tail = ANSI_RE.sub("", open(log_path, errors="replace").read())[-1500:]
    except OSError:
        pass
    exited = p.poll() is not None
    stop_app(p)
    raise RuntimeError(("the app exited (code %s) instead of serving a web page" % p.returncode if exited
                        else "no web page answered within %ds" % wait_s) + " (`%s`).\n%s" % (cmd, tail))


def port_clashes(p, log_path, settle_s=6):
    """Ports the app printed that another program on this machine also listens on.
    Both can bind (127.0.0.1 and *), so nothing fails; requests to localhost then reach the wrong program
    and the app breaks with odd errors. Returns ["port 3001 is also used by next-server (pid 67468)", ...]."""
    time.sleep(settle_s)   # an API often starts a moment after the web page
    try:
        out = ANSI_RE.sub("", open(log_path, errors="replace").read())
        own = os.getpgid(p.pid)
    except (OSError, ProcessLookupError):
        return []
    ports = sorted({int(m) for m in re.findall(r"https?://(?:localhost|127\.0\.0\.1|0\.0\.0\.0|\[::1?\]):(\d{2,5})", out)})
    found = []
    for port in ports:
        try:
            pids = subprocess.run(["lsof", "-nP", "-t", "-iTCP:%d" % port, "-sTCP:LISTEN"], capture_output=True, text=True,
                                  timeout=10).stdout.split()
        except (OSError, subprocess.TimeoutExpired):
            return found
        for pid in sorted(set(pids)):
            try:
                if os.getpgid(int(pid)) == own:
                    continue
                name = subprocess.run(["ps", "-o", "comm=", "-p", pid], capture_output=True, text=True, timeout=5).stdout.strip()
            except (OSError, ProcessLookupError, ValueError, subprocess.TimeoutExpired):
                continue
            found.append("port %d is also used by %s (pid %s), so requests to localhost:%d may reach it instead of this app"
                         % (port, os.path.basename(name) or "another program", pid, port))
    return found


def _answers(url):
    try:
        with urllib.request.urlopen(url, timeout=3):
            return True
    except urllib.error.HTTPError:
        return True
    except Exception:
        return False


def stop_app(p):
    if p is None:
        return
    try:
        os.killpg(p.pid, signal.SIGTERM)
        p.wait(timeout=10)
    except (OSError, subprocess.TimeoutExpired):
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass


def run_driver(spec, out_dir, timeout=None):
    """Run the click-through spec. Returns the driver's result dict (with "fatal" set if it could not run)."""
    os.makedirs(out_dir, exist_ok=True)
    fd, spec_path = tempfile.mkstemp(suffix=".json")
    with os.fdopen(fd, "w") as f:
        json.dump(spec, f)
    timeout = timeout or 90 + 60 * len(spec.get("flows") or []) + (90 if spec.get("crawl") else 0)
    try:
        r = subprocess.run(["node", os.path.join(DRIVER_DIR, "driver.mjs"), spec_path, out_dir],
                           cwd=DRIVER_DIR, capture_output=True, text=True, timeout=timeout)
        try:
            return json.load(open(os.path.join(out_dir, "result.json")))
        except (OSError, ValueError):
            return {"fatal": "the browser driver gave no result: " + (r.stderr or r.stdout)[-400:], "flows": [], "pages": []}
    except subprocess.TimeoutExpired:
        return {"fatal": "the browser driver took longer than %ds" % timeout, "flows": [], "pages": []}
    finally:
        os.remove(spec_path)


def inventory_text(result, limit=5000):
    """The crawled pages, as the tester sees them: what to click and fill, by the names on screen."""
    out = []
    for pg in result.get("pages", []):
        if pg.get("error"):
            out.append("PAGE %s: failed to load (%s)" % (pg["path"], pg["error"]))
            continue
        out.append("PAGE %s  title=%r\n  headings: %s\n  buttons: %s\n  links: %s\n  fields: %s\n  text: %s" % (
            pg["path"], pg.get("title", ""), "; ".join(pg.get("headings", [])), "; ".join(pg.get("buttons", [])),
            "; ".join("%s -> %s" % (l["text"], l["href"]) for l in pg.get("links", [])[:15]),
            "; ".join("%s (%s)" % (f["label"], f["type"]) for f in pg.get("fields", [])),
            pg.get("text", "")[:300].replace("\n", " | ")))
    return "\n".join(out)[:limit]
