#!/usr/bin/env python3
"""OC Tunneled Config Sync: compares and aligns the Klipper config of this SBC with the SoC config of OpenCreator (GitHub).

It only moves files: downloads the .cfg files of the repository and those of Klipper (through Moonraker), uploads and deletes
the ones confirmed in the page, after a backup next to them (config/oc-cfg-sync-backup/<date>/<file>.bak). Parsing, rules,
compare and merge run in the browser (web/index.html), the same page of the version for the printer (oc-cfg-sync).

Tunneled mode: the config of this SBC. SoC mode: the one of the printer, through its Moonraker; the page then compares 1:1,
without the tunnel rules. Everything downloaded stays in memory.

    cfg_sync.py --data-dir DIR [--port 8791]

This file may be distributed under the terms of the GNU GPLv3 license."""
import argparse
import json
import logging
import os
import re
import signal
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "app"))
import net  # noqa: E402

log = logging.getLogger("oc-cfg-sync")
OWN = (os.environ.get("OC_OWN_MOONRAKER") or "http://127.0.0.1:7125").rstrip("/")
PRINTER = os.environ.get("OC_PRINTER_HOST") or "opencreatorsoc.local"
API_PORT = int(os.environ.get("OC_PRINTER_API_PORT") or 8765)
PRINTER_PORT = int(os.environ.get("OC_PRINTER_MOONRAKER_PORT") or 7125)
MODE_CONFIG = Path.home() / "printer_data/config/config.json"             # Mode Monitor: the saved address of the printer
GITHUB_API = os.environ.get("OC_GITHUB_API") or "https://api.github.com"  # tests
RAW = "https://raw.githubusercontent.com"
BACKUP_DIR = "oc-cfg-sync-backup"
MAX_BODY = 4 << 20
MAX_FILES = 512
KEYS = ("repo", "ref", "subdir", "moonraker", "apikey", "ignore", "override", "paths", "readonly")
DEFAULTS = {"repo": "FlashForge-C5-Modding-Group/opencreator-fs", "ref": "main", "subdir": "fs/usr/data/config", "moonraker": "",
            "apikey": "", "ignore": "", "override": "my-printer.cfg", "paths": "", "readonly": ""}
MASK = "********"
SAFE = re.compile(r"[A-Za-z0-9._+/-]{1,300}")


class Refused(Exception):
    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


def safe_rel(p):
    """A relative path of plain names: no "..", no leading /."""
    return bool(SAFE.fullmatch(p)) and p[0] != "/" and ".." not in p and "//" not in p


def hidden(p):
    # api-server/ (printer) and mode-monitor/ (SBC): sections of the plugins, never the same on the two machines
    return p.startswith((".", "api-server/", "mode-monitor/")) or "/." in p


def request(url, method="GET", data=None, headers=None, timeout=30):
    """(status, body). Status 0: no answer."""
    r = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with urllib.request.urlopen(r, timeout=timeout) as x:
            return x.status, x.read(64 << 20)
    except urllib.error.HTTPError as e:
        return e.code, e.read(1 << 20)
    except (OSError, ValueError) as e:
        log.debug("%s: %s", url, e)
        return 0, b""


class Mode:
    """Where Klipper runs now. The API Server of the printer knows it; while it does not answer the last answer stays."""
    def __init__(self):
        self.soc = self.known = False

    @staticmethod
    def printer_ip():
        ip = net.resolve(PRINTER)
        if not ip:
            try:
                ip = net.resolve(str(json.loads(MODE_CONFIG.read_text()).get("creator_ip") or ""))
            except (OSError, ValueError, AttributeError):
                ip = None
        return ip

    def check(self):
        ip = self.printer_ip()
        code, body = request("http://%s:%d/api/status" % (ip, API_PORT), timeout=4) if ip else (0, b"")
        try:
            mode = json.loads(body).get("mode") if code == 200 else None
        except (ValueError, AttributeError):
            mode = None
        if mode in ("soc", "tunneled"):
            if (mode == "soc") != self.soc or not self.known:
                log.info("printer in %s mode", mode)
            self.soc, self.known = mode == "soc", True

    def loop(self):
        while True:
            time.sleep(5)
            try:
                self.check()
            except Exception:
                log.exception("mode check")

    def name(self):
        return "soc" if self.soc else "tunneled"


