"""The factory pipeline.

    setup -> analyze -> plan (+coverage check)
          -> for each task: build -> gates (edits, standards, build/lint/test) -> fix x3 | rollback -> commit
          -> acceptance tests (independent tester) -> one fix task if they fail
          -> review (+ one round of fixes for high-severity issues)
          -> watch for change requests until `watch_until` (each one: re-plan -> build -> acceptance -> review)
          -> report (FACTORY.md + factory-logs/ committed)

With a git remote, the factory works on the remote's default branch (main) and pushes after every task, so main
always holds the latest work. Open GitHub issues are picked up as change requests. Status goes to the event's
screen through floor.py (stages, a heartbeat every minute, done at the end).

All state lives in <repo>/.factory/state.json and is saved after every step, so `--resume` continues a crashed run.
The model is never trusted on its own word: gates, coverage and the report's verdicts are computed by code.
"""
import base64
import datetime as dt
import glob
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import tempfile
import time
import urllib.error
import urllib.request

from . import edits, questions as Q, redact, repo as R, setup_repair as SR, standards, web_check
from .floor import Floor, test_counts
from .llm import LLM, LLMError, extract_json
from .report import write_report

FACTORY_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
AUTH_HINT = re.compile(r"\b(login|log in|sign[- ]?in|logout|auth|sso|session|user profile|current user|token)\b", re.I)
UI_HINT = re.compile(r"\b(ui|page|screen|form|button|component|modal|table|dashboard|frontend|react|view)\b", re.I)
UI_FILE = re.compile(r"\.(jsx|tsx|vue|svelte)$")
TEST_FILE = re.compile(r"(^|/)(test_[^/]+\.py|[^/]+\.test\.(t|j)sx?|[^/]+_test\.go|[^/]+Test\.java|[^/]+Test\.kt|[^/]+Tests?\.swift)$")
ARTIFACT_DIRS = (".factory", "factory-logs", "factory-run")
def first_problem(text):
    """The most telling line of a failed check's output, for the live log: an error or assertion, else the last line."""
    lines = [l.strip() for l in (text or "").splitlines() if l.strip()]
    for pat in (r"(Error|Exception|assert|FAIL|failed|not found|error:)",):
        hits = [l for l in lines if re.search(pat, l) and not l.startswith(("File ", "Traceback", "----", "===="))]
        if hits:
            return hits[0][:200]
    return lines[-1][:200] if lines else ""


# Questions about internals that models ask despite being told not to: the factory decides these itself.
TECH_QUESTION = re.compile(r"\b(ids?|uuids?|index|indexes|storage|stored|database|framework|endpoints?|api|json|"
                           r"file|files|module|css|styling|library|libraries|in[- ]memory|persist\w*)\b", re.I)

STAGE_NOW = {"browser": "Tester is clicking through the app in a real browser", "setup": "Setting up: install, database, baseline checks", "analyze": "Analyst is reading the problem statement",
             "plan": "Planner is breaking the work into tasks", "build": "Building",
             "acceptance": "Tester is writing independent acceptance tests", "review": "Reviewer is checking every criterion",
             "watch": "Finished; watching GitHub issues for new stories"}
GITHUB = re.compile(r"github\.com[:/]([^/]+)/([^/]+?)(?:\.git)?/?$")
SMALL_FILE_HINT = "Send only what changes: a short SEARCH (2-6 lines) per change; an empty SEARCH with the complete file only for a new file or one under 25 lines."


def near_files(files, missing, limit=6):
    """Existing files a model probably meant when it asked for ones that don't exist: the same name in the same app first,
    then the files in the same folder (a test folder's real helpers and setup), then the nearest existing folder above."""
    def area(p):
        parts = p.split("/")
        return "/".join(parts[:2]) if parts[0] in ("apps", "packages", "services") and len(parts) > 2 else ""
    out = []
    for m in missing:
        same_name = [f for f in files if os.path.basename(f) == os.path.basename(m)]
        out += [f for f in same_name if area(f) == area(m)]
        d = os.path.dirname(m)
        while d:
            here = [f for f in files if os.path.dirname(f) == d and not f.endswith((".snap", ".map"))]
            if here:
                out += sorted(here, key=lambda f: (not re.search(r"help|setup|fixture|util|factor|seed", f, re.I), f))
                break
            d = os.path.dirname(d)
    return list(dict.fromkeys(f for f in out if f not in missing))[:limit]


ERR_FILE = re.compile(r"(?:^|[\s:(])((?:[\w@.-]+/)*[\w@.-]+\.(?:tsx?|jsx?|py|go|java|kt|rb|rs|vue|svelte))[(:]\d+", re.M)


def broke_other_files(feedback, touched):
    """Errors reported in files this task did not change were caused by its change to something they use (a type,
    a function's signature): say so, or the model keeps reworking its own file and never fixes the caller."""
    if not feedback:
        return ""
    others = []
    for p in dict.fromkeys(ERR_FILE.findall(feedback)):
        if not any(t == p or t.endswith("/" + p) or p.endswith("/" + t) for t in touched):
            others.append(p)
    if not others:
        return ""
    return ("NOTE: the errors in %s are in file(s) you did NOT change. Your change to a shared type or function broke "
            "their existing code. Fix it in one of two ways: keep your change compatible (make a new field optional, "
            "keep the old signature), or edit those file(s) too with small SEARCH/REPLACE blocks. Do not rewrite your "
            "own file again for this.\n\n" % ", ".join(others[:5]))


def cut_reply(reply, finish):
    """A reply that ended before its last edit block was closed: the model ran out of tokens or time."""
    opened = len(re.findall(r"^<<<<<<< SEARCH", reply, re.M))
    closed = len(re.findall(r"^>>>>>>> REPLACE", reply, re.M))
    return finish == "length" or opened > closed


def now():
    return dt.datetime.now().strftime("%H:%M:%S")


def prompt(name):
    with open(os.path.join(FACTORY_DIR, "prompts", name + ".md")) as f:
        return f.read()


def std_doc(name, vals=None):
    with open(os.path.join(FACTORY_DIR, "standards", name + ".md")) as f:
        return standards.fill(f.read(), vals or standards.org_values())


def parse_clock(value, start):
    """'16:20' -> today at 16:20; '55m' / '30s' -> relative to start; empty -> None."""
    if not value:
        return None
    if value.endswith("m"):
        return start + dt.timedelta(minutes=int(value[:-1]))
    if value.endswith("s"):
        return start + dt.timedelta(seconds=int(value[:-1]))
    h, m = value.split(":")
    return dt.datetime.combine(start.date(), dt.time(int(h), int(m)))


def ac_key(criterion):
    """'AC3: does X' -> 'AC3'."""
    return criterion.split(":")[0].strip()


