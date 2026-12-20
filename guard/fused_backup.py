"""Config backups: daily automatic, on demand, restore with a safety copy first.

Backups are zips of the Klipper config folder in <config>/fused_backups (Moonraker serves them, so the
dashboard and app can download them). Symlinks (for example config/fused pointing into the Fused OS
folder) are left out and never written through on restore, so a restore can't change Fused OS itself.

Requests arrive through the _FUSED_BACKUP macro's `request` variable (see klipper/fused_backup.cfg).
"""
import json, logging, os, threading, time, zipfile

log = logging.getLogger("fused-backup")
MACRO = "_FUSED_BACKUP"
DIRNAME = "fused_backups"
MAX_FILE = 20 * 1024 * 1024          # skip anything bigger (videos, dumps)
SKIP_EXT = (".zip", ".mp4", ".mkv", ".jpg", ".jpeg", ".png", ".gcode", ".tmp")
KEEP_MANUAL = 10


class Backup(threading.Thread):
    def __init__(self, cfg, mr, data_dir, printing=None):
        super().__init__(daemon=True, name="fused-backup")
        self.cfg, self.mr = cfg, mr
        d = os.path.realpath(os.path.expanduser(data_dir))
        # data_dir is <config>/fused; the config folder is its parent (also when fused is a symlink)
        raw = os.path.expanduser(data_dir).rstrip("/")
        self.conf = os.path.dirname(raw) if os.path.basename(raw) == "fused" else d
        self.out = os.path.join(self.conf, DIRNAME)
        self.printing = printing or self._printing
        self.last_auto = 0.0

    # ---------------------------------------------------------------- helpers
    def _printing(self):
        try:
            st = self.mr.query("print_stats")
            return (st.get("print_stats") or {}).get("state", "") in ("printing", "paused")
        except Exception:
            return True                   # unknown: don't touch the config

    def var(self, k, v):
        try:
            from fused_guard import setvar
            setvar(self.mr, MACRO, k, v)
        except Exception as e:
            log.debug("setvar %s: %s", k, e)

    def files(self):
        """Every file to back up, relative to the config folder."""
        out = []
        for root, dirs, fs in os.walk(self.conf, followlinks=False):
            rel = os.path.relpath(root, self.conf)
            keep = []
            for d in dirs:
                p = os.path.join(root, d)
                if os.path.islink(p) or (rel == "." and d == DIRNAME) or d.startswith((".git", "__pycache__")):
                    continue
                keep.append(d)
            dirs[:] = keep
            for f in fs:
                p = os.path.join(root, f)
                if os.path.islink(p) or f.lower().endswith(SKIP_EXT):
                    continue
                try:
                    if os.path.getsize(p) > MAX_FILE:
                        continue
                except OSError:
                    continue
                out.append(os.path.normpath(os.path.join(rel, f)))
        return sorted(out)

    def listing(self):
        res = []
        if os.path.isdir(self.out):
            for f in os.listdir(self.out):
                if not f.endswith(".zip"):
                    continue
                p = os.path.join(self.out, f)
                kind = f.split("-", 1)[0]
                res.append({"name": f, "size": os.path.getsize(p), "time": int(os.path.getmtime(p)), "kind": kind})
        return sorted(res, key=lambda x: -x["time"])

    def publish(self, state=None, msg=None):
        if state is not None:
            self.var("state", state)
        if msg is not None:
            self.var("msg", msg[:200])
        self.var("list", self.listing()[:30])

    # ---------------------------------------------------------------- actions
    def backup(self, kind="manual"):
        os.makedirs(self.out, exist_ok=True)
        stamp, n = time.strftime("%Y%m%d-%H%M%S"), 1
        name = "%s-%s.zip" % (kind, stamp)
        while os.path.exists(os.path.join(self.out, name)):      # two in the same second
            n += 1; name = "%s-%s-%d.zip" % (kind, stamp, n)
        tmp = os.path.join(self.out, "." + name + ".part")
        fs = self.files()
        with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
            for rel in fs:
                try:
                    z.write(os.path.join(self.conf, rel), rel)
                except OSError as e:
                    log.debug("skip %s: %s", rel, e)
            z.writestr("FUSED_BACKUP.json", json.dumps({"time": int(time.time()), "files": len(fs), "kind": kind}))
        os.replace(tmp, os.path.join(self.out, name))
        self.prune()
        return name, len(fs)

    def prune(self):
        keep_auto = int(self.cfg_get("keep", 14) or 14)
        lst = self.listing()
        for kind, keep in (("auto", keep_auto), ("manual", KEEP_MANUAL), ("before", 5)):
            for x in [x for x in lst if x["kind"] == kind][keep:]:
                try:
                    os.remove(os.path.join(self.out, x["name"]))
                except OSError:
                    pass

    def cfg_get(self, k, d):
        try:
            v = (self.mr.query("gcode_macro " + MACRO).get("gcode_macro " + MACRO) or {}).get(k)
            return d if v is None else v
        except Exception:
            return d

    def safe_name(self, name):
        name = os.path.basename(str(name or ""))
        p = os.path.join(self.out, name)
        if not name.endswith(".zip") or not os.path.isfile(p):
            raise ValueError("no backup called %s" % name)
        return p

    def restore(self, name):
        if self.printing():
            raise ValueError("Not during a print")
        src = self.safe_name(name)
        safety, _ = self.backup("before")              # the config as it is now, in case the restore was a mistake
        changed = []
        conf_real = os.path.realpath(self.conf)
        with zipfile.ZipFile(src) as z:
            for m in z.infolist():
                if m.is_dir() or m.filename == "FUSED_BACKUP.json":
                    continue
                rel = os.path.normpath(m.filename)
                if rel.startswith("..") or os.path.isabs(rel) or rel.split(os.sep)[0] == DIRNAME:
                    continue
                dest = os.path.join(self.conf, rel)
                # never write through a symlink (config/fused -> the Fused OS folder)
                walk, bad = self.conf, False
                for part in rel.split(os.sep):
                    walk = os.path.join(walk, part)
                    if os.path.islink(walk):
                        bad = True; break
                if bad or not os.path.realpath(dest).startswith(conf_real + os.sep):
                    continue
                os.makedirs(os.path.dirname(dest), exist_ok=True)
                data = z.read(m)
                try:
                    if open(dest, "rb").read() == data:
                        continue
                except OSError:
                    pass
                tmp = dest + ".fused-restore"
                with open(tmp, "wb") as f:
                    f.write(data)
                os.replace(tmp, dest)
                changed.append(rel)
        return changed, safety

    def restart_after(self, changed):
        try:
            if any(os.path.basename(c) == "moonraker.conf" for c in changed):
                self.mr._req("/server/restart", b"{}", timeout=10)
                time.sleep(8)
            self.mr._req("/printer/restart", b"{}", timeout=10)
        except Exception as e:
            log.info("restart after restore: %s", e)

    # ---------------------------------------------------------------- loop
    def handle(self, req):
        try:
            if req == "now":
                self.publish("working", "Backing up")
                name, n = self.backup("manual")
                self.publish("done", "Saved %s (%d files)" % (name, n))
            elif req.startswith("restore:"):
                name = req.split(":", 1)[1]
                self.publish("working", "Restoring %s" % name)
                changed, safety = self.restore(name)
                self.publish("done", "Restored %s: %d files changed (your previous config is in %s). Restarting Klipper"
                             % (name, len(changed), safety))
                if changed:
                    self.restart_after(changed)
            elif req.startswith("delete:"):
                os.remove(self.safe_name(req.split(":", 1)[1]))
                self.publish("done", "Deleted")
            elif req.startswith("every:"):
                h = max(0, min(int(float(req.split(":", 1)[1])), 24 * 30))
                self.var("every_h", h)
                self.publish("done", "Automatic backup every %d h" % h if h else "Automatic backup off")
        except Exception as e:
            log.warning("backup %s: %s", req, e)
            self.publish("error", str(e))

    def tick(self):
        v = self.mr.query("gcode_macro " + MACRO).get("gcode_macro " + MACRO)
        if v is None:
            return False                   # fused_backup.cfg not included
        req = v.get("request") or ""
        if req:
            self.var("request", "")
            self.handle(req)
        every = float(v.get("every_h", 24) or 0)
        last = max(self.last_auto, float(v.get("last", 0) or 0))
        if every and time.time() - last > every * 3600 and not self.printing():
            try:
                name, n = self.backup("auto")
                self.last_auto = time.time()
                self.var("last", int(self.last_auto))
                self.publish("done", "Automatic backup %s (%d files)" % (name, n))
            except Exception as e:
                self.publish("error", "Automatic backup failed: %s" % e)
        return True

    def run(self):
        time.sleep(30)
        first = True
        while True:
            try:
                ok = self.tick()
                if ok and first:
                    first = False
                    latest = self.listing()
                    autos = [x for x in latest if x["kind"] == "auto"]
                    if autos:
                        self.last_auto = autos[0]["time"]
                    self.publish()
            except Exception as e:
                log.debug("backup loop: %s", e)
            time.sleep(3)
