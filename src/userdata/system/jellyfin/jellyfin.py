#!/usr/bin/env python3
"""Jellyfin client for Knulli (Anbernic RG35XX-H). Standard library only.

  jellyfin.py sync         build a "Jellyfin" system in EmulationStation
  jellyfin.py play FILE    stream one item with mpv (called by play.sh)
  jellyfin.py buttons      one-time button setup (so controls match your labels)
"""
import configparser, glob, json, os, re, select, shlex, shutil, socket, struct
import subprocess, sys, threading, time, traceback, urllib.error, urllib.parse, urllib.request, uuid
from concurrent.futures import ThreadPoolExecutor, TimeoutError as FutTimeout, as_completed
from xml.sax.saxutils import escape

HERE = os.path.dirname(os.path.abspath(__file__))
BASE = os.environ.get("JF_ROMS", "/userdata/roms")  # each Jellyfin library becomes /userdata/roms/jellyfin_<name>
ESCFG = os.environ.get("JF_ESCFG", "/userdata/system/configs/emulationstation/es_systems_jellyfin.cfg")
INPUTS = os.environ.get("JF_INPUT_GLOB", "/dev/input/event*")
SOCK = "/tmp/jf-mpv.sock"
TICKS = 10_000_000

EV = "llHHi"
SZ = struct.calcsize(EV)


SCREEN = None  # set while `sync --screen` shows progress on the handheld
STATE = os.path.join(HERE, "state.json")


def log(*a):
    line = " ".join(str(x) for x in a)
    print(time.strftime("%H:%M:%S"), line, flush=True)
    if SCREEN:
        SCREEN.say("Jellyfin sync\n\n" + line)


def state_get(k, d=None):
    try:
        return json.load(open(STATE)).get(k, d)
    except Exception:
        return d


def state_set(**kw):
    try:
        data = json.load(open(STATE))
    except Exception:
        data = {}
    data.update(kw)
    try:
        json.dump(data, open(STATE, "w"))
    except Exception:
        pass


def load_cfg():
    c = configparser.ConfigParser(interpolation=None)
    if not c.read(os.path.join(HERE, "config.ini")):
        raise SystemExit("config.ini not found next to jellyfin.py")
    return c


# ---------------------------------------------------------------- Jellyfin API
class Api:
    def __init__(self, c):
        s = c["server"]
        self.base = s["url"].strip().rstrip("/")
        self.user, self.pw = s["username"], s.get("password", "")
        self.dev = "knulli-%x" % uuid.getnode()
        self.tok = self.uid = None
        self.tf = os.path.join(HERE, "token.json")
        try:
            d = json.load(open(self.tf))
            if d["base"] == self.base and d["user"] == self.user:
                self.tok, self.uid = d["token"], d["uid"]
        except Exception:
            pass
        if not self.tok:
            self.login()

    def hdr(self):
        h = 'MediaBrowser Client="Knulli", Device="RG35XX-H", DeviceId="%s", Version="1.0"' % self.dev
        if self.tok:
            h += ', Token="%s"' % self.tok
        return {"Authorization": h, "Content-Type": "application/json"}

    def req(self, path, data=None, raw=False, retry=True, timeout=30):
        r = urllib.request.Request(self.base + path, headers=self.hdr(),
                                   data=None if data is None else json.dumps(data).encode())
        try:
            with urllib.request.urlopen(r, timeout=timeout) as f:
                b = f.read()
        except urllib.error.HTTPError as e:
            if e.code == 401 and retry and self.tok:  # token revoked/expired
                self.login()
                return self.req(path, data, raw, False, timeout)
            raise
        return b if raw else (json.loads(b) if b else None)

    def qkey(self, probe):
        """Query-parameter name that carries the token in stream URLs (Jellyfin 12: ApiKey; older: api_key)."""
        for name in ("ApiKey", "api_key"):
            try:
                urllib.request.urlopen("%s%s%s%s=%s" % (self.base, probe, "&" if "?" in probe else "?",
                                                        name, self.tok), timeout=10).close()
                return name
            except Exception as e:
                log("token as", name, "-> HTTP", getattr(e, "code", e))
        return "ApiKey"

    def auth_key(self, probe):
        """Cached: which query parameter this server takes for the token."""
        k = state_get("key_" + self.base)
        if not k:
            k = self.qkey(probe)
            state_set(**{"key_" + self.base: k})
        return k

    def login(self):
        self.tok = None
        r = self.req("/Users/AuthenticateByName", {"Username": self.user, "Pw": self.pw}, retry=False)
        self.tok, self.uid = r["AccessToken"], r["User"]["Id"]
        json.dump({"base": self.base, "user": self.user, "token": self.tok, "uid": self.uid},
                  open(self.tf, "w"))
        os.chmod(self.tf, 0o600)


# ------------------------------------------------------------------------ sync
def safe(s):
    return re.sub(r"""[\\/:*?"<>|'\x00-\x1f]""", "", s).strip(" .")[:120] or "untitled"


