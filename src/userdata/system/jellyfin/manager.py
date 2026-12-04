#!/usr/bin/env python3
"""Jellyfin for Knulli: on-screen manager (Ports > Jellyfin). Standard library only.

Menu: sync library, server login, options, button setup, updates (GitHub releases), remove.
"""
import collections, glob, hashlib, json, os, re, select, shlex, shutil, subprocess, sys
import tempfile, threading, time, traceback, urllib.error, urllib.request, zipfile

import jellyfin as jf

APP = jf.HERE
CONFIG = os.path.join(APP, "config.ini")
APP_JSON = os.path.join(APP, "app.json")
BACKUPS = os.path.join(APP, "backup")
PORTS = os.path.join(jf.BASE, "ports")
LAUNCHER = os.path.join(PORTS, "Jellyfin.sh")
RESTART_FLAG = os.environ.get("JF_RESTART_FLAG", "/tmp/jf-restart-es")
UPDATE_API = os.environ.get("JF_UPDATE_API", "https://api.github.com")
ALLOW_HTTP = bool(os.environ.get("JF_UPDATE_API"))  # tests only; real updates must be https
UNSET = ("", "CHANGE_ME")
KEEP = {"config.ini", "token.json", "buttons.json", "state.json", "backup"}  # an update never touches these
OURS = {"jellyfin", "Jellyfin.sh", "Jellyfin Sync.sh", "Jellyfin Buttons.sh", "es_systems_jellyfin.cfg"}


# ------------------------------------------------------------------ app info, config file
def app_info():
    try:
        d = json.load(open(APP_JSON))
    except Exception:
        d = {}
    return {"version": d.get("version", "dev"), "repo": d.get("repo", "")}


def ensure_config():
    if not os.path.exists(CONFIG):
        example = os.path.join(APP, "config.ini.example")
        if os.path.exists(example):
            shutil.copyfile(example, CONFIG)
        else:
            open(CONFIG, "w").write("[server]\nurl = http://192.168.1.10:8096\nusername = CHANGE_ME\n"
                                    "password = CHANGE_ME\n")


def set_ini(section, key, value, path=None):
    """Change one setting in config.ini and keep every comment in it."""
    path = path or CONFIG
    lines = open(path, encoding="utf-8").read().split("\n") if os.path.exists(path) else []
    out, sec, done = [], None, False

    def put():
        blanks = []
        while out and out[-1] == "":
            blanks.append(out.pop())
        out.append("%s = %s" % (key, value))
        out.extend(blanks)

    for ln in lines:
        m = re.match(r"\s*\[([^\]]+)\]\s*$", ln)
        if m:
            if sec == section and not done:
                put()
                done = True
            sec = m.group(1)
        elif sec == section and not done and re.match(r"\s*%s\s*[=:]" % re.escape(key), ln, re.I):
            ln, done = "%s = %s" % (key, value), True
        out.append(ln)
    if not done:
        if sec != section:
            while out and out[-1] == "":
                out.pop()
            out += ["", "[%s]" % section]
        put()
    tmp = path + ".new"
    open(tmp, "w", encoding="utf-8").write("\n".join(out))
    os.replace(tmp, path)


def forget_login():
    try:
        os.remove(os.path.join(APP, "token.json"))
    except OSError:
        pass


def server_unset(c):
    s = c["server"] if c.has_section("server") else {}
    return s.get("username", "") in UNSET or s.get("password", "") in UNSET or not s.get("url", "")


def short(x, n=90):
    return str(getattr(x, "reason", x)).replace("\n", " ")[:n]


# ------------------------------------------------------------------ updates (GitHub releases)
def parse_ver(v):
    m = re.match(r"v?(\d+)\.(\d+)\.(\d+)$", (v or "").strip())
    return tuple(int(x) for x in m.groups()) if m else None


def http_open(url, timeout=20):
    if not (url.startswith("https://") or ALLOW_HTTP):
        raise RuntimeError("refusing a non-HTTPS address")
    return urllib.request.urlopen(urllib.request.Request(
        url, headers={"User-Agent": "jellyfin-knulli-updater", "Accept": "application/vnd.github+json"}),
        timeout=timeout)


