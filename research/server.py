"""Loopback-only workbench for a single user. No remote upload or search endpoints."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import re

from .report import ASSETS
from .workbench import Workbench

FILES = {"/": ("index.html", "text/html"), "/app.js": ("app.js", "text/javascript"),
         "/report.css": ("report.css", "text/css"), "/workbench.css": ("workbench.css", "text/css")}


class Handler(BaseHTTPRequestHandler):
    def reply(self, data, mime="application/json", status=200, download=None):
        if not isinstance(data, bytes):
            data = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", mime + ";charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy",
                         "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; "
                         "base-uri 'none'; form-action 'none'; object-src 'none'")
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{download}"')
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        # A question or a local run ID must not leak into console access logs.
        return

    def is_local(self):
        return self.headers.get("Host") == f"127.0.0.1:{self.server.server_port}"

    def do_GET(self):
        if not self.is_local():
            return self.reply({}, status=403)
        if self.path in FILES:
            name, mime = FILES[self.path]
            return self.reply((ASSETS / name).read_bytes(), mime)
        wb = self.server.workbench
        if self.path == "/catalogue":
            return self.reply(wb.catalogue())
        match = re.fullmatch(r"/download/([a-f0-9]{32})\.(html|md)", self.path)
        if match and match[1] in wb.reports:
            folder = wb.reports[match[1]]
            ext = match[2]
            return self.reply((folder / ("report." + ext)).read_bytes(), "application/octet-stream",
                              download=f"Research-{match[1][:8]}.{ext}")
        self.reply({}, status=404)

    def do_POST(self):
        origin = "http://" + self.headers.get("Host", "")
        if not self.is_local() or self.headers.get("Origin") != origin:
            return self.reply({}, status=403)
        if self.headers.get_content_type() != "application/json":
            return self.reply({}, status=415)
        if self.path not in ("/research", "/review"):
            return self.reply({}, status=404)
        wb = self.server.workbench
        try:
            size = int(self.headers.get("Content-Length", 0))
            if not 0 < size <= 1_500_000:
                return self.reply({"error": "合计正文过大，请缩短后再试"}, status=413)
            payload = json.loads(self.rfile.read(size))
            value = wb.research(payload) if self.path == "/research" else wb.review(payload)
        except ValueError as err:
            return self.reply({"error": str(err)}, status=400)
        return self.reply(value)


def serve_local(cache, output, port, open_browser=False):
    wb = Workbench(output, cache)
    with ThreadingHTTPServer(("127.0.0.1", port), Handler) as server:
        server.workbench = wb
        url = f"http://127.0.0.1:{server.server_port}/"
        print("Research V1  |  " + url + "  |  Ctrl+C to stop", flush=True)
        if open_browser:
            import webbrowser
            webbrowser.open(url)
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            print("Stopped.")
