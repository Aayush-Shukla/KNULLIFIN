"""The on-screen manager: keyboard, settings file, connection test, updates, removal."""
import hashlib, http.server, importlib.util, io, json, os, shutil, sys, tempfile, threading, unittest, zipfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h

# --- one sandbox for the whole module (the program reads its paths from the environment at import time)
ROOT = tempfile.mkdtemp(prefix="jfmgr-")
PUBLISHED = {"tag": "v1.1.0", "zip": b"", "sha": b"", "notes": "- better things"}


class GitHub(http.server.BaseHTTPRequestHandler):
    def log_message(self, *a):
        pass

    def do_GET(self):
        base = "http://127.0.0.1:%d" % self.server.server_port
        if self.path == "/repos/o/r/releases/latest":
            v = PUBLISHED["tag"]
            body = json.dumps({"tag_name": v, "body": PUBLISHED["notes"], "assets": [
                {"name": "jellyfin-knulli-%s.zip" % v, "browser_download_url": base + "/dl/zip"},
                {"name": "jellyfin-knulli-%s.zip.sha256" % v, "browser_download_url": base + "/dl/sha"}]}).encode()
        elif self.path == "/dl/zip":
            body = PUBLISHED["zip"]
        elif self.path == "/dl/sha":
            body = PUBLISHED["sha"]
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


gh = http.server.ThreadingHTTPServer(("127.0.0.1", 0), GitHub)
threading.Thread(target=gh.serve_forever, daemon=True).start()
mock, mock_port = h.start_mock()
FIFO = os.path.join(ROOT, "pad")
os.mkfifo(FIFO)
os.environ.update(JF_INPUT_GLOB=FIFO, JF_ROMS=os.path.join(ROOT, "roms"), JF_UPDATE_API="http://127.0.0.1:%d" % gh.server_port,
                  JF_ESCFG=os.path.join(ROOT, "system", "configs", "emulationstation", "es_systems_jellyfin.cfg"),
                  JF_RESTART_FLAG=os.path.join(ROOT, "restart-flag"))
APP = h.make_app(ROOT, mock_port)
sys.path.insert(0, APP)
import manager as m  # noqa: E402
import jellyfin as jf  # noqa: E402


def tearDownModule():
    mock.kill()
    gh.shutdown()
    shutil.rmtree(ROOT, ignore_errors=True)


class FakeScr:
    def __init__(self):
        self.texts = []

    def say(self, text, ms=0):
        self.texts.append(text)


class FakePad:
    def __init__(self, buttons):
        self.q = list(buttons)

    def get(self):
        assert self.q, "the test ran out of button presses"
        return self.q.pop(0)


def ui(*buttons):
    return m.UI(FakeScr(), FakePad(buttons))


def release_zip(version, marker="", code="", extra=None, app_version=None):
    """Build a release zip like CI does, optionally altered for a test."""
    spec = importlib.util.spec_from_file_location("build", os.path.join(h.ROOT, "scripts", "build.py"))
    build = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(build)
    out = tempfile.mkdtemp(dir=ROOT)
    path, _ = build.build(version, "o/r", out)
    src = zipfile.ZipFile(path)
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for i in src.infolist():
            data = src.read(i.filename)
            if i.filename.endswith("/jellyfin.py"):
                data += ("\n# %s\n%s\n" % (marker, code)).encode()
            if i.filename.endswith("/app.json") and app_version:
                data = json.dumps({"version": app_version, "repo": "o/r"}).encode()
            z.writestr(i, data)
        for name, data in (extra or {}).items():
            z.writestr(name, data)
    return buf.getvalue()


def publish(raw, tag="v1.1.0", sha=None):
    PUBLISHED.update(tag=tag, zip=raw, sha=(sha or hashlib.sha256(raw).hexdigest() + "  x.zip\n").encode())


class Gamepad(unittest.TestCase):
    def test_pad_reads_buttons_and_dpad(self):
        import struct, time
        fd = os.open(FIFO, os.O_RDWR | os.O_NONBLOCK)          # stands in for the handheld's input device
        pad = m.Pad()
        for t, c, v in [(1, 305, 1), (1, 305, 0), (3, 17, 1), (3, 17, 0)]:
            os.write(fd, struct.pack("llHHi", 0, 0, t, c, v))
        names = [pad.get(), pad.get()]
        self.assertEqual(names, ["A", "DOWN"])                  # A press, then d-pad down (hat)
        os.close(fd)


