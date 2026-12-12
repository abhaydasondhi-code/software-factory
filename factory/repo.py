"""Repo helpers: git, stack detection, repo map, running checks."""
import json
import os
import shutil
import subprocess

from .redact import project_env

IGNORE_DIRS = {".git", ".factory", "node_modules", "dist", "build", "target", ".next", ".venv", "venv",
               "__pycache__", ".gradle", ".idea", "coverage", ".turbo", "out", "vendor", ".pytest_cache"}
TEXT_EXT = {".py", ".js", ".jsx", ".ts", ".tsx", ".java", ".kt", ".go", ".rb", ".cs", ".php", ".rs",
            ".json", ".yml", ".yaml", ".toml", ".md", ".html", ".css", ".scss", ".sql", ".gradle",
            ".xml", ".properties", ".env.example", ".sh", ".vue", ".svelte", ".prisma"}


def sh(cmd, cwd, timeout=900):
    """Run a shell command; return (exit_code, combined_output)."""
    try:
        p = subprocess.run(cmd, cwd=cwd, shell=True, capture_output=True, text=True, timeout=timeout, env=project_env())
        return p.returncode, (p.stdout or "") + (p.stderr or "")
    except subprocess.TimeoutExpired as e:
        return 124, "TIMEOUT after %ss\n%s" % (timeout, (e.stdout or "") if isinstance(e.stdout, str) else "")


def git(repo, *args):
    """git without a shell, so commit messages and paths need no quoting."""
    try:
        p = subprocess.run(["git", *args], cwd=repo, capture_output=True, text=True, timeout=120)
        return p.returncode, ((p.stdout or "") + (p.stderr or "")).strip()
    except subprocess.TimeoutExpired:
        return 124, "git timeout"


def tail(text, n=3500):
    return text if len(text) <= n else "...[earlier output trimmed]...\n" + text[-n:]


def list_files(repo, limit=400):
    out = []
    for root, dirs, files in os.walk(repo):
        dirs[:] = sorted(d for d in dirs if d not in IGNORE_DIRS and not d.startswith(".") or d in (".github",))
        for f in sorted(files):
            rel = os.path.relpath(os.path.join(root, f), repo)
            out.append(rel)
            if len(out) >= limit:
                return out
    return out


def detect_stack(repo):
    """Best-effort default commands. Config values always win."""
    has = lambda p: os.path.exists(os.path.join(repo, p))
    cmds = {"install": "", "build": "", "lint": "", "typecheck": "", "test": "", "db_up": "", "db": ""}
    stack = []
    if has("android") and has("ios") and has("scripts/test.sh"):   # native mobile starter: Kotlin + Swift
        stack += ["android-kotlin", "ios-swift"]
        cmds["test"] = "bash scripts/test.sh"
        cmds["build"] = "bash scripts/build.sh" if has("scripts/build.sh") else ""
        return stack, cmds
    if has("package.json"):
        stack.append("node")
        try:
            scripts = json.load(open(os.path.join(repo, "package.json"))).get("scripts", {})
        except Exception:
            scripts = {}
        pm = "pnpm" if has("pnpm-lock.yaml") or has("pnpm-workspace.yaml") else "yarn" if has("yarn.lock") else "npm"
        cmds["install"] = "%s install" % pm
        for k in ("build", "lint", "test"):
            if k in scripts:
                cmds[k] = "%s run %s" % (pm, k) + (" -- --watchAll=false" if k == "test" and "jest" in scripts[k] else "")
        tc = next((k for k in ("typecheck", "type-check", "check-types", "types", "tsc") if k in scripts), None)
        if tc:
            cmds["typecheck"] = "%s run %s" % (pm, tc)
        # the database: reset it if there is one script for that, else migrate then seed
        reset = next((k for k in ("db:reset", "db:setup", "reset-db", "db-reset") if k in scripts), None)
        steps = [reset] if reset else [k for k in ("db:migrate", "db:seed") if k in scripts]
        if steps:
            cmds["db"] = " && ".join("%s run %s" % (pm, k) for k in steps)
    if has("pom.xml"):
        stack.append("java-maven")
        cmds["test"] = "mvn -q test"
    if has("build.gradle") or has("build.gradle.kts"):
        stack.append("gradle")
        cmds["test"] = "./gradlew test --console=plain"
    if has("go.mod"):
        stack.append("go")
        cmds["build"], cmds["test"] = "go build ./...", "go test ./..."
    if has("pyproject.toml") or has("requirements.txt") or has("setup.py") or any(f.endswith(".py") for f in os.listdir(repo)) or (has("tests") and any(f.endswith(".py") for f in os.listdir(os.path.join(repo, "tests")))):
        stack.append("python")
        cmds["test"] = cmds["test"] or "python3 -m pytest -q"
    compose = next((f for f in ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml") if has(f)), None)
    if compose and shutil.which("docker"):
        stack.append("docker-compose")
        cmds["db_up"] = "docker compose -f %s up -d --wait" % compose
    return stack, cmds


def repo_map(repo, max_chars=6000):
    files = list_files(repo)
    parts = ["Files (%d shown):" % len(files)] + files
    for key in ("AGENTS.md", "CLAUDE.md", "CONTRIBUTING.md", "README.md", "package.json", "pom.xml", "pyproject.toml", "go.mod"):
        p = os.path.join(repo, key)
        if os.path.exists(p):
            parts.append("\n--- %s (head) ---\n%s" % (key, open(p, errors="replace").read()[:1500]))
    text = "\n".join(parts)
    return text[:max_chars]


def read_files(repo, paths, max_chars=24000, cut=None):
    """Files for the prompt, in order, within max_chars. Paths not shown in full are added to the list `cut`."""
    chunks, used = [], 0
    for p in paths:
        full = os.path.join(repo, p)
        if not os.path.isfile(full):
            chunks.append("--- %s --- NEW FILE: it does not exist yet. You must CREATE it: FILE: %s, an EMPTY SEARCH, "
                          "and the complete file content in REPLACE. Do not ask for it." % (p, p))
            continue
        body = open(full, errors="replace").read()
        room = max_chars - used
        if room <= 500:
            chunks.append("--- %s --- (omitted: context budget used)" % p)
            if cut is not None:
                cut.append(p)
            continue
        if len(body) > room:
            body = body[:room] + "\n...[file truncated]..."
            if cut is not None:
                cut.append(p)
        used += len(body)
        chunks.append("--- %s ---\n%s" % (p, body))
    return "\n\n".join(chunks)


def run_checks(repo, commands, timeout):
    """Run build/lint/test in order. Returns dict name -> {ok, code, output}."""
    results = {}
    for name in ("build", "lint", "typecheck", "test"):
        cmd = commands.get(name)
        if not cmd:
            continue
        code, out = sh(cmd, repo, timeout=timeout)
        results[name] = {"ok": code == 0, "code": code, "cmd": cmd, "output": tail(out)}
    return results
