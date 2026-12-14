#!/usr/bin/env python3
"""Guards added after the event: no deleting outside a temp dir, monorepo scope, leftovers set aside on resume."""
import os
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from factory.pipeline import Factory  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


f = Factory.__new__(Factory)
logs = []
f.log = lambda e, **k: logs.append(e)
t = {"id": "T1", "files_to_change": ["apps/api/src/plan.ts"]}

bad = ("apps/api/test/db.ts", "", "afterAll(() => fs.rmSync(path.resolve(__dirname, '../..'), { recursive: true }))")
ok_tmp = ("apps/api/test/files.ts", "", "const d = fs.mkdtempSync(path.join(os.tmpdir(), 'x')); fs.rmSync(d, { recursive: true })")
plain = ("apps/api/src/plan.ts", "", "export const x = 1")
keep, errs = f.no_deleting(t, [bad, ok_tmp, plain])
check("deleting the project is refused", bad not in keep and len(errs) == 1 and "temporary directory" in errs[0])
check("deleting inside a temp dir is allowed", ok_tmp in keep and plain in keep)
check("refusal is logged", "unsafe_delete" in logs)

keep = f.in_scope(t, [plain, ("apps/web/src/Tab.tsx", "", "y"), ("README.md", "", "z")])
check("an API task cannot change the web app", [b[0] for b in keep] == ["apps/api/src/plan.ts", "README.md"])

repo = tempfile.mkdtemp()
run = lambda *a: subprocess.run(["git", "-C", repo] + list(a), capture_output=True, text=True)
run("init", "-q"); run("config", "user.email", "t@t"); run("config", "user.name", "t")
open(os.path.join(repo, "a.txt"), "w").write("1\n"); run("add", "-A"); run("commit", "-qm", "one")
open(os.path.join(repo, "a.txt"), "w").write("broken\n"); open(os.path.join(repo, "half.ts"), "w").write("x")
f.repo = repo
f.set_aside_leftovers()
check("leftovers of an interrupted task are set aside", run("status", "--porcelain").stdout.strip() == ""
      and open(os.path.join(repo, "a.txt")).read() == "1\n")
check("and kept in a stash, not deleted", "leftovers of an interrupted task" in run("stash", "list").stdout)
open(os.path.join(repo, "CHANGE_REQUEST-1.md"), "w").write("old request, done by an earlier run")
run("add", "CHANGE_REQUEST-1.md"); run("commit", "-qm", "old cr")
open(os.path.join(repo, "CHANGE_REQUEST-2.md"), "w").write("a new request")
f.cfg, f.state = {}, {"seen_cr_hashes": []}
f.issue_sources = lambda: []
f.mark_old_change_requests()
check("a committed change request from an earlier run is not redone", len(f.state["seen_cr_hashes"]) == 1)
check("a new change request still counts", "change_request_already_done" in logs)
print("\n%d failed" % len(fails) if fails else "\nall passed")
sys.exit(1 if fails else 0)