def either(api, new, old):
    """Try the current API path, fall back to the pre-10.9 one."""
    try:
        return api.req(new)
    except urllib.error.HTTPError as e:
        log("HTTP", e.code, "on", new.split("?")[0], "- trying", old.split("?")[0])
        return api.req(old)


def fetch(api, parent, types="Movie,Episode,Video,MusicVideo"):
    start, out = 0, []
    while True:
        p = {"ParentId": parent, "Recursive": "true", "SortBy": "SortName", "StartIndex": start, "Limit": 300,
             "Fields": "Overview,Genres,ProductionYear,CommunityRating,PremiereDate,SeriesName,"
                       "SeriesId,SeriesPrimaryImageTag,ParentIndexNumber,IndexNumber"}
        if types:
            p["IncludeItemTypes"] = types
        q = urllib.parse.urlencode(p)
        r = either(api, "/Items?%s&userId=%s" % (q, api.uid), "/Users/%s/Items?%s" % (api.uid, q))
        out += r["Items"]
        start += len(r["Items"])
        if not r["Items"] or start >= r["TotalRecordCount"]:
            if not out and types:  # nothing of those types: show what IS in there
                kinds = {}
                for i in fetch(api, parent, ""):
                    kinds[i.get("Type")] = kinds.get(i.get("Type"), 0) + 1
                log("  no playable items; library actually holds:", kinds or "nothing")
            return out


def tag(k, v):
    v = re.sub("[\x00-\x08\x0b\x0c\x0e-\x1f\ufffe\uffff]", "", str(v)) if v else ""
    return "<%s>%s</%s>" % (k, escape(v), k) if v else ""


def fetch_posters(api, jobs, budget):
    """jobs = [(system dir, item id)]. Parallel download; stops after `budget` seconds (rest next sync)."""
    jobs = [j for j in set(jobs) if not os.path.exists(os.path.join(j[0], "images", j[1] + ".jpg"))]
    if not jobs:
        return
    log("downloading", len(jobs), "images (up to %ds)" % budget)

    def one(job):
        p = os.path.join(job[0], "images", job[1] + ".jpg")
        try:
            data = api.req("/Items/%s/Images/Primary?maxWidth=320&quality=75&format=Jpg" % job[1],
                           raw=True, timeout=10)
            with open(p + ".part", "wb") as f:
                f.write(data)
            os.replace(p + ".part", p)
        except Exception:
            pass

    ex = ThreadPoolExecutor(6)
    done = 0
    try:
        for _ in as_completed([ex.submit(one, j) for j in jobs], timeout=budget):
            done += 1
            if done % 100 == 0:
                log("  images", done)
    except FutTimeout:
        log("  time budget reached; remaining images download on the next sync")
    ex.shutdown(wait=False, cancel_futures=True)


def write_list(sy):
    def have(iid):
        return "./images/%s.jpg" % iid if iid and os.path.exists(os.path.join(sy["dir"], "images", iid + ".jpg")) else None
    out = ['<?xml version="1.0" encoding="UTF-8"?>', "<gameList>"]
    for d, (n, iid, o) in sorted(sy["folders"].items()):
        out.append("<folder>%s%s%s%s</folder>" % (tag("path", "./" + d), tag("name", n), tag("desc", o),
                                                 tag("image", have(iid))))
    for e in sy["items"]:
        out.append("<game>%s%s%s%s%s%s%s</game>" % (tag("path", "./" + e["rel"]), tag("name", e["name"]),
                                                   tag("desc", e["desc"]), tag("image", have(e["img"])),
                                                   tag("rating", e["rating"]), tag("releasedate", e["date"]),
                                                   tag("genre", e["genre"])))
    out.append("</gameList>")
    open(os.path.join(sy["dir"], "gamelist.xml"), "w", encoding="utf-8").write("\n".join(out))


def migrate_launchers():
    """Older versions put 'Jellyfin Sync' and 'Jellyfin Buttons' in Ports; the Jellyfin app replaces them."""
    ports = os.path.join(BASE, "ports")
    if os.path.exists(os.path.join(ports, "Jellyfin.sh")):
        for fn in ("Jellyfin Sync.sh", "Jellyfin Buttons.sh"):
            try:
                os.remove(os.path.join(ports, fn))
            except OSError:
                pass


def sync(screen=False):
    global SCREEN
    c = load_cfg()
    if screen:
        try:
            SCREEN = Screen(c)
        except Exception as e:
            print("no on-screen progress:", e)
    try:
        _sync(c)
    finally:
        if SCREEN:
            SCREEN.close()


