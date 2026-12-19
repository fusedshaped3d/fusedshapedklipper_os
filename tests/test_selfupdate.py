"""Zip updates for printers without git: newer version swapped in, old kept, bad downloads rejected, idle only."""
import io, os, sys, tempfile, zipfile
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "guard"))
import fused_selfupdate as U

fails = 0
def check(n, c, i=""):
    global fails
    print(("ok   " if c else "FAIL ") + n + ("" if c else "  -> %s" % (i,)))
    fails += 0 if c else 1

def mkzip(ver, complete=True):
    b = io.BytesIO(); z = zipfile.ZipFile(b, "w")
    files = {"VERSION": ver, "guard/fused_guard.py": "#", "dashboard/index.html": "<html>", "scripts/install_klipper_device.sh": "#!/bin/sh"}
    if not complete: files.pop("guard/fused_guard.py")
    for k, v in files.items(): z.writestr("fusedshapedklipper_os-main/" + k, v)
    z.close(); return b.getvalue()

class MR:
    def __init__(s, state="standby"): s.state, s.said = state, []
    def query(s, *a): return {"print_stats": {"state": s.state}}
    def say(s, m): s.said.append(m)

root = tempfile.mkdtemp(); repo = os.path.join(root, "fused-os"); os.makedirs(repo)
open(os.path.join(repo, "VERSION"), "w").write("0.28.3")
check("versions compare", U.vtuple("0.28.10") > U.vtuple("0.28.9") and U.vtuple("v1.0") > U.vtuple("0.99.99"))
srv = {U.RAW_VERSION: b"0.29.0\n", U.ZIP_URL: mkzip("0.29.0")}
u = U.SelfUpdate({}, MR(), repo, fetch=lambda url: srv[url])
check("wanted without .git", u.wanted())
os.makedirs(os.path.join(repo, ".git")); check("git installs left to Moonraker", not u.wanted()); os.rmdir(os.path.join(repo, ".git"))
check("off with auto_update = false", not U.SelfUpdate({"auto_update": "false"}, MR(), repo).wanted())
check("waits while printing", U.SelfUpdate({}, MR("printing"), repo, fetch=lambda url: srv[url]).check_once() == "waiting")
r = u.check_once()
check("updates when idle", r == "0.29.0" and open(os.path.join(repo, "VERSION")).read() == "0.29.0", r)
check("old version kept", open(repo + ".prev/VERSION").read() == "0.28.3")
check("scripts executable", os.access(os.path.join(repo, "scripts/install_klipper_device.sh"), os.X_OK))
check("nothing when up to date", u.check_once() is None)
srv = {U.RAW_VERSION: b"0.30.0", U.ZIP_URL: mkzip("0.30.0", complete=False)}
try:
    U.SelfUpdate({}, MR(), repo, fetch=lambda url: srv[url]).check_once(); bad = False
except RuntimeError:
    bad = True
check("broken download rejected, current version untouched", bad and open(os.path.join(repo, "VERSION")).read() == "0.29.0")
print("selfupdate: %d failed" % fails)
sys.exit(1 if fails else 0)