class MainMenu(unittest.TestCase):
    def test_sync_from_the_menu_then_exit(self):
        json.dump(jf.DEFAULT_PAD, open(jf.PAD_FILE, "w"))       # buttons already set up
        u = ui("A", "A", "B")                                   # Sync library -> ok -> leave
        u.run()
        self.assertTrue(u.restart_es)                            # menu must be reloaded afterwards
        self.assertTrue(os.path.exists(os.path.join(jf.BASE, "jellyfin", "gamelist.xml")))
        self.assertTrue(any("Sync finished" in t for t in u.scr.texts))

    def test_uninstall_from_the_menu(self):
        json.dump(jf.DEFAULT_PAD, open(jf.PAD_FILE, "w"))
        calls = []
        orig = m.uninstall_everything
        m.uninstall_everything = lambda spawn=True: calls.append(1) or orig(spawn=False)
        try:
            u = ui(*["DOWN"] * 5, "A", "DOWN", "A", "A", "A")   # Remove Jellyfin -> Uninstall everything -> yes -> ok
            self.assertEqual(u.run(), 0)
        finally:
            m.uninstall_everything = orig
        self.assertEqual(calls, [1])
        self.assertTrue(u.restart_es)


class Settings(unittest.TestCase):
    def test_set_ini_keeps_comments(self):
        p = os.path.join(ROOT, "t.ini")
        open(p, "w").write("# top\n[a]\n# note\nx = 1\n\n[b]\ny = 2\n")
        m.set_ini("a", "x", "9", p)
        m.set_ini("a", "z", "7", p)
        m.set_ini("c", "k", "v", p)
        text = open(p).read()
        for want in ("# top", "# note", "x = 9", "z = 7", "[c]\nk = v", "y = 2"):
            self.assertIn(want, text)
        self.assertLess(text.index("z = 7"), text.index("[b]"))

    def test_password_with_special_characters(self):
        m.set_ini("server", "password", "p%ss#w;rd")
        self.assertEqual(jf.load_cfg()["server"]["password"], "p%ss#w;rd")
        m.set_ini("server", "password", "pw")

    def test_options_cycle(self):
        ui("A", "B").options()                      # first option: layout folders -> systems
        self.assertEqual(jf.load_cfg()["library"]["layout"], "systems")
        ui("A", "B").options()
        self.assertEqual(jf.load_cfg()["library"]["layout"], "folders")


class Keyboard(unittest.TestCase):
    def test_typing_and_delete(self):
        self.assertEqual(ui("A", "RIGHT", "A", "B", "START").keyboard("t", "xyz"), "xyz1")

    def test_clear_key(self):
        self.assertEqual(ui(*["DOWN"] * 4, *["RIGHT"] * 3, "A", "START").keyboard("t", "abc"), "")

    def test_shift_layer(self):
        self.assertEqual(ui("X", "DOWN", "A", "START").keyboard("t", ""), "Q")

    def test_cancel(self):
        self.assertIsNone(ui("SELECT").keyboard("t", "abc"))

    def test_server_menu_saves_username(self):
        u = ui("DOWN", "A", "A", "START", "B")      # Username -> add "1" to "me" -> done -> back
        u.server_menu()
        self.assertEqual(jf.load_cfg()["server"]["username"], "me1")
        m.set_ini("server", "username", "me")

    def test_connection_ok_and_wrong_password(self):
        u = ui("A")
        u.test_connection()
        self.assertTrue(any("Connected!" in t for t in u.scr.texts))
        m.set_ini("server", "url", "http://127.0.0.1:1")
        u = ui("A")
        u.test_connection()
        self.assertTrue(any("Can't reach" in t for t in u.scr.texts))
        m.set_ini("server", "url", "http://127.0.0.1:%d" % mock_port)


