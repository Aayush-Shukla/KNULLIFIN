"""Shared test setup: an app copy in a temp dir, a mock Jellyfin server, a fake mpv."""
import json, os, shutil, socket, struct, subprocess, sys, tempfile, threading, time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC_APP = os.path.join(ROOT, "src", "userdata", "system", "jellyfin")
FIX = os.path.join(ROOT, "tests", "fixtures")


def free_port():
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def start_mock(log=None):
    port = free_port()
    env = dict(os.environ, MOCK_LOG=log or os.devnull)
    proc = subprocess.Popen([sys.executable, os.path.join(FIX, "mock_jellyfin.py"), str(port)], env=env,
                            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    for _ in range(50):
        try:
            socket.create_connection(("127.0.0.1", port), timeout=0.2).close()
            break
        except OSError:
            time.sleep(0.1)
    return proc, port


def make_app(root, port, extra_cfg=""):
    """Copy the app into root/system/jellyfin and write a config that points at the mock."""
    app = os.path.join(root, "system", "jellyfin")
    shutil.copytree(SRC_APP, app, ignore=shutil.ignore_patterns("__pycache__"))
    open(os.path.join(app, "config.ini"), "w").write(
        "[server]\nurl = http://127.0.0.1:%d\nusername = me\npassword = pw\n%s" % (port, extra_cfg))
    return app


def env_for(root, **extra):
    return dict(os.environ, JF_ROMS=os.path.join(root, "roms"),
                JF_ESCFG=os.path.join(root, "system", "configs", "emulationstation", "es_systems_jellyfin.cfg"),
                FAKE_MPV_DIR=root, PATH=os.path.join(FIX, "bin") + os.pathsep + os.environ["PATH"], **extra)


def run_cli(app, root, *args, events=None, timeout=60):
    """Run `jellyfin.py <args>`; events = [(type, code, value)] written to a fake gamepad after 3 s."""
    env = env_for(root)
    if events is not None:
        fifo = os.path.join(root, "pad")
        os.mkfifo(fifo)
        env["JF_INPUT_GLOB"] = fifo

        def feed():
            fd = os.open(fifo, os.O_WRONLY)
            time.sleep(3)
            for t, c, v in events:
                os.write(fd, struct.pack("llHHi", 0, 0, t, c, v))
                time.sleep(0.5)
        threading.Thread(target=feed, daemon=True).start()
    return subprocess.run([sys.executable, os.path.join(app, "jellyfin.py")] + list(args), env=env,
                          capture_output=True, text=True, timeout=timeout)


def mpv_cmds(root):
    p = os.path.join(root, "mpv.cmds")
    return [json.loads(line) for line in open(p)] if os.path.exists(p) else []


def tmpdir():
    return tempfile.mkdtemp(prefix="jftest-")
