#!/usr/bin/env python3
"""Factory dashboard: start the software factory from a web page instead of a terminal.

    python3 dashboard.py            -> http://localhost:8765   (or double-click "Factory Dashboard" on the Desktop)

Type a requirement, pick a starter and a model, press Start. The page shows the tasks, the live log, the report,
lets you send a change request mid-run, stop a run, open the folder, and try the finished app.
Listens on 127.0.0.1 only. Projects live in ~/factory-projects/<name>; settings, logs and keys live in
~/factory-projects/.runs/ (outside the project repos, so nothing secret is ever committed).
"""
import base64
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
PORT = int(os.environ.get("DASHBOARD_PORT", "8765"))
# Docker (see Dockerfile / compose.yaml): listen on all interfaces inside the container, reach the Mac's own
# services (Ollama) through an alias, and forward "Try the app" ports. All off when run directly on the Mac.
IN_DOCKER = os.environ.get("FACTORY_IN_DOCKER") == "1"
BIND = os.environ.get("DASHBOARD_HOST", "127.0.0.1")
LOCAL_ALIAS = os.environ.get("FACTORY_LOCALHOST_ALIAS", "")
APP_PORT_START = int(os.environ.get("APP_PORT_START", "8100"))
HOME = os.path.expanduser("~/factory-projects")
META = os.path.join(HOME, ".runs")
SETTINGS = os.path.join(META, "settings.json")
PROCS = {}      # name -> Popen of the factory run (so finished children are reaped)
APPS = {}       # name -> (Popen, url) of "Try the app" servers

TEMPLATES = {
    "python-web": {"label": "Python web app (standard library, unittest)", "dir": os.path.join(HERE, "templates", "python-web"),
                   "test": "python3 -m unittest discover -s tests -t .", "start": "{py} -m app.server {port}"},
    "nextjs-sunset": {"label": "Next.js + Sunset UI + Potato-ready (Vitest)", "git": "~/practice/drill-c", "rev": "d08c29f",
                      "node_modules": True, "start": "npm run dev -- -p {port}"},
    "native-mobile": {"label": "Native mobile app (Android Kotlin + iOS Swift)", "dir": os.path.join(HERE, "templates", "native-mobile"),
                      "test": "bash scripts/test.sh", "build": "bash scripts/build.sh", "launch": "bash scripts/run.sh",
                      "mac_only": True},
    "existing": {"label": "Existing repo (git URL or local folder)"},
}


# ------------------------------------------------------------------ helpers
def slug(text):
    s = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40]
    return s or "app"


def read_json(path, default=None):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def write_json(path, data, private=False):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w") as f:
        json.dump(data, f, indent=2)
    if private:
        os.chmod(path, 0o600)


AGENT_ROLES = {"analyst": ["analyze"], "planner": ["plan"], "coder": ["build"], "fixer": ["fix"], "tester": ["test"], "uat": ["review"]}
AGENT_LABELS = {"analyst": "Business analyst", "planner": "Planner", "coder": "Coder", "fixer": "Fixer",
                "tester": "Tester", "uat": "Final UAT reviewer"}
AGENT_GROUPS = {"Business analysis": ["analyst", "planner"], "Coding": ["coder", "fixer"],
                "Testing": ["tester"], "Final UAT": ["uat"]}
OLD_AGENT_KEYS = {"ba": ["analyst", "planner"], "coding": ["coder", "fixer"], "testing": ["tester"], "uat": ["uat"]}


def catalog():
    return read_json(os.path.join(HERE, "models.json"), {"providers": {}, "models": [], "presets": {}})


def settings():
    """Saved defaults: provider URLs and keys, paid-model prices, and the model + fallback for each agent."""
    cat = catalog()
    s = {"providers": {k: {"base_url": v.get("base_url", ""), "api_key": ""} for k, v in cat["providers"].items()},
         "prices": {m["id"]: {"in": m.get("price_in"), "out": m.get("price_out")} for m in cat["models"] if "price_in" in m},
         "agents": {a: {"model": "ollama::qwen2.5-coder:7b", "fallback": ""} for a in AGENT_ROLES}}
    saved = read_json(SETTINGS, {}) or {}
    for k, v in (saved.get("providers") or {}).items():
        if k in s["providers"]:              # providers removed from models.json are dropped
            s["providers"][k].update(v)
    for k, v in (saved.get("prices") or {}).items():
        s["prices"][k] = v
    saved_agents = {}
    for k, v in (saved.get("agents") or {}).items():   # settings saved with the older 4-agent keys still load
        for n in OLD_AGENT_KEYS.get(k, [k]):
            saved_agents.setdefault(n, v)
    for a in AGENT_ROLES:
        s["agents"][a].update(saved_agents.get(a) or {})
    s["git_token"] = str(saved.get("git_token") or "")
    s["floor"] = {"url": str((saved.get("floor") or {}).get("url") or ""), "token": str((saved.get("floor") or {}).get("token") or "")}
    return s


def merge_settings(body):
    """Form values over saved settings; an empty API key field keeps the saved key."""
    s = settings()
    for k, v in (body.get("providers") or {}).items():
        p = s["providers"].setdefault(k, {"base_url": "", "api_key": ""})
        if v.get("base_url") is not None:
            p["base_url"] = str(v["base_url"]).strip()
        if v.get("api_key"):
            p["api_key"] = str(v["api_key"]).strip()
    for k, v in (body.get("prices") or {}).items():
        s["prices"][k] = {"in": v.get("in"), "out": v.get("out")}
    for a, v in (body.get("agents") or {}).items():
        if a in s["agents"]:
            s["agents"][a].update({f: str(v.get(f) or "").strip() for f in ("model", "fallback")})
    if str(body.get("git_token") or "").strip():
        s["git_token"] = str(body["git_token"]).strip()
    fl = body.get("floor") or {}
    if fl.get("url") is not None:
        s["floor"]["url"] = str(fl["url"]).strip()
    if str(fl.get("token") or "").strip():
        s["floor"]["token"] = str(fl["token"]).strip()
    return s


def provider_of(model_id):
    return model_id.split("::", 1)[0] if "::" in model_id else "ollama"


def tier_of(model_id):
    return (catalog()["providers"].get(provider_of(model_id)) or {}).get("tier", "free")


