#!/usr/bin/env python3
"""A model server that never finishes must not hold the run: each call has a total limit, and none runs past the run's end."""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from factory.llm import LLM, LLMError  # noqa: E402

fails = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


class Trickle(BaseHTTPRequestHandler):
    """Sends a byte every half second and never ends: what a stuck endpoint behind a proxy can do."""
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.send_response(200)
        stream = body.get("stream")
        if body["model"] in ("keepalive", "silent"):   # headers, then only keep-alive comments, or nothing at all
            self.send_header("Content-Type", "text/event-stream")
            self.end_headers()
            try:
                for _ in range(600):
                    if body["model"] == "keepalive":
                        self.wfile.write(b": OPENROUTER PROCESSING\n\n")
                        self.wfile.flush()
                    time.sleep(0.5)
            except (BrokenPipeError, ConnectionResetError):
                pass
            return
        self.send_header("Content-Type", "text/event-stream" if stream else "application/json")
        self.end_headers()
        try:
            for _ in range(600):
                if stream:
                    self.wfile.write(b"data: " + json.dumps({"choices": [{"delta": {"content": "x"}}]}).encode() + b"\n\n")
                else:
                    self.wfile.write(b" ")
                self.wfile.flush()
                time.sleep(0.5)
        except (BrokenPipeError, ConnectionResetError):
            pass

    def log_message(self, *a):
        pass


srv = ThreadingHTTPServer(("127.0.0.1", 0), Trickle)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = "http://127.0.0.1:%d/v1" % srv.server_address[1]
logs = []


def client(**kw):
    cfg = {"base_url": url, "models": {"default": "m"}, "retries": 1, "call_max_s": 3, **kw}
    return LLM(cfg, lambda e, **k: logs.append((e, k)))


for stream in (True, False):
    c = client(stream=stream)
    t0 = time.time()
    try:
        c.chat("build", "s", "u")
        ok = False
    except LLMError as e:
        ok = "longer than 3s" in str(e)
    took = time.time() - t0
    check("%s reply that never ends: call stops at its limit (%.1fs)" % ("streamed" if stream else "plain", took), ok and took < 10)

c = client(call_max_s=600, retries=3)
c.deadline = time.time() + 10
t0 = time.time()
try:
    c.chat("build", "s", "u")
    ok = False
except LLMError:
    ok = True
took = time.time() - t0
check("a running call is cut off at the run's end, retries included (%.1fs)" % took, ok and 8 < took < 16)

c = client()
c.deadline = time.time() - 1
t0 = time.time()
try:
    c.chat("build", "s", "u")
    ok = False
except LLMError as e:
    ok = "time limit is up" in str(e)
check("after the run's end, no new call starts", ok and time.time() - t0 < 1)
for model in ("keepalive", "silent"):
    c = LLM({"base_url": url, "models": {"default": model}, "retries": 1, "call_max_s": 600, "stall_s": 3, "stream": True},
            lambda e, **k: logs.append((e, k)))
    t0 = time.time()
    try:
        c.chat("build", "s", "u")
        ok = False
    except LLMError as e:
        ok = "nothing new" in str(e)
    took = time.time() - t0
    check("a stream that %s is given up after the stall limit (%.1fs)" % ("only sends keep-alives" if model == "keepalive"
          else "sends nothing", took), ok and took < 12)
srv.shutdown()
print("\n%d failed" % len(fails) if fails else "\nall passed")
sys.exit(1 if fails else 0)
