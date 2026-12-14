#!/usr/bin/env python3
"""Provider limits: a too-large request or a used-up daily quota goes to the fallback model at once;
a 'too many requests' waits as long as the provider asks, then tries again."""
import json
import os
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from factory.llm import LLM  # noqa: E402

fails = []
calls = []


def check(name, ok):
    print(("PASS " if ok else "FAIL ") + name)
    if not ok:
        fails.append(name)


class Provider(BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        model = body["model"]
        calls.append((model, time.time()))
        if model == "big":       # Groq: the request alone is over the per-minute limit
            return self.reply(413, {"error": {"message": "Request too large for model `big` on tokens per minute (TPM): Limit 8000, Requested 9500"}})
        if model == "tpm":       # the same, reported as a 429
            return self.reply(429, {"error": {"message": "Rate limit reached on tokens per minute (TPM): Limit 8000, Requested 12000. Please try again in 30s."}})
        if model == "broke":     # a paid key whose credit is used up
            return self.reply(402, {"error": {"message": "Insufficient credits. Add more using https://openrouter.ai/settings/credits"}})
        if model == "daily":     # OpenRouter's free tier, used up for today
            return self.reply(429, {"error": {"message": "Rate limit exceeded: free-models-per-day."}})
        if model == "small" and body["max_tokens"] > 16384:   # Groq's qwen: a smaller reply limit than we ask for
            return self.reply(400, {"error": {"message": "`max_tokens` must be less than or equal to `16384`, the maximum value for `max_tokens` is less than the `context_window` for this model"}})
        if model == "busy" and sum(1 for m, _ in calls if m == "busy") == 1:
            return self.reply(429, {"error": {"message": "Rate limit reached. Please try again in 1.2s."}}, {"retry-after": "1"})
        self.reply(200, {"choices": [{"message": {"content": "ok from " + model}, "finish_reason": "stop"}], "usage": {}})

    def reply(self, code, body, headers=None):
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(json.dumps(body).encode())

    def log_message(self, *a):
        pass


srv = ThreadingHTTPServer(("127.0.0.1", 0), Provider)
threading.Thread(target=srv.serve_forever, daemon=True).start()
url = "http://127.0.0.1:%d/v1" % srv.server_address[1]
logs = []


def ask(models):
    calls.clear()
    c = LLM({"base_url": url, "models": {"default": models}, "stream": False}, lambda e, **k: logs.append((e, k)))
    t0 = time.time()
    return c.chat("build", "s", "u"), time.time() - t0


for first, why in (("big", "413 too large"), ("tpm", "429 with Requested > Limit"), ("daily", "daily quota used up"), ("broke", "402 credit used up")):
    out, took = ask([first, "good"])
    check("%s -> fallback at once (%.1fs, %d call(s) to it)" % (why, took, sum(1 for m, _ in calls if m == first)),
          out == "ok from good" and took < 2 and sum(1 for m, _ in calls if m == first) == 1)
out, took = ask(["busy", "good"])
check("429 'try again' -> waits as asked, same model succeeds (%.1fs)" % took, out == "ok from busy" and 1 <= took < 4)
check("the wait is in the live log", any(e == "llm_rate_limited" for e, _ in logs))
calls.clear()
c = LLM({"base_url": url, "models": {"default": ["small"]}, "stream": False, "max_tokens": 32768}, lambda e, **k: logs.append((e, k)))
out = c.chat("build", "s", "u")
check("a model with a smaller max_tokens limit is asked again within it", out == "ok from small" and len(calls) == 2)
c.chat("build", "s", "u")
check("the limit is remembered for later calls", len(calls) == 3)
srv.shutdown()
print("\n%d failed" % len(fails) if fails else "\nall passed")
sys.exit(1 if fails else 0)