def llm_config(s, base_llm):
    cat = catalog()
    used, models = [], {}
    for a, roles in AGENT_ROLES.items():
        ag = s["agents"][a]
        if not ag["model"]:
            raise ValueError("Choose a model for %s." % AGENT_LABELS[a])
        chain = [m if "::" in m else "ollama::" + m for m in (ag["model"], ag["fallback"]) if m]
        for m in chain:
            prov = provider_of(m)
            p = s["providers"].get(prov) or {}
            info = cat["providers"].get(prov) or {}
            name = info.get("label", prov)
            if not p.get("base_url"):
                raise ValueError("%s uses %s, but its URL is empty. Fill it in under Providers." % (AGENT_LABELS[a], name))
            if info.get("needs_key") and not p.get("api_key"):
                raise ValueError("%s uses %s, which needs an API key. Add it under Providers%s."
                                 % (AGENT_LABELS[a], name, " (get one at %s)" % info["signup"] if info.get("signup") else ""))
            if prov not in used:
                used.append(prov)
        for r in roles:
            models[r] = chain
    models["default"] = models["build"]
    first = provider_of(models["build"][0])
    llm = dict(base_llm)
    llm.update(base_url=host_url(s["providers"][first]["base_url"]), api_key=s["providers"][first]["api_key"],
               kind=(cat["providers"].get(first) or {}).get("tier", "free"), endpoints={}, models=models)
    for prov in used:
        p = s["providers"][prov]
        prices = {mid.split("::", 1)[1]: v for mid, v in s["prices"].items() if mid.startswith(prov + "::")}
        llm["endpoints"][prov] = {"base_url": host_url(p["base_url"]), "api_key": p["api_key"],
                                  "kind": (cat["providers"].get(prov) or {}).get("tier", "free"), "prices": prices}
    return llm


def public_settings(s):
    out = json.loads(json.dumps(s))
    for p in out["providers"].values():
        p["has_api_key"] = bool(p.pop("api_key", ""))
    out["has_git_token"] = bool(out.pop("git_token", ""))
    out["floor"] = {"url": out["floor"]["url"], "has_token": bool(out["floor"]["token"])}
    return out


def run_env(s, floor=False):
    """Environment for a factory run: secrets go here, never into a file in the project.
    Factory Floor (the event's big screen) only when the run asked for it: a practice run must never send `done`."""
    env = dict(os.environ, PYTHONUNBUFFERED="1")
    if s.get("git_token"):
        env["FACTORY_GIT_TOKEN"] = s["git_token"]
    env.pop("FACTORY_FLOOR_URL", None)
    env.pop("FACTORY_FLOOR_TOKEN", None)
    if floor and s["floor"]["url"]:
        env["FACTORY_FLOOR_URL"] = s["floor"]["url"]
        if s["floor"]["token"]:
            env["FACTORY_FLOOR_TOKEN"] = s["floor"]["token"]
    return env


def check_open_models(cfg):
    """After the reveal the event allows only free sources and open-weight models: no Claude in any form."""
    from factory.llm import closed_models
    if cfg.get("llm", {}).get("allow_closed_models"):
        return
    bad = closed_models(cfg["llm"].get("models"))
    if bad:
        raise ValueError("%s is not allowed in a run: use a free or open-weight model. (To test outside the event, "
                         "set \"allow_closed_models\": true under llm in config.json.)" % ", ".join(bad))


def clone_repo(src, dest, token=""):
    """Clone a git URL without ever waiting for a password prompt (the dashboard has no terminal).
    For a private HTTPS repo the access token goes in a one-off header: it is not written into the clone's .git/config."""
    cmd = ["git"]
    if token and src.startswith("https://"):
        basic = base64.b64encode(("x-access-token:" + token).encode()).decode()
        cmd += ["-c", "credential.helper=", "-c", "http.extraHeader=Authorization: Basic " + basic]
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never", GIT_ASKPASS="", SSH_ASKPASS="")
    env.pop("DISPLAY", None)
    try:
        r = subprocess.run(cmd + ["clone", "-q", src, dest], capture_output=True, text=True, timeout=600,
                           env=env, stdin=subprocess.DEVNULL)
    except subprocess.TimeoutExpired:
        r = subprocess.CompletedProcess(cmd, 1, "", "timed out after 10 minutes")
    if r.returncode == 0:
        return
    shutil.rmtree(dest, ignore_errors=True)
    err = (r.stderr or "").replace(token, "***") if token else (r.stderr or "")
    low = err.lower()
    if any(k in low for k in ("repository not found", "could not read username", "terminal prompts disabled",
                              "authentication failed", "invalid username or password", "403", "401")):
        if src.startswith("git@"):
            raise ValueError("git clone failed: this Mac's SSH key has no access to %s. Use the https:// URL with an access token instead." % src)
        raise ValueError(("git clone failed: the access token was refused for %s. Check that it is not expired and can read this repository "
                          "(fine-grained token: Contents → Read-only)." if token else
                          "git clone failed: %s is private (or the URL is wrong). Paste a GitHub access token with read access "
                          "in the “Access token” field under the URL and start again.") % src)
    raise ValueError("git clone failed: " + err.strip()[-300:])


def alive(name):
    p = PROCS.get(name)
    if p is not None:
        return p.poll() is None
    pid = (read_json(os.path.join(META, name, "run.json"), {}) or {}).get("pid")
    if not pid:
        return False
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


def host_url(url):
    """In Docker, 'localhost' is the container: point it at the Mac (host.docker.internal) instead."""
    if not LOCAL_ALIAS or not url:
        return url
    return re.sub(r"//(localhost|127\.0\.0\.1)(?=[:/]|$)", "//" + LOCAL_ALIAS, url)


def list_models(base_url, api_key):
    base_url = host_url(base_url)
    try:
        return _list_models(base_url, api_key)
    except urllib.error.HTTPError as e:
        body = e.read()[:300].decode(errors="replace")
        if e.code == 403 and "1010" in body:
            raise ValueError("the provider's firewall blocked this request (HTTP 403, Cloudflare 1010), not the key. Try again; "
                             "if it keeps happening, a VPN or network filter may be in the way.")
        if e.code in (401, 403):
            raise ValueError("the API key was rejected (HTTP %d). Check the key." % e.code)
        raise ValueError("HTTP %d from %s" % (e.code, base_url))


def _list_models(base_url, api_key):
    headers = {"User-Agent": "software-factory/1.0"}       # Groq's Cloudflare blocks Python's default User-Agent
    if api_key:
        headers["Authorization"] = "Bearer " + api_key
    req = urllib.request.Request(base_url.rstrip("/") + "/models", headers=headers)
    with urllib.request.urlopen(req, timeout=8) as r:
        data = json.loads(r.read().decode())
    return sorted(m.get("id") for m in data.get("data", []) if m.get("id"))


def free_port(start):
    for p in range(start, start + 100):
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", p)) != 0:
                return p
    raise RuntimeError("no free port")


def git(cwd, *args):
    return subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True)


# ------------------------------------------------------------------ runs
def save_sources(folder, files):
    """Keep the text of uploaded requirement documents next to the work, for traceability."""
    for f in files or []:
        name = re.sub(r"[^A-Za-z0-9._-]+", "_", os.path.basename(f.get("name") or "file"))
        os.makedirs(folder, exist_ok=True)
        with open(os.path.join(folder, name + ".txt"), "w") as out:
            out.write(f.get("text") or "")


