#!/usr/bin/env python3
"""Print the CHANGELOG.md section for one version (used as the GitHub release text)."""
import os, re, sys

root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
version = sys.argv[1].lstrip("v")
text = open(os.path.join(root, "CHANGELOG.md"), encoding="utf-8").read()
m = re.search(r"^## \[?%s\]?.*?\n(.*?)(?=^## |\Z)" % re.escape(version), text, re.S | re.M)
if not m:
    sys.exit("CHANGELOG.md has no section for %s" % version)
print(m.group(1).strip())
