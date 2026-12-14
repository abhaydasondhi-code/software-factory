"""REPORT.md (published as FACTORY.md), written by code (not by a model) and rewritten after every step, so a report always exists.

Verdicts on acceptance criteria are decided here, not taken from the reviewer:
a criterion whose task was rolled back, or whose independent acceptance test fails, is never shown as met.
"""
import json
import os
import re

ICON = {"done": "✅", "failed": "❌", "pending": "⏳", "in_progress": "🔧", "skipped": "⏭️", "dropped": "🗑️", "no_change": "➖"}
AGENTS = [("Business analyst", ["analyze"]), ("Planner", ["plan"]), ("Coder", ["build"]), ("Fixer", ["fix"]),
          ("Tester", ["test"]), ("Final UAT reviewer", ["review"])]
MARK = {"met": "✅", "partial": "🟡", "not_met": "❌"}


def _ok(v):
    return "✅ pass" if v else "❌ fail"


def _cell(text, n=120):
    return (text or "")[:n].replace("\n", " ").replace("|", "/")


def criterion_verdicts(s):
    """Yield (criterion, mark, evidence) for every acceptance criterion."""
    tasks = s.get("tasks", [])
    reviewer = {c.get("id"): c for c in (s.get("review") or {}).get("criteria", [])}
    done = {x.strip().upper() for t in tasks if t["status"] == "done" for x in t["acceptance"]}
    lost = {x.strip().upper() for t in tasks if t["status"] in ("failed", "skipped") for x in t["acceptance"]}
    acc = s.get("acceptance") or {}
    failing = {m.replace("_", "-").upper() for m in re.findall(r"test_((?:cr_)?ac\d+)", acc.get("failing_output", ""), re.I)}
    browser_bad = {c.strip().upper() for f in (s.get("browser") or {}).get("flows", []) if not f.get("ok") for c in f.get("criteria", [])}
    for ac in (s.get("analysis") or {}).get("acceptance_criteria", []):
        key = ac.split(":")[0].strip()
        claim = reviewer.get(key, {})
        status, evidence = claim.get("status"), claim.get("evidence", "")
        said = " (reviewer said: %s)" % claim["status"] if claim.get("status") else ""
        if key.upper() in failing:
            status, evidence = "not_met", "independent acceptance test fails" + said
        elif key.upper() in browser_bad:
            status, evidence = "not_met", "its click-through in the browser fails" + said
        elif key.upper() in lost and key.upper() not in done:
            status, evidence = "not_met", "its task failed and was rolled back" + said
        elif acc.get("failing_output") and status == "met":
            evidence += " (unconfirmed: some acceptance tests fail)"
        yield ac, MARK.get(status, "•"), evidence


STAGE_TEXT = [
    ("setup", "Opens the repo, detects the stack and its commands, creates missing env files from their examples, starts the database, and runs the existing checks once to get a baseline. Red checks are repaired as setup first (known fixes, then a setup agent limited to setup commands), and the app is started once to prove it runs."),
    ("analyze", "The business analyst turns the requirement into numbered acceptance criteria and writes down every assumption."),
    ("plan", "The planner splits the work into small tasks; code checks that every criterion is covered by a task."),
    ("build", "For each task the coder writes edits, then the gates run: edits apply, standards rules, type check, lint, tests, build. "
              "On failure the fixer gets the exact errors (up to 3 times); a task that still fails has only its own files rolled back. "
              "Each finished task is one commit, pushed straight away."),
    ("acceptance", "A separate tester writes tests from the requirement (not from the code) and runs them; failures become a fix task."),
    ("browser", "The factory starts the app and the tester clicks through it in a real browser like a person, taking screenshots; "
                "failing flows and page errors become a fix task, then the flows run again."),
    ("review", "A final reviewer checks the whole change against every criterion; serious findings get one round of fixes. "
               "Then a writer documents the new feature in the README (edits only, committed like the code)."),
    ("watch", "Waits for new stories (GitHub issues or change-request files); each is re-planned, built, tested and reviewed."),
]
STUCK_EVENTS = {"readme_failed": "README update failed",
                "llm_retry": "model call retried", "llm_fallback": "switched to a fallback model", "llm_outage": "waited out a model outage",
                "json_repair": "asked a model to repair broken JSON", "need_files": "coder asked to see more files",
                "reverted": "task rolled back", "push_failed": "push failed (retried later)", "replan_failed": "re-plan failed",
                "github_error": "GitHub API error", "acceptance_skipped": "acceptance tests skipped", "browser_skipped": "browser check skipped", "browser_app_failed": "the app did not start for the browser check", "port_clash": "another program uses the app's port", "time_up": "ran out of time"}


