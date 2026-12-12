"""Deterministic standards gate: regex rules from standards/rules.json, run on changed files.

Rule kinds:
  forbid      - fail if `pattern` matches in any changed file matching `files` globs
  require_if  - if `trigger` matches in any changed file, `pattern` must match in at least one
                file in the repo matching `files` (e.g. "auth code present => PKCE S256 used")
Each rule has id, level (error|warn), message, and a `fix` hint that is fed back to the coder.
"""
import fnmatch
import glob
import json
import os
import re

# The standards name the company's own packages and URLs through placeholders, so the factory's code names no
# company. Values come from cfg["org"] (config.json, not committed), the FACTORY_<KEY> env var, or the target repo.
ORG_KEYS = {"SUNSET_PKG": "sunset_package", "NPM_REGISTRY": "npm_registry", "POTATO_URL": "potato_url"}
ORG_DEFAULTS = {"SUNSET_PKG": "sunset-ui", "NPM_REGISTRY": "https://npm.example.com/", "POTATO_URL": "https://potato.example.com"}
SUNSET_NAME = re.compile(r"^(@[\w.-]+/)?sunset-ui$")


def detect_sunset_package(repo):
    """The Sunset UI package the repo uses, e.g. '@scope/sunset-ui', from its package.json files or node_modules."""
    if not repo:
        return ""
    for pj in [os.path.join(repo, "package.json")] + sorted(glob.glob(os.path.join(repo, "*", "*", "package.json"))):
        try:
            data = json.load(open(pj))
        except (OSError, ValueError):
            continue
        for sect in ("dependencies", "devDependencies", "peerDependencies"):
            for name in (data.get(sect) or {}):
                if SUNSET_NAME.match(name):
                    return name
    for d in sorted(glob.glob(os.path.join(repo, "node_modules", "@*", "sunset-ui")) +
                    glob.glob(os.path.join(repo, "*", "*", "node_modules", "@*", "sunset-ui"))):
        return os.path.basename(os.path.dirname(d)) + "/sunset-ui"
    return ""


def org_values(cfg=None, repo=None):
    org = (cfg or {}).get("org") or {}
    vals = {}
    for key, name in ORG_KEYS.items():
        vals[key] = os.environ.get("FACTORY_" + key) or org.get(name) or ""
    vals["SUNSET_PKG"] = detect_sunset_package(repo) or vals["SUNSET_PKG"]
    for key, default in ORG_DEFAULTS.items():
        vals[key] = vals[key] or default
    vals["SUNSET_SCOPE"] = vals["SUNSET_PKG"].split("/")[0] if vals["SUNSET_PKG"].startswith("@") else ""
    return vals


def fill(text, vals, regex=False):
    """Replace {{KEY}} placeholders; in a regex the values are escaped."""
    return re.sub(r"\{\{(\w+)\}\}", lambda m: (re.escape if regex else str)(vals.get(m.group(1), m.group(0))), text)


def load_rules(factory_dir, vals=None):
    path = os.path.join(factory_dir, "standards", "rules.json")
    rules = json.load(open(path))["rules"]
    vals = vals or org_values()
    for r in rules:
        for k in ("pattern", "trigger"):
            if k in r:
                r[k] = fill(r[k], vals, regex=True)
        for k in ("message", "fix"):
            if k in r:
                r[k] = fill(r[k], vals)
    return rules


def _match_globs(path, globs):
    return any(fnmatch.fnmatch(path, g) or fnmatch.fnmatch(os.path.basename(path), g) for g in globs)


def _read(repo, rel):
    try:
        return open(os.path.join(repo, rel), errors="replace").read()
    except (IsADirectoryError, FileNotFoundError):
        return ""


def check(repo, changed_files, rules, all_files=None):
    findings = []
    changed = [f for f in changed_files if os.path.isfile(os.path.join(repo, f))]
    for r in rules:
        if not r.get("enabled", True):
            continue
        globs = r.get("files", ["*"])
        flags = re.I if r.get("ignore_case") else 0
        if r["kind"] == "forbid":
            rx = re.compile(r["pattern"], flags | re.M)
            for f in changed:
                if not _match_globs(f, globs) or _match_globs(f, r.get("exclude", [])):
                    continue
                for i, line in enumerate(_read(repo, f).split("\n"), 1):
                    if rx.search(line):
                        findings.append({"rule": r["id"], "level": r["level"], "file": f, "line": i,
                                         "message": r["message"], "fix": r.get("fix", ""),
                                         "snippet": line.strip()[:160]})
                        break
        elif r["kind"] == "require_if":
            trig = re.compile(r["trigger"], flags | re.M)
            triggered = [f for f in changed if _match_globs(f, r.get("trigger_files", globs)) and trig.search(_read(repo, f))]
            if not triggered:
                continue
            rx = re.compile(r["pattern"], flags | re.M)
            pool = all_files if all_files is not None else changed
            if not any(_match_globs(f, globs) and rx.search(_read(repo, f)) for f in pool):
                findings.append({"rule": r["id"], "level": r["level"], "file": triggered[0], "line": 0,
                                 "message": r["message"], "fix": r.get("fix", ""), "snippet": ""})
        elif r["kind"] == "sunset_seal":
            for f in changed:
                if not _match_globs(f, globs) or _match_globs(f, r.get("exclude", [])):
                    continue
                hit = _sunset_seal(_read(repo, f))
                if hit:
                    findings.append({"rule": r["id"], "level": r["level"], "file": f, "line": hit[0],
                                     "message": r["message"], "fix": r.get("fix", ""), "snippet": hit[1]})
    errors = [f for f in findings if f["level"] == "error"]
    return {"ok": not errors, "findings": findings}


SUNSET_IMPORT = re.compile(r"import\s*\{([^}]*)\}\s*from\s*['\"](?:@[\w.-]+/)?sunset-ui[^'\"]*['\"]", re.S)


def _sunset_seal(src):
    """Find className/style/asChild/render passed to a component imported from the Sunset UI package."""
    names = set()
    for group in SUNSET_IMPORT.findall(src):
        for part in group.split(","):
            part = part.strip()
            if part:
                names.add(part.split(" as ")[-1].strip())
    names = {n for n in names if n[:1].isupper()}
    if not names:
        return None
    rx = re.compile(r"<(%s)\b[^<>]*?\s(className|style|asChild|render)\s*=" % "|".join(map(re.escape, sorted(names))), re.S)
    m = rx.search(src)
    if not m:
        return None
    return src.count("\n", 0, m.start()) + 1, m.group(0).replace("\n", " ")[:160]


def format_findings(result):
    if not result["findings"]:
        return "Standards check: all rules passed."
    lines = ["Standards check findings:"]
    for f in result["findings"]:
        loc = "%s:%s" % (f["file"], f["line"]) if f["line"] else f["file"]
        lines.append("- [%s] %s %s — %s Fix: %s" % (f["level"].upper(), f["rule"], loc, f["message"], f["fix"]))
        if f["snippet"]:
            lines.append("    > " + f["snippet"])
    return "\n".join(lines)