def _sync(c):
    api = Api(c)
    want = [x.strip() for x in c.get("library", "include", fallback="movies,tvshows,homevideos,mixed").split(",")]
    layout = c.get("library", "layout", fallback="folders").strip().lower()  # folders | systems
    systems = []

    def new_system(slug, full):
        slug = re.sub(r"[^a-z0-9]", "", slug.lower())
        base, n = slug, 1
        while any(s["name"] == ("jellyfin_" + slug if slug else "jellyfin") for s in systems):
            n += 1
            slug = "%s%d" % (base or "lib", n)
        name = "jellyfin_" + slug if slug else "jellyfin"
        sy = {"name": name, "full": full, "dir": os.path.join(BASE, name), "items": [], "folders": {}, "used": set()}
        systems.append(sy)
        return sy

    def section(name):
        """Where a library goes: a folder inside the one Jellyfin menu entry, or its own menu entry."""
        if layout == "systems":
            return new_system(name, "Jellyfin " + name), ""
        return (systems[0] if systems else new_system("", "Jellyfin")), safe(name)

    def close(sy, prefix, name, desc):
        if prefix:
            sy["folders"][prefix] = (name, None, desc)

    def add(sy, folder, fn, content, name, desc, img, rating=None, date=None, genre=None):
        rel = "%s%s.strm" % (folder + "/" if folder else "", fn)
        if rel in sy["used"]:
            rel = "%s%s [%s].strm" % (folder + "/" if folder else "", fn, content[-6:])
        sy["used"].add(rel)
        sy["items"].append(dict(rel=rel, content=content, name=name, desc=desc, img=img,
                                rating=rating, date=date, genre=genre))

    views = either(api, "/UserViews?userId=%s" % api.uid, "/Users/%s/Views" % api.uid)["Items"]
    log("server libraries:", ", ".join("%s (%s)" % (v["Name"], v.get("CollectionType") or "mixed") for v in views))
    for v in views:
        if (v.get("CollectionType") or "mixed") not in want:
            continue
        items = fetch(api, v["Id"])
        log("library", v["Name"], len(items), "items")
        if not items:
            continue
        sy, prefix = section(v["Name"])
        for it in items:
            t, y, iid = it["Name"], it.get("ProductionYear"), it["Id"]
            if it["Type"] == "Episode":
                show = it.get("SeriesName") or "Unknown"
                code = "S%02dE%02d" % (it.get("ParentIndexNumber") or 0, it.get("IndexNumber") or 0)
                fn, name = safe("%s - %s - %s" % (show, code, t)), "%s - %s %s" % (show, code, t)
            else:
                fn, name = safe(t) + (" (%s)" % y if y else ""), t
            pd = (it.get("PremiereDate") or "")[:10].replace("-", "")
            add(sy, prefix, fn, iid, name, it.get("Overview"), iid if "Primary" in it.get("ImageTags", {}) else None,
                round(it["CommunityRating"] / 10, 2) if it.get("CommunityRating") else None,
                (pd + "T000000") if len(pd) == 8 else ("%s0101T000000" % y if y else None),
                ", ".join(it.get("Genres", [])[:2]))
        close(sy, prefix, v["Name"], "%d items" % len(items))
    if c.getboolean("library", "live_tv", fallback=True):
        try:
            chans, start = [], 0
            while True:
                r = api.req("/LiveTv/Channels?userId=%s&addCurrentProgram=false&startIndex=%d&limit=500"
                            % (api.uid, start))
                chans += r["Items"]
                start += len(r["Items"])
                if not r["Items"] or start >= r["TotalRecordCount"]:
                    break
            log("Live TV:", len(chans), "channels")
            favs = [ch for ch in chans if (ch.get("UserData") or {}).get("IsFavorite")]
            for label, group in (("Live TV", chans), ("Favorites", favs)):
                if not group:
                    continue
                sy, prefix = section(label)
                for ch in group:
                    add(sy, prefix, safe(ch["Name"]), "live:" + ch["Id"], ch["Name"],
                        ("Channel %s" % ch["Number"]) if ch.get("Number") else "Live channel",
                        ch["Id"] if "Primary" in ch.get("ImageTags", {}) else None)
                close(sy, prefix, label, "%d channels" % len(group))
        except urllib.error.HTTPError as e:
            log("Live TV unavailable: HTTP", e.code)

    # write everything
    keep = {sy["dir"] for sy in systems}
    ours = [d for d in glob.glob(os.path.join(BASE, "jellyfin*"))
            if os.path.basename(d) == "jellyfin" or os.path.basename(d).startswith("jellyfin_")]
    for d in ours:  # drop last sync's entries, keep the image cache
        if d not in keep:
            shutil.rmtree(d, ignore_errors=True)
            continue
        for e in os.listdir(d):
            if e != "images":
                pth = os.path.join(d, e)
                shutil.rmtree(pth) if os.path.isdir(pth) else os.remove(pth)
    jobs = []
    for sy in systems:
        os.makedirs(os.path.join(sy["dir"], "images"), exist_ok=True)
        for e in sy["items"]:
            os.makedirs(os.path.dirname(os.path.join(sy["dir"], e["rel"])), exist_ok=True)
            open(os.path.join(sy["dir"], e["rel"]), "w").write(e["content"])
            if e["img"]:
                jobs.append((sy["dir"], e["img"]))
        write_list(sy)
    os.makedirs(os.path.dirname(ESCFG), exist_ok=True)
    cfg = ['<?xml version="1.0" encoding="UTF-8"?>', "<systemList>"]
    for sy in systems:
        cfg.append("""  <system>
    <name>%s</name>
    <fullname>%s</fullname>
    <manufacturer>Jellyfin</manufacturer>
    <release>2018</release>
    <hardware>other</hardware>
    <path>%s</path>
    <extension>.strm .STRM</extension>
    <command>bash /userdata/system/jellyfin/play.sh %%ROM%%</command>
    <platform>pc</platform>
    <emulators>
      <emulator name="jellyfin">
        <cores>
          <core>mpv</core>
        </cores>
      </emulator>
    </emulators>
  </system>""" % (sy["name"], escape(sy["full"]), escape(sy["dir"])))
    cfg.append("</systemList>")
    open(ESCFG, "w", encoding="utf-8").write("\n".join(cfg))
    migrate_launchers()
    for sy in systems:
        log("menu entry: %s (%d titles)" % (sy["full"], len(sy["items"])))
        for d, (n, _, o) in sorted(sy["folders"].items()):
            log("   folder: %s - %s" % (n, o))
    fetch_posters(api, jobs, c.getint("library", "image_seconds", fallback=150))
    for sy in systems:
        write_list(sy)
    log("done. Restart EmulationStation to load the menu (knulli-es-swissknife --restart).")