def create_run(body):
    req_text = (body.get("requirement") or "").strip()
    if len(req_text) < 15:
        raise ValueError("Write the requirement first (a few sentences).")
    tpl = body.get("template", "python-web")
    if tpl not in TEMPLATES:
        raise ValueError("unknown starter")
    if IN_DOCKER and TEMPLATES[tpl].get("mac_only"):
        raise ValueError("The native mobile starter needs Xcode and the Android SDK on the Mac. Run the dashboard with python3 dashboard.py instead of Docker.")
    llm_config(merge_settings(body), {})   # fail fast on a bad agent setup, before any folder is created
    name = slug(body.get("name") or req_text.split("\n")[0])
    base_name, k = name, 2
    while os.path.exists(os.path.join(META, name)):
        name, k = "%s-%d" % (base_name, k), k + 1
    meta = os.path.join(META, name)
    os.makedirs(meta)

    if tpl == "existing":
        src = (body.get("source") or "").strip()
        if re.match(r"^(https://|git@)", src):
            repo = os.path.join(HOME, name)
            typed = str(body.get("git_token") or "").strip()
            saved_token = settings()["git_token"]
            token = typed or saved_token
            try:
                clone_repo(src, repo, token)
            except ValueError:
                if not (typed and saved_token and typed != saved_token):
                    shutil.rmtree(meta)
                    raise
                try:   # the typed token (often a browser autofill) was refused: the saved one may work
                    clone_repo(src, repo, saved_token)
                    token, typed = saved_token, ""
                    body["git_token"] = ""   # and the run pushes with the saved one too
                except ValueError:
                    shutil.rmtree(meta)
                    raise
            if typed:   # it worked: keep the token for the next private repo
                saved = read_json(SETTINGS, {}) or {}
                saved["git_token"] = token
                write_json(SETTINGS, saved, private=True)
        else:
            repo = os.path.abspath(os.path.expanduser(src))
            if not os.path.isdir(repo):
                shutil.rmtree(meta)
                raise ValueError("folder not found: " + src)
        req_path = os.path.join(meta, "REQUIREMENT.md")
    else:
        repo = os.path.join(HOME, name)
        t = TEMPLATES[tpl]
        if "dir" in t:
            shutil.copytree(t["dir"], repo, ignore=shutil.ignore_patterns("__pycache__"))
        else:
            src = os.path.expanduser(t["git"])
            os.makedirs(repo)
            arch = subprocess.run("git -C '%s' archive %s | tar -x -C '%s'" % (src, t["rev"], repo), shell=True,
                                  capture_output=True, text=True)
            if arch.returncode:
                raise ValueError("could not copy starter: " + arch.stderr[-300:])
            if t.get("node_modules") and not IN_DOCKER and os.path.isdir(os.path.join(src, "node_modules")):   # Mac builds; Docker runs npm install
                subprocess.run(["cp", "-cR", os.path.join(src, "node_modules"), repo])   # APFS clone: instant
        req_path = os.path.join(repo, "REQUIREMENT.md")
        with open(req_path, "w") as f:
            f.write(req_text + "\n")
        save_sources(os.path.join(repo, "docs", "requirements"), body.get("files"))
        git(repo, "init", "-q")
        git(repo, "add", "-A")
        git(repo, "-c", "user.name=factory", "-c", "user.email=factory@localhost", "commit", "-qm", "starter + requirement")
    if tpl == "existing":
        with open(req_path, "w") as f:
            f.write(req_text + "\n")
        save_sources(os.path.join(meta, "sources"), body.get("files"))

    # config for this run, outside the repo (it may hold an API key)
    s = merge_settings(body)
    cfg = read_json(os.path.join(HERE, "config.json")) or read_json(os.path.join(HERE, "config.example.json"))
    allow = (cfg.get("llm") or {}).get("allow_closed_models")
    cfg["llm"] = llm_config(s, cfg["llm"])
    cfg["llm"]["allow_closed_models"] = bool(allow)
    try:
        check_open_models(cfg)
    except ValueError:
        shutil.rmtree(meta, ignore_errors=True)
        raise
    if provider_of(s["agents"]["coder"]["model"]) == "ollama":   # small local coder: smaller prompts work better
        cfg["max_context_chars"], cfg["max_standards_chars"], cfg["llm"]["timeout_s"] = 12000, 6000, 600
    if provider_of(s["agents"]["coder"]["model"]) == "event":    # shared GPUs at ~13 tokens a second: wait longer, ask for less
        cfg["llm"]["timeout_s"], cfg["llm"]["max_tokens"] = max(cfg["llm"].get("timeout_s", 300), 900), 8000
    minutes = int(body.get("minutes") or 30)
    watch = int(body.get("watch_minutes") or 0)
    cfg["hard_stop"] = "%dm" % minutes
    if str(body.get("push_branch") or "").strip():   # e.g. work after a hand-in, without touching main
        cfg["push_branch"] = str(body["push_branch"]).strip()
    cfg["watch_until"] = "%dm" % watch if watch else ""
    cfg["watch_interval_s"] = 10
    cmds = dict(cfg.get("commands") or {})
    for k in ("install", "build", "lint", "test"):
        v = (body.get("cmd_" + k) or "").strip()
        cmds[k] = "" if v.lower().strip(" ()") in ("auto", "auto-detected", "autodetect", "detect", "default", "none", "-") else v
    for k in ("test", "build"):                 # the starter's own commands, unless the form gave others
        if not cmds[k] and TEMPLATES[tpl].get(k):
            cmds[k] = TEMPLATES[tpl][k]
    cfg["commands"] = cmds
    cfg_path = os.path.join(meta, "config.json")
    write_json(cfg_path, cfg, private=True)
    if body.get("save_default"):
        write_json(SETTINGS, s, private=True)

    log = open(os.path.join(meta, "run.log"), "w")
    report_floor = bool(body.get("report_floor"))
    env = run_env(settings() if not body.get("git_token") else merge_settings(body), report_floor)
    p = subprocess.Popen([sys.executable, os.path.join(HERE, "run.py"), "run", "--repo", repo, "--req", req_path, "--config", cfg_path],
                         cwd=HERE, stdout=log, stderr=subprocess.STDOUT, start_new_session=True, env=env)
    PROCS[name] = p
    write_json(os.path.join(meta, "run.json"), {"name": name, "repo": repo, "template": tpl, "pid": p.pid,
                                                "source": (body.get("source") or "").strip() if tpl == "existing" else "",
                                                "created": time.strftime("%Y-%m-%d %H:%M:%S"), "minutes": minutes,
                                                "report_floor": report_floor,
                                                "model": s["agents"]["coder"]["model"].split("::")[-1], "requirement": req_text,
                                                "agents": {a: dict(v, label=AGENT_LABELS[a], tier=tier_of(v["model"])) for a, v in s["agents"].items()}})
    return name