class Sync:
    def __init__(self, data):
        self.data, self.mode, self.lock = Path(data), Mode(), threading.RLock()
        self.started = int(time.time()) ^ os.getpid()     # the page reloads when it changes
        self.version = json.loads((ROOT / "opencreator-plugin.json").read_text())["version"]
        self.soc, self.sbc, self.backups = {}, {}, []     # path -> bytes, path -> bytes, paths
        self.source = None                                # the Moonraker of the last check: never write elsewhere
        self.load()

    # ---- settings
    def load(self):
        self.set = dict(DEFAULTS)
        try:
            lines = (self.data / "settings.conf").read_text(encoding="utf-8").splitlines()
        except OSError:
            return
        for line in lines:
            key, eq, value = line.partition("=")
            value = value.strip()
            if not eq or key not in KEYS or (not value and key in ("repo", "ref", "subdir", "override")):
                continue
            if key == "override" and not (safe_rel(value) and value.endswith(".cfg")):
                continue
            self.set[key] = value

    def save_settings(self, form):
        new = {k: form.get(k, "") for k in KEYS}
        if any(ord(c) < 0x21 or c in "\"'\\`" for v in new.values() for c in v):
            raise Refused(400, "invalid characters in settings")
        if new["moonraker"].rstrip("/") == OWN:
            new["moonraker"] = ""                         # the default is not pinned in the file
        if new["moonraker"] and not new["moonraker"].startswith(("http://", "https://")):
            raise Refused(400, "Moonraker URL: http://address:7125")
        if new["override"] and not (safe_rel(new["override"]) and new["override"].endswith(".cfg")):
            raise Refused(400, "override file: a .cfg name like my-printer.cfg")
        if new["apikey"] == MASK:
            new["apikey"] = self.set["apikey"]
        self.data.mkdir(parents=True, exist_ok=True)
        tmp = self.data / "settings.conf.tmp"
        with open(os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w", encoding="utf-8") as f:
            f.writelines("%s=%s\n" % kv for kv in new.items())
        os.replace(tmp, self.data / "settings.conf")
        self.load()
        log.info("settings saved")

    def settings(self):
        return dict(self.set, ok=True, moonraker=self.set["moonraker"] or OWN, apikey=MASK if self.set["apikey"] else "",
                    mode=self.mode.name(), target=self.target(), started=self.started, version=self.version, curl="python")

    def rules(self):
        for folder in (self.data, ROOT):
            try:
                return (folder / "rules.json").read_bytes()
            except OSError:
                pass
        raise Refused(404, "rules.json missing")

    # ---- Moonraker
    def target(self):
        if not self.mode.soc:
            return (self.set["moonraker"] or OWN).rstrip("/")
        return "http://%s:%d" % (self.mode.printer_ip() or PRINTER, PRINTER_PORT)

    def moonraker(self, path, method="GET", data=None, headers=None, timeout=30, base=None):
        headers = dict(headers or {})
        if self.set["apikey"]:
            headers["X-Api-Key"] = self.set["apikey"]
        return request(net.by_ip((base or self.target()) + path), method, data, headers, timeout)

    @staticmethod
    def config(rel):
        return "/server/files/config/" + urllib.parse.quote(rel)

    def upload(self, base, rel, data):
        folder, _, name = rel.rpartition("/")
        boundary = uuid.uuid4().hex
        head = "".join('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (boundary, k, v)
                       for k, v in (("root", "config"), ("path", folder)) if v)
        head += ('--%s\r\nContent-Disposition: form-data; name="file"; filename="%s"\r\nContent-Type: application/octet-stream\r\n\r\n'
                 % (boundary, name))
        code, _ = self.moonraker("/server/files/upload", "POST", head.encode() + data + ("\r\n--%s--\r\n" % boundary).encode(),
                                 {"Content-Type": "multipart/form-data; boundary=" + boundary}, base=base)
        if not 200 <= code <= 299:
            raise Refused(502, "upload %s failed (HTTP %d)" % (rel, code))

    # ---- downloads
    @staticmethod
    def get_all(names, get):
        """{name: bytes}, [errors]"""
        with ThreadPoolExecutor(8) as pool:
            answers = list(pool.map(get, names))
        return ({n: b for n, (c, b) in zip(names, answers) if c == 200},
                ["%s failed (HTTP %d)" % (n, c) for n, (c, b) in zip(names, answers) if c != 200])

    def fetch_soc(self):
        s, agent = self.set, {"User-Agent": "oc-cfg-sync"}
        code, body = request("%s/repos/%s/git/trees/%s?recursive=1" % (GITHUB_API, urllib.parse.quote(s["repo"]),
                                                                      urllib.parse.quote(s["ref"], safe="")), headers=agent, timeout=60)
        try:
            tree = json.loads(body)["tree"] if code == 200 else None
        except (ValueError, KeyError, TypeError):
            tree = None
        if tree is None:
            return "GitHub file list failed (HTTP %d, %s@%s)%s" % (code, s["repo"], s["ref"],
                                                                   ": too many requests, try again later" if code in (403, 429) else "")
        prefix = s["subdir"].strip("/") + "/"
        names = [e["path"][len(prefix):] for e in tree if e.get("type") == "blob" and e["path"].startswith(prefix)]
        names = [n for n in names if n.endswith(".cfg") and safe_rel(n) and not hidden(n)][:MAX_FILES]
        if not names:
            return "no .cfg under %s in %s@%s" % (s["subdir"], s["repo"], s["ref"])
        base = "%s/%s/%s/%s" % (RAW, urllib.parse.quote(s["repo"]), urllib.parse.quote(s["ref"]), urllib.parse.quote(prefix))
        files, errors = self.get_all(names, lambda n: request(base + urllib.parse.quote(n), headers=agent, timeout=60))
        if errors:
            return "download " + "; ".join(errors[:5])
        self.soc = files
        log.info("SoC: %d files from %s@%s", len(files), s["repo"], s["ref"])
        return ""

    def fetch_sbc(self):
        base = self.target()
        code, body = self.moonraker("/server/files/list?root=config", timeout=20, base=base)
        if code != 200:
            return "Moonraker %s: file list failed (HTTP %d%s)" % (base, code, ", set the API key" if code == 401 else
                                                                  ", not reachable" if code == 0 else "")
        paths = [str(f.get("path", "")) for f in json.loads(body)["result"]]
        paths = [p for p in paths if safe_rel(p)]
        names = [p for p in paths if p.endswith(".cfg") and not hidden(p) and not p.startswith(BACKUP_DIR + "/")][:MAX_FILES]
        files, errors = self.get_all(names, lambda n: self.moonraker(self.config(n), base=base))
        if errors:
            return "download " + "; ".join(errors[:5])
        self.sbc, self.source = files, base
        self.backups = [p for p in paths if p.startswith(BACKUP_DIR + "/") and p.endswith(".bak")]
        log.info("%s: %d files from %s", "Creator" if self.mode.soc else "SBC", len(files), base)
        return ""

    def fetch(self):
        self.mode.check()
        with self.lock:
            return self.lists("; ".join(e for e in (self.fetch_soc(), self.fetch_sbc()) if e))

    def lists(self, error=""):
        s = self.set
        return {"ok": not error, "error": error, "source": "%s@%s/%s" % (s["repo"], s["ref"], s["subdir"]), "moonraker": self.target(),
                "mode": self.mode.name(), "soc": list(self.soc), "sbc": list(self.sbc), "backups": list(self.backups)}

    # ---- writes
    def writable(self, rel):
        if not safe_rel(rel) or not rel.endswith(".cfg") or rel.startswith(BACKUP_DIR + "/"):
            raise Refused(400, "bad path")
        self.mode.check()
        if self.source is None:
            raise Refused(409, "run Check diff first")
        if self.target() != self.source:
            raise Refused(409, "the mode (SoC / tunneled) has changed since the last check: run Check diff again")

    def backup(self, rel):
        """Copies the file as it is now, not as it was at the last check. Returns the path of the copy, "" for a new file."""
        code, now = self.moonraker(self.config(rel), base=self.source)
        if code == 404:
            return ""
        if code != 200:
            raise Refused(502, "cannot read %s for its backup (HTTP %d): nothing was changed" % (rel, code))
        copy = "%s/%s/%s.bak" % (BACKUP_DIR, time.strftime("%Y%m%d-%H%M%S"), rel)
        self.upload(self.source, copy, now)
        if copy not in self.backups:
            self.backups.append(copy)
        return copy

    def save(self, rel, data):
        with self.lock:
            self.writable(rel)
            copy = self.backup(rel)
            self.upload(self.source, rel, data)
            self.sbc[rel] = data
            log.info("saved %s%s", rel, ", backup " + copy if copy else "")
            return {"ok": True, "backup": copy}

    def delete(self, rel):
        with self.lock:
            self.writable(rel)
            copy = self.backup(rel)
            code, _ = self.moonraker(self.config(rel), "DELETE", timeout=20, base=self.source)
            if not 200 <= code <= 299:
                raise Refused(502, "delete failed (HTTP %d)" % code)
            self.sbc.pop(rel, None)
            log.info("deleted %s, backup %s", rel, copy)
            return {"ok": True, "backup": copy}

    # ---- printer
    def state(self):
        code, body = self.moonraker("/printer/objects/query?print_stats=state", timeout=10)
        try:
            return code == 200, json.loads(body)["result"]["status"]["print_stats"]["state"]
        except (ValueError, KeyError, TypeError):
            return code == 200, "unknown"

    def restart(self, force):
        if self.state()[1] in ("printing", "paused") and not force:
            raise Refused(409, "the printer is printing: Klipper not restarted")
        if self.moonraker("/printer/restart", "POST", b"", timeout=20)[0] != 200:
            raise Refused(502, "restart failed")
        log.info("Klipper restart requested")
        return {"ok": True}


class Handler(BaseHTTPRequestHandler):
    sync = None
    timeout = 30

    def log_message(self, *a):
        pass

    def answer(self, body, code=200, kind="application/json"):
        if not isinstance(body, bytes):
            body = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def run(self, handler):
        try:
            handler()
        except Refused as e:
            self.answer({"ok": False, "error": str(e)}, e.code)
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            pass
        except Exception as e:
            log.exception("%s", self.path)
            self.answer({"ok": False, "error": "%s: %s" % (type(e).__name__, e)}, 500)

    def do_GET(self):
        self.run(self.get)

    def do_POST(self):
        self.run(self.post)

    def split(self):
        u = urllib.parse.urlsplit(self.path)
        return u.path, dict(urllib.parse.parse_qsl(u.query, keep_blank_values=True))

    def get(self):
        s, (path, q) = self.sync, self.split()
        text = "text/plain; charset=utf-8"
        rel = q.get("path", "")
        if path in ("/", "/index.html"):
            self.answer((ROOT / "web/index.html").read_bytes(), kind="text/html; charset=utf-8")
        elif path == "/api/list":
            self.answer(s.lists())
        elif path == "/api/file":
            files = {"soc": s.soc, "sbc": s.sbc}.get(q.get("side"))
            if files is None or not safe_rel(rel):
                raise Refused(400, "bad side or path")
            if rel not in files:
                raise Refused(404, "not downloaded: run Check diff")
            self.answer(files[rel], kind=text)
        elif path == "/api/sbc_get":
            if not safe_rel(rel):
                raise Refused(400, "bad path")
            code, body = s.moonraker(s.config(rel))
            if code != 200:
                raise Refused(502, "download failed")
            self.answer(body, kind=text)
        elif path == "/api/state":
            ok, state = s.state()
            self.answer({"ok": ok, "state": state})
        elif path == "/api/mr":
            what = {"server_info": "/server/info", "printer_info": "/printer/info"}.get(q.get("what"))
            if not what:
                raise Refused(400, "what: server_info or printer_info")
            code, body = s.moonraker(what, timeout=10)
            if not code:
                raise Refused(502, "Moonraker not reachable")
            self.answer(body, 200 if code == 200 else 502)
        elif path == "/api/rules":
            self.answer(s.rules())
        elif path == "/api/settings":
            self.answer(s.settings())
        else:
            raise Refused(404, "not found")

    def post(self):
        s, (path, q) = self.sync, self.split()
        origin = self.headers.get("Origin")
        if origin and urllib.parse.urlsplit(origin).netloc.lower() != (self.headers.get("Host") or "").lower():
            self.close_connection = True
            raise Refused(403, "request from another site refused")
        size = int(self.headers.get("Content-Length") or 0)
        if not 0 <= size <= MAX_BODY:
            self.close_connection = True
            raise Refused(413, "request too large")
        body = self.rfile.read(size)
        if path == "/api/fetch":
            self.answer(s.fetch())
        elif path == "/api/save":
            self.answer(s.save(q.get("path", ""), body))
        elif path == "/api/delete":
            self.answer(s.delete(q.get("path", "")))
        elif path == "/api/restart":
            self.answer(s.restart(q.get("force") == "1"))
        elif path == "/api/settings":
            s.save_settings(dict(urllib.parse.parse_qsl(body.decode("utf-8", "replace"), keep_blank_values=True)))
            self.answer(s.settings())
        else:
            raise Refused(404, "not found")


def main():
    a = argparse.ArgumentParser()
    a.add_argument("--data-dir", required=True)
    a.add_argument("--port", type=int, default=8791)
    a = a.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s", datefmt="%Y-%m-%d %H:%M:%S", stream=sys.stdout)
    Handler.sync = s = Sync(a.data_dir)
    server = ThreadingHTTPServer(("0.0.0.0", a.port), Handler)
    server.daemon_threads = True
    s.mode.check()
    threading.Thread(target=s.mode.loop, daemon=True).start()
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
    log.info("OC Tunneled Config Sync %s on port %d, Moonraker %s", s.version, a.port, s.target())
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