# ------------------------------------------------------------------------ play
def open_inputs():
    fds = []
    for p in glob.glob(INPUTS):
        try:
            fds.append(os.open(p, os.O_RDONLY | os.O_NONBLOCK))
        except OSError:
            pass
    return fds


def read_events(fd):
    """[(type, code, value)], [] if nothing yet, None if the device is gone."""
    try:
        data = os.read(fd, SZ * 64)
    except BlockingIOError:
        return []
    except OSError:
        return None
    if not data:
        return None
    return [struct.unpack_from(EV, data, o)[2:] for o in range(0, len(data) - SZ + 1, SZ)]


class Ipc:
    """Tiny mpv JSON-IPC client (safe to use from two threads)."""
    def __init__(self):
        self.s, self.n, self.lock = None, 0, threading.Lock()

    def cmd(self, *cmd):
        with self.lock:
            try:
                if not self.s:
                    self.s = socket.socket(socket.AF_UNIX)
                    self.s.settimeout(1.0)
                    self.s.connect(SOCK)
                self.n += 1
                self.s.sendall((json.dumps({"command": list(cmd), "request_id": self.n}) + "\n").encode())
                buf = b""
                while True:
                    chunk = self.s.recv(65536)
                    if not chunk:
                        raise OSError("mpv closed the socket")
                    buf += chunk
                    for line in buf.split(b"\n"):
                        try:
                            d = json.loads(line)
                        except ValueError:
                            continue
                        if d.get("request_id") == self.n:
                            return d
            except Exception:
                if self.s:
                    self.s.close()
                self.s = None
                return None

    def call(self, *cmd):
        r = self.cmd(*cmd)
        return r.get("data") if r else None

    def wait(self, timeout=15):
        end = time.time() + timeout
        while time.time() < end:
            if self.cmd("get_property", "idle-active") is not None:
                return True
            time.sleep(0.2)
        return False


def pick_vo(mpv, want):
    """This device's mpv has no `drm` output; ask it what it does have (cached)."""
    sig = "vo_%s_%d" % (mpv, os.path.getmtime(mpv))
    have = state_get(sig)
    if not have:
        try:
            r = subprocess.run([mpv, "--vo=help"], capture_output=True, text=True, timeout=15)
            have = sorted(set(re.findall(r"^\s+([\w-]+)\s", r.stdout + r.stderr, re.M)))
        except Exception:
            have = []
        if have:
            state_set(**{sig: have})
    if want != "auto" and (not have or want in have):
        return want
    return next((v for v in ("sdl", "drm", "gpu") if v in have), "sdl")


def start_mpv(c, idle, extra=()):
    """Start mpv with no file: a screen we can write messages on and load a stream into."""
    mpv = shutil.which("mpv")
    if not mpv:
        raise SystemExit("mpv not found on this system (see README)")
    conf = os.path.join(HERE, "input.conf")
    open(conf, "w").write(INPUT_CONF)
    vo = pick_vo(mpv, c.get("playback", "vo", fallback="auto"))
    log("video output:", vo)
    args = [mpv, "--fs", "--no-terminal", "--idle=" + idle, "--force-window=yes", "--input-ipc-server=" + SOCK,
            "--input-conf=" + conf, "--osd-level=1", "--osd-font-size=30",
            "--log-file=" + os.path.join(HERE, "mpv.log"), "--hwdec=no", "--framedrop=vo", "--cache=yes",
            "--audio-channels=stereo", "--vo=" + vo] + list(extra)
    if os.path.exists(SOCK):
        os.remove(SOCK)
    return subprocess.Popen(args)


class Screen:
    """A bare mpv window for messages (sync progress, button setup)."""
    def __init__(self, c):
        self.ipc, self.proc = Ipc(), start_mpv(c, "yes")
        if not self.ipc.wait(15):
            self.proc.kill()
            raise RuntimeError("could not open the player window")

    def say(self, text, ms=600000):
        self.ipc.call("show-text", text, ms)

    def close(self):
        self.ipc.cmd("quit")
        try:
            self.proc.wait(5)
        except Exception:
            self.proc.kill()


