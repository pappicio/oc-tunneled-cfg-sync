#!/usr/bin/env python3
"""OC Tunneled Config Sync: compares and aligns the Klipper configs of the repository of OpenCreator (GitHub), of the printer
(SoC) and of this SBC, two at a time: a left side that is read, and a right side that is written.

It only moves files: downloads the .cfg files of the two sides, uploads and deletes the ones confirmed in the page, after a backup
next to them (config/oc-cfg-sync-backup/<date>/<file>.bak). Parsing, rules, compare and merge run in the browser (web/index.html),
the same page of the version for the printer (oc-cfg-sync).

The machine that runs Klipper is reached through its Moonraker. The other one has it off: this SBC is then read from its folder, the
printer through a command of its API Server (bridge/cmd/oc-config, 1.33.0 or later). Everything downloaded stays in memory.

    cfg_sync.py --data-dir DIR [--port 8791]

This file may be distributed under the terms of the GNU GPLv3 license."""
import argparse
import base64
import json
import logging
import os
import re
import secrets
import shutil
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
import oc_net  # noqa: E402

log = logging.getLogger("oc-cfg-sync")
OWN = (os.environ.get("OC_OWN_MOONRAKER") or "http://127.0.0.1:7125").rstrip("/")
PRINTER = os.environ.get("OC_PRINTER_HOST") or "opencreatorsoc.local"
API_PORT = int(os.environ.get("OC_PRINTER_API_PORT") or 8765)
PRINTER_PORT = int(os.environ.get("OC_PRINTER_MOONRAKER_PORT") or 7125)
CONFIG = os.environ.get("OC_OWN_CONFIG") or str(Path.home() / "printer_data/config")
MODE_CONFIG = Path.home() / "printer_data/config/config.json"             # Mode Monitor: the saved address of the printer
GITHUB_API = os.environ.get("OC_GITHUB_API") or "https://api.github.com"  # tests
RAW = "https://raw.githubusercontent.com"
MAX_BODY = 4 << 20
MAX_FILES = 512
KEYS = ("repo", "ref", "subdir", "moonraker", "apikey", "ignore", "override", "paths", "readonly")
DEFAULTS = {"repo": "FlashForge-C5-Modding-Group/opencreator-fs", "ref": "main", "subdir": "fs/usr/data/config", "moonraker": "",
            "apikey": "", "ignore": "", "override": "my-printer.cfg", "paths": "", "readonly": ""}
MASK = "********"
SIDES = {"repo": "Repo", "soc": "SoC", "sbc": "SBC"}

# --- the same in both files, from here
BACKUP_DIR = "oc-cfg-sync-backup"
SAFE = re.compile(r"[A-Za-z0-9._+/-]{1,300}")
LEFTOVERS = (".conflict", ".mine", ".before-save-fix")      # written by the OpenCreator updater next to a config


class Refused(Exception):
    def __init__(self, code, text):
        super().__init__(text)
        self.code = code


def safe_rel(p):
    """A relative path of plain names: no "..", no leading /."""
    return bool(SAFE.fullmatch(p)) and p[0] != "/" and ".." not in p and "//" not in p


