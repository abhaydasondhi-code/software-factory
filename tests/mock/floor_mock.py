"""Stand-in for the event's status screen: checks each message like the real one and logs it as one JSON line.

    python3 tests/mock/floor_mock.py PORT LOGFILE
"""
import json
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

STATUSES = {"working", "blocked", "waiting_on_human", "done"}
TYPES = {"heartbeat", "pipeline", "stage_change", "human_intervention", "artifact", "done"}
STATE = {"stages": []}


class H(BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_POST(self):
        raw = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        problems = []
        if not self.headers.get("Authorization", "").startswith("Bearer "):
            return self.reply(401, {"error": "token missing"})
        if len(raw) > 32 * 1024:
            problems.append("body over 32 KB")
        try:
            ev = json.loads(raw)
        except ValueError:
            return self.reply(400, {"problems": ["not JSON"]})
        if ev.get("type") not in TYPES:
            problems.append("bad type %r" % ev.get("type"))
        if "stages" in ev:
            st = ev["stages"]
            if not (1 <= len(st) <= 20) or len(set(s.lower() for s in st)) != len(st) or any(len(s) > 30 for s in st):
                problems.append("bad stages")
            STATE["stages"] = [s.lower() for s in st]
        if "stage" in ev and ev["stage"].lower() not in STATE["stages"]:
            problems.append("stage %r is not in your stages" % ev["stage"])
        if "status" in ev and ev["status"] not in STATUSES:
            problems.append("bad status %r" % ev["status"])
        if len(ev.get("now") or "") > 200:
            problems.append("now over 200 characters")
        with open(sys.argv[2], "a") as f:
            f.write(json.dumps({"event": ev, "problems": problems}) + "\n")
        self.reply(400 if problems else 202, {"problems": problems} if problems else {"ok": True})

    def reply(self, code, body):
        b = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(b)))
        self.end_headers()
        self.wfile.write(b)


HTTPServer(("127.0.0.1", int(sys.argv[1])), H).serve_forever()
