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
from factory.pipeline import cut_reply
whole = "FILE: a.ts\n<<<<<<< SEARCH\nx\n=======\ny\n>>>>>>> REPLACE\n"
check("a complete reply is not cut off", not cut_reply(whole, "stop"))
check("a reply that stops inside an edit block is cut off", cut_reply(whole + "FILE: b.ts\n<<<<<<< SEARCH\nconst a =", None))
check("a reply stopped by the token limit is cut off", cut_reply(whole, "length"))
check("a reply that only talks is not cut off", not cut_reply("Let me fix these issues:", "stop"))
from factory.pipeline import near_files
fl = ["apps/web/src/test/setup.ts", "apps/api/test/helpers.ts", "apps/api/test/global-setup.ts", "apps/api/test/auth.test.ts", "apps/api/src/app.ts"]
nf = near_files(fl, ["apps/api/test/setup.ts", "apps/api/test/fixtures.ts"])
check("a missing test file points to the same app's real test helpers", nf[:2] == ["apps/api/test/global-setup.ts", "apps/api/test/helpers.ts"])
check("never to another app's file of the same name", "apps/web/src/test/setup.ts" not in nf)
check("a missing file in a new folder points to the nearest existing one", near_files(fl, ["apps/api/src/services/x.ts"]) == ["apps/api/src/app.ts"])
from factory.pipeline import broke_other_files
fb = "apps/api build: src/routes/voyages.ts(89,47): error TS2345: Property 'cleaningHours' is missing\napps/api build: src/services/autoPlan.ts(12,3): error TS2552"
note = broke_other_files(fb, ["apps/api/src/services/autoPlan.ts"])
check("an error in a file the task did not change is pointed out", "src/routes/voyages.ts" in note and "autoPlan" not in note)
check("no note when every error is in the task's own files", broke_other_files(fb, ["apps/api/src/services/autoPlan.ts", "apps/api/src/routes/voyages.ts"]) == "")
print("\n%d failed" % len(fails) if fails else "\nall passed")
sys.exit(1 if fails else 0)