class Folder:
    """A config folder on this machine, without Moonraker."""
    def __init__(self, root):
        self.root = root

    def path(self, rel, write=False):
        if not safe_rel(rel):
            raise Refused(400, "bad path")
        path, root = os.path.join(self.root, rel), os.path.realpath(self.root)
        if write and (os.path.islink(path) or (os.path.realpath(os.path.dirname(path)) + "/").find(root + "/") != 0):
            raise Refused(403, "%s is a link to a file outside the config folder (HTTP 403)" % rel)
        return path

    def list(self):
        if not os.path.isdir(self.root):
            raise Refused(502, "no folder " + self.root)
        out, seen = [], set()
        for folder, dirs, files in os.walk(self.root, followlinks=True):
            real = os.path.realpath(folder)
            if real in seen:
                dirs[:] = []
                continue
            seen.add(real)
            out += [os.path.relpath(os.path.join(folder, f), self.root) for f in files]
        return sorted(p for p in out if safe_rel(p))

    def get(self, rel):
        """The file, None if there is none"""
        try:
            with open(self.path(rel), "rb") as f:
                return f.read()
        except (FileNotFoundError, NotADirectoryError):
            return None

    def put(self, rel, data):
        path, owner = self.path(rel, True), os.stat(self.root)
        if not (rel.startswith(BACKUP_DIR + "/") and rel.endswith(".bak")) and not rel.endswith(".cfg"):
            raise Refused(400, "bad path")
        missing, folder = [], os.path.dirname(path)
        while not os.path.isdir(folder):
            missing.append(folder)
            folder = os.path.dirname(folder)
        for folder in reversed(missing):
            os.mkdir(folder, 0o755)
            os.chown(folder, owner.st_uid, owner.st_gid)
        mode = os.stat(path).st_mode & 0o777 if os.path.exists(path) else 0o644
        with open(path + ".new", "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.chmod(path + ".new", mode)
        os.chown(path + ".new", owner.st_uid, owner.st_gid)
        os.replace(path + ".new", path)

    def delete(self, rel):
        path = self.path(rel, True)
        if not rel.endswith((".cfg",) + LEFTOVERS):
            raise Refused(400, "bad path")
        os.unlink(path)

    def drop_backups(self, date=""):
        """One backup, or all of them"""
        if date and not re.fullmatch(r"\d{8}-\d{6}", date):
            raise Refused(400, "bad date")
        path = self.path(BACKUP_DIR + ("/" + date if date else ""), True)
        if os.path.isdir(path):
            shutil.rmtree(path)
# --- to here


def hidden(p):
    # api-server/ (printer) and mode-monitor/ (SBC): sections of the plugins, never the same on the two machines
    return p.startswith((".", "api-server/", "mode-monitor/")) or "/." in p


def request(url, method="GET", data=None, headers=None, timeout=30):
    """(status, body). Status 0: no answer."""
    r = urllib.request.Request(url, data=data, method=method, headers=headers or {})
    try:
        with (oc_net.send if "/api/cmd/" in url else urllib.request.urlopen)(r, timeout=timeout) as x:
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


class Moonraker:
    def __init__(self, base, key):
        self.base, self.headers, self.name = base, {"X-Api-Key": key} if key else {}, base

    def ask(self, path, method="GET", data=None, headers=None, timeout=30):
        return request(net.by_ip(self.base + path), method, data, dict(self.headers, **(headers or {})), timeout)

    @staticmethod
    def url(rel):
        return "/server/files/config/" + urllib.parse.quote(rel)

    def list(self):
        code, body = self.ask("/server/files/list?root=config", timeout=20)
        if code != 200:
            raise Refused(502, "Moonraker %s: file list failed (HTTP %d%s)" % (
                self.base, code, ", set the API key" if code == 401 else ", not reachable" if code == 0 else ""))
        return [p for p in (str(f.get("path", "")) for f in json.loads(body)["result"]) if safe_rel(p)]

    def read(self, names):
        return get_all(names, lambda n: self.ask(self.url(n)))

    def get(self, rel):
        code, body = self.ask(self.url(rel))
        if code not in (200, 404):
            raise Refused(502, "cannot read %s (HTTP %d)" % (rel, code))
        return body if code == 200 else None

    def put(self, rel, data):
        folder, _, name = rel.rpartition("/")
        boundary = uuid.uuid4().hex
        head = "".join('--%s\r\nContent-Disposition: form-data; name="%s"\r\n\r\n%s\r\n' % (boundary, k, v)
                       for k, v in (("root", "config"), ("path", folder)) if v)
        head += ('--%s\r\nContent-Disposition: form-data; name="file"; filename="%s"\r\nContent-Type: application/octet-stream\r\n\r\n'
                 % (boundary, name))
        code, _ = self.ask("/server/files/upload", "POST", head.encode() + data + ("\r\n--%s--\r\n" % boundary).encode(),
                           {"Content-Type": "multipart/form-data; boundary=" + boundary})
        if not 200 <= code <= 299:
            raise Refused(502, "upload %s failed (HTTP %d)" % (rel, code))

    def delete(self, rel):
        code, _ = self.ask(self.url(rel), "DELETE", timeout=20)
        if not 200 <= code <= 299:
            raise Refused(502, "delete %s failed (HTTP %d)" % (rel, code))

    def drop_backups(self, date=""):
        path = "config/" + BACKUP_DIR + ("/" + date if date else "")
        code, _ = self.ask("/server/files/directory?force=true&path=" + urllib.parse.quote(path), "DELETE")
        if not 200 <= code <= 299 and code != 404:
            raise Refused(502, "delete %s failed (HTTP %d)" % (path, code))


class Own(Folder):
    """The config of this SBC when its Moonraker is off"""
    name = "folder of this SBC"

    def read(self, names):
        return {n: d for n, d in ((n, self.get(n)) for n in names) if d is not None}


class Bridge:
    """The config of the printer when its Moonraker is off: class Folder there, driven from here"""
    jobs = {}           # id -> [what to do, answer]

    def __init__(self, ip, port):
        self.ip, self.port, self.name = ip, port, "files of the printer (API Server)"

    def ask(self, op, **more):
        if not self.ip:
            raise Refused(502, "the printer is not found on the network")
        job = secrets.token_hex(16)
        self.jobs[job] = [dict(more, op=op), None]
        try:
            code, body = request("http://%s:%d/api/cmd/oc-config" % (self.ip, API_PORT), "POST",
                                 json.dumps({"port": self.port, "job": job}).encode(), {"X-OC-Timeout": "60"}, 65)
            answer = self.jobs[job][1]
        finally:
            del self.jobs[job]
        if answer is None:
            if code == 404:
                raise Refused(502, "the config of the printer needs its API Server 1.33.0 or later: update it on the printer")
            try:
                why = str(json.loads(body).get("stderr") or "").strip()[-200:]
            except (ValueError, AttributeError):
                why = ""
            raise Refused(502, "the API Server of the printer %s" % (("answers: " + (why or "HTTP %d" % code)) if code else "does not answer"))
        if not answer.get("ok"):
            raise Refused(int(answer.get("code") or 502), str(answer.get("error")))
        return answer.get("result")

    def list(self):
        return [p for p in self.ask("list") if safe_rel(p)]

    def read(self, names):
        return {n: base64.b64decode(d) for n, d in self.ask("read", paths=names).items()}

    def get(self, rel):
        return self.read([rel]).get(rel)

    def put(self, rel, data):
        self.ask("put", path=rel, data=base64.b64encode(data).decode())

    def delete(self, rel):
        self.ask("delete", path=rel)

    def drop_backups(self, date=""):
        self.ask("drop_backups", date=date)


def get_all(names, get):
    """{name: bytes}"""
    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(get, names))
    errors = ["%s failed (HTTP %d)" % (n, c) for n, (c, b) in zip(names, answers) if c != 200]
    if errors:
        raise Refused(502, "download " + "; ".join(errors[:5]))
    return {n: b for n, (c, b) in zip(names, answers)}