def latest_release(repo):
    if not re.match(r"^[\w.-]+/[\w.-]+$", repo or "") or "YOUR-USER" in repo:
        raise RuntimeError("update source not set (repo in app.json)")
    with http_open("%s/repos/%s/releases/latest" % (UPDATE_API, repo)) as r:
        rel = json.load(r)
    ver = parse_ver(rel.get("tag_name"))
    if not ver:
        raise RuntimeError("unexpected release tag")
    v = "%d.%d.%d" % ver
    assets = {a.get("name"): a for a in rel.get("assets", [])}
    name = "jellyfin-knulli-v%s.zip" % v
    for a in (assets.get(name), assets.get(name + ".sha256")):
        if a and not (ALLOW_HTTP or a["browser_download_url"].startswith(
                "https://github.com/%s/releases/download/" % repo)):
            raise RuntimeError("release asset is not hosted on this repository")
    return {"version": v, "tuple": ver, "notes": rel.get("body") or "", "zip": assets.get(name),
            "sha": assets.get(name + ".sha256")}


def is_newer(rel):
    cur = parse_ver(app_info()["version"])
    return bool(cur) and rel["tuple"] > cur


def download(url, dest, progress=None, limit=30_000_000):
    h, done = hashlib.sha256(), 0
    with http_open(url, timeout=30) as r, open(dest, "wb") as f:
        total = int(r.headers.get("Content-Length") or 0)
        while True:
            chunk = r.read(65536)
            if not chunk:
                break
            done += len(chunk)
            if done > limit:
                raise RuntimeError("download is too large")
            h.update(chunk)
            f.write(chunk)
            if progress:
                progress(done, total)
    return h.hexdigest()


def map_path(name):
    """Where a file from the release zip goes. Anything else in the zip is ignored."""
    pre = "userdata/system/jellyfin/"
    if name.startswith(pre):
        rel = name[len(pre):]
        return None if not rel or rel.split("/")[0] in KEEP else os.path.join(APP, rel)
    return LAUNCHER if name == "userdata/roms/ports/Jellyfin.sh" else None


def apply_zip(zpath, version, stage):
    """Check a release zip, back up what it replaces, then replace it."""
    plan = []
    with zipfile.ZipFile(zpath) as z:
        infos = [i for i in z.infolist() if not i.is_dir()]
        if len(infos) > 200 or sum(i.file_size for i in infos) > 30_000_000:
            raise RuntimeError("the zip is not what I expected")
        for n, i in enumerate(infos):
            name = i.filename
            if name.startswith("/") or "\\" in name or ".." in name.split("/"):
                raise RuntimeError("unsafe path in zip: %s" % name)
            if (i.external_attr >> 16) & 0o170000 == 0o120000:
                raise RuntimeError("link in zip: %s" % name)
            dest = map_path(name)
            if dest:
                staged = os.path.join(stage, "f%d" % n)
                with z.open(i) as src, open(staged, "wb") as out:
                    shutil.copyfileobj(src, out)
                if dest.endswith(".py"):
                    compile(open(staged, encoding="utf-8").read(), dest, "exec")  # must at least parse
                plan.append((name, staged, dest))
    info = [p for p in plan if p[0].endswith("/app.json")]
    if not info or json.load(open(info[0][1])).get("version") != version:
        raise RuntimeError("zip version does not match the release")
    if not any(p[2].endswith("manager.py") for p in plan) or not any(p[2].endswith("jellyfin.py") for p in plan):
        raise RuntimeError("zip is missing program files")
    cur = app_info()["version"]
    bdir = os.path.join(BACKUPS, cur)
    shutil.rmtree(bdir, ignore_errors=True)
    os.makedirs(bdir)
    manifest = []
    for k, (_, staged, dest) in enumerate(plan):
        if os.path.exists(dest):
            shutil.copyfile(dest, os.path.join(bdir, "b%d" % k))
            manifest.append({"dest": dest, "file": "b%d" % k})
    json.dump(manifest, open(os.path.join(bdir, "manifest.json"), "w"))
    for _, staged, dest in plan:
        os.makedirs(os.path.dirname(dest), exist_ok=True)
        shutil.copyfile(staged, dest + ".new")
        os.chmod(dest + ".new", 0o755 if dest.endswith(".sh") else 0o644)
        os.replace(dest + ".new", dest)
    old = sorted(glob.glob(os.path.join(BACKUPS, "*")), key=os.path.getmtime)[:-2]  # keep two
    for d in old:
        shutil.rmtree(d, ignore_errors=True)