def run_info(name, full=False):
    meta = os.path.join(META, name)
    r = read_json(os.path.join(meta, "run.json"))
    if not r:
        return None
    st = read_json(os.path.join(r["repo"], ".factory", "state.json"), {}) or {}
    tasks = st.get("tasks", [])
    info = {"name": name, "repo": r["repo"], "template": r["template"], "created": r["created"], "model": r.get("model"),
            "running": alive(name), "phase": st.get("phase", "starting"), "fatal": st.get("fatal"),
            "done": sum(t["status"] == "done" for t in tasks), "total": len(tasks),
            "failed": sum(t["status"] == "failed" for t in tasks),
            "app_url": APPS[name][1] if name in APPS and APPS[name][0].poll() is None else None,
            "can_try": bool(TEMPLATES.get(r["template"], {}).get("start")
                            or (TEMPLATES.get(r["template"], {}).get("launch") and not IN_DOCKER)),
            "launches": bool(TEMPLATES.get(r["template"], {}).get("launch")),
            "launch": launch_status(name)}
    if not info["running"] and info["phase"] not in ("done",):
        info["phase"] = "stopped" if st else "failed to start"
    info["minutes"] = r.get("minutes", 30)
    info["own_folder"] = bool(own_folder(r))
    info["started_ts"] = time.mktime(time.strptime(r.get("started") or r["created"], "%Y-%m-%d %H:%M:%S"))
    info["retries"] = r.get("retries", 0)
    acc = str((st.get("acceptance") or {}).get("result") or "")
    acc_bad = bool(acc) and not acc.startswith(("all acceptance tests pass", "acceptance tests failed at first; the code"))
    info["can_retry"] = not info["running"] and (info["failed"] > 0 or any(t["status"] == "skipped" for t in tasks)
                                                 or bool(info["fatal"]) or info["phase"] != "done" or acc_bad)
    info["finished"] = st.get("finished")
    from factory import questions as Q
    info["questions"] = Q.open_questions(r["repo"]) if info["running"] else []
    info["decisions"] = st.get("decisions") or []
    info["browser"] = st.get("browser")
    last = ""
    try:
        with open(os.path.join(meta, "run.log"), "rb") as f:
            f.seek(max(0, os.path.getsize(f.name) - 6000))
            tail = f.read().decode(errors="replace").strip().split("\n")
        events = [l for l in tail if re.match(r"^\[\d\d:\d\d:\d\d\] ", l)]
        last = events[-1] if events else ""
        info["last_event"] = re.sub(r"\s+", " ", last[11:])[:140]
    except OSError:
        info["last_event"] = ""
    ph = info["phase"]
    if ph in ("init", "starting"):
        stage = "setup"
    elif ph in ("analyze", "plan", "review", "done", "watching"):
        stage = {"watching": "watch"}.get(ph, ph)
    elif ph == "build":
        current = next((t for t in tasks if t["status"] == "in_progress"), None)
        if st.get("stage") == "browser" or (current and current["id"].startswith("BR")):
            stage = "browser"
        else:
            stage = "test" if ("acceptance" in last or "role=test" in last or (current and current["id"].startswith("AT"))) else "build"
    else:
        stage = ph
    info["stage"] = stage
    info["current_task"] = next(({"id": t["id"], "title": t["title"], "attempts": t.get("attempts", 0)}
                                 for t in tasks if t["status"] == "in_progress"), None)
    if full:
        info["requirement"] = r.get("requirement", "")
        hist = task_history(r["repo"])
        info["tasks"] = [dict({k: t.get(k) for k in ("id", "title", "status", "attempts", "commit", "description",
                                                     "started", "finished", "files_to_change", "acceptance")},
                              cr=t.get("change_request"), error=(t.get("last_error") or "")[:1500],
                              notes=(t.get("notes") or [])[-5:], history=hist.get(t["id"], [])) for t in tasks]
        info["change_requests"] = [{"n": c["n"], "received": c["received"], "added": c["added"]} for c in st.get("change_requests", [])]
        info["acceptance"] = (st.get("acceptance") or {}).get("result")
        sys.path.insert(0, HERE)
        from factory.report import criterion_verdicts
        info["criteria"] = [{"text": ac, "mark": mark, "evidence": ev} for ac, mark, ev in criterion_verdicts(st)]
        info["assumptions"] = (st.get("analysis") or {}).get("assumptions", [])
        usage = st.get("llm_usage_by_role") or {}
        info["agents"] = []
        for a, roles in AGENT_ROLES.items():
            cfg_a = (r.get("agents") or {}).get(a) or {}
            u = {"calls": 0, "prompt_tokens": 0, "completion_tokens": 0, "seconds": 0.0, "cost_usd": 0.0, "models": {}}
            for role in roles:
                for k in ("calls", "prompt_tokens", "completion_tokens", "seconds", "cost_usd"):
                    u[k] += (usage.get(role) or {}).get(k, 0) or 0
                for m, n in ((usage.get(role) or {}).get("models") or {}).items():
                    u["models"][m] = u["models"].get(m, 0) + n
            info["agents"].append(dict(u, agent=AGENT_LABELS[a], tier=cfg_a.get("tier", "free"),
                                       model=cfg_a.get("model") or r.get("model"), fallback=cfg_a.get("fallback", "")))
        tot = st.get("llm_usage") or {}
        info["usage"] = {k: tot.get(k, 0) for k in ("calls", "prompt_tokens", "completion_tokens", "seconds", "cost_usd")}
        try:
            with open(os.path.join(meta, "run.log"), errors="replace") as f:
                info["log"] = f.read()[-60000:]
        except OSError:
            info["log"] = ""
        try:
            with open(os.path.join(r["repo"], ".factory", "REPORT.md"), errors="replace") as f:
                info["report"] = f.read()
        except OSError:
            info["report"] = ""
    return info


def all_runs():
    if not os.path.isdir(META):
        return []
    out = [run_info(n) for n in os.listdir(META) if os.path.isdir(os.path.join(META, n))]
    return sorted((x for x in out if x), key=lambda x: x["created"], reverse=True)


TEXT_EXT = {".md", ".txt", ".markdown", ".json", ".yaml", ".yml", ".csv", ".xml", ".feature", ".rst", ".log", ".ini", ".toml",
            ".py", ".js", ".ts", ".tsx", ".jsx", ".java", ".sql", ".html", ".htm"}
