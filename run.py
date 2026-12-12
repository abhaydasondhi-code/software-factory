#!/usr/bin/env python3
"""Buildathon software factory: requirement in, tested and committed code plus a report out. Runs with nobody at the keyboard.

  python3 run.py run    --repo ../target --req REQUIREMENT.md [--config config.json]
  python3 run.py run    --repo ../target --resume          # continue after a crash
  python3 run.py run    --repo ../target --retry           # resume and try failed/skipped tasks again
  python3 run.py status --repo ../target
  python3 run.py ping   [--config config.json]              # test the model endpoint
  python3 run.py check  --repo ../target                    # run the standards gate on all files
  python3 run.py answer --repo ../target --id Q1 --text "..."  # answer a question the factory is waiting on
"""
import argparse
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from factory import questions, repo as R, standards  # noqa: E402
from factory.llm import LLM  # noqa: E402
from factory.pipeline import Factory, FACTORY_DIR  # noqa: E402


def load_config(path):
    cfg = json.load(open(path))
    # env overrides, so secrets never live in the file
    llm = cfg["llm"]
    llm["base_url"] = os.environ.get("FACTORY_BASE_URL", llm.get("base_url", ""))
    llm["api_key"] = os.environ.get("FACTORY_API_KEY", llm.get("api_key", ""))
    for name, ep in (llm.get("endpoints") or {}).items():   # e.g. FACTORY_PAID_API_KEY for endpoints.paid
        ep["api_key"] = os.environ.get("FACTORY_%s_API_KEY" % name.upper(), ep.get("api_key", ""))
    if os.environ.get("FACTORY_MODEL"):
        llm["models"] = {"default": [m.strip() for m in os.environ["FACTORY_MODEL"].split(",")]}
    return cfg


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", choices=["run", "status", "ping", "check", "answer"])
    ap.add_argument("--repo")
    ap.add_argument("--req", help="requirement markdown file")
    ap.add_argument("--config", default=os.path.join(HERE, "config.json"))
    ap.add_argument("--resume", action="store_true")
    ap.add_argument("--id", help="answer: the question id, e.g. Q1")
    ap.add_argument("--text", help="answer: your answer")
    ap.add_argument("--retry", action="store_true", help="resume, and give failed/skipped tasks a fresh set of attempts")
    ap.add_argument("--retry-task", action="append", metavar="ID",
                    help="like --retry, but only this failed/skipped task (repeat for more)")
    a = ap.parse_args()

    if a.cmd == "ping":
        cfg = load_config(a.config)
        llm = LLM(cfg["llm"], lambda e, **k: print(e, k))
        for role, choices in llm.describe().items():
            t = time.time()
            out = llm.chat(role, "Reply with exactly: OK", "ping", max_tokens=20)
            print("%-8s %-50s %.1fs -> %r" % (role, ", ".join("%s [%s]" % (m, k) for _, k, m in choices), time.time() - t, out[:40]))
        return

    if a.cmd == "answer":
        err = questions.answer(a.repo, a.id or "", a.text or "")
        print(err or "Answer saved; the factory picks it up within 2 seconds.")
        sys.exit(1 if err else 0)
    if a.cmd == "status":
        for q in questions.open_questions(a.repo):
            print("QUESTION %s (%ds left, then it decides: %s)\n  %s%s\n  answer: python3 run.py answer --repo %s --id %s --text '...'"
                  % (q["id"], q["seconds_left"], q["default"], q["question"],
                     "\n  options: " + " / ".join(q["options"]) if q["options"] else "", a.repo, q["id"]))
        st = json.load(open(os.path.join(a.repo, ".factory", "state.json")))
        print("phase:", st.get("phase"), "| heartbeat:", st.get("heartbeat", "-"))
        for t in st.get("tasks", []):
            print("  %-10s %-12s %s" % (t["id"], t["status"], t["title"]))
        print("change requests:", len(st.get("change_requests", [])))
        return

    if a.cmd == "check":
        files = R.list_files(a.repo, limit=5000)
        res = standards.check(a.repo, files, standards.load_rules(FACTORY_DIR), files)
        print(standards.format_findings(res))
        sys.exit(0 if res["ok"] else 1)

    retry = a.retry or bool(a.retry_task)
    resume = a.resume or retry
    if not a.repo or (not a.req and not resume):
        ap.error("run needs --repo and --req (or --resume / --retry)")
    Factory(load_config(a.config), a.repo, a.req, resume=resume, retry=retry, retry_only=a.retry_task).run()


if __name__ == "__main__":
    main()