def check_stream(url):
    """Log what the server answers, so a refusal is visible in run.log."""
    try:
        with urllib.request.urlopen(url, timeout=15) as r:
            log("stream check: HTTP", r.status, r.read(40))
    except urllib.error.HTTPError as e:
        log("stream check: HTTP", e.code, e.read(300))
    except Exception as e:
        log("stream check:", e)


def pick(streams, typ, lang):
    for s in streams:
        if lang and s.get("Type") == typ and (s.get("Language") or "").lower() == lang.lower():
            return s["Index"]


INPUT_CONF = """RIGHT osd-msg-bar seek 10
LEFT osd-msg-bar seek -10
F3 osd-msg-bar seek 30
F4 osd-msg-bar seek -30
UP osd-msg-bar seek 60
DOWN osd-msg-bar seek -60
PGUP osd-msg-bar seek 300
PGDWN osd-msg-bar seek -300
v osd-msg cycle sub
a osd-msg cycle audio
F1 osd-msg-bar add volume 5
F2 osd-msg-bar add volume -5
q quit
"""

# Physical button -> input event(s) [type, code, value]. Run the button setup once to match your device exactly.
PAD_FILE = os.path.join(HERE, "buttons.json")
PAD_ORDER = ["A", "B", "X", "Y", "L1", "R1", "L2", "R2", "SELECT", "START", "UP", "DOWN", "LEFT", "RIGHT"]
DEFAULT_PAD = {"A": [[1, 305, 1]], "B": [[1, 304, 1]], "X": [[1, 307, 1]], "Y": [[1, 308, 1]],
               "L1": [[1, 310, 1]], "R1": [[1, 311, 1]], "L2": [[1, 312, 1]], "R2": [[1, 313, 1]],
               "SELECT": [[1, 314, 1]], "START": [[1, 315, 1]],
               "UP": [[1, 544, 1], [3, 17, -1]], "DOWN": [[1, 545, 1], [3, 17, 1]],
               "LEFT": [[1, 546, 1], [3, 16, -1]], "RIGHT": [[1, 547, 1], [3, 16, 1]]}
REPEAT = {"LEFT", "RIGHT", "L2", "R2"}  # keep going while held


def pad_maps():
    try:
        pad = json.load(open(PAD_FILE))
    except Exception:
        pad = DEFAULT_PAD
    press, release = {}, {}
    for name, sigs in pad.items():
        for t, c, v in sigs:
            press[(t, c, v)] = name
            release.setdefault((t, c, 0), []).append(name)
    return press, release


def hms(sec):
    sec = int(sec or 0)
    h, m, s = sec // 3600, sec % 3600 // 60, sec % 60
    return "%d:%02d:%02d" % (h, m, s) if h else "%d:%02d" % (m, s)


def hint(live):
    if live:
        return ("A pause        B stop (press twice)\nUP/DOWN or L1/R1  change channel\n"
                "LEFT/RIGHT or L2/R2  volume\nX subtitles   Y audio   SELECT help")
    return ("A pause        B stop (press twice)\nLEFT/RIGHT seek (hold = faster)\n"
            "UP/DOWN 1 min     L1/R1 5 min\nX subtitles   Y audio   L2/R2 volume\nSELECT help")


def open_item(api, c, iid, live, title=None):
    """Ask the server about an item (tuning it first if it is a channel); return what the player needs."""
    pb = lambda k: c.get("playback", k, fallback="")
    it = None if (live and title) else either(api, "/Items/%s?userId=%s" % (iid, api.uid),
                                              "/Users/%s/Items/%s" % (api.uid, iid))
    st = {"iid": iid, "live": live, "title": title or it["Name"], "lsid": None, "sid": uuid.uuid4().hex,
          "total": 0, "saved": 0, "method": "Transcode"}
    if live:
        pi = api.req("/Items/%s/PlaybackInfo?%s" % (iid, urllib.parse.urlencode(
            {"UserId": api.uid, "AutoOpenLiveStream": "true", "IsPlayback": "true"})),
            {"DeviceProfile": {"Name": "Knulli", "MaxStreamingBitrate": 2000000, "DirectPlayProfiles": [],
                               "TranscodingProfiles": [{"Type": "Video", "Container": "ts", "Protocol": "hls",
                                                        "VideoCodec": "h264", "AudioCodec": "aac",
                                                        "Context": "Streaming", "MaxAudioChannels": "2"}]}},
            timeout=20)
        if not pi.get("MediaSources"):
            raise RuntimeError("channel did not open: %s" % (pi.get("ErrorCode") or pi))
        ms = pi["MediaSources"][0]
        st["lsid"] = ms.get("LiveStreamId")
    else:
        ms = it["MediaSources"][0]
        st["total"] = it.get("RunTimeTicks") or 0
        st["saved"] = (it.get("UserData") or {}).get("PlaybackPositionTicks", 0)
    st["msid"] = ms["Id"]
    streams = ms.get("MediaStreams", [])
    subs = [x for x in streams if x.get("Type") == "Subtitle"]
    auds = [x for x in streams if x.get("Type") == "Audio"]
    st["labels"] = {x["Index"]: x.get("DisplayTitle") or x.get("Language") or "track %d" % x["Index"]
                    for x in subs + auds}
    st["subs"] = [None] + [x["Index"] for x in subs]  # None = subtitles off
    st["auds"] = [x["Index"] for x in auds]
    ps, pa = pick(streams, "Subtitle", pb("subtitle_lang")), pick(streams, "Audio", pb("audio_lang"))
    st["si"] = st["subs"].index(ps) if ps in st["subs"] else 0
    st["ai"] = st["auds"].index(pa) if pa in st["auds"] else next(
        (i for i, x in enumerate(auds) if x.get("IsDefault")), 0)
    return st


