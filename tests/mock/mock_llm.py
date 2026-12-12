"""Scripted OpenAI-compatible server for testing the factory's mechanics without a real model.

It answers by role (read from the system prompt). The script deliberately:
  - makes T2's first attempt break the standards gate (hard-coded secret) so the fix loop runs,
  - answers the change request with one new task.
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

CALLS = {"T2_build": 0}

ANALYSIS = {
    "summary": "Add subtract and a Potato config loader to the calc package.",
    "stack": "python, unittest",
    "acceptance_criteria": ["AC1: calc.subtract(a, b) returns a - b", "AC2: potato_config() reads POTATO_* settings from env"],
    "assumptions": ["Config is read from environment variables"],
    "questions": [{"question": "Should subtract accept floats as well as integers?", "options": ["Yes", "Integers only"],
                   "default": "Yes", "why": "The requirement does not say; Python handles both at no cost."}],
    "risks": [],
    "standards_apply": ["auth-potato"],
}
PLAN = {"tasks": [
    {"id": "T1", "title": "Add subtract", "description": "add subtract(a,b) to calc.py with a test",
     "files_to_read": ["calc.py", "test_calc.py"], "files_to_change": ["calc.py", "test_calc.py"], "acceptance": ["AC1"], "tests": "test_calc.py"},
    {"id": "T2", "title": "Add Potato config loader", "description": "add config.py with potato_config()",
     "files_to_read": [], "files_to_change": ["config.py", "test_config.py"], "acceptance": ["AC2"], "tests": "test_config.py"},
]}

T1 = '''FILE: calc.py
<<<<<<< SEARCH
def add(a, b):
    return a + b
=======
def add(a, b):
    return a + b


def subtract(a, b):
    return a - b
>>>>>>> REPLACE

FILE: test_calc.py
<<<<<<< SEARCH
    def test_add(self):
        self.assertEqual(calc.add(2, 3), 5)
=======
    def test_add(self):
        self.assertEqual(calc.add(2, 3), 5)

    def test_subtract(self):
        self.assertEqual(calc.subtract(5, 3), 2)
>>>>>>> REPLACE
'''

T2_BAD = '''FILE: config.py
<<<<<<< SEARCH
=======
import os

CLIENT_SECRET = "abcdef1234567890abcdef"


def potato_config():
    return {"base_url": os.environ.get("POTATO_BASE_URL", "https://potato.example.com"),
            "client_id": os.environ.get("POTATO_CLIENT_ID", ""), "client_secret": CLIENT_SECRET}
>>>>>>> REPLACE

FILE: test_config.py
<<<<<<< SEARCH
=======
import unittest

import config


class TestConfig(unittest.TestCase):
    def test_defaults(self):
        self.assertEqual(config.potato_config()["base_url"], "https://potato.example.com")


if __name__ == "__main__":
    unittest.main()
>>>>>>> REPLACE
'''

T2_FIX = '''FILE: config.py
<<<<<<< SEARCH
CLIENT_SECRET = "abcdef1234567890abcdef"
=======
CLIENT_SECRET = os.environ.get("POTATO_CLIENT_SECRET", "")
>>>>>>> REPLACE
'''

REPLAN = {"impact": "Adds multiply; nothing finished is affected.", "new_acceptance_criteria": ["CR-AC1: calc.multiply(a, b) returns a * b"],
          "drop_task_ids": [], "new_tasks": [{"id": "C1", "title": "Add multiply", "description": "add multiply(a,b)",
                                              "files_to_read": ["calc.py", "test_calc.py"], "files_to_change": ["calc.py", "test_calc.py"],
                                              "acceptance": ["CR-AC1"], "tests": "test_calc.py"}]}
C1 = '''FILE: calc.py
<<<<<<< SEARCH
def subtract(a, b):
    return a - b
=======
def subtract(a, b):
    return a - b


def multiply(a, b):
    return a * b
>>>>>>> REPLACE

FILE: test_calc.py
<<<<<<< SEARCH
    def test_subtract(self):
        self.assertEqual(calc.subtract(5, 3), 2)
=======
    def test_subtract(self):
        self.assertEqual(calc.subtract(5, 3), 2)

    def test_multiply(self):
        self.assertEqual(calc.multiply(4, 3), 12)
>>>>>>> REPLACE
'''
REVIEW = {"criteria": [{"id": "AC1", "status": "met", "evidence": "calc.subtract, test_subtract"},
                       {"id": "AC2", "status": "met", "evidence": "config.potato_config, test_defaults"},
                       {"id": "CR-AC1", "status": "met", "evidence": "calc.multiply, test_multiply"}],
          "issues": [], "verdict": "All criteria met; tests pass."}


def readme_edit(user):
    """The writer: append a section after the README's last lines, as a real model would."""
    cur = user.split("CURRENT README.md:\n", 1)[1]
    section = "\n## Subtract and Potato config\n\n- `calc.subtract(a, b)` returns a - b.\n- `potato_config()` reads POTATO_* settings from the environment.\n"
    if cur.startswith("(empty"):
        return "FILE: README.md\n<<<<<<< SEARCH\n=======\n# calc\n%s>>>>>>> REPLACE\n" % section
    tail = "\n".join(cur.rstrip("\n").split("\n")[-2:])
    return "FILE: README.md\n<<<<<<< SEARCH\n%s\n=======\n%s\n%s>>>>>>> REPLACE\n" % (tail, tail, section)


def answer(system, user):
    if "TECH WRITER" in system:
        return readme_edit(user)
    if "ANALYST" in system:
        return "```json\n%s\n```" % json.dumps(ANALYSIS)
    if "CHANGE REQUEST arrived" in system:
        return json.dumps(REPLAN)
    if "PLANNER" in system:
        return "Here is the plan:\n" + json.dumps(PLAN)
    if "REVIEWER" in system:
        return json.dumps(REVIEW)
    if "TASK T1:" in user:
        return T1
    if "TASK T2:" in user:
        CALLS["T2_build"] += 1
        return T2_BAD if CALLS["T2_build"] == 1 else T2_FIX
    if "Add multiply" in user:
        return "<think>simple</think>\n" + C1
    return "NO_IDEA"


class H(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        msgs = body["messages"]
        text = answer(msgs[0]["content"], msgs[1]["content"])
        out = json.dumps({"choices": [{"message": {"role": "assistant", "content": text}}],
                          "usage": {"prompt_tokens": len(msgs[1]["content"]) // 4, "completion_tokens": len(text) // 4}}).encode()
        if body.get("stream"):   # server-sent events, in small pieces, like a real endpoint
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            for i in range(0, len(text), 40):
                self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": {"content": text[i:i + 40]}}]}).encode() + b"\n\n")
            self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": {}, "finish_reason": "stop"}],
                                                     "usage": json.loads(out)["usage"]}).encode() + b"\n\n")
            self.wfile.write(b"data: [DONE]\n\n")
            return
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.end_headers()
        self.wfile.write(out)

    def log_message(self, *a):
        pass


if __name__ == "__main__":
    HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
