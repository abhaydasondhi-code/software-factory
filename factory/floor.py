"""Status reports to the event's big screen ("Factory Floor").

Three kinds of message, all small JSON over HTTP:
  pipeline   once at the start: the factory's stage names, in order
  heartbeat  every 60 seconds from a background thread (it keeps going while a model call is slow),
             and straight away when the stage or status changes
  done       once at the end (compulsory: no done means not finished)

Reporting must never hurt the run: every call has a short timeout and every error is swallowed.
Configured by cfg["floor"] = {url, token} or the env vars FACTORY_FLOOR_URL / FACTORY_FLOOR_TOKEN;
with no URL it does nothing.
"""
import json
import os
import re
import threading
import time
import urllib.error
import urllib.request

STAGES = ["setup", "analyze", "plan", "build", "acceptance", "browser", "review", "watch"]
STATUSES = ("working", "blocked", "waiting_on_human", "done")


def test_counts(output):
    """(passed, failed) from a test runner's output: vitest, jest, pytest, unittest, go test, gradle. None if unknown."""
    if not output:
        return None
    text = re.sub(r"\x1b\[[0-9;]*m", "", output)
    passed = [int(n) for n in re.findall(r"(\d+)\s+passed", text)]
    failed = [int(n) for n in re.findall(r"(\d+)\s+failed", text)]
    if passed or failed:   # vitest prints a files line and then a tests line: the last one is the tests
        return (passed[-1] if passed else 0), (failed[-1] if failed else 0)
    m = re.search(r"Ran (\d+) tests?.*?\n\s*(OK|FAILED \((?:failures|errors)=(\d+)(?:, (?:failures|errors)=(\d+))?)", text, re.S)
    if m:   # python unittest
        total, bad = int(m.group(1)), sum(int(x) for x in (m.group(3), m.group(4)) if x)
        return total - bad, bad
    return None


class Floor:
    def __init__(self, cfg, snapshot, log):
        """snapshot() -> dict with stage, status, now, progress, tests, agents_active, human_interventions, links, usage."""
        fc = cfg.get("floor") or {}
        self.url = (os.environ.get("FACTORY_FLOOR_URL") or fc.get("url") or "").strip()
        self.token = (os.environ.get("FACTORY_FLOOR_TOKEN") or fc.get("token") or "").strip()
        if self.url and not self.url.rstrip("/").endswith("/v1/events"):
            self.url = self.url.rstrip("/") + "/v1/events"
        self.interval = fc.get("interval_s", 60)
        self.snapshot = snapshot
        self.log = log
        self.last = {}            # what was last sent, so a change triggers an immediate heartbeat
        self.lock = threading.Lock()
        self.stop_evt = threading.Event()
        self.wake = threading.Event()       # set by beat(): the thread sends a heartbeat now instead of in a minute
        self.thread = None
        self.sent_at = 0.0

    @property
    def on(self):
        return bool(self.url)

    def post(self, event):
        if not self.on:
            return None
        with self.lock:
            wait = 2.5 - (time.time() - self.sent_at)    # stays far under the 30-a-minute limit
            if wait > 0:
                time.sleep(wait)
            self.sent_at = time.time()
            body = json.dumps(event).encode()
            if len(body) > 32000:                          # the server takes 32 KB at most
                event.pop("usage", None)
                body = json.dumps(event).encode()
            headers = {"Content-Type": "application/json", "User-Agent": "software-factory/1.0"}
            if self.token:
                headers["Authorization"] = "Bearer " + self.token
            try:
                req = urllib.request.Request(self.url, data=body, headers=headers, method="POST")
                with urllib.request.urlopen(req, timeout=5) as r:
                    code = r.status
            except urllib.error.HTTPError as e:
                code = e.code
                try:
                    detail = e.read().decode(errors="replace")[:200]
                except Exception:
                    detail = ""
                self.log("floor_error", type=event.get("type"), code=code, detail=detail)
            except Exception as e:   # never crash the factory over a report
                self.log("floor_error", type=event.get("type"), error=repr(e)[:120])
                return None
            return code

    def _beat_event(self, kind="heartbeat"):
        s = self.snapshot()
        ev = {"type": kind}
        for k in ("stage", "status", "now", "progress", "tests", "agents_active", "human_interventions", "links", "usage"):
            if s.get(k) is not None:
                ev[k] = s[k]
        if ev.get("now"):
            ev["now"] = ev["now"][:200]
        if ev.get("stage") not in STAGES:
            ev.pop("stage", None)
        if ev.get("status") not in STATUSES:
            ev.pop("status", None)
        return ev

    def start(self):
        """Send the stage list, then heartbeat every minute until stop()."""
        if not self.on:
            return
        s = self.snapshot()
        self.post({"type": "pipeline", "stages": STAGES, "stage": s.get("stage") if s.get("stage") in STAGES else STAGES[0]})
        self.wake.set()
        self.thread = threading.Thread(target=self._loop, name="floor-heartbeat", daemon=True)
        self.thread.start()

    def _loop(self):
        while not self.stop_evt.is_set():
            self.wake.wait(self.interval)
            self.wake.clear()
            if not self.stop_evt.is_set():
                self._send_beat()

    def beat(self, force=False):
        """Ask for a heartbeat now if forced, or if the stage or status changed. Never blocks the factory."""
        if not self.on:
            return
        if force:
            self.wake.set()
            return
        try:
            s = self.snapshot()
        except Exception:
            return
        if (s.get("stage"), s.get("status")) != (self.last.get("stage"), self.last.get("status")):
            self.wake.set()

    def _send_beat(self):
        try:
            ev = self._beat_event()
        except Exception as e:      # a snapshot taken mid-update: skip this one, the next will do
            self.log("floor_error", error="snapshot: %r" % e)
            return
        self.last = {"stage": ev.get("stage"), "status": ev.get("status")}
        self.post(ev)

    def done(self, message):
        """The compulsory last message. The finish time is the first done the server receives."""
        if not self.on:
            return
        try:
            ev = self._beat_event("done")
        except Exception:
            ev = {"type": "done"}
        ev["status"] = "done"
        ev["message"] = message[:200]
        code = self.post(ev)
        self.log("floor_done", code=code)

    def stop(self, status=None, message=""):
        """End the heartbeat without done (a crash or a stop): say why, so the tile is not just silent."""
        if not self.on:
            return
        self.stop_evt.set()
        self.wake.set()
        if status:
            try:
                ev = self._beat_event()
            except Exception:
                ev = {"type": "heartbeat"}
            ev["status"] = status
            if message:
                ev["now"] = message[:200]
            self.post(ev)