OFFICE_EXT = {".docx", ".doc", ".rtf", ".odt", ".rtfd", ".wordml", ".webarchive"}
PDF_JXA = ('ObjC.import("PDFKit"); function run(argv){ var d=$.PDFDocument.alloc.initWithURL($.NSURL.fileURLWithPath(argv[0]));'
           ' return d.js ? d.string.js : ""; }')
MAX_UPLOAD = 15 * 1024 * 1024
MAX_REQ_CHARS = 30000


def office_xml_text(path, ext):
    """Text of a .docx or .odt without Word or textutil: paragraphs from the zipped XML."""
    import html
    import zipfile
    member = "word/document.xml" if ext == ".docx" else "content.xml"
    try:
        with zipfile.ZipFile(path) as z:
            xml = z.read(member).decode("utf-8", errors="replace")
    except (zipfile.BadZipFile, KeyError) as e:
        raise ValueError("not a valid %s file (%s)" % (ext, e))
    xml = re.sub(r"</w:p>|</text:p>|</text:h>|<w:br/>|<w:tab/>", lambda m: "\t" if "tab" in m.group() else "\n", xml)
    return html.unescape(re.sub(r"<[^>]+>", "", xml))


def extract_text(filename, data):
    """Uploaded file -> plain text, on this Mac only: text files directly, Word/RTF via textutil, PDF via PDFKit."""
    import base64
    import tempfile
    raw = base64.b64decode(data)
    if len(raw) > MAX_UPLOAD:
        raise ValueError("%s is larger than 15 MB." % filename)
    ext = os.path.splitext(filename.lower())[1]
    if ext in TEXT_EXT or not ext:
        text = raw.decode("utf-8", errors="replace")
        if ext in (".html", ".htm"):
            text = re.sub(r"<(script|style)[^>]*>.*?</\1>", " ", text, flags=re.S | re.I)
            text = re.sub(r"<[^>]+>", " ", text)
    elif ext in OFFICE_EXT or ext == ".pdf":
        os.makedirs(os.path.join(META, ".uploads"), exist_ok=True)
        with tempfile.NamedTemporaryFile(suffix=ext, dir=os.path.join(META, ".uploads"), delete=False) as f:
            f.write(raw)
            tmp = f.name
        try:
            if ext == ".pdf" and shutil.which("osascript"):
                r = subprocess.run(["osascript", "-l", "JavaScript", "-e", PDF_JXA, tmp], capture_output=True, text=True, timeout=60)
            elif ext == ".pdf" and shutil.which("pdftotext"):      # Linux / Docker: poppler-utils
                r = subprocess.run(["pdftotext", "-layout", tmp, "-"], capture_output=True, text=True, timeout=60)
            elif shutil.which("textutil"):
                r = subprocess.run(["textutil", "-convert", "txt", "-stdout", tmp], capture_output=True, text=True, timeout=60)
            elif ext in (".docx", ".odt"):                          # Linux / Docker: read the document XML directly
                r = subprocess.CompletedProcess([], 0, office_xml_text(tmp, ext), "")
            else:
                raise ValueError("%s: this file type can't be read here. Save it as PDF or .docx and try again." % filename)
            if r.returncode != 0:
                raise ValueError("could not read %s: %s" % (filename, r.stderr.strip()[-200:]))
            text = r.stdout
        finally:
            os.remove(tmp)
    else:
        raise ValueError("%s: unsupported file type. Use .md, .txt, .pdf, .docx, .doc, .rtf or .html." % filename)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text).strip()
    if not text:
        raise ValueError("%s has no readable text (a scanned PDF needs OCR first)." % filename)
    truncated = len(text) > MAX_REQ_CHARS
    return {"name": filename, "text": text[:MAX_REQ_CHARS], "chars": len(text), "truncated": truncated}


def send_cr(name, text):
    r = read_json(os.path.join(META, name, "run.json"))
    if not text.strip():
        raise ValueError("Write the change request first.")
    n = len([f for f in os.listdir(r["repo"]) if f.startswith("CHANGE_REQUEST")]) + 1
    path = os.path.join(r["repo"], "CHANGE_REQUEST-%d.md" % n)
    with open(path, "w") as f:
        f.write("# Change request %d\n\n%s\n" % (n, text.strip()))
    return os.path.basename(path)


def stop_run(name):
    r = read_json(os.path.join(META, name, "run.json"))
    fdir = os.path.join(r["repo"], ".factory")
    if alive(name) and os.path.isdir(fdir):     # a person stopping the run is an intervention: the report and the screen count it
        with open(os.path.join(fdir, "human.jsonl"), "a") as f:
            f.write(json.dumps({"t": time.strftime("%Y-%m-%dT%H:%M:%S"), "kind": "stop", "detail": "a person stopped the run"}) + "\n")
    try:
        os.killpg(r["pid"], signal.SIGTERM)
    except OSError:
        pass


def own_folder(r):
    """The project folder, if the factory made it (a starter, or a clone it made under ~/factory-projects).
    A local folder the person pointed an "existing" run at is theirs, never ours to delete."""
    repo = os.path.realpath(r.get("repo") or "")
    if (not repo or os.path.dirname(repo) != os.path.realpath(HOME) or os.path.basename(repo) != r.get("name")
            or repo == os.path.realpath(META)):
        return None
    if r.get("template") == "existing" and not re.match(r"^(https://|git@)", str(r.get("source") or "")):
        return None
    return repo


def delete_run(name, delete_files):
    """Remove a run from the dashboard and, if asked, its project folder. Refuses while it is running."""
    meta = os.path.join(META, name)
    r = read_json(os.path.join(meta, "run.json"))
    if not r:
        raise ValueError("No such run.")
    if alive(name):
        raise ValueError("This run is still going. Stop it first, then delete it.")
    stop_app(name)
    PROCS.pop(name, None)
    folder = own_folder(r) if delete_files else None
    if folder and os.path.isdir(folder):
        shutil.rmtree(folder)
    shutil.rmtree(meta)
    return {"deleted_folder": folder, "kept_folder": None if folder else r.get("repo")}


def task_history(repo):
    """Per task, what happened and when (from the run's event log), oldest first."""
    hist, retry_ids = {}, []
    try:
        with open(os.path.join(repo, ".factory", "log.jsonl"), errors="replace") as f:
            for line in f:
                try:
                    e = json.loads(line)
                except ValueError:
                    continue
                ev = e.get("event")
                if ev == "retry":
                    for tid in str(e.get("tasks") or "").split(","):
                        if tid and tid != "-":
                            hist.setdefault(tid, []).append({"t": e.get("t"), "event": "retry"})
                    continue
                tid = e.get("id")
                if not tid or not ev or ev.startswith("llm"):
                    continue
                keep = {k: e[k] for k in ("attempt", "attempts", "ok", "changed", "apply_errors", "commit", "files") if k in e}
                hist.setdefault(tid, []).append(dict(t=e.get("t"), event=ev, **keep))
    except OSError:
        pass
    return {k: v[-40:] for k, v in hist.items()}