def stream_url(api, c, st):
    pb = lambda k, d: c.get("playback", k, fallback=d)
    live = st["live"]
    q = {"MediaSourceId": st["msid"], "PlaySessionId": st["sid"], "DeviceId": api.dev, api.key: api.tok}
    if st["lsid"]:
        q["LiveStreamId"] = st["lsid"]
    if pb("live_mode" if live else "mode", "transcode") == "direct":
        st["method"] = "DirectPlay"
        return "%s/Videos/%s/stream%s?%s" % (api.base, st["iid"], ".ts" if live else "",
                                             urllib.parse.urlencode(dict(q, Static="true")))
    st["method"] = "Transcode"  # the server shrinks it to the screen; smaller = quicker to start
    q.update(VideoCodec="h264", AudioCodec="aac",
             MaxWidth=pb("live_width", "480") if live else pb("max_width", "640"),
             VideoBitrate=int(pb("live_kbps", "1000") if live else pb("video_kbps", "1500")) * 1000,
             AudioBitrate=128000, MaxFramerate=30, MaxAudioChannels=2, TranscodingMaxAudioChannels=2,
             SegmentContainer="ts", MinSegments=1, BreakOnNonKeyFrames="true")
    if live:
        q["SegmentLength"] = 2  # first picture after ~2 s of video instead of ~6
    if len(st["auds"]) > 1:
        q["AudioStreamIndex"] = st["auds"][st["ai"]]
    sub = st["subs"][st["si"]]
    if sub is not None:  # burn the subtitles into the picture
        q.update(SubtitleStreamIndex=sub, SubtitleMethod="Encode")
    return "%s/Videos/%s/master.m3u8?%s" % (api.base, st["iid"], urllib.parse.urlencode(q))


