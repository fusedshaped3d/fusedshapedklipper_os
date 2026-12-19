"""Fused OS updates on printers without git (Creality K2 stock firmware, installs from a zip).

Moonraker's update manager needs git. Where Fused OS was installed from a zip, this thread checks GitHub every
few hours and, when a newer version exists and the printer is idle, downloads it, swaps it in (the previous
version is kept next to it as <folder>.prev) and exits so the service starts the new version. The installer
links into the same folder, so the dashboard, macros and Fused Cloud all move to the new version.

guard.conf:  auto_update = true | false      update_hours = 6
"""
import io, logging, os, shutil, stat, threading, time, urllib.request, zipfile

log = logging.getLogger("fused-update")
REPO_URL = "https://github.com/fusedshaped3d/fusedshapedklipper_os"
RAW_VERSION = "https://raw.githubusercontent.com/fusedshaped3d/fusedshapedklipper_os/main/VERSION"
ZIP_URL = REPO_URL + "/archive/refs/heads/main.zip"


def vtuple(v):
    out = []
    for p in str(v).strip().lstrip("v").split("."):
        try:
            out.append(int("".join(c for c in p if c.isdigit()) or 0))
        except ValueError:
            out.append(0)
    return tuple(out + [0] * (3 - len(out)))


def install_zip(data, repo):
    """Unpack a GitHub zip of Fused OS and swap it in for `repo`. Returns the new version."""
    parent, name = os.path.dirname(repo.rstrip("/")), os.path.basename(repo.rstrip("/"))
    tmp = os.path.join(parent, "." + name + "-new")
    shutil.rmtree(tmp, ignore_errors=True)
    zipfile.ZipFile(io.BytesIO(data)).extractall(tmp)
    tops = [d for d in os.listdir(tmp) if os.path.isdir(os.path.join(tmp, d))]
    src = os.path.join(tmp, tops[0]) if len(tops) == 1 else tmp
    for need in ("VERSION", "guard/fused_guard.py", "dashboard/index.html", "scripts/install_klipper_device.sh"):
        if not os.path.exists(os.path.join(src, need)):
            shutil.rmtree(tmp, ignore_errors=True)
            raise RuntimeError("download is not a Fused OS release (missing %s)" % need)
    for d, _, files in os.walk(os.path.join(src, "scripts")):      # zips lose the executable bit
        for f in files:
            if f.endswith((".sh", ".py")):
                p = os.path.join(d, f)
                os.chmod(p, os.stat(p).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    prev = repo.rstrip("/") + ".prev"
    shutil.rmtree(prev, ignore_errors=True)
    os.rename(repo, prev)
    try:
        os.rename(src, repo)
    except Exception:
        os.rename(prev, repo)                                       # put the old version back
        raise
    shutil.rmtree(tmp, ignore_errors=True)
    return open(os.path.join(repo, "VERSION")).read().strip()


class SelfUpdate(threading.Thread):
    def __init__(self, cfg, mr, repo, fetch=None):
        super().__init__(daemon=True, name="fused-selfupdate")
        self.cfg, self.mr, self.repo = cfg, mr, repo
        self.fetch = fetch or (lambda url: urllib.request.urlopen(url, timeout=120).read())

    def wanted(self):
        on = str(self.cfg.get("auto_update", "true")).strip().lower() not in ("0", "false", "no", "off")
        return on and not os.path.isdir(os.path.join(self.repo, ".git"))   # git installs update through Moonraker

    def local(self):
        try:
            return open(os.path.join(self.repo, "VERSION")).read().strip()
        except Exception:
            return "0"

    def idle(self):
        try:
            st = self.mr.query("print_stats", "webhooks")
            return (st.get("print_stats") or {}).get("state", "") not in ("printing", "paused")
        except Exception:
            return False

    def check_once(self):
        remote = self.fetch(RAW_VERSION).decode().strip()
        if vtuple(remote) <= vtuple(self.local()):
            return None
        if not self.idle():
            return "waiting"
        log.info("Fused OS %s available (have %s): downloading", remote, self.local())
        new = install_zip(self.fetch(ZIP_URL), self.repo)
        try:
            self.mr.say("Fused OS updated to %s: restarting Fused services" % new)
        except Exception:
            pass
        return new

    def run(self):
        if not self.wanted():
            return
        hours = float(self.cfg.get("update_hours", 6) or 6)
        time.sleep(120)
        while True:
            try:
                r = self.check_once()
                if r and r != "waiting":
                    time.sleep(3)
                    os._exit(0)                                     # the service starts the new version
                time.sleep(600 if r == "waiting" else hours * 3600)
            except Exception as e:
                log.warning("update check failed: %s", e)
                time.sleep(3600)