STACK_TEXT = {
    "python-web": "Python 3 standard-library web server (app/server.py routes) with plain HTML pages, a little inline CSS and "
                  "vanilla JavaScript that calls the app's own /api endpoints; unittest tests. No frameworks.",
    "nextjs-sunset": "Next.js App Router with TypeScript; screens use the Sunset UI React component library; "
                     "API routes under app/api; Vitest tests.",
    "native-mobile": "Native mobile apps for BOTH platforms with the same screens: Android in Kotlin with Jetpack Compose "
                     "(Material 3) and iOS in Swift with SwiftUI; logic in plain Kotlin/Swift with unit tests; no extra libraries.",
    "existing": "an existing repository; follow its stack.",
}


def plain(v):
    """Model output -> one readable line; weaker models return objects where a sentence was asked for."""
    if isinstance(v, dict):
        return ", ".join("%s: %s" % (k, plain(x)) for k, x in v.items() if x not in (None, "", [], {}))
    if isinstance(v, list):
        return "; ".join(plain(x) for x in v)
    return str(v).strip()


def design_md(d):
    """High-level design JSON -> markdown the person can edit and the factory reads as part of the requirement."""
    def bullets(items):
        items = items if isinstance(items, list) else [items]
        return "".join("- %s\n" % plain(i) for i in items if plain(i))
    out = ["### Summary\n%s\n" % str(d.get("summary", "")).strip()]
    screens = d.get("screens") or []
    if screens:
        out.append("### Screens")
        for sc in [x for x in screens if isinstance(x, dict)]:
            out.append("#### %s%s\n%s" % (sc.get("name", "Screen"), " (`%s`)" % sc["route"] if sc.get("route") else "",
                                           ("Purpose: %s\n" % sc["purpose"]) if sc.get("purpose") else ""))
            for label, key in (("Shows", "elements"), ("Actions", "actions"), ("States", "states")):
                if sc.get(key):
                    out.append("%s:\n%s" % (label, bullets(sc[key])))
    elif d.get("has_ui") is False:
        out.append("### Screens\nNone: this is an API/service without its own screens.\n")
    if d.get("flows"):
        out.append("### User flows\n" + bullets(d["flows"]))
    if d.get("api"):
        out.append("### API\n" + "".join(
            "- `%s %s`: %s%s%s%s\n" % (a.get("method", ""), a.get("path", ""), plain(a.get("purpose", "")),
                                       "; request: %s" % plain(a["request"]) if a.get("request") else "",
                                       "; response: %s" % plain(a["response"]) if a.get("response") else "",
                                       "; errors: %s" % plain(a["errors"]) if a.get("errors") else "")
            if isinstance(a, dict) else "- %s\n" % plain(a) for a in d["api"]))
    if d.get("data"):
        out.append("### Data\n" + "".join("- **%s** (%s): %s\n" % (e.get("entity", ""), plain(e.get("storage") or "storage not set"),
                                                                   ", ".join(plain(f) for f in e.get("fields") or []))
                                           if isinstance(e, dict) else "- %s\n" % plain(e) for e in d["data"]))
    if d.get("rules"):
        out.append("### Business rules\n" + bullets(d["rules"]))
    if d.get("out_of_scope"):
        out.append("### Out of scope\n" + bullets(d["out_of_scope"]))
    return "\n".join(out).strip() + "\n"


def explain_llm_error(err, model_id):
    """A model call failed: say why in plain words, and what to do about it."""
    who = "The Business analyst's model (%s)" % model_id.split("::")[-1]
    low = err.lower()
    if "free-models-per-day" in low or ("429" in err and "openrouter" in model_id):
        return ("%s can't answer: the free OpenRouter limit of 50 requests a day is used up. It resets at midnight UTC "
                "(5:30 AM IST). To continue now, pick another model for the Business analyst on the Team step "
                "(for example Ollama on this Mac), or add credits to your OpenRouter account." % who)
    if "429" in err:
        return "%s is rate-limited right now. Wait a minute and try again, or pick another model on the Team step." % who
    if "401" in err or "403" in err:
        return "%s refused the API key. Check the key under Providers." % who
    if "404" in err:
        return "%s doesn't exist at this provider any more. Pick another model on the Team step." % who
    if "urlerror" in low or "connection refused" in low or "nodename" in low or "timed out" in low:
        return "%s can't be reached. Check your internet connection (or that Ollama is running) and try again." % who
    return "%s did not answer: %s" % (who, err[-300:])


def design_brd(body):
    """One call to the Business analyst's model: BRD -> high-level design + questions for the person (UI first)."""
    from factory.llm import LLM, LLMError, extract_json
    req = (body.get("requirement") or "").strip()
    if len(req) < 15:
        raise ValueError("Write the requirement first (a few sentences).")
    s = merge_settings({"agents": body.get("agents") or {}, "providers": {}})
    base = read_json(os.path.join(HERE, "config.json")) or read_json(os.path.join(HERE, "config.example.json"))
    cfg = llm_config(s, base["llm"])
    cfg["retries"] = 2
    with open(os.path.join(HERE, "prompts", "design.md")) as f:
        system = f.read()
    user = "STACK: %s\n\nBRD:\n%s" % (STACK_TEXT.get(body.get("template"), STACK_TEXT["existing"]), req[:60000])
    llm = LLM(cfg, lambda *a, **k: None)
    try:
        reply = llm.chat("analyze", system, user)
        d = extract_json(reply)
    except LLMError as e:
        raise ValueError(explain_llm_error(str(e), cfg["models"]["analyze"][0]))
    except ValueError:
        raise ValueError("The model's reply was not a valid design. Try again, or pick a stronger model for the Business analyst.")
    if not isinstance(d, dict):
        raise ValueError("The model's reply was not a valid design. Try again.")
    qs = [q for q in (d.get("questions") or []) if isinstance(q, dict) and str(q.get("question", "")).strip()][:8]
    return {"design": design_md(d), "has_ui": bool(d.get("has_ui")), "screens": len(d.get("screens") or []),
            "questions": [{"topic": str(q.get("topic") or "other"), "question": str(q["question"]).strip(),
                           "why": str(q.get("why") or ""), "suggestion": str(q.get("suggestion") or "")} for q in qs],
            "model": cfg["models"]["analyze"][0].split("::")[-1], "usage": llm.usage}