class Player:
    def __init__(self, api, c, strm):
        self.api, self.c, self.file = api, c, strm
        self.ipc, self.pos, self.b_at, self.st = Ipc(), 0, 0, None
        self.asking, self.answer, self.failed, self.url, self.proc = False, None, False, None, None

    # ---- talking to mpv
    def key(self, k):
        self.ipc.call("keypress", k)

    def say(self, text, ms=2500):
        self.ipc.call("show-text", text, ms)

    def time(self):
        t = self.ipc.call("get_property", "time-pos")
        if isinstance(t, (int, float)):
            self.pos = t
            return True
        return False

    def load(self, st, pos):
        url = stream_url(self.api, self.c, st)
        r = self.ipc.cmd("loadfile", url, "replace", -1, "start=%d" % pos)
        if not r or r.get("error") != "success":  # mpv older than 0.38 has no index argument
            self.ipc.cmd("loadfile", url, "replace", "start=%d" % pos)
        return url

    # ---- telling Jellyfin
    def report(self, ep):
        st = self.st
        try:
            self.api.req("/Sessions/Playing" + ep, {
                "ItemId": st["iid"], "MediaSourceId": st["msid"], "PlaySessionId": st["sid"],
                "PositionTicks": int(self.pos * TICKS), "PlayMethod": st["method"],
                "CanSeek": not st["live"], "LiveStreamId": st["lsid"]}, timeout=8)
        except Exception as e:
            log("report failed:", e)

    def finish(self):
        self.report("/Stopped")
        if self.st["lsid"]:
            try:
                self.api.req("/LiveStreams/Close?liveStreamId=%s" % self.st["lsid"], {}, timeout=8)
            except Exception as e:
                log("close failed:", e)

    # ---- what the buttons do
    def press(self, name, held=0):
        if self.asking:  # "resume?" question
            if name in ("A", "START"):
                self.answer = "A"
            elif name == "B":
                self.answer = "B"
            return
        if name == "B":
            if time.time() - self.b_at < 2:
                self.time()
                self.key("q")
            else:
                self.b_at = time.time()
                self.say("Press B again to stop")
            return
        if not self.st:
            return
        live = self.st["live"]
        if name in ("A", "START"):
            self.toggle_pause()
        elif name == "SELECT":
            self.info()
        elif name in ("L2", "R2"):
            self.key("F2" if name == "L2" else "F1")
        elif name == "X":
            self.cycle("sub")
        elif name == "Y":
            self.cycle("audio")
        elif name in ("LEFT", "RIGHT"):
            if live:  # nothing to seek in live TV: use them as volume
                self.key("F1" if name == "RIGHT" else "F2")
            else:  # 10 s, then 30 s, then 60 s the longer you hold
                lvl = 0 if held < 1.5 else 1 if held < 4 else 2
                self.key(("RIGHT", "F3", "UP")[lvl] if name == "RIGHT" else ("LEFT", "F4", "DOWN")[lvl])
        elif name in ("UP", "DOWN"):
            self.zap(1 if name == "UP" else -1) if live else self.key(name)
        elif name in ("L1", "R1"):
            self.zap(1 if name == "R1" else -1) if live else self.key("PGUP" if name == "R1" else "PGDWN")

    def toggle_pause(self):
        paused = bool(self.ipc.call("get_property", "pause"))
        self.ipc.call("set_property", "pause", not paused)
        self.say(" " if paused else "PAUSED\nA to resume", 1 if paused else 3600000)

    def info(self):
        self.time()
        dur = self.ipc.call("get_property", "duration")
        stamp = "%s / %s" % (hms(self.pos), hms(dur)) if isinstance(dur, (int, float)) and not self.st["live"] \
            else ("LIVE  " + hms(self.pos) if self.st["live"] else hms(self.pos))
        self.say("%s\n%s\n\n%s" % (self.st["title"], stamp, hint(self.st["live"])), 9000)

    def cycle(self, kind):
        st, word = self.st, "Subtitles" if kind == "sub" else "Audio"
        if st["method"] != "Transcode":  # direct play: mpv has the real tracks
            self.key("v" if kind == "sub" else "a")
            return
        lst = st["subs"] if kind == "sub" else st["auds"]
        if len(lst) < 2:
            self.say("No %s to switch" % ("subtitles" if kind == "sub" else "other audio tracks"))
            return
        k = "si" if kind == "sub" else "ai"
        st[k] = (st[k] + 1) % len(lst)
        label = "Off" if lst[st[k]] is None else st["labels"].get(lst[st[k]], "track")
        self.time()
        self.say("%s: %s (loading...)" % (word, label), 5000)
        self.load(st, self.pos)

    def zap(self, step):
        d = os.path.dirname(self.file)
        names = sorted((f for f in os.listdir(d) if f.lower().endswith(".strm")), key=str.lower)
        i = names.index(os.path.basename(self.file)) if os.path.basename(self.file) in names else 0
        for k in range(1, len(names) + 1):  # next entry that really is a channel
            cand = names[(i + step * k) % len(names)]
            raw = open(os.path.join(d, cand)).read().strip()
            if raw.startswith("live:"):
                break
        else:
            return
        try:
            self.say("Tuning %s ..." % cand[:-5], 30000)
            new = open_item(self.api, self.c, raw[5:], True, cand[:-5])
            self.finish()
            self.st, self.file, self.pos = new, os.path.join(d, cand), 0
            self.url = self.load(new, 0)
            self.ipc.call("set_property", "force-media-title", new["title"])
            self.report("")
            self.say(new["title"], 3000)
        except Exception as e:
            log("channel change failed:", e)
            self.say("Could not tune that channel", 3000)

    # ---- start up (runs next to the button loop, so you can already press B to cancel)
    def ask_resume(self, pos):
        self.answer, self.asking = None, True
        self.say("Resume from %s?\n\nA   resume\nB   start from the beginning" % hms(pos), 600000)
        end = time.time() + 10
        while self.answer is None and time.time() < end and self.proc.poll() is None:
            time.sleep(0.1)
        self.asking = False
        return 0 if self.answer == "B" else pos

    def prepare(self, iid, live, title):
        api, c = self.api, self.c
        try:
            if not self.ipc.wait(15):
                raise RuntimeError("the player window did not open")
            self.say(("Tuning %s ..." if live else "Loading %s ...") % title, 600000)
            api.key = api.auth_key("/Items/%s?userId=%s" % (iid, api.uid))
            st = open_item(api, c, iid, live, title if live else None)
            start = 0
            if not live and st["saved"] > 60 * TICKS and (not st["total"] or st["saved"] < st["total"] * 0.95):
                mode = c.get("playback", "resume", fallback="ask").strip().lower()
                if mode == "auto":
                    start = st["saved"] / TICKS
                elif mode not in ("no", "false", "off", "0"):
                    start = self.ask_resume(st["saved"] / TICKS)
                    self.say("Loading %s ..." % title, 600000)
            self.st, self.pos = st, start
            self.url = self.load(st, start)
            self.ipc.call("set_property", "force-media-title", st["title"])
            log("playing", st["title"], st["method"], "from %ds" % start)
            self.report("")
        except Exception as e:
            log("could not start:", repr(e))
            traceback.print_exc()
            self.failed = True
            self.say("Could not play\n%s\n\n(details in run.log)" % str(e)[:100], 9000)
            time.sleep(7)
            self.ipc.cmd("quit")

    # ---- run
    def run(self):
        c = self.c
        raw = open(self.file).read().strip()
        live = raw.startswith("live:")
        iid = raw[5:] if live else raw
        title = os.path.basename(self.file)[:-5]
        extra = ["--demuxer-lavf-analyzeduration=1", "--demuxer-lavf-probesize=1000000"] if live else []
        extra += [a for a in shlex.split(c.get("playback", "mpv_args", fallback="")) if not a.startswith("--vo=")]
        self.proc = proc = start_mpv(c, "once", extra)
        began = time.time()
        worker = threading.Thread(target=self.prepare, args=(iid, live, title), daemon=True)
        worker.start()
        press, release = pad_maps()
        fds, held, t0, last, hinted = open_inputs(), {}, time.time(), 0, False
        while proc.poll() is None:
            for fd in select.select(fds, [], [], 0.1 if held else 1.0)[0]:
                evs = read_events(fd)
                if evs is None:
                    fds.remove(fd)
                    os.close(fd)
                    continue
                for t, code, val in evs:
                    if time.time() - t0 < 1.5:  # ignore the press that launched us
                        continue
                    if val == 0:
                        for n in release.get((t, code, 0), []):
                            held.pop(n, None)
                    name = press.get((t, code, val))
                    if name:
                        self.press(name)
                        if name in REPEAT:
                            held[name] = [time.time() + 0.5, time.time()]
            for n, (due, since) in list(held.items()):
                if time.time() >= due:
                    self.press(n, time.time() - since)
                    held[n][0] = time.time() + 0.35
            if (not hinted or time.time() - last > 10) and self.st and self.time():
                if not hinted:
                    hinted = True
                    self.say(hint(self.st["live"]), 7000)
                if time.time() - last > 10:
                    last = time.time()
                    self.report("/Progress")
        for fd in fds:
            os.close(fd)
        worker.join(10)
        rc = proc.returncode
        log("mpv exited", rc, "at %ds" % self.pos)
        if self.st:
            self.finish()
        if rc and not self.failed and time.time() - began < 25:  # it never really started: say why
            state_set(**{"key_" + self.api.base: None})
            if self.url and self.st and self.st["method"] == "Transcode":
                check_stream(self.url)
        return 1 if self.failed else rc


