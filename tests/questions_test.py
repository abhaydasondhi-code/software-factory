#!/usr/bin/env python3
"""Questions during a run: the factory asks, waits, and carries on with a person's answer or its own default.

Checks the answered path (a person picks another option, so the analyst runs again with the answer in the
requirement), the command-line answer, refusing an answer nobody is waiting for, and the timeout path.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
os.environ["FACTORY_NO_NOTIFY"] = "1"   # no desktop pop-ups from tests
sys.path.insert(0, HERE)
from factory.pipeline import Factory  # noqa: E402
from factory import questions as Q  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


class FloorStub:
    def __init__(self, f):
        self.f, self.seen = f, []

    def beat(self, force=False):
        self.seen.append(self.f.status)


def factory(work, timeout):
    repo = os.path.join(work, "repo")
    os.makedirs(os.path.join(repo, ".factory"))
    f = Factory.__new__(Factory)
    f.repo, f.fdir = repo, os.path.join(repo, ".factory")
    f.cfg = {"question_timeout_s": timeout}
    f.state = {"requirement": "Add subtract to calc.", "tasks": [], "change_requests": []}
    f.status = "working"
    f.floor = FloorStub(f)
    f.time_left = lambda: 3600
    f.save = lambda: None
    f.log = lambda e, **k: None
    f.artifact = lambda *a: None
    f.set_stage = lambda s: None
    return f


ANALYSIS = {"summary": "s", "acceptance_criteria": ["AC1: subtract works"], "assumptions": [],
            "questions": [{"question": "Floats too?", "options": ["Yes", "Integers only"], "default": "Yes", "why": "unclear"}]}


def main():
    work = tempfile.mkdtemp(prefix="questions-")
    try:
        # 1. a person answers on the command line with the non-default option -> the analyst runs again
        f = factory(os.path.join(work, "a"), timeout=30)
        calls = []

        def ask_json(role, system, user, key):
            calls.append(user)
            return dict(ANALYSIS) if len(calls) == 1 else {"summary": "s2", "acceptance_criteria": ["AC1: integers only"], "assumptions": []}
        f.ask_json = ask_json

        def person():
            for _ in range(50):
                if Q.open_questions(f.repo):
                    break
                time.sleep(0.1)
            check("question visible while waiting", [q["id"] for q in Q.open_questions(f.repo)] == ["Q1"])
            r = subprocess.run([sys.executable, os.path.join(HERE, "run.py"), "answer", "--repo", f.repo, "--id", "Q1", "--text", "Integers only"],
                               capture_output=True, text=True)
            check("run.py answer accepted", r.returncode == 0)
        threading.Thread(target=person).start()
        t0 = time.time()
        f.analyze()
        took = time.time() - t0
        d = f.state["decisions"][0]
        check("carried on as soon as it was answered", took < 10)
        check("status was waiting_on_human, then working", "waiting_on_human" in f.floor.seen and f.status == "working")
        check("answer recorded as the person's", d["by"] == "person" and d["answer"] == "Integers only")
        check("answer added to the requirement", "Answers to the factory's questions" in f.state["requirement"] and "Integers only" in f.state["requirement"])
        check("analyst ran again with the answer", len(calls) == 2 and "Integers only" in calls[1])
        check("criteria from the second analysis", f.state["analysis"]["acceptance_criteria"] == ["AC1: integers only"])
        check("no questions left in the analysis", "questions" not in f.state["analysis"])
        human = open(os.path.join(f.fdir, "human.jsonl")).read()
        check("answer counted as a human intervention", "answered_question" in human)
        check("question closed afterwards", Q.open_questions(f.repo) == [])
        check("late answer refused", Q.answer(f.repo, "Q1", "Yes") is not None)

        # 2. nobody answers -> the factory's default, after the time limit, no second analysis
        f = factory(os.path.join(work, "b"), timeout=3)
        calls.clear()
        f.ask_json = ask_json
        t0 = time.time()
        f.analyze()
        d = f.state["decisions"][0]
        check("waited for the time limit", 2.5 < time.time() - t0 < 8)
        check("default used, decided by the factory", d["by"] == "factory" and d["answer"] == "Yes" and "no answer within 3s" in d["note"])
        check("no re-analysis without an answer", len(calls) == 1)
        check("no human intervention counted", not os.path.exists(os.path.join(f.fdir, "human.jsonl")))

        # 3. too little time left -> decides at once, never blocks
        f = factory(os.path.join(work, "c"), timeout=300)
        f.time_left = lambda: 400
        calls.clear()
        f.ask_json = ask_json
        t0 = time.time()
        f.analyze()
        check("no waiting when time is short", time.time() - t0 < 2 and f.state["decisions"][0]["by"] == "factory")

        # 4. questions about internals are dropped; the analyst gave none -> the narrow check runs, low impact ignored
        f = factory(os.path.join(work, "d"), timeout=30)
        seen = []

        def ask_json2(role, system, user, key):
            seen.append(key)
            if key == "acceptance_criteria":
                return {"summary": "s", "acceptance_criteria": ["AC1"], "assumptions": ["ids are integers"], "questions": []}
            return {"questions": [{"question": "Should book IDs be UUIDs?", "options": ["Yes", "No"], "default": "No", "impact": "high"},
                                  {"question": "Show the count of loans?", "options": ["Yes", "No"], "default": "No", "impact": "low"}]}
        f.ask_json = ask_json2
        t0 = time.time()
        f.analyze()
        check("narrow check asked when the analyst had no questions", seen == ["acceptance_criteria", "questions"])
        check("internals and low-impact questions never asked", not f.state.get("decisions") and time.time() - t0 < 2)
        from factory import questions as QS
        old = tempfile.mkdtemp()
        os.makedirs(os.path.join(old, ".factory"))
        QS.post(old, [{"id": "Q1", "question": "Old?", "options": ["A", "B"], "default": "A"}], 60)
        QS.answer(old, "Q1", "B")
        QS.close(old)
        QS.post(old, [{"id": "Q1", "question": "New?", "options": ["C", "D"], "default": "C"}], 60)
        check("a new round of questions never reuses an earlier run's answer", not QS.answers(old))
        shutil.rmtree(old, ignore_errors=True)
    finally:
        shutil.rmtree(work, ignore_errors=True)
    print("\n%d failed" % len(fails) if fails else "\nall passed")
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
