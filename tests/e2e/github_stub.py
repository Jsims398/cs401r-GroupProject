"""Fake GitHub API for local end-to-end tests.

Records every POST /repos/<owner>/<repo>/dispatches to tests/e2e/.out/dispatches.jsonl
and answers 204, like GitHub. The Authorization header is stored redacted.
Run: python tests/e2e/github_stub.py [port]
"""
import json
import re
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

OUT = Path(__file__).parent / ".out" / "dispatches.jsonl"
DISPATCH_PATH = re.compile(r"^/repos/[\w.-]+/[\w.-]+/dispatches$")


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
        if not DISPATCH_PATH.match(self.path):
            self.send_response(404)
            self.end_headers()
            return
        auth = self.headers.get("Authorization", "")
        record = {
            "path": self.path,
            "auth_scheme": auth.split(" ")[0] if auth else "",
            "auth_is_test_token": auth == "Bearer test-token",
            "body": json.loads(body or b"{}"),
        }
        with OUT.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record) + "\n")
        self.send_response(204)
        self.end_headers()

    def log_message(self, *args):
        pass


def main():
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8765
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text("", encoding="utf-8")
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()


if __name__ == "__main__":
    main()
