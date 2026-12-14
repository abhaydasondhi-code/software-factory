"""Make a freshly cloned repo install, start and pass its own checks before any work begins.

Known problems get known fixes (no model needed); anything else goes to a setup agent that may only propose
setup commands from a short allowlist, never code edits. Every fix is logged and reported in FACTORY.md.
"""
import glob
import os
import re
import shutil
import subprocess

from . import redact

ENV_EXAMPLES = (".env.example", ".env.sample", ".env.template", ".env.dist", ".env.local.example")

# Commands a setup agent may run: package scripts, env-file copies, the project's own docker compose, migrations.
ALLOWED = re.compile(r"^(cp \.?[\w./-]*\.env[\w.-]* [\w./-]*\.env[\w.-]*"
                     r"|(pnpm|npm|yarn|bun)( --filter [@\w./-]+)? (install|ci|run [\w:.-]+|[\w:.-]+)( -- [\w =./:-]+)?"
                     r"|npx (prisma|drizzle-kit|knex|sequelize-cli|typeorm) [\w :./=-]+"
                     r"|docker compose( -f [\w./-]+)? (up -d( --wait)?|down|ps|logs)( [\w-]+)*"
                     r"|(python3?|pip3?|uv|poetry) (-m )?[\w :./=-]+"
                     r"|make [\w-]+)$")
FORBIDDEN = re.compile(r"[;&|`$<>]|\brm\b|\bsudo\b|\bcurl\b|\bwget\b|\bgit\b|\bchmod\b|\bmv\b")

NODE_STORAGE_ERR = re.compile(r"localStorage is not available because --localstorage-file|"
                              r"Cannot read properties of undefined \(reading '(getItem|setItem|clear|removeItem)'\)")
PORT_BUSY = re.compile(r"port is already allocated|address already in use|Bind for [\d.:]+:(\d+) failed", re.I)


def create_env_files(repo):
    """Copy .env.example (and friends) to .env wherever .env is missing and git ignores it. Returns the files made."""
    made = []
    dirs = [repo] + sorted(glob.glob(os.path.join(repo, "apps", "*"))) + sorted(glob.glob(os.path.join(repo, "packages", "*")))
    for d in dirs:
        target = os.path.join(d, ".env")
        if os.path.exists(target):
            continue
        for name in ENV_EXAMPLES:
            src = os.path.join(d, name)
            if not os.path.isfile(src):
                continue
            rel = os.path.relpath(target, repo)
            ignored = subprocess.run(["git", "-C", repo, "check-ignore", "-q", rel], capture_output=True).returncode == 0
            if not ignored:      # a .env git would commit could leak secrets later: leave it to a person
                break
            shutil.copyfile(src, target)
            made.append(rel)
            break
    return made


def node_major():
    try:
        out = subprocess.run(["node", "-v"], capture_output=True, text=True, timeout=10).stdout.strip()
        return int(out.lstrip("v").split(".")[0])
    except (OSError, ValueError, subprocess.TimeoutExpired):
        return 0


def known_env_fixes(outputs):
    """Environment changes that fix known failures in the given check outputs. Returns {name: value}."""
    text = "\n".join(outputs)
    fixes = {}
    if NODE_STORAGE_ERR.search(text) and node_major() >= 25:
        # Node 25+ has its own localStorage, which hides the one jsdom gives tests
        current = redact.EXTRA_ENV.get("NODE_OPTIONS", os.environ.get("NODE_OPTIONS", ""))
        if "--no-experimental-webstorage" not in current:
            fixes["NODE_OPTIONS"] = (current + " --no-experimental-webstorage").strip()
    return fixes


def compose_ports(repo):
    """Host ports the project's docker compose file publishes."""
    ports = set()
    for name in ("docker-compose.yml", "docker-compose.yaml", "compose.yml", "compose.yaml"):
        path = os.path.join(repo, name)
        if os.path.isfile(path):
            for m in re.finditer(r"""['"]?(?:[\d.]+:)?(\d{2,5}):\d{2,5}['"]?""", open(path, errors="replace").read()):
                ports.add(int(m.group(1)))
    return sorted(ports)


def containers_on_port(port, project=None):
    """Running docker containers (not of this project) that publish the given host port: [(name, project)]."""
    try:
        out = subprocess.run(["docker", "ps", "--filter", "publish=%d" % port, "--format",
                              '{{.Names}}\t{{.Label "com.docker.compose.project"}}'],
                             capture_output=True, text=True, timeout=20).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    found = []
    for line in out.splitlines():
        name, _, proj = line.partition("\t")
        if name and (not project or proj != project):
            found.append((name, proj))
    return found


def compose_project(repo):
    return re.sub(r"[^a-z0-9_-]", "", os.path.basename(os.path.abspath(repo)).lower())


def command_allowed(cmd):
    cmd = cmd.strip()
    return bool(cmd) and not FORBIDDEN.search(cmd) and bool(ALLOWED.match(cmd))


def readme_setup(repo, limit=6000):
    """The README's text, for the setup agent: projects usually say there how to run them."""
    for name in ("README.md", "readme.md", "README", "README.rst"):
        path = os.path.join(repo, name)
        if os.path.isfile(path):
            return open(path, errors="replace").read()[:limit]
    return ""