class Updates(unittest.TestCase):
    def setUp(self):
        json.dump({"version": "1.0.0", "repo": "o/r"}, open(m.APP_JSON, "w"))
        self.jf_py = os.path.join(m.APP, "jellyfin.py")
        self.cfg_before = open(m.CONFIG).read()
        self.py_before = open(self.jf_py).read()
        shutil.rmtree(m.BACKUPS, ignore_errors=True)

    def tearDown(self):
        open(self.jf_py, "w").write(self.py_before)

    def test_install_keeps_settings_and_can_roll_back(self):
        publish(release_zip("1.1.0", marker="NEW-VERSION"))
        rel = m.latest_release("o/r")
        self.assertTrue(m.is_newer(rel))
        m.install_update(rel)
        self.assertIn("NEW-VERSION", open(self.jf_py).read())
        self.assertEqual(open(m.CONFIG).read(), self.cfg_before)            # login untouched
        self.assertEqual(m.app_info()["version"], "1.1.0")
        self.assertEqual(m.previous_version(), "1.0.0")
        m.rollback()
        self.assertNotIn("NEW-VERSION", open(self.jf_py).read())

    def test_not_newer(self):
        publish(release_zip("1.0.0"), tag="v1.0.0")
        self.assertFalse(m.is_newer(m.latest_release("o/r")))

    def test_bad_checksum_changes_nothing(self):
        publish(release_zip("1.1.0", marker="NEW-VERSION"), sha="0" * 64 + "  x.zip\n")
        with self.assertRaisesRegex(RuntimeError, "checksum"):
            m.install_update(m.latest_release("o/r"))
        self.assertEqual(open(self.jf_py).read(), self.py_before)

    def test_unsafe_zip_rejected(self):
        publish(release_zip("1.1.0", extra={"userdata/../evil.sh": b"echo hi"}))
        with self.assertRaisesRegex(RuntimeError, "unsafe"):
            m.install_update(m.latest_release("o/r"))

    def test_version_mismatch_rejected(self):
        publish(release_zip("1.0.5", app_version="1.0.5"), tag="v1.1.0")
        with self.assertRaisesRegex(RuntimeError, "version"):
            m.install_update(m.latest_release("o/r"))

    def test_broken_python_rejected(self):
        raw = release_zip("1.1.0", code="def broken(:")
        publish(raw)
        with self.assertRaises(SyntaxError):
            m.install_update(m.latest_release("o/r"))
        self.assertEqual(open(self.jf_py).read(), self.py_before)

    def test_repo_must_be_set(self):
        with self.assertRaisesRegex(RuntimeError, "not set"):
            m.latest_release("YOUR-USER/jellyfin-knulli")


class Removal(unittest.TestCase):
    def setUp(self):
        roms = jf.BASE
        for d in ("jellyfin", "jellyfin_movies", "jellyfin_livetv", "snes", "ports"):
            os.makedirs(os.path.join(roms, d), exist_ok=True)
        for p in (jf.ESCFG, os.path.join(roms, "ports", "Jellyfin Sync.sh"), os.path.join(roms, "ports", "Other.sh")):
            os.makedirs(os.path.dirname(p), exist_ok=True)
            open(p, "w").write("x")

    def test_remove_from_menu_keeps_everything_else(self):
        m.remove_synced()
        roms = jf.BASE
        self.assertFalse(any(d.startswith("jellyfin") for d in os.listdir(roms)))
        self.assertTrue(os.path.isdir(os.path.join(roms, "snes")))
        self.assertTrue(os.path.exists(os.path.join(roms, "ports", "Other.sh")))
        self.assertFalse(os.path.exists(jf.ESCFG))
        self.assertTrue(os.path.exists(m.CONFIG))                            # the app and login stay

    def test_uninstall_command_targets_only_our_files(self):
        cmd = m.uninstall_everything(spawn=False)
        self.assertIn(m.APP, cmd)
        self.assertIn(m.LAUNCHER, cmd)
        self.assertNotIn(" /userdata/roms ", cmd)

    def test_refuses_unknown_paths(self):
        with self.assertRaises(RuntimeError):
            m._rm(os.path.join(jf.BASE, "snes"))


if __name__ == "__main__":
    unittest.main()
