"""Harness server: serves the built page and the plugin's two GET routes straight from slop_store.

Same JSON shapes and status codes as dashboard/plugin_api.py; used because the Hermes gateway (and
FastAPI) are not available in the test environment. Counts non-GET requests so the test can prove
browsing is read-only.
"""
import json, sys, tempfile, threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "dashboard")); sys.path.insert(0, str(ROOT / "tests"))
import slop_store as S

mode, port = sys.argv[1], int(sys.argv[2])
if mode == "real":
    HOME = Path.home() / ".hermes" / "profiles" / "kejar-orchestrator"
else:
    import test_store
    tmp = tempfile.mkdtemp()
    HOME = Path(tmp) / "profiles" / "kejar-orchestrator"
    test_store.build_fixture(HOME)
DIST = Path(__file__).parent
STATS = {"gets": 0, "other": 0}

class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def _send(self, code, body, ctype="application/json"):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(code); self.send_header("content-type", ctype); self.send_header("content-length", str(len(data))); self.end_headers(); self.wfile.write(data)
    def do_GET(self):
        STATS["gets"] += 1
        path = unquote(self.path.split("?")[0])
        if path == "/__stats": return self._send(200, STATS)
        if path == "/": return self._send(200, (DIST / "index.html").read_bytes(), "text/html")
        if path == "/bundle.js": return self._send(200, (DIST / "dist" / "bundle.js").read_bytes(), "text/javascript")
        pre = "/api/plugins/slop-analyzer"
        if not path.startswith(pre): return self._send(404, {"detail": "not found"})
        parts = path[len(pre):].strip("/").split("/")
        try:
            conn = S.connect(HOME); S.authorise(HOME, S.DEFAULT_ALLOWED_PROFILES)
            try:
                if parts == ["runs"]: return self._send(200, S.list_runs(conn))
                if len(parts) == 4 and parts[0] == "runs" and parts[2] == "sessions": return self._send(200, S.read_chat(conn, parts[1], parts[3]))
            finally: conn.close()
            return self._send(404, {"detail": "not found"})
        except S.StoreError as e: return self._send(e.status, {"detail": e.detail})
    def _other(self):
        STATS["other"] += 1; self._send(405, {"detail": "read-only"})
    do_POST = do_PUT = do_DELETE = do_PATCH = _other

ThreadingHTTPServer(("127.0.0.1", port), H).serve_forever()
