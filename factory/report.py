"""REPORT.md, written by code (not by a model) and rewritten after every step, so a report always exists.

Verdicts on acceptance criteria are decided here, not taken from the reviewer:
a criterion whose task was rolled back, or whose independent acceptance test fails, is never shown as met.
"""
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
    for ac in (s.get("analysis") or {}).get("acceptance_criteria", []):
        key = ac.split(":")[0].strip()
        claim = reviewer.get(key, {})
        status, evidence = claim.get("status"), claim.get("evidence", "")
        said = " (reviewer said: %s)" % claim["status"] if claim.get("status") else ""
        if key.upper() in failing:
            status, evidence = "not_met", "independent acceptance test fails" + said
        elif key.upper() in lost and key.upper() not in done:
            status, evidence = "not_met", "its task failed and was rolled back" + said
        elif acc.get("failing_output") and status == "met":
            evidence += " (unconfirmed: some acceptance tests fail)"
        yield ac, MARK.get(status, "•"), evidence


def write_report(f):
    s = f.state
    tasks = s.get("tasks", [])
    a = s.get("analysis") or {}
    u = s.get("llm_usage", {})
    L = ["# Factory run report\n", "| | |\n|---|---|",
         "| Started | %s |" % s.get("started", ""),
         "| Finished | %s |" % s.get("finished", "running (phase: %s)" % s.get("phase")),
         "| Branch | `%s` (base `%s`) |" % (s.get("branch", "-"), (s.get("base_commit") or "")[:8]),
         "| Stack | %s |" % (", ".join(s.get("stack", [])) or "-"),
         "| Tasks | %d/%d done |" % (sum(t["status"] == "done" for t in tasks), len(tasks)),
         "| Change requests | %d handled |" % len(s.get("change_requests", [])),
         "| Model calls | %s calls, %s prompt + %s completion tokens, %ss in model, est. cost %s |"
         % (u.get("calls", 0), u.get("prompt_tokens", 0), u.get("completion_tokens", 0), round(u.get("seconds", 0)),
            "$%.4f" % u["cost_usd"] if u.get("cost_usd") else "$0 (free models)"),
         "| Human interventions | %d |" % len(f.human_events())]
    if s.get("pushed"):
        L.append("| Pushed | `%s` to `%s` at %s |" % (s["pushed"]["commit"], s.get("push_branch"), s["pushed"]["at"]))
    if s.get("stopped"):
        L.append("| Stopped | %s |" % s["stopped"])
    if s.get("fatal"):
        L.append("| Fatal error | `%s` |" % s["fatal"])

    L.append("\n## 1. Requirement\n")
    L.append("> " + s.get("requirement", "").strip().replace("\n", "\n> "))
    if a:
        L.append("\n**Understanding:** %s\n" % a.get("summary", ""))
        L.append("**Acceptance criteria** (verdicts checked by code against task outcomes and the independent tests)")
        for ac, mark, ev in criterion_verdicts(s):
            L.append("- %s %s%s" % (mark, ac, (" — _%s_" % ev) if ev else ""))
        if a.get("assumptions"):
            L.append("\n**Assumptions made (no human in the loop)**")
            L += ["- " + x for x in a["assumptions"]]

    L.append("\n## 2. Plan and execution\n")
    L.append("| Task | Status | Attempts | Commit | Notes |\n|---|---|---|---|---|")
    for t in tasks:
        notes = "; ".join(t.get("notes", []))
        if t["status"] == "failed":
            notes = (notes + " " if notes else "") + "last error: " + _cell(t.get("last_error"))
        L.append("| **%s** %s | %s %s | %s | %s | %s |" % (t["id"], _cell(t["title"], 90), ICON.get(t["status"], ""),
                                                        t["status"], t.get("attempts", 0), t.get("commit") or "-", _cell(notes, 200)))

    if s.get("change_requests"):
        L.append("\n## 3. Change requests\n")
        for cr in s["change_requests"]:
            src = "GitHub issue #%d" % cr["issue"] if cr.get("issue") else "`%s`" % os.path.basename(cr["source"])
            L.append("**CR%d** received %s from %s%s\n" % (cr["n"], cr["received"], src, " (closed when done)" if cr.get("issue_closed") else ""))
            L.append("> " + cr["text"][:800].replace("\n", "\n> "))
            L.append("\n- Impact: %s\n- Tasks added: %s\n- Tasks dropped: %s\n"
                     % (cr["impact"], ", ".join(cr["added"]) or "-", ", ".join(cr["dropped"]) or "-"))

    L.append("\n## 4. Quality gates\n")
    L.append("| Check | Command | Baseline | Final |\n|---|---|---|---|")
    base, fin = s.get("baseline_checks", {}), s.get("final_checks") or s.get("last_checks", {})
    for k in ("build", "lint", "typecheck", "test"):
        if k in base or k in fin:
            L.append("| %s | `%s` | %s | %s |" % (k, (base.get(k) or fin.get(k))["cmd"],
                                                 _ok(base[k]["ok"]) if k in base else "-", _ok(fin[k]["ok"]) if k in fin else "-"))
    not_gating = [k for k in base if k not in s.get("gating", [])]
    if not_gating:
        L.append("\n_Checks already failing at baseline (not used as gates): %s_" % ", ".join(not_gating))
    fc = s.get("fresh_clone")
    if fc:
        L.append("\n**From a fresh clone** (what the judges do: install, reset the database, type check, test, build): %s"
                 % ("✅ all steps pass" if fc.get("ok") else "❌ " + (fc.get("error") or ", ".join(
                     "%s failed" % k for k, v in fc.get("steps", {}).items() if not v["ok"]))))
    acc = s.get("acceptance")
    if acc:
        L.append("\n**Independent acceptance tests** (`%s`, written from the requirement by a separate tester role): %s"
                 % (acc.get("path"), acc.get("result", "")))
        if acc.get("failing_output"):
            L.append("\n<details><summary>Known gaps: failing acceptance output</summary>\n\n```\n%s\n```\n</details>" % acc["failing_output"])

    L.append("\n## 5. Project standards (Potato login, Sunset UI, security)\n")
    fs = s.get("final_standards")
    if fs is None:
        L.append("_Final standards scan not run yet._")
    elif not fs["findings"]:
        L.append("✅ All standards rules pass on the changed files.")
    else:
        L.append("| Level | Rule | Location | Message |\n|---|---|---|---|")
        for x in fs["findings"]:
            L.append("| %s | %s | %s:%s | %s |" % (x["level"], x["rule"], x["file"], x["line"], x["message"]))
    runs = s.get("standards_runs", [])
    if runs:
        L.append("\nThe standards gate ran %d times during the build and blocked %d attempts. Each blocked attempt was then fixed or rolled back automatically."
                 % (len(runs), sum(not r["ok"] for r in runs)))

    by_role = s.get("llm_usage_by_role") or {}
    if s.get("agents") or by_role:
        L.append("\n## Agents and models\n")
        L.append("| Agent | Role | Model (tier) | Calls | Tokens in / out | Time | Est. cost |\n|---|---|---|---|---|---|---|")
        for agent, roles in AGENTS:
            for role in roles:
                u = by_role.get(role, {})
                planned = ", ".join("%s (%s)" % (m, k) for _, k, m in (s.get("agents") or {}).get(role, []))
                used = ", ".join("%s ×%d" % (m, n) for m, n in u.get("models", {}).items())
                L.append("| %s | %s | %s | %d | %s / %s | %ss | %s |" % (agent, role, used or planned or "-", u.get("calls", 0),
                         u.get("prompt_tokens", 0), u.get("completion_tokens", 0), round(u.get("seconds", 0)),
                         "$%.4f" % u["cost_usd"] if u.get("cost_usd") else "free"))

    rvw = s.get("review")
    if rvw:
        L.append("\n## 6. Automated review\n")
        L.append("**Verdict:** %s\n" % rvw.get("verdict", ""))
        for i in rvw.get("issues", []):
            L.append("- **%s** `%s`: %s → %s" % (i.get("severity"), i.get("file"), i.get("problem"), i.get("fix")))

    people = f.human_events()
    L.append("\n## Human interventions\n")
    if people:
        L += ["- %s · %s: %s" % (h.get("t", ""), h.get("kind", ""), h.get("detail", "")) for h in people]
    else:
        L.append("None: nobody typed, approved, fixed, restarted or stopped anything during this run.")

    L.append("\n## 7. Artifacts\n")
    L.append("- `factory-run/log.jsonl`: a timestamped log of every step and model call")
    L.append("- `factory-run/01-analysis.json`, `02-plan.json`, `03-review.json`, `cr-*.json`, `state.json`")
    L.append("- `factory-run/replies/`: every raw model reply, by task and attempt")
    L.append("- One git commit per task: `git log --oneline %s..HEAD`" % (s.get("base_commit") or "")[:8])
    with open(os.path.join(f.fdir, "REPORT.md"), "w") as fh:
        fh.write("\n".join(L) + "\n")