def _events(f):
    try:
        with open(os.path.join(f.fdir, "log.jsonl")) as fh:
            return [json.loads(line) for line in fh if line.strip()]
    except (OSError, ValueError):
        return []


def write_report(f):
    """FACTORY.md: how the factory works, what it built, how it tested itself, its decisions, and where it got stuck."""
    s = f.state
    tasks = s.get("tasks", [])
    a = s.get("analysis") or {}
    u = s.get("llm_usage", {})
    people = f.human_events()
    events = _events(f)
    L = ["# FACTORY.md\n", "What the software factory did in this repository, written by its own code (not by a model) "
         "and rewritten after every step.\n", "| | |\n|---|---|",
         "| Started | %s |" % s.get("started", ""),
         "| Finished | %s |" % s.get("finished", "running (stage: %s)" % (s.get("stage") or s.get("phase"))),
         "| Branch | `%s` (base `%s`) |" % (s.get("branch", "-"), (s.get("base_commit") or "")[:8]),
         "| Stack | %s |" % (", ".join(s.get("stack", [])) or "-"),
         "| Tasks | %d/%d done |" % (sum(t["status"] == "done" for t in tasks), len(tasks)),
         "| New stories / change requests | %d handled |" % len(s.get("change_requests", [])),
         "| Model calls | %s calls, %s prompt + %s completion tokens, %ss in model, est. cost %s |"
         % (u.get("calls", 0), u.get("prompt_tokens", 0), u.get("completion_tokens", 0), round(u.get("seconds", 0)),
            "$%.4f" % u["cost_usd"] if u.get("cost_usd") else "$0 (free models)"),
         "| Human interventions | %d |" % len(people)]
    if s.get("pushed"):
        L.append("| Pushed | `%s` to `%s` at %s |" % (s["pushed"]["commit"], s.get("push_branch"), s["pushed"]["at"]))
    if s.get("stopped"):
        L.append("| Stopped | %s |" % s["stopped"])
    if s.get("fatal"):
        L.append("| Fatal error | `%s` |" % s["fatal"])

    # ---- 1. how it works
    L.append("\n## 1. How the factory works\n")
    L.append("A pipeline of separate agents, each with its own prompt and model. Code, not the models, decides whether "
             "work passes: every edit must apply, follow the standards and keep the checks green before it is committed.\n")
    L += ["%d. **%s**: %s" % (i, n, t) for i, (n, t) in enumerate(STAGE_TEXT, 1)]
    by_role = s.get("llm_usage_by_role") or {}
    if s.get("agents") or by_role:
        L.append("\n| Agent | Role | Model | Calls | Tokens in / out | Time | Est. cost |\n|---|---|---|---|---|---|---|")
        for agent, roles in AGENTS:
            for role in roles:
                ru = by_role.get(role, {})
                planned = ", ".join("%s (%s)" % (m, k) for _, k, m in (s.get("agents") or {}).get(role, []))
                used = ", ".join("%s ×%d" % (m, n) for m, n in ru.get("models", {}).items())
                L.append("| %s | %s | %s | %d | %s / %s | %ss | %s |" % (agent, role, used or planned or "-", ru.get("calls", 0),
                         ru.get("prompt_tokens", 0), ru.get("completion_tokens", 0), round(ru.get("seconds", 0)),
                         "$%.4f" % ru["cost_usd"] if ru.get("cost_usd") else "free"))

    # ---- 2. what it built
    L.append("\n## 2. What it built\n")
    L.append("> " + s.get("requirement", "").strip()[:1500].replace("\n", "\n> "))
    if a:
        L.append("\n**Understanding:** %s\n" % a.get("summary", ""))
        L.append("**Acceptance criteria** (verdicts decided by code from task outcomes and the independent tests)")
        for ac, mark, ev in criterion_verdicts(s):
            L.append("- %s %s%s" % (mark, ac, (" — _%s_" % ev) if ev else ""))
    L.append("\n| Task | Status | Attempts | Commit | Notes |\n|---|---|---|---|---|")
    for t in tasks:
        notes = "; ".join(t.get("notes", []))
        if t["status"] == "failed":
            notes = (notes + " " if notes else "") + "last error: " + _cell(t.get("last_error"))
        L.append("| **%s** %s | %s %s | %s | %s | %s |" % (t["id"], _cell(t["title"], 90), ICON.get(t["status"], ""),
                                                        t["status"], t.get("attempts", 0), t.get("commit") or "-", _cell(notes, 200)))
    for cr in s.get("change_requests", []):
        src = "GitHub issue #%d" % cr["issue"] if cr.get("issue") else "`%s`" % os.path.basename(cr["source"])
        L.append("\n**CR%d** received %s from %s%s\n" % (cr["n"], cr["received"], src, " (closed when done)" if cr.get("issue_closed") else ""))
        L.append("> " + cr["text"][:800].replace("\n", "\n> "))
        L.append("\n- Impact: %s\n- Tasks added: %s\n- Tasks dropped: %s" % (cr["impact"], ", ".join(cr["added"]) or "-", ", ".join(cr["dropped"]) or "-"))

    rd = s.get("readme") or {}
    if rd:
        L.append("\n**README:** %s" % ("updated to document the feature (commit `factory: README: document the new feature`)"
                                        if rd.get("updated") else "not updated: %s" % (rd.get("note") or "nothing to commit")))

    # ---- 3. how it tested its own work
    L.append("\n## 3. How it tested its own work\n")
    L.append("The agent that writes code is never the only one to check it: code runs the project's own checks after every "
             "task, a separate tester writes acceptance tests from the requirement, and a separate reviewer reads the result.\n")
    L.append("| Check | Command | Before the run | After the run |\n|---|---|---|---|")
    base, fin = s.get("baseline_checks", {}), s.get("final_checks") or s.get("last_checks", {})
    for k in ("build", "lint", "typecheck", "test"):
        if k in base or k in fin:
            L.append("| %s | `%s` | %s | %s |" % (k, (base.get(k) or fin.get(k))["cmd"],
                                                 _ok(base[k]["ok"]) if k in base else "-", _ok(fin[k]["ok"]) if k in fin else "-"))
    if s.get("setup_fixes"):
        L.append("\n**Setup, repaired by the factory before any work** (a fresh clone did not pass its own checks at first):\n")
        L.extend("- %s" % f for f in s["setup_fixes"])
    ac = s.get("app_check")
    if ac:
        L.append("\n**The app starts:** %s" % ("yes, `%s` served its page at %s." % (ac["command"], ac["url"]) if ac.get("ok")
                                                else "no. `%s`: %s" % (ac.get("command"), ac.get("error", "")[:300])))
    fc = s.get("fresh_clone")
    if fc:
        L.append("\n**From a fresh clone** (install, reset the database, type check, test, build): %s"
                 % ("✅ all steps pass" if fc.get("ok") else "❌ " + (fc.get("error") or ", ".join(
                     "%s failed" % k for k, v in fc.get("steps", {}).items() if not v["ok"]))))
    acc = s.get("acceptance")
    if acc:
        L.append("\n**Independent acceptance tests** (`%s`, written from the requirement by the tester): %s" % (acc.get("path"), acc.get("result", "")))
        if acc.get("failing_output"):
            L.append("\n<details><summary>Known gaps: failing acceptance output</summary>\n\n```\n%s\n```\n</details>" % acc["failing_output"])
    br = s.get("browser")
    if br:
        L.append("\n**In a real browser** (the app started with `%s`%s): %s" % (br.get("command"), " at %s" % br["url"] if br.get("url") else "",
                                                                          br.get("result", "")))
        for c in br.get("port_clashes") or []:
            L.append("\n> **Warning:** %s. Stop that program or move the app's port; flows may fail for this reason alone." % c)
        bad_pages = ["`%s`: %s" % (pg["path"], "; ".join(pg["errors"][:2]) or pg.get("error")) for pg in br.get("pages", [])
                     if pg.get("errors") or pg.get("error")]
        if br.get("pages"):
            L.append("\nIt opened %d page(s) by following the app's own links%s" % (len(br["pages"]),
                     ", with errors on: " + "; ".join(bad_pages[:4]) if bad_pages else ", all without errors."))
        if br.get("flows"):
            L.append("\n| Flow | Criteria | Result | Screenshots |\n|---|---|---|---|")
            for fl in br["flows"]:
                res = "✅ pass" + (" (after a fix)" if fl.get("fixed") else "") if fl["ok"] else "❌ step %s: %s" % (fl.get("failed_step") or "-", _cell(fl.get("error"), 140))
                L.append("| %s | %s | %s | %s |" % (_cell(fl["name"], 60), ", ".join(fl["criteria"]) or "-", res,
                                                    " ".join("[%d](%s)" % (i, p) for i, p in enumerate(fl["screenshots"], 1)) or "-"))
            best = [fl["screenshots"][-1] for fl in br["flows"] if fl["ok"] and fl["screenshots"]][:3]
            L += ["\n![%s](%s)" % (os.path.basename(p), p) for p in best]
    fs = s.get("final_standards")
    runs = s.get("standards_runs", [])
    if fs is not None:
        L.append("\n**Project standards** (UI kit, sign-in, security rules): " + ("✅ all rules pass on the changed files." if not fs["findings"] else ""))
        if fs["findings"]:
            L.append("\n| Level | Rule | Location | Message |\n|---|---|---|---|")
            for x in fs["findings"]:
                L.append("| %s | %s | %s:%s | %s |" % (x["level"], x["rule"], x["file"], x["line"], x["message"]))
    if runs:
        L.append("\nThe standards gate ran %d times and blocked %d attempts; each was then fixed or rolled back." % (len(runs), sum(not r["ok"] for r in runs)))
    rvw = s.get("review")
    if rvw:
        L.append("\n**Final review:** %s" % rvw.get("verdict", ""))
        for i in rvw.get("issues", []):
            L.append("- **%s** `%s`: %s → %s" % (i.get("severity"), i.get("file"), i.get("problem"), i.get("fix")))

    # ---- 4. decisions
    L.append("\n## 4. Decisions it made, and why\n")
    dec = []
    for d in s.get("decisions") or []:
        dec.append("**Asked %s:** %s → **%s** (%s)" % (
            d["id"], d["question"], d["answer"],
            "answered by a person at %s" % d.get("at", "") if d["by"] == "person"
            else "decided by the factory, %s%s" % (d.get("note", "no answer"), "; reason: " + d["why"] if d.get("why") else "")))
    dec += ["Where the requirement was unclear: %s" % x for x in a.get("assumptions", [])]
    not_gating = [k for k in base if k not in s.get("gating", [])]
    if not_gating:
        dec.append("Did not use %s as a gate: already failing before the run, so it could not tell new breakage apart." % ", ".join(not_gating))
    for t in tasks:
        if t["status"] in ("failed", "skipped"):
            dec.append("%s %s: %s, so its files were rolled back and the run went on without it." % (
                t["id"], _cell(t["title"], 80), "failed every attempt" if t["status"] == "failed" else "skipped (no time left or blocked by another task)"))
        elif t["status"] == "dropped":
            dec.append("%s %s: dropped after a change request made it unnecessary." % (t["id"], _cell(t["title"], 80)))
    for cr in s.get("change_requests", []):
        dec.append("CR%d: %s" % (cr["n"], cr.get("impact", "")))
    L += ["- " + d for d in dec] or ["- No open choices: the requirement was clear enough to follow as written."]

    # ---- 5. stuck
    L.append("\n## 5. Where it got stuck, and what people did\n")
    counts = {}
    for e in events:
        if e.get("event") in STUCK_EVENTS:
            counts[e["event"]] = counts.get(e["event"], 0) + 1
    L.append("Handled by the factory on its own:")
    L += ["- %s: %d×" % (STUCK_EVENTS[k], n) for k, n in sorted(counts.items(), key=lambda x: -x[1])]
    hard = [t for t in tasks if t["status"] == "failed"]
    for t in tasks:
        if t["status"] == "done" and t.get("attempts", 0) > 1:
            L.append("- %s needed %d attempts: the gates rejected the first try and the fixer repaired it from the exact errors."
                     % (t["id"], t["attempts"]))
            counts["fixed"] = counts.get("fixed", 0) + 1
    for t in hard:
        L.append("- **%s did not pass** after %d attempts. Last error: `%s`" % (t["id"], t.get("attempts", 0), _cell(t.get("last_error"), 300)))
    if not counts and not hard:
        L[-1] = "It did not get stuck: no retries, fallbacks, repairs or failed tasks."
    L.append("\n**What people did:**")
    if people:
        L += ["- %s · %s: %s" % (h.get("t", ""), h.get("kind", ""), h.get("detail", "")) for h in people]
    else:
        L.append("Nothing: nobody typed, approved, fixed, restarted or stopped anything during this run.")

    L.append("\n## 6. Logs\n")
    L.append("- `factory-logs/log.jsonl`: a timestamped log of every step and model call")
    L.append("- `factory-logs/prompts/`: every prompt sent to a model and its reply, one file per call")
    L.append("- `factory-logs/replies/`: the coder's and fixer's raw replies, by task and attempt")
    L.append("- `factory-logs/screens/`: screenshots from the browser check; `04-browser-flows.json` holds its flows")
    L.append("- `factory-logs/01-analysis.json`, `02-plan.json`, `03-review.json`, `cr-*.json`, `state.json`")
    L.append("- One git commit per task: `git log --oneline %s..HEAD`" % (s.get("base_commit") or "")[:8])
    with open(os.path.join(f.fdir, "REPORT.md"), "w") as fh:
        fh.write("\n".join(L) + "\n")
