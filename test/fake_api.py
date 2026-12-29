#!/usr/bin/env python3
# test only: the API Server of the printer. usage: fake_api.py MARKER PORT BASE COMMAND   (MARKER executable = tunneled)
import json, os, subprocess, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def send(self, o, code=200):
        b = json.dumps(o).encode()
        self.send_response(code); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
    def do_GET(self):
        self.send({"mode": "tunneled" if os.stat(sys.argv[1]).st_mode & 0o111 else "soc"})
    def do_POST(self):
        body = self.rfile.read(int(self.headers["Content-Length"]))
        if self.path != "/api/cmd/oc-config" or not os.path.isfile(sys.argv[4]): return self.send({"error": "Not found"}, 404)
        r = subprocess.run([sys.executable, "-I", sys.argv[4]], input=body, capture_output=True, timeout=60,
                           env=dict(os.environ, OC_API_BASE_DIR=sys.argv[3], OC_BRIDGE_PEER="127.0.0.1"))
        self.send({"success": r.returncode == 0, "rc": r.returncode, "stdout": r.stdout.decode()[:16384], "stderr": r.stderr.decode()[:16384]})
HTTPServer(("127.0.0.1", int(sys.argv[2])), H).serve_forever()