class Sync:
    def __init__(self, data, port=8791):
        self.data, self.port, self.mode, self.lock = Path(data), port, Mode(), threading.RLock()
        self.started = int(time.time()) ^ os.getpid()     # the page reloads when it changes
        self.version = json.loads((ROOT / "opencreator-plugin.json").read_text())["version"]
        self.sides = {}                                   # side -> {files: path -> bytes, others: paths, source: text}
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

    def moonraker(self, path, method="GET", data=None, timeout=30):
        """The Moonraker of the machine that runs Klipper now"""
        return Moonraker(self.target(), self.set["apikey"]).ask(path, method, data, timeout=timeout)

    def machine(self, side):
        """How the config of soc / sbc is reached now"""
        if side == "soc":
            if self.mode.soc and self.moonraker("/server/info", timeout=5)[0]:
                return Moonraker(self.target(), self.set["apikey"])
            return Bridge(self.mode.printer_ip(), self.port)
        base = (self.set["moonraker"] or OWN).rstrip("/")
        there = Moonraker(base, self.set["apikey"])
        if base == OWN and not there.ask("/server/info", timeout=5)[0] and os.path.isdir(CONFIG):
            return Own(CONFIG)
        return there

    # ---- downloads
    def fetch_repo(self):
        s, agent = self.set, {"User-Agent": "oc-cfg-sync"}
        code, body = request("%s/repos/%s/git/trees/%s?recursive=1" % (GITHUB_API, urllib.parse.quote(s["repo"]),
                                                                      urllib.parse.quote(s["ref"], safe="")), headers=agent, timeout=60)
        try:
            tree = json.loads(body)["tree"] if code == 200 else None
        except (ValueError, KeyError, TypeError):
            tree = None
        if tree is None:
            raise Refused(502, "GitHub file list failed (HTTP %d, %s@%s)%s" % (
                code, s["repo"], s["ref"], ": too many requests, try again later" if code in (403, 429) else ""))
        prefix = s["subdir"].strip("/") + "/"
        names = [e["path"][len(prefix):] for e in tree if e.get("type") == "blob" and e["path"].startswith(prefix)]
        names = [n for n in names if n.endswith(".cfg") and safe_rel(n) and not hidden(n)][:MAX_FILES]
        if not names:
            raise Refused(502, "no .cfg under %s in %s@%s" % (s["subdir"], s["repo"], s["ref"]))
        base = "%s/%s/%s/%s" % (RAW, urllib.parse.quote(s["repo"]), urllib.parse.quote(s["ref"]), urllib.parse.quote(prefix))
        files = get_all(names, lambda n: request(base + urllib.parse.quote(n), headers=agent, timeout=60))
        return {"files": files, "others": [], "source": "%s@%s/%s" % (s["repo"], s["ref"], s["subdir"])}

    def fetch_machine(self, side):
        there = self.machine(side)
        paths = there.list()
        names = [p for p in paths if p.endswith(".cfg") and not hidden(p) and not p.startswith(BACKUP_DIR + "/")][:MAX_FILES]
        return {"files": there.read(names), "others": self.others(paths), "source": there.name}

    @staticmethod
    def others(paths):
        return [p for p in paths if (p.startswith(BACKUP_DIR + "/") and p.endswith(".bak"))
                or (p.endswith(LEFTOVERS) and not hidden(p) and not p.startswith(BACKUP_DIR + "/"))]

    def fetch(self, left, right, cached=False):
        """cached: only what was not downloaded yet"""
        self.mode.check()
        errors = []
        with self.lock:
            for side in (left, right):
                if cached and side in self.sides:
                    continue
                self.sides.pop(side, None)
                try:
                    self.sides[side] = new = self.fetch_repo() if side == "repo" else self.fetch_machine(side)
                    log.info("%s: %d files from %s", SIDES[side], len(new["files"]), new["source"])
                except Refused as e:
                    errors.append("%s: %s" % (SIDES[side], e))
            return self.lists(left, right, "; ".join(errors))

    def lists(self, left, right, error=""):
        none = {"files": {}, "others": [], "source": "-"}
        a, b = self.sides.get(left, none), self.sides.get(right, none)
        others = b["others"]
        return {"ok": not error, "error": error, "mode": self.mode.name(), "left": list(a["files"]), "right": list(b["files"]),
                "source_left": a["source"], "source_right": b["source"],
                "backups": [p for p in others if p.startswith(BACKUP_DIR + "/")],
                "leftovers": [p for p in others if not p.startswith(BACKUP_DIR + "/")]}

    # ---- writes
    def writable(self, side, rel):
        if not safe_rel(rel) or not rel.endswith(".cfg") or rel.startswith(BACKUP_DIR + "/"):
            raise Refused(400, "bad path")
        self.not_printing(side)
        if side not in self.sides:
            raise Refused(409, "run Check diff first")
        return self.machine(side)

    def not_printing(self, side):
        self.mode.check()
        if side == ("soc" if self.mode.soc else "sbc") and self.state()[1] in ("printing", "paused"):
            raise Refused(409, "the printer is printing: the config that Klipper is using is not changed now")

    def backup(self, there, side, rel):
        """Copies the file as it is now. Returns the path of the copy, "" for a new file."""
        now = there.get(rel)
        if now != self.sides[side]["files"].get(rel):
            raise Refused(409, "%s has changed on the %s since the last check (SAVE_CONFIG?): nothing was written, run Check diff again"
                          % (rel, SIDES[side]))
        if now is None:
            return ""
        copy = "%s/%s/%s.bak" % (BACKUP_DIR, time.strftime("%Y%m%d-%H%M%S"), rel)
        there.put(copy, now)
        if copy not in self.sides[side]["others"]:
            self.sides[side]["others"].append(copy)
        return copy

    def save(self, side, rel, data):
        with self.lock:
            there = self.writable(side, rel)
            copy = self.backup(there, side, rel)
            there.put(rel, data)
            self.sides[side]["files"][rel] = data
            log.info("saved %s on the %s%s", rel, SIDES[side], ", backup " + copy if copy else "")
            return {"ok": True, "backup": copy}

    def delete(self, side, rel):
        with self.lock:
            there = self.writable(side, rel)
            copy = self.backup(there, side, rel)
            there.delete(rel)
            self.sides[side]["files"].pop(rel, None)
            log.info("deleted %s on the %s, backup %s", rel, SIDES[side], copy)
            return {"ok": True, "backup": copy}

    def clean(self, side, what, date):
        """Deletes for good: the backups (all, or those of a date), or what the OpenCreator updater left (conflict / mine)"""
        with self.lock:
            there = self.machine(side)
            if what == "backups":
                if date and not re.fullmatch(r"\d{8}-\d{6}", date):
                    raise Refused(400, "bad date")
                there.drop_backups(date)
            elif what in ("conflict", "mine"):
                ends = LEFTOVERS[:1] if what == "conflict" else LEFTOVERS[1:]
                for p in self.others(there.list()):
                    if p.endswith(ends) and not p.startswith(BACKUP_DIR + "/"):
                        there.delete(p)
            else:
                raise Refused(400, "what: backups, conflict or mine")
            others = self.others(there.list())
            if side in self.sides:
                self.sides[side]["others"] = others
            log.info("cleaned on the %s: %s %s", SIDES[side], what, date)
            return {"ok": True, "backups": [p for p in others if p.startswith(BACKUP_DIR + "/")],
                    "leftovers": [p for p in others if not p.startswith(BACKUP_DIR + "/")]}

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

    @staticmethod
    def side(q, name, write=False):
        side = q.get(name)
        if side not in SIDES or (write and side == "repo"):
            raise Refused(400, "bad side")
        return side

    def get(self):
        s, (path, q) = self.sync, self.split()
        text = "text/plain; charset=utf-8"
        rel = q.get("path", "")
        if path in ("/", "/index.html"):
            self.answer((ROOT / "web/index.html").read_bytes(), kind="text/html; charset=utf-8")
        elif path == "/api/list":
            self.answer(s.lists(self.side(q, "left"), self.side(q, "right", True)))
        elif path == "/api/file":
            files = s.sides.get(self.side(q, "side"), {"files": {}})["files"]
            if not safe_rel(rel):
                raise Refused(400, "bad path")
            if rel not in files:
                raise Refused(404, "not downloaded: run Check diff")
            self.answer(files[rel], kind=text)
        elif path == "/api/get":                          # as it is now: backups, conflicts
            if not safe_rel(rel):
                raise Refused(400, "bad path")
            body = s.machine(self.side(q, "side", True)).get(rel)
            if body is None:
                raise Refused(404, "%s is no longer there" % rel)
            self.answer(body, kind=text)
        elif path == "/api/job" and q.get("id") in Bridge.jobs:
            self.answer(Bridge.jobs[q["id"]][0])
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
        job = Bridge.jobs.get(q.get("id")) if path == "/api/job" else None
        if not 0 <= size <= (MAX_BODY if job is None else 16 << 20):
            self.close_connection = True
            raise Refused(413, "request too large")
        body = self.rfile.read(size)
        if job is not None:
            job[1] = json.loads(body)
            self.answer({"ok": True})
        elif path == "/api/fetch":
            self.answer(s.fetch(self.side(q, "left"), self.side(q, "right", True), q.get("cached") == "1"))
        elif path == "/api/save":
            self.answer(s.save(self.side(q, "side", True), q.get("path", ""), body))
        elif path == "/api/delete":
            self.answer(s.delete(self.side(q, "side", True), q.get("path", "")))
        elif path == "/api/clean":
            self.answer(s.clean(self.side(q, "side", True), q.get("what"), q.get("date", "")))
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
    Handler.sync = s = Sync(a.data_dir, a.port)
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
