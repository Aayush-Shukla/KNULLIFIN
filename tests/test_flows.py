"""End-to-end: sync and playback against a mock Jellyfin server and a fake mpv."""
import glob, os, re, shutil, sys, unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import helpers as h

A, B, X, R1, SPACER = (1, 305, 1), (1, 304, 1), (1, 307, 1), (1, 311, 1), (1, 30, 1)  # default button codes


class Flows(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mock, cls.port = h.start_mock()

    @classmethod
    def tearDownClass(cls):
        cls.mock.kill()

    def setUp(self):
        self.root = h.tmpdir()
        self.addCleanup(shutil.rmtree, self.root, True)

    def synced(self, cfg=""):
        app = h.make_app(self.root, self.port, cfg)
        r = h.run_cli(app, self.root, "sync")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return app

    def test_sync_folders_layout(self):
        self.synced()
        base = os.path.join(self.root, "roms", "jellyfin")
        for folder in ("Movies", "Shows", "Live TV", "Favorites"):
            self.assertTrue(glob.glob(os.path.join(base, folder, "*.strm")), folder)
        gl = open(os.path.join(base, "gamelist.xml"), encoding="utf-8").read()
        self.assertEqual(len(re.findall("<folder>", gl)), 4)
        cfg = open(os.path.join(self.root, "system", "configs", "emulationstation",
                                "es_systems_jellyfin.cfg")).read()
        self.assertEqual(cfg.count("<system>"), 1)
        self.assertIn("<name>jellyfin</name>", cfg)

    def test_sync_systems_layout(self):
        self.synced("[library]\nlayout = systems\n")
        roms = os.path.join(self.root, "roms")
        self.assertEqual(sorted(d for d in os.listdir(roms) if d.startswith("jellyfin")),
                         ["jellyfin_favorites", "jellyfin_livetv", "jellyfin_movies", "jellyfin_shows"])

    def test_play_movie_controls(self):
        app = self.synced()
        strm = os.path.join(self.root, "roms", "jellyfin", "Movies", "Schindlers List (1993).strm")
        r = h.run_cli(app, self.root, "play", strm, events=[A, SPACER, SPACER, SPACER, A, A, X, B, B])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        cmds = h.mpv_cmds(self.root)
        loads = [c for c in cmds if c[0] == "loadfile"]
        self.assertEqual(loads[0][-1], "start=600")                      # resumed from the saved position
        self.assertIn("SubtitleStreamIndex=3", loads[-1][1])             # X switched subtitles on
        self.assertIn(["set_property", "pause", True], cmds)             # A paused
        self.assertEqual(cmds[-1], ["keypress", "q"])                    # B twice stopped it

    def test_play_live_zap_and_speed_settings(self):
        app = self.synced()
        strm = os.path.join(self.root, "roms", "jellyfin", "Live TV", "News 24.strm")
        r = h.run_cli(app, self.root, "play", strm, events=[R1, SPACER, SPACER, B, B])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        loads = [c[1] for c in h.mpv_cmds(self.root) if c[0] == "loadfile"]
        self.assertEqual(len(loads), 2)
        for token in ("MaxWidth=480", "SegmentLength=2", "MinSegments=1", "MaxFramerate=30", "LiveStreamId=LS1"):
            self.assertIn(token, loads[0])
        self.assertIn("/Videos/ch3/", loads[1])                          # R1 -> next channel in the list

    def test_play_failure_is_shown_on_screen(self):
        app = self.synced()
        bad = os.path.join(self.root, "roms", "jellyfin", "Live TV", "Bad.strm")
        open(bad, "w").write("live:chbad")
        r = h.run_cli(app, self.root, "play", bad, events=[])
        self.assertEqual(r.returncode, 1)
        shown = [c[1] for c in h.mpv_cmds(self.root) if c[0] == "show-text"]
        self.assertTrue(any("Could not play" in t for t in shown))


if __name__ == "__main__":
    unittest.main()