def retry_run(name, task=None):
    """Continue a finished, crashed or stopped run: failed and skipped tasks get a fresh set of attempts
    (or just `task`, when given). Uses the current agent models and LLM limits from the settings,
    so a stronger model can be chosen first."""
    if alive(name):
        raise ValueError("This run is still going.")
    meta = os.path.join(META, name)
    r = read_json(os.path.join(meta, "run.json"))
    if task:
        st = read_json(os.path.join(r["repo"], ".factory", "state.json"), {}) or {}
        t = next((t for t in st.get("tasks") or [] if t.get("id") == task), None)
        if not t:
            raise ValueError("There is no task %s in this run." % task)
        if t.get("status") not in ("failed", "skipped"):
            raise ValueError("Only a failed or skipped task can be retried; %s is %s." % (task, t.get("status")))
    cfg_path = os.path.join(meta, "config.json")
    cfg = read_json(cfg_path)
    if not cfg:
        raise ValueError("This run has no saved configuration to retry with.")
    s = settings()
    base = read_json(os.path.join(HERE, "config.json")) or read_json(os.path.join(HERE, "config.example.json"))
    cfg["llm"] = llm_config(s, base["llm"])
    cfg["llm"]["allow_closed_models"] = bool(base["llm"].get("allow_closed_models"))
    check_open_models(cfg)
    cfg["max_context_chars"] = base.get("max_context_chars", 60000)
    cfg["max_standards_chars"] = base.get("max_standards_chars", cfg.get("max_standards_chars", 12000))
    if provider_of(s["agents"]["coder"]["model"]) == "ollama":   # small local coder: smaller prompts work better
        cfg["max_context_chars"], cfg["max_standards_chars"], cfg["llm"]["timeout_s"] = 12000, 6000, 600
    if provider_of(s["agents"]["coder"]["model"]) == "event":    # shared GPUs at ~13 tokens a second: wait longer, ask for less
        cfg["llm"]["timeout_s"], cfg["llm"]["max_tokens"] = max(cfg["llm"].get("timeout_s", 300), 900), 8000
    cfg["hard_stop"] = "%dm" % r.get("minutes", 30)
    write_json(cfg_path, cfg, private=True)
    args = [sys.executable, os.path.join(HERE, "run.py"), "run", "--repo", r["repo"], "--config", cfg_path]
    args += ["--retry-task", task] if task else ["--retry"]
    if not os.path.exists(os.path.join(r["repo"], ".factory", "state.json")):   # it never got going: start it over
        req = next((f for f in (os.path.join(r["repo"], "REQUIREMENT.md"), os.path.join(meta, "REQUIREMENT.md")) if os.path.exists(f)), None)
        if not req:
            raise ValueError("The requirement file is missing, so the run cannot be retried.")
        args += ["--req", req]
    log = open(os.path.join(meta, "run.log"), "a")
    log.write("\n[%s] ---------------- retry%s requested from the dashboard\n" % (time.strftime("%H:%M:%S"), " of " + task if task else ""))
    log.flush()
    p = subprocess.Popen(args, cwd=HERE, stdout=log, stderr=subprocess.STDOUT, start_new_session=True, env=run_env(s, r.get("report_floor", False)))
    PROCS[name] = p
    r.update(pid=p.pid, started=time.strftime("%Y-%m-%d %H:%M:%S"), retries=r.get("retries", 0) + 1,
             model=s["agents"]["coder"]["model"].split("::")[-1],
             agents={a: dict(v, label=AGENT_LABELS[a], tier=tier_of(v["model"])) for a, v in s["agents"].items()})
    write_json(os.path.join(meta, "run.json"), r)


def forward(public_port, target_port):
    """Docker only: the apps listen on 127.0.0.1 inside the container, so expose them on 0.0.0.0 with a small TCP relay."""
    import socketserver
    import threading

    class Relay(socketserver.BaseRequestHandler):
        def handle(self):
            try:
                up = socket.create_connection(("127.0.0.1", target_port), timeout=10)
            except OSError:
                return
            up.settimeout(None)

            def pipe(a, b):
                try:
                    while True:
                        data = a.recv(65536)
                        if not data:
                            break
                        b.sendall(data)
                except OSError:
                    pass
                finally:
                    for x in (a, b):
                        try:
                            x.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass

            t = threading.Thread(target=pipe, args=(up, self.request), daemon=True)
            t.start()
            pipe(self.request, up)
            t.join()
            up.close()

    class Server(socketserver.ThreadingTCPServer):
        allow_reuse_address = True
        daemon_threads = True

    srv = Server(("0.0.0.0", public_port), Relay)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def launch_status(name):
    """Native mobile: is the simulator launch still going, and its last line ("Launched." or the error)."""
    entry = APPS.get(name)
    if not entry or entry[1] is not None:
        return None
    last = ""
    try:
        with open(os.path.join(META, name, "app.log"), errors="replace") as f:
            lines = [l.strip() for l in f.read().strip().split("\n") if l.strip()]
        last = lines[-1][:200] if lines else ""
    except OSError:
        pass
    code = entry[0].poll()
    repo = (read_json(os.path.join(META, name, "run.json")) or {}).get("repo", "")
    shots = {k: int(os.path.getmtime(f)) for k in ("ios", "android")
             for f in [os.path.join(repo, "build", "screens", k + ".png")] if os.path.isfile(f)}
    return {"running": code is None, "ok": code == 0, "last": last, "shots": shots}


def launch_in_simulators(name, r):
    """Native mobile: build both apps and open them in the iPhone simulator and Android emulator (scripts/run.sh)."""
    if IN_DOCKER:
        raise ValueError("Simulators can't be opened from Docker. Run the dashboard on the Mac (python3 dashboard.py).")
    if name in APPS and APPS[name][0].poll() is None:
        return ""
    log = open(os.path.join(META, name, "app.log"), "w")
    p = subprocess.Popen(TEMPLATES[r["template"]]["launch"], shell=True, cwd=r["repo"], stdout=log, stderr=subprocess.STDOUT,
                         start_new_session=True)
    APPS[name] = (p, None, None)
    return ""


def try_app(name):
    r = read_json(os.path.join(META, name, "run.json"))
    if TEMPLATES.get(r["template"], {}).get("launch"):
        return launch_in_simulators(name, r)
    if name in APPS and APPS[name][0].poll() is None:
        return APPS[name][1]
    stop_app(name)   # a crashed app: free its relay port first
    port = free_port(APP_PORT_START)
    app_port = free_port(port + 1000) if IN_DOCKER else port
    cmd = TEMPLATES[r["template"]]["start"].format(py=sys.executable, port=app_port)
    log = open(os.path.join(META, name, "app.log"), "w")
    p = subprocess.Popen(cmd, shell=True, cwd=r["repo"], stdout=log, stderr=subprocess.STDOUT, start_new_session=True)
    url = "http://localhost:%d" % port
    for _ in range(60):   # wait until it answers (Next dev needs a few seconds)
        time.sleep(0.5)
        if p.poll() is not None:
            raise ValueError("the app did not start; see %s" % os.path.join(META, name, "app.log"))
        with socket.socket() as s:
            if s.connect_ex(("127.0.0.1", app_port)) == 0:
                break
    relay = forward(port, app_port) if IN_DOCKER else None
    APPS[name] = (p, url, relay)
    return url


