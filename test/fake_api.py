#!/usr/bin/env python3
# test only: the API Server of the printer. usage: fake_api.py MARKER PORT   (MARKER executable = tunneled)
import json, os, sys
from http.server import BaseHTTPRequestHandler, HTTPServer
class H(BaseHTTPRequestHandler):
    def log_message(self, *a): pass
    def do_GET(self):
        b = json.dumps({"mode": "tunneled" if os.stat(sys.argv[1]).st_mode & 0o111 else "soc"}).encode()
        self.send_response(200); self.send_header("Content-Length", str(len(b))); self.end_headers(); self.wfile.write(b)
HTTPServer(("127.0.0.1", int(sys.argv[2])), H).serve_forever()
