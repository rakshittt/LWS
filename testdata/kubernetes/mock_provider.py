import os
from http.server import BaseHTTPRequestHandler, HTTPServer


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        if self.path != "/v1/responses" or self.headers.get("Authorization") != "Bearer fixture-provider":
            self.send_error(400)
            return
        self.rfile.read(int(self.headers["Content-Length"]))
        body = b'{"model":"gpt-5.4-mini","usage":{"input_tokens":2,"output_tokens":1}}'
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("X-Request-Id", "req_cluster_fixture")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_):
        pass


port = os.getenv("FIXTURE_MOCK_PORT")
bind = ("127.0.0.1", int(port)) if port else ("0.0.0.0", 8000)
HTTPServer(bind, Handler).serve_forever()
