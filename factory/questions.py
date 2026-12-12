"""Questions from the factory to a person, and their answers, through two files in <repo>/.factory/.

  questions.json  written by the run: {"open": true, "deadline": epoch, "questions": [{id, question, options, default, why}]}
  answers.json    written by the dashboard or `run.py answer`: {"Q1": {"answer": "...", "at": "..."}}

Files keep it simple and robust: the run polls, any tool can answer, and nothing is lost if the dashboard restarts.
"""
import json
import os
import subprocess
import sys
import time


def _paths(repo):
    d = os.path.join(repo, ".factory")
    return os.path.join(d, "questions.json"), os.path.join(d, "answers.json")


def _read(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except (OSError, ValueError):
        return default


def _write(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w") as f:
        json.dump(data, f, indent=2)
    os.replace(tmp, path)


def open_questions(repo):
    """The questions waiting for an answer right now, with seconds left; [] if none."""
    qpath, apath = _paths(repo)
    q = _read(qpath, {})
    if not q.get("open"):
        return []
    answered = _read(apath, {})
    left = max(0, int(q.get("deadline", 0) - time.time()))
    return [dict(x, seconds_left=left) for x in q.get("questions", []) if x["id"] not in answered]


def answer(repo, qid, text):
    """Record a person's answer. Returns an error message, or None."""
    text = (text or "").strip()
    if not text:
        return "the answer is empty"
    if qid not in {x["id"] for x in open_questions(repo)}:
        return "%s is not waiting for an answer (already answered, or the factory decided after the time limit)" % qid
    _, apath = _paths(repo)
    got = _read(apath, {})
    got[qid] = {"answer": text[:1000], "at": time.strftime("%H:%M:%S")}
    _write(apath, got)
    return None


def post(repo, questions, timeout_s):
    qpath, apath = _paths(repo)
    try:
        os.remove(apath)   # answers belong to the questions they answered: a new round (or a re-run) starts with none
    except FileNotFoundError:
        pass
    _write(qpath, {"open": True, "asked_at": time.strftime("%H:%M:%S"), "timeout_s": timeout_s,
                   "deadline": time.time() + timeout_s, "questions": questions})


def answers(repo):
    return _read(_paths(repo)[1], {})


def close(repo):
    qpath, _ = _paths(repo)
    q = _read(qpath, {})
    if q:
        q["open"] = False
        _write(qpath, q)


def notify(title, text):
    """A desktop notification on a Mac, so the person watching notices. Never fails."""
    if sys.platform != "darwin" or os.environ.get("FACTORY_NO_NOTIFY"):
        return
    esc = lambda s: s.replace("\\", "\\\\").replace('"', '\\"')[:200]
    try:
        subprocess.run(["osascript", "-e", 'display notification "%s" with title "%s" sound name "Glass"' % (esc(text), esc(title))],
                       capture_output=True, timeout=5)
    except Exception:
        pass