def install_update(rel, progress=None):
    if not rel.get("zip") or not rel.get("sha"):
        raise RuntimeError("the release has no zip + checksum")
    tmp = tempfile.mkdtemp(prefix="jf-update-")
    try:
        zpath = os.path.join(tmp, "update.zip")
        got = download(rel["zip"]["browser_download_url"], zpath, progress)
        with http_open(rel["sha"]["browser_download_url"]) as r:
            want = r.read(4096).decode().split()[0].lower()
        if got != want:
            raise RuntimeError("checksum mismatch - nothing was installed")
        apply_zip(zpath, rel["version"], tmp)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def previous_version():
    dirs = sorted(glob.glob(os.path.join(BACKUPS, "*", "manifest.json")), key=os.path.getmtime)
    return os.path.basename(os.path.dirname(dirs[-1])) if dirs else None


def rollback():
    ver = previous_version()
    if not ver:
        raise RuntimeError("no earlier version saved")
    bdir = os.path.join(BACKUPS, ver)
    for m in json.load(open(os.path.join(bdir, "manifest.json"))):
        shutil.copyfile(os.path.join(bdir, m["file"]), m["dest"] + ".new")
        os.replace(m["dest"] + ".new", m["dest"])
    return ver


# ------------------------------------------------------------------ remove
def _rm(path):
    base = os.path.basename(path)
    if not (base in OURS or base.startswith("jellyfin_")):
        raise RuntimeError("refusing to delete " + path)
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path, ignore_errors=True)
    elif os.path.lexists(path):
        os.remove(path)


def remove_synced():
    """Take Jellyfin out of the menu: synced lists, posters and the menu definition. Keeps the app."""
    for d in glob.glob(os.path.join(jf.BASE, "jellyfin*")):
        b = os.path.basename(d)
        if b == "jellyfin" or b.startswith("jellyfin_"):
            _rm(d)
    for p in (jf.ESCFG, os.path.join(PORTS, "Jellyfin Sync.sh"), os.path.join(PORTS, "Jellyfin Buttons.sh")):
        if os.path.lexists(p):
            _rm(p)