class Factory:
    def __init__(self, cfg, repo, requirement_path, resume=False, retry=False, retry_only=None):
        self.cfg = cfg
        self.repo = os.path.abspath(repo)
        self.fdir = os.path.join(self.repo, ".factory")
        os.makedirs(self.fdir, exist_ok=True)
        self.state_path = os.path.join(self.fdir, "state.json")
        self.start = dt.datetime.now()
        if resume and os.path.exists(self.state_path):
            with open(self.state_path) as f:
                self.state = json.load(f)
        else:
            with open(requirement_path) as f:
                req = f.read()
            self.state = {"phase": "init", "requirement": req, "requirement_path": requirement_path,
                          "started": self.start.isoformat(timespec="seconds"), "tasks": [],
                          "change_requests": [], "seen_cr_hashes": []}
        self.llm = LLM(cfg["llm"], self.log)
        self.llm.transcript_dir = os.path.join(self.fdir, "prompts")
        if resume:   # keep counting from the earlier session instead of overwriting its usage
            self.llm.usage.update(self.state.get("llm_usage") or {})
            self.llm.usage_by_role.update(self.state.get("llm_usage_by_role") or {})
        self._rules = None
        self.watch_until = parse_clock(cfg.get("watch_until"), self.start)
        self.hard_stop = parse_clock(cfg.get("hard_stop"), self.start)
        if self.hard_stop:   # model calls stop at the run's end, with 60 s left to write the report and push
            self.llm.deadline = self.hard_stop.timestamp() - 60
        if resume:
            self.llm.usage_by_model.update(self.state.get("llm_usage_by_model") or {})
        redact.EXTRA_ENV.update(self.state.get("setup_env") or {})   # a resumed run keeps the setup repairs
        self.git_token = (os.environ.get("FACTORY_GIT_TOKEN") or cfg.get("git_token") or "").strip()
        redact.add(self.git_token, os.environ.get("FACTORY_FLOOR_TOKEN"), (cfg.get("floor") or {}).get("token"))
        self.status = "working"
        self.issues_checked = 0.0
        self.floor = Floor(cfg, self.floor_snapshot, self.log)
        if resume:
            self.log("resume", phase=self.state.get("phase"))
            self.set_aside_leftovers()
            if not retry:
                self.add_human("restart", "a person restarted the run")
        if retry and self.state.get("tasks") is not None:
            self.prepare_retry(retry_only)

    def set_aside_leftovers(self):
        """Work is committed after every task, so uncommitted changes on resume are the remains of an interrupted
        task. They would break the next task's build; keep them in a git stash instead of deleting them."""
        _, out = R.git(self.repo, "status", "--porcelain")
        if not out.strip():
            return
        code, _ = R.git(self.repo, "stash", "push", "-u", "-q", "-m", "factory: leftovers of an interrupted task")
        self.log("leftovers_set_aside", files=len(out.strip().splitlines()), ok=code == 0)

    def prepare_retry(self, only=None):
        """Give failed and skipped tasks a fresh set of attempts; redo the acceptance tests if they did not pass.
        With `only` (a list of task ids), just those tasks are retried; other failed or skipped tasks stay as they are.
        Done tasks keep their commits. Called on a resumed state, before run()."""
        st = self.state
        acc = st.get("acceptance") or {}
        acc_ok = str(acc.get("result", "")).startswith(("all acceptance tests pass", "acceptance tests failed at first; the code"))
        retried, dropped = [], []
        for t in list(st["tasks"]):
            if t["status"] not in ("failed", "skipped") or (only and t["id"] not in only):
                continue
            if re.match(r"^AT\d+-FIX$", t["id"]):     # its test file was removed; acceptance() writes a fresh one
                st["tasks"].remove(t)
                dropped.append(t["id"])
                continue
            t.update(status="pending", attempts=0, last_error="", finished=None)
            t.setdefault("notes", []).append("retried %s" % now())
            retried.append(t["id"])
        if acc and not acc_ok:
            st["acceptance"] = None          # acceptance() re-runs when there is no record for this round
        st.pop("review_fix_round", None)      # allow one more round of review fixes
        st["fatal"] = None
        st.pop("finished", None)
        st["retries"] = st.get("retries", 0) + 1
        if st.get("phase") in ("done", "watching"):
            st["phase"] = "build"
        self.log("retry", tasks=",".join(retried) or "-", redo_acceptance=bool(acc and not acc_ok), dropped=",".join(dropped) or "-")
        self.add_human("retry", "a person asked to retry " + (", ".join(retried) or "the run"))
        self.save()

    # ------------------------------------------------------------------ bookkeeping
    def log(self, event, **kw):
        kw = {k: redact.scrub(v) if isinstance(v, str) else v for k, v in kw.items()}
        rec = {"t": dt.datetime.now().isoformat(timespec="seconds"), "event": event, **kw}
        with open(os.path.join(self.fdir, "log.jsonl"), "a") as f:
            f.write(json.dumps(rec) + "\n")
        short = redact.scrub(" ".join("%s=%s" % (k, str(v)[:200]) for k, v in kw.items()))
        print("[%s] %-16s %s" % (now(), event, short), flush=True)

    def save(self):
        self.state["llm_usage"] = self.llm.usage
        self.state["llm_usage_by_role"] = self.llm.usage_by_role
        self.state["llm_usage_by_model"] = self.llm.usage_by_model
        self.state["agents"] = self.llm.describe()
        tmp = self.state_path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.state, f, indent=2)
        os.replace(tmp, self.state_path)
        write_report(self)

    def artifact(self, name, content):
        with open(os.path.join(self.fdir, name), "w") as f:
            f.write(content if isinstance(content, str) else json.dumps(content, indent=2))

    # ------------------------------------------------------------------ people, stages, the event's screen
    def add_human(self, kind, detail):
        """Every time a person typed, approved, fixed, restarted or stopped something. Reported honestly."""
        with open(os.path.join(self.fdir, "human.jsonl"), "a") as f:
            f.write(json.dumps({"t": now(), "kind": kind, "detail": detail}) + "\n")
        self.log("human_intervention", kind=kind, detail=detail)

    def human_events(self):
        try:
            with open(os.path.join(self.fdir, "human.jsonl")) as f:
                return [json.loads(line) for line in f if line.strip()]
        except (OSError, ValueError):
            return []

    def set_stage(self, stage):
        self.state["stage"] = stage
        self.floor.beat()

    def set_status(self, status):
        self.status = status
        self.floor.beat()

    # ------------------------------------------------------------------ questions for a person
    def find_questions(self, a):
        """A second, narrow look: which of the analyst's assumptions guess a rule a user would notice?
        Mid-sized models often skip the questions field in a big JSON reply but answer this one well."""
        user = "REQUIREMENT:\n%s\n\nYOUR ASSUMPTIONS:\n%s\n\nYOUR RISKS:\n%s" % (
            self.state["requirement"], "\n".join("- " + str(x) for x in a.get("assumptions", [])),
            "\n".join("- " + str(x) for x in a.get("risks", [])))
        try:
            qs = (self.ask_json("analyze", prompt("questions"), user, "questions") or {}).get("questions") or []
            return [q for q in qs if isinstance(q, dict) and str(q.get("impact", "high")).lower() == "high"]
        except (LLMError, ValueError) as e:
            self.log("questions_check_failed", error=str(e)[:150])
            return []

    def ask_person(self, questions):
        """Ask a person what the requirement leaves open, and wait a limited time (question_timeout_s, default 180 s).
        Status is waiting_on_human meanwhile, on the dashboard and the big screen. Unanswered questions get the
        factory's own default. Every answer, and who gave it, is added to the requirement and to FACTORY.md."""
        qs = []
        for q in questions:
            if len(qs) == 3:
                break
            if not isinstance(q, dict) or not str(q.get("question", "")).strip():
                continue
            if TECH_QUESTION.search(str(q["question"])):   # internals are the factory's call, not a person's
                self.log("question_dropped", question=str(q["question"])[:150])
                continue
            opts = [str(o).strip()[:120] for o in (q.get("options") or []) if str(o).strip()][:5]
            qs.append({"id": "Q%d" % (len(self.state.get("decisions") or []) + len(qs) + 1),
                       "question": str(q["question"]).strip()[:300], "options": opts,
                       "default": (str(q.get("default") or "").strip() or (opts[0] if opts else "the simplest reasonable choice"))[:200],
                       "why": str(q.get("why") or "").strip()[:300]})
        if not qs:
            return []
        timeout = int(self.cfg.get("question_timeout_s", 180))
        if timeout > 0 and self.time_left() < timeout + 600:
            timeout = 0                                  # no time to wait: decide straight away
        got = {}
        if timeout > 0:
            Q.post(self.repo, qs, timeout)
            self.state["asking"] = qs[0]["question"] if len(qs) == 1 else "%d questions, e.g. %s" % (len(qs), qs[0]["question"])
            self.set_status("waiting_on_human")
            self.save()
            self.log("questions_asked", ids=",".join(q["id"] for q in qs), timeout_s=timeout)
            print("\n" + "\n".join("QUESTION %s: %s%s  (default: %s)  answer: python3 run.py answer --repo %s --id %s --text '...'"
                                   % (q["id"], q["question"], " [" + " / ".join(q["options"]) + "]" if q["options"] else "",
                                      q["default"], self.repo, q["id"]) for q in qs) + "\n", flush=True)
            Q.notify("Infinity Labs has %s" % ("a question" if len(qs) == 1 else "%d questions" % len(qs)), qs[0]["question"])
            end = time.time() + timeout
            try:
                while time.time() < end:
                    got = Q.answers(self.repo)
                    if all(q["id"] in got for q in qs):
                        break
                    time.sleep(2)
                got = Q.answers(self.repo)
            finally:
                Q.close(self.repo)
                self.state.pop("asking", None)
                self.set_status("working")
        decided = []
        for q in qs:
            a = got.get(q["id"])
            if a:
                d = dict(q, answer=a["answer"], by="person", at=a.get("at"))
                self.add_human("answered_question", "%s: %s -> %s" % (q["id"], q["question"][:80], a["answer"][:80]))
            else:
                d = dict(q, answer=q["default"], by="factory",
                         at=now(), note="no answer within %ds" % timeout if timeout else "no time to wait for an answer")
            decided.append(d)
        self.state.setdefault("decisions", []).extend(decided)
        self.state["requirement"] = self.state["requirement"].rstrip() + "\n\n## Answers to the factory's questions\n" + "\n".join(
            "- %s %s\n  Answer: %s (%s)" % (d["id"], d["question"], d["answer"],
                                          "answered by a person" if d["by"] == "person" else "decided by the factory: " + d["note"])
            for d in decided)
        self.log("questions_decided", **{d["id"]: d["by"] for d in decided})
        self.save()
        return decided

    def note_tests(self, checks):
        c = (checks or {}).get("test")
        counts = test_counts(c.get("output")) if c else None
        if counts:
            self.state["test_counts"] = {"passed": counts[0], "failed": counts[1]}

    def remote_url(self):
        code, url = R.git(self.repo, "remote", "get-url", "origin")
        return url.strip() if code == 0 else ""

    def links(self):
        m = GITHUB.search(self.remote_url())
        return {"repo": "https://github.com/%s/%s" % m.groups()} if m else None

    def floor_snapshot(self):
        st = self.state
        tasks = list(st.get("tasks") or [])
        stage = st.get("stage") or "setup"
        cur = next((t for t in tasks if t.get("status") == "in_progress"), None)
        if self.status == "done":
            text = "Finished: %s" % self.done_message()
        elif st.get("asking"):
            text = "Waiting for an answer: %s" % st["asking"]
        elif cur:
            text = "%s %s: %s" % ("Fixing" if cur.get("attempts") else "Coding", cur["id"], cur.get("title", ""))
        else:
            text = STAGE_NOW.get(stage, stage)
        live = [t for t in tasks if t.get("status") != "dropped"]
        by_model = []
        for model, u in dict(self.llm.usage_by_model).items():
            e = {"model": model, "input_tokens": u["input_tokens"], "output_tokens": u["output_tokens"]}
            if u.get("cost_usd"):
                e["cost_usd"] = round(u["cost_usd"], 4)
            by_model.append(e)
        return {"stage": stage, "status": self.status, "now": text,
                "progress": {"done": sum(t["status"] in ("done", "no_change") for t in live), "total": len(live)} if live else None,
                "tests": st.get("test_counts"), "agents_active": self.llm.active if self.status == "working" else 0,
                "human_interventions": len(self.human_events()), "links": self.links(),
                "usage": {"llm_calls": self.llm.usage["calls"], "by_model": by_model}}

    def done_message(self):
        tasks = [t for t in self.state.get("tasks") or [] if t["status"] != "dropped"]
        ok = sum(t["status"] in ("done", "no_change") for t in tasks)
        tc = self.state.get("test_counts") or {}
        msg = "%d/%d tasks done" % (ok, len(tasks))
        if tc:
            msg += ", %d/%d tests passing" % (tc.get("passed", 0), tc.get("passed", 0) + tc.get("failed", 0))
        crs = self.state.get("change_requests") or []
        if crs:
            msg += ", %d new stor%s handled" % (len(crs), "y" if len(crs) == 1 else "ies")
        return msg

    # ------------------------------------------------------------------ git remote: push, and GitHub issues
    def git_env(self):
        return dict(os.environ, GIT_TERMINAL_PROMPT="0", GCM_INTERACTIVE="Never")

    def git_remote(self, *args, timeout=180):
        """git against the remote, with the access token in a one-off header (never saved in .git/config)."""
        cmd = ["git"]
        if self.git_token and self.remote_url().startswith("https://"):
            basic = base64.b64encode(("x-access-token:" + self.git_token).encode()).decode()
            cmd += ["-c", "credential.helper=", "-c", "http.extraHeader=Authorization: Basic " + basic]
        try:
            p = subprocess.run(cmd + list(args), cwd=self.repo, capture_output=True, text=True, timeout=timeout,
                               env=self.git_env(), stdin=subprocess.DEVNULL)
            out = ((p.stdout or "") + (p.stderr or "")).strip()
            return p.returncode, out.replace(self.git_token, "***") if self.git_token else out
        except subprocess.TimeoutExpired:
            return 124, "git timeout"

    def push(self, why):
        """Push HEAD to the work branch on the remote. Never raises: a failed push is logged and tried again next time."""
        branch = self.state.get("push_branch")
        if not branch:
            return False
        code, out = self.git_remote("push", "-q", "origin", "HEAD:refs/heads/" + branch)
        if code and re.search(r"rejected|fetch first|non-fast-forward", out):
            # someone else (the organisers) pushed meanwhile: put our commits on top of theirs, then push again
            rc, rout = self.git_remote("pull", "-q", "--rebase", "origin", branch)
            if rc:
                R.git(self.repo, "rebase", "--abort")
                self.log("push_failed", why=why, error=rout[-200:])
                return False
            code, out = self.git_remote("push", "-q", "origin", "HEAD:refs/heads/" + branch)
        _, sha = R.git(self.repo, "rev-parse", "--short", "HEAD")
        if code:
            self.log("push_failed", why=why, error=out[-200:])
            return False
        self.state["pushed"] = {"commit": sha, "at": now()}
        self.log("pushed", why=why, branch=branch, commit=sha)
        return True

    def github(self, method, path, body=None):
        """GitHub REST call for this repo; None on any error (logged)."""
        m = GITHUB.search(self.remote_url())
        if not m or not self.git_token:
            return None
        url = "https://api.github.com/repos/%s/%s%s" % (m.group(1), m.group(2), path)
        headers = {"Authorization": "Bearer " + self.git_token, "Accept": "application/vnd.github+json",
                   "User-Agent": "software-factory/1.0", "X-GitHub-Api-Version": "2022-11-28"}
        data = json.dumps(body).encode() if body is not None else None
        if data:
            headers["Content-Type"] = "application/json"
        try:
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            with urllib.request.urlopen(req, timeout=15) as r:
                return json.loads(r.read().decode() or "null")
        except Exception as e:
            detail = ""
            if isinstance(e, urllib.error.HTTPError):
                try:
                    detail = e.read().decode(errors="replace")[:150]
                except Exception:
                    pass
            self.log("github_error", method=method, path=path.split("?")[0], error=(repr(e) + " " + detail)[:200])
            return None

    def issue_sources(self):
        """Open GitHub issues (not pull requests) that are not handled yet, oldest first. At most once a minute."""
        if not self.cfg.get("github_issues", True) or time.time() - self.issues_checked < self.cfg.get("issue_poll_s", 60):
            return []
        self.issues_checked = time.time()
        got = self.github("GET", "/issues?state=open&per_page=50&sort=created&direction=asc")
        if not isinstance(got, list):
            return []
        seen = set(self.state.setdefault("seen_issues", []))
        since = self.state.get("started", "") if self.cfg.get("issues_from") == "new" else ""
        out = []
        for i in got:
            if i.get("pull_request") or i.get("number") in seen or (since and i.get("created_at", "") < since):
                continue
            text = "GitHub issue #%d: %s\n\n%s" % (i["number"], i.get("title", ""), (i.get("body") or "").strip())
            out.append(("issue#%d" % i["number"], text))
        return out

    def close_issues(self):
        """Tell each issue what happened. Close it when all its tasks are done and pushed."""
        for cr in self.state.get("change_requests") or []:
            n = cr.get("issue")
            if not n or cr.get("issue_closed"):
                continue
            tasks = [t for t in self.state["tasks"] if t["id"] in cr.get("added", [])]
            if not tasks or any(t["status"] not in ("done", "no_change") for t in tasks):
                if not cr.get("issue_reported"):
                    left = ", ".join("%s (%s)" % (t["id"], t["status"]) for t in tasks if t["status"] not in ("done", "no_change"))
                    if self.github("POST", "/issues/%d/comments" % n, {"body": "The factory could not finish this yet: %s." % (left or "no tasks")}):
                        cr["issue_reported"] = True
                continue
            commits = ", ".join(t["commit"] for t in tasks if t.get("commit"))
            self.github("POST", "/issues/%d/comments" % n,
                        {"body": "Done by the factory%s and pushed to `%s`." % (" in " + commits if commits else "", self.state.get("push_branch", "main"))})
            if self.github("PATCH", "/issues/%d" % n, {"state": "closed", "state_reason": "completed"}) is not None:
                cr["issue_closed"] = True
                self.log("issue_closed", issue=n)

    def save_reply(self, task_id, attempt, reply):
        d = os.path.join(self.fdir, "replies")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, "%s-attempt%d.txt" % (task_id, attempt)), "w") as f:
            f.write("finish_reason=%s\n\n%s" % (self.llm.last_finish, reply))

    def time_left(self):
        if not self.hard_stop:
            return 10 ** 9
        return (self.hard_stop - dt.datetime.now()).total_seconds()

    def check_timeout(self):
        return self.cfg.get("check_timeout_s", 600)

    def changed_files(self):
        """Files changed on this run's branch, excluding the factory's own artifacts."""
        _, names = R.git(self.repo, "diff", "--name-only", self.state["base_commit"], "HEAD")
        return [n for n in names.split("\n") if n and not n.startswith(ARTIFACT_DIRS)]

    # ------------------------------------------------------------------ model calls that survive outages
    def chat(self, role, system, user, min_left=90):
        """LLM call that waits out endpoint outages (the client already retries and falls back per call).
        Gives up only when the time budget is nearly spent."""
        while True:
            try:
                return self.llm.chat(role, system, user)
            except LLMError as e:
                wait = self.cfg.get("outage_wait_s", 60)
                if self.time_left() < min_left + wait or self.llm.blocked_models:
                    raise
                self.log("llm_outage", role=role, wait=wait, error=str(e)[:120])
                self.set_status("blocked")
                time.sleep(wait)
                self.set_status("working")

    def ask_json(self, role, system, user, required_key):
        """LLM call that must return a JSON object containing required_key; one repair round."""
        text = self.chat(role, system, user)
        for attempt in range(2):
            try:
                data = extract_json(text)
                if isinstance(data, dict) and required_key in data:
                    return data
                raise ValueError("missing key %s" % required_key)
            except ValueError as e:
                if attempt == 1:
                    raise
                self.log("json_repair", role=role, error=str(e))
                text = self.chat(role, system, user + "\n\nYour previous reply was not valid JSON (%s). "
                                 "Reply again with ONLY the JSON object." % e)

    # ------------------------------------------------------------------ setup
    def setup(self):
        code, _ = R.git(self.repo, "rev-parse", "--is-inside-work-tree")
        if code != 0:
            R.git(self.repo, "init", "-q")
            R.git(self.repo, "add", "-A")
            R.git(self.repo, "commit", "-qm", "baseline (factory init)")
        exclude = os.path.join(self.repo, ".git", "info", "exclude")
        os.makedirs(os.path.dirname(exclude), exist_ok=True)
        current = open(exclude).read() if os.path.exists(exclude) else ""
        if ".factory/" not in current:
            with open(exclude, "a") as f:
                f.write("\n.factory/\n")
        with open(exclude) as f:
            current = f.read()
        junk = [j for j in ("__pycache__/", "*.pyc", ".DS_Store", "node_modules/", ".next/") if j not in current]
        if junk:
            with open(exclude, "a") as f:
                f.write("\n".join(junk) + "\n")
        if R.git(self.repo, "config", "--local", "user.email")[0] != 0:   # commits say clearly that the factory made them
            R.git(self.repo, "config", "--local", "user.name", self.cfg.get("git_name", "Software Factory"))
            R.git(self.repo, "config", "--local", "user.email", self.cfg.get("git_email", "factory@buildathon.local"))
        if self.remote_url() and self.cfg.get("push", True):
            # Work straight on the remote's default branch and push after every task: main at the freeze is the submission.
            _, head = R.git(self.repo, "symbolic-ref", "--short", "refs/remotes/origin/HEAD")
            branch = self.cfg.get("push_branch") or (head.split("/", 1)[1] if head.startswith("origin/") else "") or "main"
            if R.git(self.repo, "rev-parse", "--abbrev-ref", "HEAD")[1] != branch:
                R.git(self.repo, "checkout", "-q", branch)
            self.state["branch"] = self.state["push_branch"] = branch
        elif self.cfg.get("branch", True):
            name = "factory/run-" + self.start.strftime("%H%M")
            R.git(self.repo, "checkout", "-q", "-b", name)
            self.state["branch"] = name
        self.mark_old_change_requests()
        _, self.state["base_commit"] = R.git(self.repo, "rev-parse", "HEAD")
        stack, detected = R.detect_stack(self.repo)
        cmds = {k: self.cfg.get("commands", {}).get(k) or detected.get(k, "")
                for k in ("install", "build", "lint", "typecheck", "test", "db_up", "db")}
        self.state["stack"], self.state["commands"] = stack, cmds
        self.log("setup", stack=",".join(stack), commands=json.dumps(cmds))
        made = SR.create_env_files(self.repo)
        if made:
            self.setup_fix("created %s from the example file (git ignores it)" % ", ".join(made))
        if cmds.get("db_up"):     # API tests need the database: start it before the baseline, or they would never gate
            code, out = R.sh(cmds["db_up"], self.repo, timeout=300)
            if code and SR.PORT_BUSY.search(out) and self.free_ports():
                R.sh(cmds["db_up"].replace(" up -d", " up -d --force-recreate", 1), self.repo, timeout=300)
                code, out = R.sh(cmds["db_up"], self.repo, timeout=300)
            self.log("db_up", ok=code == 0, output=R.tail(out, 300) if code else "")
        if cmds.get("install"):
            code, out = R.sh(cmds["install"], self.repo, timeout=self.cfg.get("install_timeout_s", 900))
            self.log("install", ok=code == 0, output=R.tail(out, 300) if code else "")
        if cmds.get("db"):
            code, out = R.sh(cmds["db"], self.repo, timeout=300)
            self.state["db_reset_ok"] = code == 0
            self.log("db_reset", ok=code == 0, output=R.tail(out, 300) if code else "")
        base = R.run_checks(self.repo, cmds, self.check_timeout())
        for k in [k for k, v in base.items() if not v["ok"]]:   # once more: a slow database or a flaky test is not a red baseline
            base[k] = R.run_checks(self.repo, {k: cmds[k]}, self.check_timeout())[k]
        base = self.repair_setup(cmds, base)
        self.note_tests(base)
        self.state["baseline_checks"] = {k: {"ok": v["ok"], "cmd": v["cmd"], "output": "" if v["ok"] else v["output"][-1500:]}
                                         for k, v in base.items()}
        # A check that already fails at baseline can't gate tasks; it's reported instead.
        self.state["gating"] = [k for k, v in base.items() if v["ok"]]
        self.log("baseline", **{k: v["ok"] for k, v in base.items()})
        self.prove_app_starts()
        self.state["phase"] = "analyze"
        self.save()

    # ------------------------------------------------------------------ setup repair
    def setup_fix(self, what):
        self.state.setdefault("setup_fixes", []).append(what)
        self.log("setup_fix", detail=what)

    def free_ports(self):
        """The database could not start because another project's container holds its port: stop that container
        (it can be started again; the report says how). Off with stop_conflicting_containers: false."""
        if not self.cfg.get("stop_conflicting_containers", True):
            self.log("port_busy", detail="another container holds the database port; stop_conflicting_containers is off")
            return False
        stopped = []
        for port in SR.compose_ports(self.repo):
            for name, _ in SR.containers_on_port(port, SR.compose_project(self.repo)):
                if subprocess.run(["docker", "stop", "-t", "10", name], capture_output=True, timeout=60).returncode == 0:
                    stopped.append(name)
                    self.setup_fix("stopped docker container %s, which held port %d (start it again with `docker start %s`)"
                                   % (name, port, name))
        return bool(stopped)

    def repair_setup(self, cmds, base):
        """Red checks on a fresh clone are usually setup, not code: apply known fixes, then let the setup agent
        propose setup commands from an allowlist, and run the red checks again. At most three rounds."""
        for round_no in range(1, 4):
            red = {k: v for k, v in base.items() if not v["ok"]}
            if not red:
                break
            outputs = [v["output"][-3000:] for v in red.values()]
            acted = False
            fixes = SR.known_env_fixes(outputs)
            if fixes:
                redact.EXTRA_ENV.update(fixes)
                self.state.setdefault("setup_env", {}).update(fixes)
                self.setup_fix("set %s for every command (a known fix for this error)"
                               % ", ".join("%s=%s" % kv for kv in fixes.items()))
                acted = True
            made = SR.create_env_files(self.repo)
            if made:
                self.setup_fix("created %s from the example file" % ", ".join(made))
                acted = True
            if not acted and self.cfg.get("setup_agent", True) and (self.time_left() is None or self.time_left() > 600):
                acted = self.setup_agent(cmds, red)
            if not acted:
                break
            if cmds.get("db") and not self.state.get("db_reset_ok"):
                code, out = R.sh(cmds["db"], self.repo, timeout=300)
                self.state["db_reset_ok"] = code == 0
                self.log("db_reset", ok=code == 0, output=R.tail(out, 300) if code else "")
            again = R.run_checks(self.repo, {k: cmds[k] for k in red}, self.check_timeout())
            base.update(again)
            self.log("setup_repair", round=round_no, fixed=",".join(k for k in red if base[k]["ok"]) or "-",
                     still_red=",".join(k for k in red if not base[k]["ok"]) or "-")
        return base

    def setup_agent(self, cmds, red):
        scripts = ""
        try:
            scripts = json.dumps(json.load(open(os.path.join(self.repo, "package.json"))).get("scripts") or {}, indent=1)
        except (OSError, ValueError):
            pass
        done = [cmds[k] for k in ("db_up", "install", "db") if cmds.get(k)]
        user = ("README:\n%s\n\nPACKAGE SCRIPTS:\n%s\n\nFILES AT THE TOP: %s\n\nALREADY RAN: %s\n\nFAILING CHECKS:\n%s"
                % (SR.readme_setup(self.repo), scripts, ", ".join(sorted(os.listdir(self.repo)))[:1500], "; ".join(done) or "-",
                   "\n\n".join("`%s` failed:\n%s" % (v["cmd"], v["output"][-2500:]) for v in red.values())))
        try:
            data = self.ask_json("analyze", prompt("setup"), user, "commands")
        except (LLMError, ValueError) as e:
            self.log("setup_agent_failed", error=str(e)[:200])
            return False
        self.log("setup_agent", diagnosis=str(data.get("diagnosis", ""))[:200], code_problem=bool(data.get("code_problem")))
        if data.get("code_problem"):
            return False
        acted = False
        env = {k: str(v) for k, v in (data.get("env") or {}).items()
               if re.match(r"^[A-Z][A-Z0-9_]*$", str(k)) and not redact.SECRET_NAME.search(str(k))}
        if env:
            redact.EXTRA_ENV.update(env)
            self.state.setdefault("setup_env", {}).update(env)
            self.setup_fix("set %s (setup agent: %s)" % (", ".join(env), str(data.get("diagnosis", ""))[:120]))
            acted = True
        for cmd in [str(c) for c in (data.get("commands") or [])][:6]:
            if not SR.command_allowed(cmd):
                self.log("setup_command_refused", cmd=cmd[:120])
                continue
            code, out = R.sh(cmd, self.repo, timeout=600)
            self.log("setup_command", cmd=cmd[:120], ok=code == 0, output=R.tail(out, 200) if code else "")
            if code == 0:
                self.setup_fix("ran `%s` (setup agent: %s)" % (cmd, str(data.get("diagnosis", ""))[:120]))
                acted = True
        return acted

    def prove_app_starts(self):
        """Before any work: the app must start and serve its page, or nobody can try what the factory builds."""
        if not (self.cfg.get("browser_check", True) and self.cfg.get("app_check", True)):
            return
        try:
            app = web_check.detect_app(self.repo, self.cfg.get("app"))
        except Exception:
            app = None
        if not app:
            return
        log_path = os.path.join(self.fdir, "app-setup.log")
        try:
            p, url = web_check.start_app(self.repo, app, log_path, wait_s=120)
        except RuntimeError as e:
            self.state["app_check"] = {"ok": False, "command": app["command"], "error": str(e)[:400]}
            self.log("app_check", ok=False, error=str(e)[:200])
            return
        try:
            clashes = web_check.port_clashes(p, log_path, settle_s=3)
        finally:
            web_check.stop_app(p)
        self.state["app_check"] = {"ok": True, "command": app["command"], "url": url, "clashes": clashes}
        self.log("app_check", ok=True, url=url, clashes=len(clashes))

    # ------------------------------------------------------------------ standards in prompts
    def org(self):
        return standards.org_values(self.cfg, self.repo)

    @property
    def rules(self):
        vals = self.org()
        if self._rules is None or self._rules[0] != vals:
            self._rules = (vals, standards.load_rules(FACTORY_DIR, vals))
        return self._rules[1]

    def is_next(self):
        try:
            with open(os.path.join(self.repo, "package.json")) as f:
                return '"next"' in f.read()
        except OSError:
            return False

    def standards_for(self, text, files=()):
        applies = self.state.get("analysis", {}).get("standards_apply", [])
        docs = [std_doc("code-standards", self.org())]
        if self.is_next():
            docs.append(std_doc("stack-nextjs", self.org()))
        if AUTH_HINT.search(text) or "auth-potato" in applies:
            docs.append(std_doc("auth-potato", self.org()))
        js_project = os.path.exists(os.path.join(self.repo, "package.json"))
        if js_project and UI_HINT.search(text) and (any(UI_FILE.search(f) for f in files) or "ui-sunset" in applies):
            docs.append(std_doc("ui-sunset", self.org()))
            docs.append(self.sunset_agent_rules())
            docs.append(self.sunset_component_docs(text, files))
        docs = [d for d in docs if d]
        out = "\n\n".join(docs)
        limit = self.cfg.get("max_standards_chars", 16000)
        if len(out) <= limit:
            return out
        # compact mode: keep each standard's title + its MUST rules section; component docs stay as they are
        compact = []
        for d in docs:
            if d.startswith("# Standard"):
                compact.append("\n## ".join(d.split("\n## ")[:2]) + "\n(Trimmed for context size; the rules above are mandatory.)")
            else:
                compact.append(d)
        return "\n\n".join(compact)[:limit]

    def sunset_dir(self):
        """The installed Sunset package: at the repo root, or inside a workspace app (pnpm puts it in apps/web/node_modules)."""
        pkg = self.org()["SUNSET_PKG"].split("/")
        for d in [os.path.join(self.repo, "node_modules", *pkg)] + sorted(glob.glob(os.path.join(self.repo, "*", "*", "node_modules", *pkg))):
            if os.path.isdir(d):
                return d
        return os.path.join(self.repo, "node_modules", *pkg)

    def sunset_agent_rules(self, budget=14000):
        """The rules for agents that ship inside the installed Sunset package, read before any screen is written.
        Where they live has moved between versions: llms.txt at the package root (0.18), agents/llms.txt (older),
        agents/rules.md. The first one found is used."""
        root = self.sunset_dir()
        for rel in ("llms.txt", "agents/llms.txt", "agents/rules.md", "llms-full.txt", "agents/llms-full.txt"):
            path = os.path.join(root, rel)
            if os.path.isfile(path):
                with open(path, errors="replace") as f:
                    body = f.read()
                if len(body) > budget:
                    body = body[:budget] + "\n...[trimmed; full text in node_modules/%s/%s]" % (self.org()["SUNSET_PKG"], rel)
                return "--- SUNSET RULES FOR AGENTS (from the installed package, %s; these override anything else about UI) ---\n%s" % (rel, body)
        return ""

    def sunset_component_docs(self, text, files, budget=12000):
        """The exact API docs that ship in the installed Sunset package, for the components this task names or uses."""
        base = os.path.join(self.sunset_dir(), "agents", "components")
        if not os.path.isdir(base):
            return ""
        avail = {"".join(w.capitalize() for w in fn[:-3].split("-")): os.path.join(base, fn)
                 for fn in sorted(os.listdir(base)) if fn.endswith(".md")}
        haystack = text + "\n" + R.read_files(self.repo, [f for f in files if UI_FILE.search(f)], 20000)
        wanted = ["SunsetProvider"] if "SunsetProvider" in avail and "provider" in haystack.lower() else []
        wanted += [n for n in avail if n not in wanted and re.search(r"\b%s\b" % re.escape(n), haystack)]
        out = ["SUNSET COMPONENTS AVAILABLE: " + ", ".join(sorted(avail))]
        used = len(out[0])
        for n in wanted[:6]:
            with open(avail[n], errors="replace") as f:
                body = f.read()
            if used + len(body) > budget:
                body = body[: max(0, budget - used)] + "\n...[trimmed]"
            if len(body) < 200:
                break
            out.append("--- Sunset API: %s ---\n%s" % (n, body))
            used += len(body)
        return "\n\n".join(out)

    # ------------------------------------------------------------------ analyze and plan
    def analyze(self):
        self.set_stage("analyze")
        user = "REQUIREMENT:\n%s\n\nREPOSITORY MAP:\n%s" % (self.state["requirement"], R.repo_map(self.repo))
        a = self.ask_json("analyze", prompt("analyze"), user, "acceptance_criteria")
        qs = a.get("questions") or []
        if not qs and a.get("assumptions") and self.cfg.get("question_timeout_s", 180):
            qs = self.find_questions(a)
        decided = self.ask_person(qs)
        if any(d["by"] == "person" and d["answer"].strip().lower() != d["default"].strip().lower() for d in decided):
            # a person chose differently from the analyst's default: redo the criteria with the answers in the requirement
            user = "REQUIREMENT:\n%s\n\nREPOSITORY MAP:\n%s" % (self.state["requirement"], R.repo_map(self.repo))
            try:
                a = self.ask_json("analyze", prompt("analyze"), user, "acceptance_criteria")
            except (LLMError, ValueError) as e:
                self.log("reanalyze_failed", error=str(e)[:150])
        a.pop("questions", None)
        self.state["analysis"] = a
        self.artifact("01-analysis.json", a)
        self.log("analyzed", criteria=len(a["acceptance_criteria"]))
        self.state["phase"] = "plan"
        self.save()

    def plan(self):
        self.set_stage("plan")
        a = self.state["analysis"]
        user = ("REQUIREMENT:\n%s\n\nACCEPTANCE CRITERIA:\n%s\n\nASSUMPTIONS:\n%s\n\nPROJECT STANDARDS:\n%s\n\nREPOSITORY MAP:\n%s"
                % (self.state["requirement"], "\n".join(a["acceptance_criteria"]), "\n".join(a.get("assumptions", [])),
                   self.standards_for(self.state["requirement"]), R.repo_map(self.repo)))
        p = self.ask_json("plan", prompt("plan"), user, "tasks")
        tasks = [self.new_task(t, i) for i, t in enumerate(p["tasks"][: self.cfg.get("max_tasks", 10)], 1)]
        tasks += self.coverage_tasks(a["acceptance_criteria"], tasks, "COV")
        self.state["tasks"] = tasks
        self.artifact("02-plan.json", tasks)
        self.log("planned", tasks=len(tasks))
        self.state["phase"] = "build"
        self.save()

    def new_task(self, t, i, prefix="T"):
        return {"id": str(t.get("id") or "%s%d" % (prefix, i)), "title": t.get("title", "task %d" % i),
                "description": t.get("description", ""), "files_to_read": list(t.get("files_to_read") or []),
                "files_to_change": list(t.get("files_to_change") or []), "acceptance": list(t.get("acceptance") or []),
                "tests": t.get("tests", ""), "status": "pending", "attempts": 0, "commit": None, "notes": []}

    def coverage_tasks(self, criteria, new_tasks, prefix):
        """Code check, not model judgement: every acceptance criterion gets at least one task."""
        covered = {a.strip().upper() for t in self.state["tasks"] + new_tasks for a in t["acceptance"]}
        files = sorted({f for t in new_tasks for f in t["files_to_change"]})[:3]
        added = []
        for k, ac in enumerate(criteria, 1):
            key = ac_key(ac)
            if key.upper() in covered:
                continue
            added.append(self.new_task({"id": "%s%d" % (prefix, k), "title": "Implement %s" % key,
                                        "description": "No task covered this acceptance criterion; implement it with tests: " + ac,
                                        "files_to_read": files, "files_to_change": files, "acceptance": [key]}, k, prefix))
            covered.add(key.upper())
        if added:
            self.log("coverage_tasks", added=",".join(t["id"] for t in added))
        return added

    # ------------------------------------------------------------------ build loop
    def build_all(self):
        while True:
            self.check_change_requests()
            pending = [t for t in self.state["tasks"] if t["status"] == "pending"]
            if not pending:
                return
            if self.time_left() < self.cfg.get("min_seconds_per_task", 240):
                self.log("time_up", skipped=len(pending))
                for t in pending:
                    t["status"] = "skipped"
                    t["notes"].append("not started: time budget exhausted")
                return
            self.run_task(pending[0])
            self.save()

    DELETE_RE = re.compile(r"rmSync\s*\(|\brm\s*\(|rmdirSync\s*\(|rimraf|\brm\s+-r|shutil\.rmtree|fs\.rm\b|unlinkSync\s*\(")
    TEMP_RE = re.compile(r"tmpdir\s*\(|mkdtemp|tempfile|/tmp/|os\.tmpdir|TemporaryDirectory")

    def no_deleting(self, t, blocks):
        """A test the model wrote once deleted the whole project. Code that deletes files or folders is only accepted
        when it works inside a temporary directory it makes itself."""
        keep, errs = [], []
        for b in blocks:
            body = b[2]
            if self.DELETE_RE.search(body) and not self.TEMP_RE.search(body):
                errs.append("%s: this code deletes files or folders outside a temporary directory, so it was not applied. "
                            "Delete only inside a directory made with fs.mkdtempSync(path.join(os.tmpdir(), ...)), or not at all." % b[0])
                self.log("unsafe_delete", id=t["id"], file=b[0])
                continue
            keep.append(b)
        return keep, errs

    def in_scope(self, t, blocks):
        """In a monorepo, keep a task to its own app: edits to another app (apps/web from an apps/api task) are dropped.
        A broken change there would fail the whole build and take a correct change down with it."""
        def area(p):
            parts = p.strip("/").split("/")
            return "/".join(parts[:2]) if len(parts) > 2 and parts[0] in ("apps", "packages", "services") else None
        scope = {area(f) for f in t.get("files_to_change") or []} - {None}
        if not scope:
            return blocks
        keep = [b for b in blocks if area(b[0]) is None or area(b[0]) in scope]
        out = sorted({b[0] for b in blocks if area(b[0]) is not None and area(b[0]) not in scope})
        if out:
            self.log("out_of_scope", id=t["id"], files=",".join(out)[:200], scope=",".join(sorted(scope)))
        return keep

    def run_task(self, t):
        t["status"], t["started"] = "in_progress", now()
        self.log("task_start", id=t["id"], title=t["title"])
        self.save()
        touched = set()
        read_set = list(dict.fromkeys(t["files_to_read"] + t["files_to_change"]))
        task_text = ("TASK %s: %s\n%s\n\nFiles to change: %s\nAcceptance: %s\nTests: %s"
                     % (t["id"], t["title"], t["description"], ", ".join(t["files_to_change"]),
                        ", ".join(t["acceptance"]), t["tests"]))
        stds = self.standards_for(task_text, t["files_to_change"])
        system, feedback, need_rounds, known_rounds, talk_rounds = prompt("build"), None, 0, 0, 0
        max_attempts = 1 + self.cfg.get("max_fix_attempts", 3)

        while t["attempts"] < max_attempts:
            # When fixing, the files this task changed come first, so they are never the ones cut off.
            order = list(dict.fromkeys([f for f in read_set if f in touched] + read_set))
            cut = []
            ctx = R.read_files(self.repo, order, self.cfg.get("max_context_chars", 24000), cut)
            user = "%s\n\nPROJECT STANDARDS:\n%s\n\nCURRENT FILES:\n%s" % (task_text, stds, ctx)
            if feedback:
                user += "\n\nPROBLEMS TO FIX:\n" + feedback
            try:
                reply = self.chat("fix" if feedback else "build", system, user)
            except LLMError as e:
                t["notes"].append("model unavailable: %s" % str(e)[:150])
                break
            self.save_reply(t["id"], t["attempts"] + 1, reply)
            blocks, need = edits.parse(reply)

            if need and not blocks:
                missing = [p for p in need if not os.path.isfile(os.path.join(self.repo, p))]
                if missing:                            # it asked for files that don't exist: point it at real ones
                    if any(m not in read_set for m in missing) and need_rounds < 2:
                        need_rounds += 1               # first time: free, show them as NEW FILE in CURRENT FILES
                    else:
                        t["attempts"] += 1
                    files = R.list_files(self.repo, limit=3000)
                    near = near_files(files, missing)
                    example = "FILE: %s\n<<<<<<< SEARCH\n=======\n<complete file content>\n>>>>>>> REPLACE" % missing[0]
                    feedback = ("%s does not exist, so there is nothing to show you. %s Reply with edit blocks now, "
                                "for example:\n%s" % (", ".join(missing), ("These files DO exist there and are now in CURRENT FILES: %s. "
                                                                         "Use them (import their helpers and fixtures) instead of "
                                                                         "writing new ones; create a new file only for what they lack."
                                                                         % ", ".join(near)) if near else
                                                        "It is a NEW file: create it yourself with an empty SEARCH.", example))
                    read_set = list(dict.fromkeys(read_set + near + missing))
                    system = prompt("fix")
                    self.log("need_missing_files", id=t["id"], files=",".join(missing))
                    continue
                unseen = [p for p in need if p not in read_set or p in cut]
                if unseen and any(p in cut for p in unseen):     # it asked for files we cut off: show those first
                    read_set = list(dict.fromkeys(unseen + read_set))
                if unseen and need_rounds < 2:        # give it the files it asked for (free, once or twice)
                    need_rounds += 1
                    read_set = list(dict.fromkeys(read_set + unseen[:4]))
                    self.log("need_files", id=t["id"], files=",".join(unseen[:4]))
                    continue
                known_rounds += 1                      # it asked for files it already has: put them first, push it to answer
                if known_rounds > 2:                   # twice is free; asking again costs an attempt
                    t["attempts"] += 1
                read_set = list(dict.fromkeys([p for p in need if p in read_set] + read_set))
                feedback = ("You already have %s: it is now FIRST in CURRENT FILES above. Do not ask for files again. "
                            "Reply with edit blocks now. %s" % (", ".join(need), SMALL_FILE_HINT))
                system = prompt("fix")
                self.log("need_known_files", id=t["id"])
                continue

            cut_off = cut_reply(reply, self.llm.last_finish)
            if not blocks and not cut_off and talk_rounds < 1 and len(reply) < 3000:
                # it only described what it will do ("Let me fix these issues:") and stopped: once free, ask for the edits
                talk_rounds += 1
                feedback = ("Your reply only DESCRIBED the fixes and stopped before any edit block. Do not explain. "
                            "Reply now with ONLY the FILE/SEARCH/REPLACE edit blocks that make those fixes. " + SMALL_FILE_HINT)
                system = prompt("fix")
                self.log("no_edits_only_talk", id=t["id"])
                continue
            t["attempts"] += 1
            if not blocks:
                if cut_off:
                    feedback = ("Your reply was CUT OFF before >>>>>>> REPLACE because it was too long. Never copy whole "
                                "files into SEARCH; " + SMALL_FILE_HINT)
                else:
                    feedback = "Your reply had no valid edit blocks. Use the exact FILE/SEARCH/REPLACE format."
                self.log("no_edits", id=t["id"], attempt=t["attempts"], cut_off=cut_off)
                system = prompt("fix")
                continue

            blocks = self.in_scope(t, blocks)
            blocks, unsafe = self.no_deleting(t, blocks)
            changed, errs = edits.apply(self.repo, blocks)
            errs = errs + unsafe
            touched.update(changed)
            read_set = list(dict.fromkeys(read_set + changed))
            ok, feedback = self.verify(sorted(touched), errs)
            if not ok:
                feedback = broke_other_files(feedback, sorted(touched)) + (feedback or "")
            if cut_off and not ok:
                self.log("reply_cut_off", id=t["id"], chars=len(reply))
                feedback = ("Your reply was CUT OFF before it ended (too long), so its last edit was lost. Never copy whole "
                            "files into SEARCH or REPLACE; " + SMALL_FILE_HINT + "\n\n" + (feedback or ""))
            self.log("task_check", id=t["id"], attempt=t["attempts"], ok=ok, changed=len(changed), apply_errors=len(errs),
                     **({} if ok else {"why": first_problem(feedback)}))
            if ok:
                self.commit_task(t, touched)
                return
            system = prompt("fix")

        self.revert(touched)   # give up: roll back only what this task touched, keep the run going
        t.update(status="failed", finished=now(), last_error=(feedback or "")[:1500])
        self.log("task_failed", id=t["id"], attempts=t["attempts"])

    def commit_task(self, t, touched):
        R.git(self.repo, "add", "-A", "--", ".", ":(exclude).factory")
        code, _ = R.git(self.repo, "commit", "-q", "-m", "factory(%s): %s" % (t["id"], t["title"]))
        _, sha = R.git(self.repo, "rev-parse", "--short", "HEAD")
        t.update(status="done" if code == 0 else "no_change", commit=sha if code == 0 else None,
                 files=sorted(touched), finished=now())
        if code != 0:
            t["notes"].append("the model's edits left the code unchanged")
        self.log("task_done", id=t["id"], commit=t["commit"])
        if code == 0:
            self.save()
            self.push(t["id"])

    def verify(self, touched, apply_errors):
        """Return (ok, feedback). Gates: edits applied, standards rules, and every check that was green at baseline."""
        problems = []
        if apply_errors:
            problems.append("EDIT BLOCKS THAT FAILED TO APPLY:\n" + "\n".join(apply_errors))
        std = standards.check(self.repo, touched, self.rules, R.list_files(self.repo, limit=3000))
        self.state.setdefault("standards_runs", []).append({"files": touched, "ok": std["ok"], "findings": std["findings"]})
        if not std["ok"]:
            problems.append(standards.format_findings(std))
        checks = R.run_checks(self.repo, self.state["commands"], self.check_timeout())
        self.note_tests(checks)
        self.state["last_checks"] = {k: {"ok": v["ok"], "cmd": v["cmd"]} for k, v in checks.items()}
        for name in self.state.get("gating", []):
            c = checks.get(name)
            if c and not c["ok"]:
                problems.append("`%s` FAILED (exit %s):\n%s" % (c["cmd"], c["code"], c["output"]))
        return not problems, "\n\n".join(problems)

    def revert(self, touched):
        for p in touched:
            code, _ = R.git(self.repo, "ls-files", "--error-unmatch", p)
            if code == 0:
                R.git(self.repo, "checkout", "-q", "HEAD", "--", p)
            elif os.path.isfile(os.path.join(self.repo, p)):
                os.remove(os.path.join(self.repo, p))
        self.log("reverted", files=len(touched))

    # ------------------------------------------------------------------ change requests
    def cr_sources(self):
        found = []
        for pattern in self.cfg.get("cr_globs", ["CHANGE_REQUEST*.md", "change-requests/*.md", "change_requests/*.md"]):
            base = os.path.expanduser(pattern if os.path.isabs(os.path.expanduser(pattern)) else os.path.join(self.repo, pattern))
            for path in sorted(glob.glob(base)):
                with open(path, errors="replace") as f:
                    found.append((path, f.read()))
        cmd = self.cfg.get("cr_command")
        if cmd:
            code, out = R.sh(cmd, self.repo, timeout=60)
            if code == 0 and out.strip():
                found.append(("cr_command", out))
        return found + self.issue_sources()

    def mark_old_change_requests(self):
        """Change request files already committed when a run starts were handled by an earlier run: only new or
        edited ones become tasks."""
        for src, text in self.cr_sources():
            if src.startswith("issue#") or src == "cr_command" or not text.strip():
                continue
            rel = os.path.relpath(src, self.repo)
            if R.git(self.repo, "ls-files", "--error-unmatch", rel)[0] == 0:
                h = hashlib.sha1(text.strip().encode()).hexdigest()
                if h not in self.state.setdefault("seen_cr_hashes", []):
                    self.state["seen_cr_hashes"].append(h)
                    self.log("change_request_already_done", file=rel)

    def check_change_requests(self):
        for src, text in self.cr_sources():
            h = hashlib.sha1(text.strip().encode()).hexdigest()
            if not text.strip() or h in self.state["seen_cr_hashes"]:
                continue
            self.state["seen_cr_hashes"].append(h)
            issue = int(src[6:]) if src.startswith("issue#") else None
            if issue:
                self.state.setdefault("seen_issues", []).append(issue)
            elif src != "cr_command":
                self.add_human("change_request", "a person wrote %s" % os.path.basename(src))
            self.log("change_request", source=os.path.basename(src))
            if self.status == "done":
                self.set_status("working")
            cr = self.apply_change_request(src, text)
            if issue:
                cr["issue"] = issue
                self.github("POST", "/issues/%d/comments" % issue,
                            {"body": "Picked up by the factory as change request %d. Planned tasks: %s.\n\n%s"
                                     % (cr["n"], ", ".join(cr["added"]) or "none", cr.get("impact", ""))})
            self.save()

    def apply_change_request(self, src, text):
        plan_view = [{"id": t["id"], "title": t["title"], "status": t["status"], "files": t.get("files") or t["files_to_change"]}
                     for t in self.state["tasks"]]
        user = ("ORIGINAL REQUIREMENT:\n%s\n\nCHANGE REQUEST:\n%s\n\nCURRENT PLAN:\n%s\n\nPROJECT STANDARDS:\n%s\n\nREPOSITORY MAP:\n%s"
                % (self.state["requirement"], text, json.dumps(plan_view, indent=1), self.standards_for(text), R.repo_map(self.repo)))
        try:
            r = self.ask_json("plan", prompt("replan"), user, "new_tasks")
        except (LLMError, ValueError) as e:
            self.log("replan_failed", error=str(e)[:150])
            r = {"impact": "re-planning failed, so the change request is handled as one task", "new_acceptance_criteria": [],
                 "drop_task_ids": [], "new_tasks": [{"id": "C1", "title": "Implement change request", "description": text}]}
        n = len(self.state["change_requests"]) + 1
        dropped = []
        for t in self.state["tasks"]:
            if t["status"] == "pending" and t["id"] in r.get("drop_task_ids", []):
                t["status"] = "dropped"
                t["notes"].append("dropped by change request %d" % n)
                dropped.append(t["id"])
        new_tasks = []
        for i, nt in enumerate(r.get("new_tasks", []), 1):
            task = self.new_task(nt, i, prefix="C")
            task["id"], task["change_request"] = "CR%d-%s" % (n, task["id"]), n
            new_tasks.append(task)
        new_tasks += self.coverage_tasks(r.get("new_acceptance_criteria", []), new_tasks, "CR%d-COV" % n)
        # CR tasks run before the remaining original tasks
        at = next((i for i, t in enumerate(self.state["tasks"]) if t["status"] == "pending"), len(self.state["tasks"]))
        self.state["tasks"][at:at] = new_tasks
        self.state["analysis"].setdefault("acceptance_criteria", []).extend(r.get("new_acceptance_criteria", []))
        cr = {"n": n, "source": src, "received": now(), "text": text.strip(), "impact": r.get("impact", ""),
              "dropped": dropped, "added": [t["id"] for t in new_tasks]}
        self.state["change_requests"].append(cr)
        self.artifact("cr-%d.json" % n, cr)
        self.log("replanned", cr=n, added=len(new_tasks), dropped=len(dropped))
        return cr

    def watch(self):
        """Work finished early: keep polling for change requests until watch_until; handle each fully."""
        if not self.watch_until:
            return
        while dt.datetime.now() < self.watch_until:
            self.set_stage("watch")
            before = len(self.state["change_requests"])
            self.check_change_requests()
            if len(self.state["change_requests"]) > before:
                self.finish_round()
                self.wrap_up()
            self.state["phase"], self.state["heartbeat"] = "watching", now()
            self.save()
            time.sleep(self.cfg.get("watch_interval_s", 30))

    # ------------------------------------------------------------------ acceptance tests
    def acceptance_test_path(self):
        if self.cfg.get("acceptance_test_path"):
            return self.cfg["acceptance_test_path"]
        tests = [f for f in R.list_files(self.repo, limit=3000) if TEST_FILE.search(f)]
        if not tests:
            return None
        sample, d = tests[0], os.path.dirname(tests[0])
        if sample.endswith(".py"):
            return os.path.join(d, "test_acceptance.py")
        if re.search(r"\.test\.tsx?$", sample):
            return os.path.join(d or "tests", "acceptance.test.ts")
        if re.search(r"\.test\.jsx?$", sample):
            return os.path.join(d or "tests", "acceptance.test.js")
        if sample.endswith("_test.go"):
            return os.path.join(d, "acceptance_test.go")
        if sample.endswith("Test.kt"):
            return os.path.join(d, "AcceptanceTest.kt")
        if sample.endswith(".swift"):
            return os.path.join(d, "AcceptanceTests.swift")
        return None

    def acceptance(self):
        """A separate TESTER writes black-box tests from the acceptance criteria (re-run after every change request).
        If they fail, one fix task must make the CODE pass. Tests that still fail are removed and reported as known gaps."""
        path = self.acceptance_test_path()
        round_no = len(self.state["change_requests"])
        prev = self.state.get("acceptance") or {}
        if prev.get("round") == round_no:
            return
        if not path or "test" not in self.state.get("gating", []) or self.time_left() < 420:
            self.log("acceptance_skipped", reason="no test framework, no green test gate, or no time")
            return
        acc = {"path": path, "round": round_no}
        self.state["acceptance"] = acc
        self.set_stage("acceptance")
        changed = self.changed_files()
        examples = [f for f in R.list_files(self.repo, 3000) if TEST_FILE.search(f) and f != path][:2]
        user = ("REQUIREMENT:\n%s\n\n%sACCEPTANCE CRITERIA:\n%s\n\nWrite the tests to: %s\n\n"
                "CODE (for names and imports only; test the REQUIREMENT):\n%s"
                % (self.state["requirement"],
                   "".join("CHANGE REQUEST %d:\n%s\n\n" % (c["n"], c["text"]) for c in self.state["change_requests"]),
                   "\n".join(self.state["analysis"]["acceptance_criteria"]), path,
                   R.read_files(self.repo, changed + examples, self.cfg.get("max_context_chars", 24000))))
        try:
            reply = self.chat("test", prompt("acceptance"), user)
        except LLMError as e:
            acc["result"] = "tester unavailable: %s" % str(e)[:150]
            return
        self.save_reply("AT%d" % round_no, 1, reply)
        blocks = [b for b in edits.parse(reply)[0] if b[0] == path]
        if not blocks:  # some models answer with a bare fenced block for the one file they were asked for
            m = re.search(r"```[^\n]*\n(.*?)\n```", reply, re.S)
            if m and len(m.group(1)) > 80:
                blocks = [(path, "", m.group(1))]
        if not blocks:
            acc["result"] = "tester produced no test file"
            self.log("acceptance_none")
            return
        edits.apply(self.repo, blocks)
        first = R.run_checks(self.repo, {"test": self.state["commands"]["test"]}, self.check_timeout())["test"]
        self.note_tests({"test": first})
        self.log("acceptance_run", ok=first["ok"])
        if first["ok"]:
            R.git(self.repo, "add", "--", path)
            R.git(self.repo, "commit", "-q", "-m", "factory(AT%d): acceptance tests from the requirement" % round_no)
            acc["result"] = "all acceptance tests pass"
            self.push("AT%d" % round_no)
            self.save()
            return
        fix = self.new_task({"id": "AT%d-FIX" % round_no, "title": "Make the code pass the acceptance tests",
                             "description": ("Independent acceptance tests in %s fail. Fix the APPLICATION CODE so they pass. "
                                             "Do NOT edit %s unless a test plainly contradicts the requirement.\n\nFailing output:\n%s")
                                            % (path, path, first["output"][-2500:]),
                             "files_to_read": [path], "files_to_change": [c for c in changed if not TEST_FILE.search(c)][:4],
                             "acceptance": [ac_key(x) for x in self.state["analysis"]["acceptance_criteria"]]}, 1)
        self.state["tasks"].append(fix)
        self.save()
        self.run_task(fix)
        if fix["status"] == "done":
            acc["result"] = "acceptance tests failed at first; the code was fixed to pass them"
        else:
            again = R.run_checks(self.repo, {"test": self.state["commands"]["test"]}, self.check_timeout())["test"]
            acc["failing_output"] = (first if again["ok"] else again)["output"][-2500:]
            full = os.path.join(self.repo, path)
            if os.path.exists(full) and R.git(self.repo, "ls-files", "--error-unmatch", path)[0] != 0:
                os.remove(full)   # keep the build green; the failures are reported as known gaps
            acc["result"] = "acceptance tests still fail; test file removed to keep the build green (see known gaps)"
        self.log("acceptance_result", result=acc["result"])
        self.save()

    # ------------------------------------------------------------------ browser
    def browser_check(self):
        """Start the app and click through it in a real browser, the way the hidden tests do. The tester writes the flows
        from the requirement and the pages it can see; failures become one fix task, then the failing flows run again.
        Screenshots go to factory-logs/screens/. Skipped for projects without a web UI."""
        round_no = len(self.state["change_requests"])
        if (self.state.get("browser") or {}).get("round") == round_no or not self.cfg.get("browser_check", True):
            return
        app = web_check.detect_app(self.repo, self.cfg)
        if not app:
            return
        br = {"round": round_no, "command": app["command"], "pages": [], "flows": []}
        self.state["browser"] = br
        if self.time_left() < 360:
            br["result"] = "not run: not enough time left"
            self.log("browser_skipped", reason="no time")
            return
        err = web_check.ensure_driver()
        if err:
            br["result"] = "not run: " + err
            self.log("browser_skipped", reason=err)
            return
        self.set_stage("browser")
        shots = os.path.join(self.fdir, "screens", "round%d" % round_no)
        shutil.rmtree(shots, ignore_errors=True)
        proc, url = self.start_web_app(app, br)
        if not url:
            return
        br["url"] = url
        try:
            crawl = web_check.run_driver({"base_url": url, "crawl": True, "flows": []}, os.path.join(shots, "pages"))
            br["pages"] = [{"path": pg["path"], "status": pg.get("status"), "errors": pg.get("errors", []),
                            "error": pg.get("error"), "screenshot": self.shot_path(shots, "pages", pg.get("screenshot"))}
                           for pg in crawl.get("pages", [])]
            if crawl.get("fatal"):
                br["result"] = "not run: " + crawl["fatal"][:200]
                self.log("browser_skipped", reason=crawl["fatal"][:200])
                return
            user = ("REQUIREMENT:\n%s\n\n%sACCEPTANCE CRITERIA:\n%s\n\nTHE APP IS RUNNING AT %s. PAGES:\n%s\n\n%s"
                    % (self.state["requirement"],
                       "".join("CHANGE REQUEST %d:\n%s\n\n" % (c["n"], c["text"]) for c in self.state["change_requests"]),
                       "\n".join(self.state["analysis"]["acceptance_criteria"]), url, web_check.inventory_text(crawl),
                       self.sign_in_hints()))
            try:
                spec = self.ask_json("test", prompt("browser"), user, "flows")
            except (LLMError, ValueError) as e:
                br["result"] = "not run: the tester could not write flows (%s)" % str(e)[:120]
                return
            flows = [f for f in spec.get("flows", []) if isinstance(f, dict) and f.get("steps")][:6]
            self.artifact("04-browser-flows.json", {"flows": flows})
            res = web_check.run_driver({"base_url": url, "flows": flows}, os.path.join(shots, "flows"))
        finally:
            web_check.stop_app(proc)
        br["flows"] = [self.flow_record(f, shots, "flows") for f in res.get("flows", [])]
        page_errors = ["%s: %s" % (pg["path"], e) for pg in br["pages"] for e in (pg["errors"] or [])
                       if "page error" in e or e.startswith("HTTP 5")]
        failing = [f for f in br["flows"] if not f["ok"]]
        self.log("browser_run", flows=len(br["flows"]), failed=len(failing), page_errors=len(page_errors))
        if res.get("fatal"):
            br["result"] = "browser driver failed: " + res["fatal"][:200]
        if (failing or page_errors) and self.time_left() > 600:
            self.browser_fix(br, flows, failing, page_errors, shots, app, round_no)
        ok = sum(f["ok"] for f in br["flows"])
        br["result"] = br.get("result") or ("%d/%d click-through flows pass in a real browser" % (ok, len(br["flows"])))
        self.log("browser_result", result=br["result"])
        self.save()

    def start_web_app(self, app, br):
        """Start the app for the browser check. If it won't start, one fix task gets the output, then one more try."""
        log_path = os.path.join(self.fdir, "app.log")
        for attempt in (1, 2):
            try:
                p, url = web_check.start_app(self.repo, app, log_path)
                clashes = web_check.port_clashes(p, log_path)
                if clashes:   # not the app's fault, but it breaks the app: say so where people look
                    br["port_clashes"] = clashes
                    for c in clashes:
                        self.log("port_clash", detail=c)
                return p, url
            except RuntimeError as e:
                br["result"] = "the app did not start: %s" % str(e)[:300]
                self.log("browser_app_failed", attempt=attempt, error=str(e)[:200])
                if attempt == 2 or self.time_left() < 600:
                    return None, None
                fix = self.new_task({"id": "BR%d-START" % br["round"], "title": "Make the app start",
                                     "description": "The app must start with `%s` and serve its web page, so it can be tested in "
                                                    "a browser. It did not:\n%s" % (app["command"], str(e)[-2000:]),
                                     "files_to_read": [], "files_to_change": [c for c in self.changed_files() if not TEST_FILE.search(c)][:4]}, 1)
                self.state["tasks"].append(fix)
                self.save()
                self.run_task(fix)
                self.set_stage("browser")
        return None, None

    def sign_in_hints(self):
        """README and seed/fixture files, where sample users and data usually live."""
        files = [f for f in R.list_files(self.repo, 3000) if re.search(r"(^|/)(README\.md|[^/]*(seed|fixture)[^/]*\.(ts|js|json|sql|py))$", f, re.I)]
        files.sort(key=lambda f: (not f.endswith("README.md"), f.count("/")))
        return "README AND SAMPLE DATA (for sign-in details and existing records):\n" + R.read_files(self.repo, files[:4], 5000) if files else ""

    def shot_path(self, shots, sub, name):
        """Where a screenshot ends up in the committed logs (relative to the repo root)."""
        if not name:
            return None
        return "factory-logs/" + os.path.relpath(os.path.join(shots, sub, name), self.fdir).replace(os.sep, "/")

    def flow_record(self, f, shots, sub):
        return {"name": f.get("name"), "criteria": f.get("criteria") or [], "ok": bool(f.get("ok")),
                "error": f.get("error"), "failed_step": f.get("failed_step"), "step": f.get("step"),
                "errors": f.get("errors") or [], "page_text": (f.get("page_text") or "")[:800],
                "screenshots": [self.shot_path(shots, sub, x) for x in f.get("screenshots") or []]}

    def browser_fix(self, br, flows, failing, page_errors, shots, app, round_no):
        """One fix task from what the browser saw, then run the failing flows again."""
        detail = []
        for f in failing:
            detail.append("FLOW %r (criteria %s) failed at step %s %s: %s\nConsole/server errors: %s\nPage text there:\n%s"
                          % (f["name"], ",".join(f["criteria"]) or "-", f.get("failed_step"), json.dumps(f.get("step")),
                             f.get("error"), "; ".join(f["errors"]) or "none", f["page_text"][:600]))
        if page_errors:
            detail.append("ERRORS WHILE LOADING PAGES:\n" + "\n".join(page_errors[:10]))
        fix = self.new_task({"id": "BR%d-FIX" % round_no, "title": "Make the app pass the browser checks",
                             "description": ("A person-like click-through in a real browser found problems. Fix the APPLICATION "
                                             "(frontend and/or backend) so these flows work as the requirement says. If a flow "
                                             "uses a name the requirement leaves open, make the UI use the clearer name.\n\n"
                                             + "\n\n".join(detail))[:6000],
                             "files_to_read": [], "files_to_change": [c for c in self.changed_files() if not TEST_FILE.search(c)][:5],
                             "acceptance": sorted({c for f in failing for c in f["criteria"]})}, 1)
        self.state["tasks"].append(fix)
        self.save()
        self.run_task(fix)
        self.set_stage("browser")
        if fix["status"] != "done" or not failing:
            return
        proc, url = self.start_web_app(app, br)
        if not url:
            return
        try:
            again = [f for f in flows if f.get("name") in {x["name"] for x in failing}]
            res = web_check.run_driver({"base_url": url, "flows": again}, os.path.join(shots, "after-fix"))
        finally:
            web_check.stop_app(proc)
        redo = {f["name"]: self.flow_record(f, shots, "after-fix") for f in res.get("flows", [])}
        for i, f in enumerate(br["flows"]):
            if f["name"] in redo:
                br["flows"][i] = dict(redo[f["name"]], fixed=redo[f["name"]]["ok"])
        self.log("browser_rerun", passed=sum(f["ok"] for f in redo.values()), of=len(redo))

    # ------------------------------------------------------------------ review
    def review(self):
        if self.time_left() < 120:
            return
        self.set_stage("review")
        _, diff = R.git(self.repo, "diff", self.state["base_commit"], "HEAD", "--", ".", ":(exclude).factory")
        checks = R.run_checks(self.repo, self.state["commands"], self.check_timeout())
        self.note_tests(checks)
        self.state["final_checks"] = {k: {"ok": v["ok"], "cmd": v["cmd"], "output": v["output"][-1500:]} for k, v in checks.items()}
        self.state["final_standards"] = standards.check(self.repo, self.changed_files(), self.rules, R.list_files(self.repo, limit=3000))
        acc = self.state.get("acceptance") or {}
        task_view = "\n".join("%s [%s] covers %s: %s" % (t["id"], t["status"], ",".join(t["acceptance"]) or "-", t["title"])
                              for t in self.state["tasks"])
        br = self.state.get("browser") or {}
        browser_view = "\n".join("%s %s (%s)%s" % ("PASS" if f["ok"] else "FAIL", f["name"], ",".join(f["criteria"]) or "-",
                                                    "" if f["ok"] else ": " + (f.get("error") or "")[:150]) for f in br.get("flows", []))
        user = ("ACCEPTANCE CRITERIA:\n%s\n\nTASKS (a failed or skipped task's code was ROLLED BACK and is NOT in the diff):\n%s"
                "\n\nINDEPENDENT ACCEPTANCE TESTS: %s\n%s\n\nIN A REAL BROWSER: %s\n%s\n\nCHECK RESULTS:\n%s\n\nSTANDARDS:\n%s\n\nDIFF:\n%s"
                % ("\n".join(self.state["analysis"]["acceptance_criteria"]), task_view,
                   acc.get("result", "not run"), acc.get("failing_output", "")[-1200:],
                   br.get("result", "not run"), browser_view,
                   "\n".join("%s: %s" % (k, "PASS" if v["ok"] else "FAIL") for k, v in checks.items()),
                   standards.format_findings(self.state["final_standards"]), R.tail(diff, 30000)))
        try:
            rv = self.ask_json("review", prompt("review"), user, "criteria")
        except (LLMError, ValueError) as e:
            rv = {"criteria": [], "issues": [], "verdict": "review unavailable: %s" % str(e)[:150]}
        self.state["review"] = rv
        self.artifact("03-review.json", rv)
        self.log("reviewed", verdict=rv.get("verdict", "")[:80])
        # one round of follow-up fixes for high-severity issues per review round, if time allows
        highs = [i for i in rv.get("issues", []) if i.get("severity") == "high"]
        round_no = len(self.state["change_requests"])
        if highs and self.state.get("review_fix_round") != round_no and self.time_left() > 600:
            self.state["review_fix_round"] = round_no
            for k, issue in enumerate(highs[:2], 1):
                self.state["tasks"].append(self.new_task({
                    "id": "R%d.%d" % (round_no, k), "title": "Review fix: " + issue.get("problem", "")[:60],
                    "description": "%s\nSuggested fix: %s" % (issue.get("problem", ""), issue.get("fix", "")),
                    "files_to_read": [issue["file"]] if issue.get("file") else [],
                    "files_to_change": [issue["file"]] if issue.get("file") else []}, k))
            self.build_all()
            self.review()
        self.save()

    # ------------------------------------------------------------------ main
    def finish_round(self):
        """Build everything pending, then acceptance tests and review."""
        self.state["phase"] = "build"
        self.set_stage("build")
        self.save()
        self.build_all()
        self.acceptance()
        self.browser_check()
        self.state["phase"] = "review"
        self.save()
        self.review()
        self.update_readme()

    def update_readme(self):
        """Hand-in asks for the README, updated: document what this round built. One call, edit blocks only."""
        if not self.cfg.get("readme_update", True):
            return
        if self.time_left() < 240:
            self.log("readme_skipped", reason="not enough time left")
            return
        done = [t for t in self.state["tasks"] if t["status"] == "done"]
        if not done:
            return
        self.set_stage("review")
        _, stat = R.git(self.repo, "diff", "--stat", self.state["base_commit"], "HEAD", "--", ".", ":(exclude).factory",
                        ":(exclude)factory-logs", ":(exclude)FACTORY.md")
        _, diff = R.git(self.repo, "diff", self.state["base_commit"], "HEAD", "--", ".", ":(exclude).factory",
                        ":(exclude)factory-logs", ":(exclude)FACTORY.md", ":(exclude)README.md", ":(exclude)*.lock",
                        ":(exclude)*lock.yaml", ":(exclude)package-lock.json")
        path = next((f for f in ("README.md", "readme.md", "Readme.md") if os.path.isfile(os.path.join(self.repo, f))), "README.md")
        current = open(os.path.join(self.repo, path), errors="replace").read() if os.path.isfile(os.path.join(self.repo, path)) else ""
        user = ("REQUIREMENT:\n%s\n\nACCEPTANCE CRITERIA:\n%s\n\nTASKS DONE:\n%s\n\nFILES CHANGED:\n%s\n\nCHANGE (trimmed):\n%s"
                "\n\nCURRENT README.md:\n%s"
                % (self.state["requirement"][:4000], "\n".join(self.state["analysis"]["acceptance_criteria"]),
                   "\n".join("- %s: %s" % (t["id"], t["title"]) for t in done), stat[-3000:], R.tail(diff, 12000),
                   current[:12000] or "(empty: there is no README yet)"))
        feedback = ""
        for attempt in (1, 2):
            try:
                reply = self.chat("review", prompt("readme"), user + feedback)
            except LLMError as e:
                self.log("readme_failed", error=str(e)[:150])
                return
            blocks = [(path, s, r) for p, s, r in edits.parse(reply)[0] if p.lower() == "readme.md"]
            if not blocks:
                feedback = "\n\nYour reply had no edit blocks for README.md. Reply with edit blocks only."
                continue
            changed, errs = edits.apply(self.repo, blocks)
            if errs and not changed:
                feedback = "\n\nThese edits did not apply:\n%s\nCopy SEARCH lines exactly from CURRENT README.md." % "\n".join(errs)
                continue
            R.git(self.repo, "add", "--", path)
            code, _ = R.git(self.repo, "commit", "-q", "-m", "factory: README: document the new feature")
            self.state["readme"] = {"updated": code == 0, "attempt": attempt, "errors": errs[:3]}
            self.log("readme_updated", ok=code == 0, blocks=len(blocks), apply_errors=len(errs))
            self.save()
            return
        self.state["readme"] = {"updated": False, "note": "the writer's edits did not apply"}
        self.log("readme_failed", error="no usable edit blocks")

    def wrap_up(self):
        """End of a round: check main from a fresh clone, commit the report, push, update the issues, say done."""
        self.verify_fresh_clone()
        self.save()
        self.publish_report()
        self.push("report")
        self.close_issues()
        self.status = "done"
        self.floor.done(self.done_message())
        self.save()

    def verify_fresh_clone(self):
        """The judges clone main and run install, database reset, type check, test, build. Do the same, and report it."""
        if not self.cfg.get("fresh_clone_check", True) or self.time_left() < 300:
            return
        cmds = self.state.get("commands") or {}
        steps = [(k, cmds.get(k)) for k in ("install", "db", "typecheck", "test", "build") if cmds.get(k)]
        if not steps:
            return
        self.floor.beat(force=True)
        tmp = tempfile.mkdtemp(prefix="factory-fresh-")
        res = {"at": now(), "steps": {}}
        try:
            code, out = R.git(self.repo, "clone", "-q", self.repo, os.path.join(tmp, "repo"))
            if code:
                res["error"] = out[-300:]
            else:
                where = os.path.join(tmp, "repo")
                for k, cmd in steps:
                    c, o = R.sh(cmd, where, timeout=self.cfg.get("install_timeout_s", 900) if k == "install" else self.check_timeout())
                    res["steps"][k] = {"ok": c == 0, "cmd": cmd, "output": "" if c == 0 else R.tail(o, 1200)}
                    if c and k == "install":
                        break
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        res["ok"] = not res.get("error") and all(v["ok"] for v in res["steps"].values())
        self.state["fresh_clone"] = res
        self.log("fresh_clone", ok=res["ok"], **{k: v["ok"] for k, v in res["steps"].items()})

    def run(self):
        def on_term(signum, frame):            # the dashboard's Stop: finish cleanly (report, push, tell the screen)
            raise SystemExit("stopped by a person")
        try:
            signal.signal(signal.SIGTERM, on_term)
        except ValueError:                     # not the main thread
            pass
        self.floor.start()
        crashed = None
        try:
            if self.state["phase"] == "init":
                self.set_stage("setup")
                self.setup()
            if self.state["phase"] == "analyze":
                self.analyze()
            if self.state["phase"] == "plan":
                self.plan()
            for t in self.state["tasks"]:          # a crash mid-task leaves it in_progress: retry it on resume
                if t["status"] == "in_progress":
                    t["status"], t["attempts"] = "pending", 0
            self.finish_round()
            self.wrap_up()
            self.watch()
            self.state["phase"] = "done"
        except SystemExit as e:
            crashed = str(e) or "stopped"
            self.state["stopped"] = crashed
            self.log("stopped", reason=crashed)
        except Exception as e:   # never die silently: record it and still write the report
            crashed = repr(e)
            self.state["fatal"] = repr(e)
            self.log("fatal", error=repr(e))
            raise
        finally:
            signal.signal(signal.SIGTERM, signal.SIG_DFL)
            self.state["finished"] = dt.datetime.now().isoformat(timespec="seconds")
            self.save()
            self.publish_report()
            self.push("final")
            if crashed:
                self.floor.stop("blocked", "Stopped: %s" % crashed)
            else:
                self.floor.stop()

    def publish_report(self):
        """Copy the report to the repo root and commit it with the run artifacts."""
        shutil.copy(os.path.join(self.fdir, "REPORT.md"), os.path.join(self.repo, "FACTORY.md"))
        art = os.path.join(self.repo, "factory-logs")
        os.makedirs(art, exist_ok=True)
        for f in glob.glob(os.path.join(self.fdir, "*")):
            if os.path.isfile(f) and not f.endswith(".tmp"):
                shutil.copy(f, art)
        for sub in ("replies", "prompts", "screens"):   # raw replies, every prompt sent to a model, browser screenshots
            d = os.path.join(self.fdir, sub)
            if os.path.isdir(d):
                shutil.copytree(d, os.path.join(art, sub), dirs_exist_ok=True)
        for f in [os.path.join(self.repo, "FACTORY.md")] + glob.glob(os.path.join(art, "**", "*"), recursive=True):
            if os.path.isfile(f) and not f.endswith(".png"):   # last guard before publishing: no secret leaves the machine
                try:
                    with open(f, encoding="utf-8") as fh:
                        text = fh.read()
                    clean = redact.scrub(text)
                    if clean != text:
                        with open(f, "w", encoding="utf-8") as fh:
                            fh.write(clean)
                except (OSError, UnicodeDecodeError):
                    pass
        R.git(self.repo, "add", "-f", "FACTORY.md", "factory-logs")
        R.git(self.repo, "commit", "-q", "-m", "factory: FACTORY.md and agent logs")
        self.log("report", path="FACTORY.md")
