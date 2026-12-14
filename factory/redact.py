"""Keep secrets out of everything the factory writes or hands to code it did not write.

- scrub(): every secret value the run knows (API keys, git token, Factory Floor token) is replaced with
  "[secret]" in the live log, the saved prompts and the factory-logs/ that get committed and pushed.
- project_env(): the environment for the project's own commands (install, tests, the app in the browser
  check). Model-written code runs there, so it gets no tokens, keys or passwords from the factory's
  environment. A project that needs one names it in FACTORY_PASS_ENV (comma-separated).
"""
import os
import re

_SECRETS = set()
SECRET_NAME = re.compile(r"TOKEN|SECRET|API_?KEY|PASSWORD|PASSWD|CREDENTIAL|PRIVATE_KEY|AUTH", re.I)


def add(*values):
    for v in values:
        v = str(v or "").strip()
        if len(v) >= 8:          # short values would blank out ordinary words
            _SECRETS.add(v)


def scrub(text):
    if not text or not _SECRETS or not isinstance(text, str):
        return text
    for v in sorted(_SECRETS, key=len, reverse=True):
        if v in text:
            text = text.replace(v, "[secret]")
    return text


EXTRA_ENV = {}   # set by the setup repair (for example a NODE_OPTIONS flag): every project command gets it


def project_env(**extra):
    keep = {k.strip() for k in os.environ.get("FACTORY_PASS_ENV", "").split(",") if k.strip()}
    env = {k: v for k, v in os.environ.items()
           if k in keep or not (SECRET_NAME.search(k) or (k.startswith("FACTORY_") and k != "FACTORY_NO_NOTIFY"))}
    env.update(EXTRA_ENV)
    env.update({k: str(v) for k, v in extra.items()})
    return env
