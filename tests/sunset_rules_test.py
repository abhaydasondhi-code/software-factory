#!/usr/bin/env python3
"""Sunset's agent rules are found wherever the installed version keeps them, including inside a pnpm workspace."""
import os
import shutil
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


def factory(repo):
    f = Factory.__new__(Factory)
    f.repo = repo
    f._org = {"SUNSET_PKG": "@acme/sunset-ui", "NPM_REGISTRY": "", "POTATO_URL": "", "SUNSET_SCOPE": "@acme"}
    f.org = lambda: f._org
    return f


work = tempfile.mkdtemp(prefix="sunset-")
try:
    for layout, rel, where in (("0.18: llms.txt at the package root", "llms.txt", ""),
                               ("older: agents/llms.txt", "agents/llms.txt", ""),
                               ("rules.md only", "agents/rules.md", ""),
                               ("pnpm workspace: apps/web/node_modules", "llms.txt", "apps/web")):
        repo = os.path.join(work, layout.split(":")[0].replace(" ", "_"))
        pkg = os.path.join(repo, where, "node_modules", "@acme", "sunset-ui")
        os.makedirs(os.path.dirname(os.path.join(pkg, rel)), exist_ok=True)
        open(os.path.join(pkg, "package.json"), "w").write('{"name": "@acme/sunset-ui"}')
        open(os.path.join(pkg, rel), "w").write("- Sunset components cannot be restyled.\n" + "x" * 20000)
        out = factory(repo).sunset_agent_rules()
        check("%s -> rules found (%s)" % (layout, rel), "cannot be restyled" in out and rel in out and len(out) < 15000)
    check("no Sunset installed -> no rules, no error", factory(os.path.join(work, "empty")).sunset_agent_rules() == "")
finally:
    shutil.rmtree(work, ignore_errors=True)
print("\n%d failed" % len(fails) if fails else "\nall passed")
sys.exit(1 if fails else 0)
