"""Fixture identity for the isolated rehearsal only. No real users or credentials."""
from http.client import HTTPConnection
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import os


class LocalIdentity(BaseHTTPRequestHandler):
    def forward(self):
        if self.headers.get("Host", "").split(":")[0] not in ("localhost", "127.0.0.1"):
            return self.send_error(400)
        if not self.path.startswith("/") or self.headers.get("Sec-Fetch-Site") == "cross-site":
            return self.send_error(403)
        size = int(self.headers.get("Content-Length", 0))
        if not 0 <= size <= 65536:
            return self.send_error(413)
        headers = {k: v for k,v in self.headers.items() if k.lower() in {
            "content-type", "x-lws-billing", "x-lws-finance", "idempotency-key", "sec-fetch-site",
        }}
        headers.update({"Host": "localhost", "X-Lws-Subject": "test-admin",
                        "X-Lws-Proxy-Token": os.environ["LWS_DASHBOARD_PROXY_TOKEN"]})
        upstream = HTTPConnection(os.environ.get("FIXTURE_CONSOLE", "console"),
                                  int(os.getenv("FIXTURE_CONSOLE_PORT", 8090)), timeout=10)
        try:
            upstream.request(self.command, self.path, self.rfile.read(size), headers)
            reply = upstream.getresponse()
            self.send_response(reply.status)
            for key, value in reply.getheaders():
                if key.lower() in {"content-type","content-disposition","content-security-policy","cache-control"}:
                    self.send_header(key, value)
            self.end_headers()
            self.wfile.write(reply.read())
        except OSError:
            self.send_error(502)
        finally:
            upstream.close()

    do_GET = do_POST = forward

    def log_message(self, *_):
        pass


port = os.getenv("FIXTURE_IDENTITY_PORT")
bind = ("127.0.0.1", int(port)) if port else ("0.0.0.0", 8089)
ThreadingHTTPServer(bind, LocalIdentity).serve_forever()
