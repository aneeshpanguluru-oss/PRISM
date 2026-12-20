"""Local-only deterministic HTTP responses for PRISM Docker experiments."""

import time
from http.server import BaseHTTPRequestHandler, HTTPServer


HIGH_LATENCY_DELAY_SECONDS = 1.0


class ExperimentHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        host = self.headers.get("Host", "").split(":")[0]

        if host == "http-failure.prism.test":
            self.send_response(503)
            self.end_headers()
            self.wfile.write(b"controlled service failure")
            return

        if host == "high-latency.prism.test":
            time.sleep(HIGH_LATENCY_DELAY_SECONDS)

        self.send_response(200)
        self.end_headers()
        self.wfile.write(b"healthy controlled service")

    def log_message(self, format, *args):
        return


HTTPServer(("0.0.0.0", 8080), ExperimentHandler).serve_forever()