def play(strm):
    c = load_cfg()
    return Player(Api(c), c, strm).run()


def capture(fds, timeout=None, stdin=False):
    """Wait for one gamepad button press; None if the time is up (or Enter was pressed)."""
    end = time.time() + timeout if timeout else None
    while True:
        left = None if end is None else end - time.time()
        if left is not None and left <= 0:
            return None
        for fd in select.select(fds + ([sys.stdin] if stdin else []), [], [], left)[0]:
            if fd is sys.stdin:
                sys.stdin.readline()
                return None
            for t, code, val in read_events(fd) or []:
                if (t == 1 and val == 1 and code >= 256) or (t == 3 and code in (16, 17) and val):
                    stop = time.time() + 0.6  # let go of it, swallow the release
                    while time.time() < stop:
                        for f in select.select(fds, [], [], 0.1)[0]:
                            read_events(f)
                    return [t, code, val]


def buttons(screen=False, scr=None):
    """Learn which physical button sends which event, so the controls match your labels."""
    fds = open_inputs()
    if not fds:
        raise SystemExit("no input devices found")
    own = False
    if scr is None and screen:
        try:
            scr, own = Screen(load_cfg()), True
        except Exception as e:
            print("no on-screen prompts:", e)
    say = (lambda t: scr.say(t)) if scr else (lambda t: None)
    out = (lambda *a, **k: None) if scr else print
    out("Button setup. When asked, press that button ON THE HANDHELD.")
    out("Press Enter on this keyboard to skip a button.\n")
    pad, used = {}, {}
    for i, name in enumerate(PAD_ORDER):
        while True:
            say("Button setup  %d / %d\n\nPress   %s\n\n(wait 8 seconds to skip)" % (i + 1, len(PAD_ORDER), name))
            out("Press %-6s: " % name, end="", flush=True)
            sig = capture(fds, 8 if scr else None, stdin=not scr)
            if sig is None:
                out("skipped")
                break
            if tuple(sig) in used:
                out("already used for %s, try again" % used[tuple(sig)])
                say("That was %s.\nPress  %s  instead" % (used[tuple(sig)], name))
                time.sleep(1.2)
                continue
            used[tuple(sig)] = name
            pad[name] = [sig]
            out("ok")
            break
    json.dump(pad, open(PAD_FILE, "w"))
    out("\nSaved %s. Controls now follow your labels." % PAD_FILE)
    say("Saved!\n\nControls now match your buttons.")
    time.sleep(2.5)
    if scr and own:
        scr.close()


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else ""
    screen = "--screen" in sys.argv
    try:
        if cmd == "sync":
            sync(screen)
        elif cmd == "play" and len(sys.argv) > 2:
            sys.exit(play(sys.argv[2]))
        elif cmd == "buttons":
            buttons(screen)
        else:
            print(__doc__)
    except SystemExit:
        raise
    except KeyboardInterrupt:
        pass
    except Exception:
        traceback.print_exc()
        sys.exit(1)
