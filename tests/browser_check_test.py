#!/usr/bin/env python3
"""The browser stage end to end: a real app, a real browser, a scripted tester and fixer.

The app is a small notes page whose save endpoint has a bug (HTTP 500). The stage must: start the app, crawl it, ask
the tester for flows, find the failure, give the fixer one task with what the browser saw, run the failing flow again
after the fix, and report it all with screenshots in FACTORY.md.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from factory.pipeline import Factory  # noqa: E402
from factory import report  # noqa: E402

SERVER = '''import json, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
NOTES = []
PAGE = """<!doctype html><html><head><title>Notes</title></head><body><main><h1>Notes</h1>
<form id="f"><label for="n">Note</label> <input id="n" name="note"> <button>Add note</button></form>
<ul id="list"></ul><p id="msg"></p>
<script>
document.getElementById("f").onsubmit = async (e) => {
  e.preventDefault();
  const r = await fetch("/api/notes", {method: "POST", body: JSON.stringify({text: document.getElementById("n").value})});
  if (!r.ok) { document.getElementById("msg").textContent = "Could not save"; return; }
  const notes = await r.json();
  document.getElementById("list").innerHTML = notes.map(t => "<li>" + t + "</li>").join("");
};
</script></main></body></html>"""
class H(BaseHTTPRequestHandler):
    def do_GET(self):
        self.reply(200, "text/html", PAGE)
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        NOTES.append(body["txt"])   # BUG: the page sends "text"
        self.reply(200, "application/json", json.dumps(NOTES))
    def reply(self, code, ctype, text):
        self.send_response(code); self.send_header("Content-Type", ctype); self.end_headers(); self.wfile.write(text.encode())
    def log_message(self, *a): pass
print("Serving on http://localhost:%s" % sys.argv[1], flush=True)
HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
'''

FLOWS = {"flows": [
    {"name": "Page shows the notes form", "criteria": ["AC1"], "steps": [{"goto": "/"}, {"expect_text": "Notes"}, {"screenshot": "form"}]},
    {"name": "Add a note", "criteria": ["AC2"], "steps": [
        {"goto": "/"}, {"fill": {"label": "Note", "value": "Factory check 1"}}, {"click": "Add note"},
        {"expect_text": "Factory check 1"}, {"screenshot": "note added"}]},
]}

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


def main():
    work = tempfile.mkdtemp(prefix="browser-check-")
    repo = os.path.join(work, "repo")
    os.makedirs(os.path.join(repo, "app"))
    open(os.path.join(repo, "app", "server.py"), "w").write(SERVER)
    subprocess.run("git init -q && git add -A && git -c user.email=t@e -c user.name=t commit -qm init", shell=True, cwd=repo, check=True)

    f = Factory.__new__(Factory)
    f.repo, f.fdir = repo, os.path.join(repo, ".factory")
    os.makedirs(f.fdir)
    f.cfg = {"app": {"command": "python3 app/server.py {port}", "url": "http://localhost:{port}"}}
    f.state = {"change_requests": [], "tasks": [], "requirement": "A notes page: type a note, press Add note, see it in the list.",
               "analysis": {"acceptance_criteria": ["AC1: the page shows a notes form", "AC2: an added note appears in the list"]}}
    f.status = "working"
    events, asked = [], []
    f.log = lambda e, **k: events.append((e, k))
    f.set_stage = lambda s: f.state.__setitem__("stage", s)
    f.time_left = lambda: 3600
    f.save = lambda: None
    f.artifact = lambda name, content: open(os.path.join(f.fdir, name), "w").write(json.dumps(content))
    f.changed_files = lambda: ["app/server.py"]
    f.human_events = lambda: []

    def ask_json(role, system, user, key):
        asked.append((role, system, user))
        return FLOWS
    f.ask_json = ask_json

    def run_task(t):   # the fixer: it gets what the browser saw and repairs the server
        f.state.setdefault("fix_descriptions", []).append(t["description"])
        path = os.path.join(repo, "app", "server.py")
        src = open(path).read()
        open(path, "w").write(src.replace('body["txt"]', 'body["text"]'))
        t["status"] = "done"
    f.run_task = run_task

    try:
        f.browser_check()
    finally:
        pass
    br = f.state.get("browser") or {}
    print(json.dumps({k: v for k, v in br.items() if k != "pages"}, indent=1)[:1500])

    check("tester asked with the page inventory", asked and "PAGE /" in asked[0][2] and "Add note" in asked[0][2])
    check("tester used its own role", asked and asked[0][0] == "test")
    check("crawl screenshot taken", any(pg.get("screenshot") for pg in br.get("pages", [])))
    check("one fix task, from the browser failure", [t["id"] for t in f.state["tasks"]] == ["BR0-FIX"])
    desc = "\n".join(f.state.get("fix_descriptions", []))
    check("fix task says which flow failed and why", "Add a note" in desc and "Factory check 1" in desc)
    check("fix task carries the server/console error", "500" in desc or "Could not save" in desc or "request failed" in desc)
    flows = {fl["name"]: fl for fl in br.get("flows", [])}
    check("first flow passes", flows.get("Page shows the notes form", {}).get("ok"))
    check("failing flow passes after the fix", flows.get("Add a note", {}).get("ok") and flows["Add a note"].get("fixed"))
    shots = [p for fl in br.get("flows", []) for p in fl["screenshots"]]
    check("screenshots exist on disk", shots and all(os.path.isfile(os.path.join(repo, ".factory", p[len("factory-logs/"):])) for p in shots))
    check("app stopped afterwards", not subprocess.run("lsof -nP -iTCP:%s -sTCP:LISTEN" % br.get("url", ":0").rsplit(":", 1)[-1],
                                                      shell=True, capture_output=True).stdout)
    check("result line written", br.get("result", "").startswith("2/2 click-through flows pass"))

    report.write_report(f)
    md = open(os.path.join(f.fdir, "REPORT.md")).read()
    check("FACTORY.md has the browser section", "**In a real browser**" in md and "Add a note" in md and "(after a fix)" in md)
    check("FACTORY.md shows a screenshot", "![" in md and "factory-logs/screens/" in md)
    if os.environ.get("KEEP"):
        json.dump(f.state, open(os.path.join(f.fdir, "state.json"), "w"))
        print("kept:", repo)
    else:
        shutil.rmtree(work, ignore_errors=True)
    print("\n%d failed" % len(fails) if fails else "\nall passed")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
