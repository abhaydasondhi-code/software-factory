#!/usr/bin/env python3
"""Secrets never reach model-written code or the published logs."""
import os
import shutil
import subprocess
import sys
import tempfile

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
os.environ.update(FACTORY_GIT_TOKEN="ghp_testtoken1234567890", FACTORY_FLOOR_TOKEN="ft_floortoken123456",
                  OPENAI_API_KEY="sk-test-abcdefghijkl", MY_SERVICE_PASSWORD="hunter2hunter2", KEEP_ME="visible",
                  DATABASE_URL="postgres://localhost/db")
from factory import redact, repo as R  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


work = tempfile.mkdtemp(prefix="security-")
try:
    code, out = R.sh("env", work)
    check("project commands get no factory tokens", "ghp_testtoken" not in out and "ft_floortoken" not in out)
    check("project commands get no API keys or passwords", "sk-test-" not in out and "hunter2" not in out)
    check("project commands keep ordinary variables", "KEEP_ME=visible" in out and "DATABASE_URL=" in out and "PATH=" in out)
    os.environ["FACTORY_PASS_ENV"] = "MY_SERVICE_PASSWORD"
    code, out = R.sh("env", work)
    check("a project can opt a variable in (FACTORY_PASS_ENV)", "MY_SERVICE_PASSWORD=hunter2hunter2" in out)
    from factory import web_check
    p = subprocess.Popen  # the browser check starts the app with the same clean environment
    env = redact.project_env(PORT="4310")
    check("the app in the browser check gets no tokens", "FACTORY_GIT_TOKEN" not in env and "OPENAI_API_KEY" not in env and env["PORT"] == "4310")

    redact.add("ghp_testtoken1234567890", "ft_floortoken123456", "short")
    text = "push https://x:ghp_testtoken1234567890@github.com/a/b failed; floor ft_floortoken123456"
    check("known secrets are scrubbed from text", redact.scrub(text) == "push https://x:[secret]@github.com/a/b failed; floor [secret]")
    check("short values are never treated as secrets", redact.scrub("a short word") == "a short word")

    from factory.llm import LLM
    c = LLM({"base_url": "http://127.0.0.1:9", "api_key": "sk-endpoint-key-99999", "models": {"default": "m"}}, lambda *a, **k: None)
    c.transcript_dir = os.path.join(work, "prompts")
    c._transcript("build", "m", "system", "key is sk-endpoint-key-99999", "reply ghp_testtoken1234567890", 1.0)
    saved = open(os.path.join(work, "prompts", os.listdir(os.path.join(work, "prompts"))[0])).read()
    check("saved prompts never contain keys or tokens", "sk-endpoint-key" not in saved and "ghp_testtoken" not in saved and "[secret]" in saved)
finally:
    shutil.rmtree(work, ignore_errors=True)
print("\n%d failed" % len(fails) if fails else "\nall passed")
sys.exit(1 if fails else 0)
