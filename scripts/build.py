#!/usr/bin/env python3
"""Build the release zip: dist/jellyfin-knulli-vX.Y.Z.zip and its .sha256.

    python scripts/build.py [--repo OWNER/NAME] [--version X.Y.Z]

The zip holds a `userdata/` tree that is unpacked over /userdata on the device.
It never contains config.ini, so installing or updating can't overwrite a user's login.
"""
import argparse, hashlib, json, os, re, sys, zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SRC = os.path.join(ROOT, "src")
APP_JSON = "userdata/system/jellyfin/app.json"
FORBIDDEN = {"config.ini", "token.json", "buttons.json", "state.json", "app.json"}


def build(version, repo, out_dir):
    if not re.match(r"^\d+\.\d+\.\d+$", version):
        sys.exit("version must look like 1.2.3, got %r" % version)
    if repo and not re.match(r"^[\w.-]+/[\w.-]+$", repo):
        sys.exit("repo must look like OWNER/NAME, got %r" % repo)
    files = []
    for base, dirs, names in os.walk(SRC):
        dirs[:] = sorted(d for d in dirs if d != "__pycache__")
        for n in sorted(names):
            if n in FORBIDDEN or n.endswith((".pyc", ".log")):
                sys.exit("refusing to ship %s" % n)
            full = os.path.join(base, n)
            files.append((os.path.relpath(full, SRC).replace(os.sep, "/"), full))
    os.makedirs(out_dir, exist_ok=True)
    name = "jellyfin-knulli-v%s.zip" % version
    path = os.path.join(out_dir, name)

    def add(z, arc, data, mode):
        info = zipfile.ZipInfo(arc, date_time=(2020, 1, 1, 0, 0, 0))  # fixed date: same input, same zip
        info.external_attr = (0o100000 | mode) << 16
        info.compress_type = zipfile.ZIP_DEFLATED
        z.writestr(info, data)

    with zipfile.ZipFile(path, "w") as z:
        for arc, full in files:
            add(z, arc, open(full, "rb").read(), 0o755 if arc.endswith(".sh") else 0o644)
        add(z, APP_JSON, json.dumps({"version": version, "repo": repo}, indent=1).encode(), 0o644)
    digest = hashlib.sha256(open(path, "rb").read()).hexdigest()
    open(path + ".sha256", "w").write("%s  %s\n" % (digest, name))
    return path, digest


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=os.environ.get("GITHUB_REPOSITORY", ""))
    ap.add_argument("--version", default=open(os.path.join(ROOT, "VERSION")).read().strip())
    ap.add_argument("--out", default=os.path.join(ROOT, "dist"))
    a = ap.parse_args()
    p, d = build(a.version, a.repo, a.out)
    print("built %s\nsha256 %s" % (p, d))