def uninstall_everything(spawn=True):
    """Also remove the app, its settings and the Ports launcher (a moment after we exit)."""
    remove_synced()
    if os.path.basename(APP) != "jellyfin":
        raise RuntimeError("refusing to delete " + APP)
    cmd = "sleep 4; rm -rf %s %s" % (shlex.quote(APP), shlex.quote(LAUNCHER))
    if spawn:
        subprocess.Popen(["sh", "-c", cmd], start_new_session=True, stdin=subprocess.DEVNULL,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    return cmd


def want_es_restart():
    open(RESTART_FLAG, "w").close()


# ------------------------------------------------------------------ gamepad + screen UI
class Pad:
    NAV = {"UP", "DOWN", "LEFT", "RIGHT"}

    def __init__(self):
        self.fds, self.q, self.held = jf.open_inputs(), collections.deque(), {}
        self.refresh()

    def refresh(self):
        self.press, self.release = jf.pad_maps()
        self.q.clear()
        self.held.clear()
        end = time.time() + 0.3
        while time.time() < end:
            ready = select.select(self.fds, [], [], 0.05)[0]
            if not ready:
                break
            for fd in ready:
                jf.read_events(fd)

    def get(self):
        """Next button name (d-pad repeats while held)."""
        while not self.q:
            due = min(self.held.values(), default=None)
            wait = 0.5 if due is None else max(0.0, due - time.time())
            for fd in select.select(self.fds, [], [], wait)[0]:
                evs = jf.read_events(fd)
                if evs is None:
                    self.fds.remove(fd)
                    continue
                for t, code, val in evs:
                    if val == 0:
                        for n in self.release.get((t, code, 0), []):
                            self.held.pop(n, None)
                    name = self.press.get((t, code, val))
                    if name:
                        self.q.append(name)
                        if name in self.NAV:
                            self.held[name] = time.time() + 0.45
            for n, d in list(self.held.items()):
                if time.time() >= d:
                    self.q.append(n)
                    self.held[n] = time.time() + 0.12
        return self.q.popleft()


LAYERS = {"abc": ["1234567890", "qwertyuiop", "asdfghjkl-", "zxcvbnm._@"],
          "ABC": ["1234567890", "QWERTYUIOP", "ASDFGHJKL-", "ZXCVBNM._@"],
          "#+=": ["!@#$%^&*()", "-_=+[]{}\\|", ";:'\",<>/?`", "~.:/@_-+=#"]}
NEXT = {"abc": "ABC", "ABC": "#+=", "#+=": "abc"}
# (title, config section, [(label, {key: value}), ...], index used when the file has no matching value)
OPTIONS = [
    ("Menu layout", "library", [("One entry, folders", {"layout": "folders"}),
                                ("Entry per library", {"layout": "systems"})], 0),
    ("Live TV in menu", "library", [("Yes", {"live_tv": "yes"}), ("No", {"live_tv": "no"})], 0),
    ("Live TV quality", "playback", [("Fast 320px", {"live_width": "320", "live_kbps": "600"}),
                                     ("Balanced 480px", {"live_width": "480", "live_kbps": "1000"}),
                                     ("Sharp 640px", {"live_width": "640", "live_kbps": "1500"})], 1),
    ("Resume playback", "playback", [("Ask me", {"resume": "ask"}), ("Always", {"resume": "auto"}),
                                     ("Never", {"resume": "no"})], 0),
    ("Check for updates", "update", [("At start", {"check": "yes"}), ("Never", {"check": "no"})], 0),
]


class UI:
    def __init__(self, scr, pad):
        self.scr, self.pad = scr, pad
        self.rc, self.update_info, self.restart_es = 0, None, False

    # ---- drawing
    def show(self, lines):
        self.scr.say("\n".join(lines), 3600000)

    def busy(self, text):
        self.show(text.split("\n"))

    def message(self, text, footer="A ok"):
        self.show(text.split("\n") + ["", footer])
        while self.pad.get() not in ("A", "B", "START"):
            pass

    def confirm(self, text, footer="A yes     B no"):
        self.show(text.split("\n") + ["", footer])
        while True:
            b = self.pad.get()
            if b in ("A", "START"):
                return True
            if b == "B":
                return False

    def choose(self, title, items, start=0, footer="UP/DOWN move   A select   B back"):
        i, n, view = min(start, len(items) - 1), len(items), 8
        while True:
            top = max(0, min(i - view // 2, n - view))
            lines = [title, "-" * 26]
            lines += [("> " if top + k == i else "   ") + lab[:30] for k, lab in enumerate(items[top:top + view])]
            self.show(lines + ["-" * 26, footer])
            b = self.pad.get()
            if b == "UP":
                i = (i - 1) % n
            elif b == "DOWN":
                i = (i + 1) % n
            elif b in ("A", "START"):
                return i
            elif b == "B":
                return None

    def keyboard(self, label, text="", secret=False, quick=()):
        """Type with the d-pad. A type, B delete, X shift, Y space, START done, SELECT cancel."""
        layer, r, c, reveal = "abc", 0, 0, not secret
        while True:
            grid = [[(ch, ("ins", ch)) for ch in row] for row in LAYERS[layer]]
            if quick:
                grid.append([(q, ("ins", q)) for q in quick])
            grid.append([(NEXT[layer], ("layer", "")), ("Space", ("ins", " ")), ("Del", ("del", "")),
                         ("Clear", ("clear", "")), ("OK", ("ok", ""))])
            r, c = min(r, len(grid) - 1), min(c, len(grid[min(r, len(grid) - 1)]) - 1)
            shown = text if reveal else "*" * len(text)
            lines = [label, "> " + ("..." + shown[-24:] if len(shown) > 27 else shown) + "_"]
            for ri, row in enumerate(grid):
                lines.append("".join(("[%s]" if (ri, ci) == (r, c) else " %s ") % lab
                                     for ci, (lab, _) in enumerate(row)))
            lines.append("A type  B del  X shift  START ok")
            self.show(lines)
            b = self.pad.get()
            if b in ("UP", "DOWN"):
                old = len(grid[r])
                r = (r + (1 if b == "DOWN" else -1)) % len(grid)
                c = min(len(grid[r]) - 1, c * len(grid[r]) // old)
            elif b in ("LEFT", "RIGHT"):
                c = (c + (1 if b == "RIGHT" else -1)) % len(grid[r])
            elif b == "A":
                kind, val = grid[r][c][1]
                if kind == "ins":
                    text += val
                elif kind == "del":
                    text = text[:-1]
                elif kind == "clear":
                    text = ""
                elif kind == "layer":
                    layer = NEXT[layer]
                elif kind == "ok":
                    return text
            elif b == "B":
                text = text[:-1]
            elif b == "X":
                layer = NEXT[layer]
            elif b == "Y":
                text += " "
            elif b == "START":
                return text
            elif b == "SELECT":
                return None
            elif b in ("L1", "R1"):
                reveal = not reveal

    # ---- server settings
    def server_menu(self):
        idx = 0
        while True:
            c = jf.load_cfg()
            s = c["server"] if c.has_section("server") else {}
            url, user, pw = s.get("url", ""), s.get("username", ""), s.get("password", "")
            i = self.choose("Server settings", [
                "URL: " + (url or "-"), "User: " + ("-" if user in UNSET else user),
                "Password: " + ("-" if pw in UNSET else "*" * min(len(pw), 10)),
                "Test connection", "Back"], start=idx)
            if i is None or i == 4:
                return
            idx = i
            if i == 3:
                self.test_connection()
                continue
            label, key, cur, secret, quick = (
                ("Server address", "url", url, False, ("http://", "https://", ":8096", "192.168.")),
                ("Username", "username", "" if user in UNSET else user, False, ()),
                ("Password", "password", "" if pw in UNSET else pw, True, ()))[i]
            v = self.keyboard(label, cur, secret, quick)
            if v is not None and v.strip() != cur:
                set_ini("server", key, v.strip())
                forget_login()

    def test_connection(self):
        c = jf.load_cfg()
        base = c.get("server", "url", fallback="").strip().rstrip("/")
        self.busy("Connecting to\n%s ..." % base)
        try:
            with urllib.request.urlopen(base + "/System/Info/Public", timeout=10) as r:
                info = json.load(r)
            forget_login()
            jf.Api(c)  # logs in
            self.message("Connected!\n%s\nJellyfin %s\nLogged in as %s" % (
                info.get("ServerName", "server"), info.get("Version", "?"), c.get("server", "username")))
        except urllib.error.HTTPError as e:
            self.message("Wrong username or password" if e.code in (400, 401, 403)
                         else "Server answered HTTP %d" % e.code)
        except Exception as e:
            self.message("Can't reach the server.\n%s\n\nCheck the address and wifi." % short(e))

    # ---- sync
    def sync(self):
        c = jf.load_cfg()
        if server_unset(c):
            self.message("Enter your server address,\nusername and password first.")
            return self.server_menu()
        jf.SCREEN = self.scr  # sync progress is written to the screen
        try:
            jf._sync(c)
        except urllib.error.HTTPError as e:
            self.message("Sync failed: HTTP %d\n%s" % (e.code, "Check the username/password."
                                                         if e.code in (401, 403) else ""))
            return
        except Exception as e:
            traceback.print_exc()
            self.message("Sync failed.\n%s" % short(e))
            return
        finally:
            jf.SCREEN = None
        self.restart_es = True
        self.message("Sync finished.\nThe menu reloads when you leave\nthis app.\n\n"
                     "Flat list? Set Show Folders to\nAlways in EmulationStation's\nView customization.")

    # ---- options
    def options(self):
        idx = 0
        while True:
            c = jf.load_cfg()
            cur = []
            for _, sec, choices, default in OPTIONS:
                hit = [k for k, (_, kv) in enumerate(choices)
                       if all(c.get(sec, key, fallback=None) == v for key, v in kv.items())]
                cur.append(hit[0] if hit else default)
            i = self.choose("Options", ["%s: %s" % (t, o[cur[k]][0]) for k, (t, _, o, _) in enumerate(OPTIONS)]
                            + ["Back"], start=idx, footer="A change   B back")
            if i is None or i == len(OPTIONS):
                return
            idx = i
            title, sec, choices, _ = OPTIONS[i]
            for key, v in choices[(cur[i] + 1) % len(choices)][1].items():
                set_ini(sec, key, v)

    # ---- updates
    def start_update_check(self):
        c = jf.load_cfg()
        if c.get("update", "check", fallback="yes") == "no" or not app_info()["repo"]:
            return

        def work():
            try:
                rel = latest_release(app_info()["repo"])
                self.update_info = rel if is_newer(rel) else None
            except Exception:
                pass
        threading.Thread(target=work, daemon=True).start()

    def updates(self):
        idx = 0
        while True:
            prev = previous_version()
            items = ["Check for updates now", "About"] + (["Restore version %s" % prev] if prev else []) + ["Back"]
            i = self.choose("Updates", items, start=idx)
            if i is None or items[i] == "Back":
                return
            idx = i
            if i == 0:
                self.check_now()
            elif i == 1:
                a = app_info()
                self.message("Jellyfin for Knulli\nversion %s\n%s\n\nUpdates come from the project's\nGitHub releases." % (
                    a["version"], a["repo"] or "(no update source set)"))
            elif self.confirm("Go back to version %s?" % prev):
                try:
                    rollback()
                except Exception as e:
                    self.message("Could not restore.\n%s" % short(e))
                    continue
                self.rc = 10
                self.message("Restored version %s.\nRestarting the app..." % prev)
                return

    def check_now(self):
        self.busy("Checking GitHub ...")
        try:
            rel = latest_release(app_info()["repo"])
        except Exception as e:
            self.message("Could not check.\n%s" % short(e))
            return
        if not is_newer(rel):
            self.update_info = None
            self.message("You are up to date.\nVersion %s" % app_info()["version"])
            return
        self.update_info = rel
        notes = "\n".join([ln for ln in rel["notes"].splitlines() if ln.strip()][:5])
        if not self.confirm("Version %s is available\n(you have %s)\n\n%s" % (
                rel["version"], app_info()["version"], notes[:300]), "A install    B later"):
            return

        def progress(done, total):
            self.busy("Downloading update ...\n%d%%" % (100 * done // total if total else 0))
        try:
            install_update(rel, progress)
        except Exception as e:
            self.message("Update failed. Nothing was\nchanged.\n%s" % short(e))
            return
        self.rc = 10
        self.message("Updated to version %s.\nRestarting the app..." % rel["version"])

    # ---- remove
    def remove(self):
        i = self.choose("Remove Jellyfin", ["Remove from menu", "Uninstall everything", "Back"])
        if i == 0 and self.confirm("Remove the Jellyfin menu\nentry and all synced files?\n(The app and your login stay.)"):
            remove_synced()
            self.restart_es = True
            self.message("Removed from the menu.\nRun Sync library to bring\nit back.")
        elif i == 1 and self.confirm("Uninstall Jellyfin completely?\nMenu entry, files, settings and\nthis app are deleted."):
            try:
                uninstall_everything()
            except Exception as e:
                self.message("Could not uninstall.\n%s" % short(e))
                return
            self.restart_es = True
            self.rc = -1
            self.message("Jellyfin was uninstalled.\nThe menu reloads now.")

    # ---- main menu
    def run(self):
        if not os.path.exists(jf.PAD_FILE):
            self.message("Welcome!\nFirst I need to learn your\nbuttons. Press each one when\nasked.")
            jf.buttons(scr=self.scr)
            self.pad.refresh()
        if server_unset(jf.load_cfg()):
            self.message("Next: your Jellyfin server\naddress and login.")
            self.server_menu()
        self.start_update_check()
        idx = 0
        while True:
            up = self.update_info
            items = ["Sync library", "Server settings", "Options", "Button setup",
                     "Updates" + ("  (new: v%s)" % up["version"] if up else ""), "Remove Jellyfin", "Exit"]
            i = self.choose("Jellyfin  v%s" % app_info()["version"], items, start=idx,
                            footer="UP/DOWN move   A select   B exit")
            if i is None or i == 6:
                break
            idx = i
            [self.sync, self.server_menu, self.options, self.buttons, self.updates, self.remove][i]()
            if self.rc:
                break
        return 0 if self.rc == -1 else self.rc

    def buttons(self):
        jf.buttons(scr=self.scr)
        self.pad.refresh()


def main():
    ensure_config()
    c = jf.load_cfg()
    try:
        scr = jf.Screen(c)
    except Exception as e:
        print("could not open the screen:", e)
        return 1
    ui = UI(scr, Pad())
    rc = 0
    try:
        rc = ui.run()
    except Exception as e:
        traceback.print_exc()
        try:
            ui.message("Something went wrong.\n%s\n\nDetails: manager.log" % short(e))
        except Exception:
            pass
        rc = 1
    finally:
        if ui.restart_es:
            want_es_restart()
        scr.close()
    return rc


if __name__ == "__main__":
    sys.exit(main())