def stop_app(name):
    if name in APPS:
        try:
            os.killpg(APPS[name][0].pid, signal.SIGTERM)
        except OSError:
            pass
        relay = APPS.pop(name)[2]
        if relay:
            relay.shutdown()
            relay.server_close()


# ------------------------------------------------------------------ http
class Handler(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def _json(self, data, status=200):
        b = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)

    def _host_ok(self):
        # only pages served by this dashboard may call it (blocks DNS-rebinding and cross-site requests)
        allowed = {"127.0.0.1:%d" % PORT, "localhost:%d" % PORT}
        if self.headers.get("Host") not in allowed:
            return False
        origin = self.headers.get("Origin")
        return origin is None or origin.split("//", 1)[-1] in allowed

    def do_GET(self):
        if not self._host_ok():
            return self._json({"error": "forbidden"}, 403)
        path = self.path.split("?")[0]
        if path == "/":
            with open(os.path.join(HERE, "dashboard_ui.html"), encoding="utf-8") as f:
                b = f.read().encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            return self.wfile.write(b)
        if path == "/api/ping":
            return self._json({"ok": True})
        if path == "/api/meta":
            tpls = [{"id": k, "label": v["label"]} for k, v in TEMPLATES.items()
                    if ("git" not in v or os.path.isdir(os.path.expanduser(v["git"]))) and not (IN_DOCKER and v.get("mac_only"))]
            return self._json({"templates": tpls, "settings": public_settings(settings()), "agents": AGENT_LABELS, "groups": AGENT_GROUPS,
                               "catalog": catalog(), "projects_dir": HOME})
        if path == "/api/runs":
            return self._json(all_runs())
        m = re.match(r"^/api/runs/([a-z0-9-]+)/screen/(ios|android)\.png$", path)
        if m:   # native mobile: the phone screenshot scripts/run.sh saved
            r = read_json(os.path.join(META, m.group(1), "run.json"))
            shot = os.path.join(r["repo"], "build", "screens", m.group(2) + ".png") if r else ""
            if not shot or not os.path.isfile(shot):
                return self._json({"error": "not found"}, 404)
            with open(shot, "rb") as f:
                b = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(b)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            return self.wfile.write(b)
        m = re.match(r"^/api/runs/([a-z0-9-]+)/shot/((?:[A-Za-z0-9_-]+/)*[A-Za-z0-9._-]+\.png)$", path)
        if m:   # a browser-check screenshot, from the run's .factory/screens/
            r = read_json(os.path.join(META, m.group(1), "run.json"))
            root = os.path.realpath(os.path.join(r["repo"], ".factory", "screens")) if r else ""
            shot = os.path.realpath(os.path.join(root, m.group(2))) if root else ""
            if not shot or not shot.startswith(root + os.sep) or not os.path.isfile(shot):
                return self._json({"error": "not found"}, 404)
            with open(shot, "rb") as f:
                b = f.read()
            self.send_response(200)
            self.send_header("Content-Type", "image/png")
            self.send_header("Content-Length", str(len(b)))
            self.end_headers()
            return self.wfile.write(b)
        m = re.match(r"^/api/runs/([a-z0-9-]+)$", path)
        if m:
            info = run_info(m.group(1), full=True)
            return self._json(info or {"error": "not found"}, 200 if info else 404)
        self._json({"error": "not found"}, 404)

    def do_POST(self):
        if not self._host_ok() or "application/json" not in (self.headers.get("Content-Type") or ""):
            return self._json({"error": "forbidden"}, 403)
        try:
            length = int(self.headers.get("Content-Length") or 0)
            if length > MAX_UPLOAD * 1.4:
                raise ValueError("upload too large (15 MB max)")
            body = json.loads(self.rfile.read(length) or b"{}")
            path = self.path.split("?")[0]
            if path == "/api/models":
                prov = body.get("provider") or "ollama"
                saved = settings()["providers"].get(prov) or {"base_url": "", "api_key": ""}
                url = body.get("base_url") or saved["base_url"]
                if not url:
                    raise ValueError("Fill in the URL for %s first." % prov)
                return self._json({"models": list_models(url, body.get("api_key") or saved["api_key"])})
            if path == "/api/runs":
                return self._json({"name": create_run(body)})
            if path == "/api/settings":
                merged = merge_settings(body)
                write_json(SETTINGS, merged, private=True)
                return self._json({"settings": public_settings(merged)})
            if path == "/api/design":
                return self._json(design_brd(body))
            if path == "/api/extract":
                return self._json(extract_text(os.path.basename(body.get("name") or "file"), body.get("data") or ""))
            m = re.match(r"^/api/runs/([a-z0-9-]+)/(cr|stop|open|try|stop_app|retry|delete|answer)$", path)
            if not m or not os.path.exists(os.path.join(META, m.group(1), "run.json")):
                return self._json({"error": "not found"}, 404)
            name, action = m.groups()
            if action == "cr":
                return self._json({"file": send_cr(name, body.get("text", ""))})
            if action == "stop":
                stop_run(name)
            elif action == "open":
                folder = read_json(os.path.join(META, name, "run.json"))["repo"]
                if IN_DOCKER:
                    raise ValueError("Finder can't be opened from Docker. The project folder on your Mac is: " + folder)
                subprocess.run(["open", folder])
            elif action == "try":
                return self._json({"url": try_app(name)})
            elif action == "stop_app":
                stop_app(name)
            elif action == "retry":
                retry_run(name, str(body.get("task") or "").strip() or None)
            elif action == "delete":
                return self._json(delete_run(name, bool(body.get("files"))))
            elif action == "answer":   # a person answers a question the run is waiting on
                from factory import questions as Q
                err = Q.answer(read_json(os.path.join(META, name, "run.json"))["repo"], str(body.get("id") or ""), str(body.get("answer") or ""))
                if err:
                    raise ValueError(err)
            return self._json({"ok": True})
        except (ValueError, OSError, urllib.error.URLError, subprocess.SubprocessError) as e:
            return self._json({"error": str(e)}, 400)


# The page itself lives in dashboard_ui.html (served fresh on every load).


def main():
    os.makedirs(META, exist_ok=True)
    srv = ThreadingHTTPServer((BIND, PORT), Handler)
    print("Factory dashboard on http://localhost:%d  (projects in %s)" % (PORT, HOME), flush=True)
    srv.serve_forever()


if __name__ == "__main__":
    main()
