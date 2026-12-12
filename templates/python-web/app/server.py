"""Tiny web app on the Python standard library. Run: python3 -m app.server  ->  http://localhost:8000"""
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, HTTPServer

PAGE = """<!doctype html>
<html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>App</title></head>
<body><main><h1>App</h1><p>Starter page.</p></main></body></html>"""


def route(method, path, body=None):
    """Pure function: (method, path, body) -> (status, content_type, text). Tests call this directly."""
    if method == "GET" and path == "/":
        return 200, "text/html; charset=utf-8", PAGE
    if method == "GET" and path == "/api/health":
        return 200, "application/json", json.dumps({"ok": True})
    return 404, "application/json", json.dumps({"error": "not found"})


class Handler(BaseHTTPRequestHandler):
    def _send(self, method):
        length = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(length).decode() if length else None
        status, ctype, text = route(method, self.path, body)
        data = text.encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        self._send("GET")

    def do_POST(self):
        self._send("POST")


def main(port=None):
    port = int(port or (sys.argv[1] if len(sys.argv) > 1 else os.environ.get("PORT", 8000)))
    print("Serving on http://localhost:%d" % port)
    HTTPServer(("127.0.0.1", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
