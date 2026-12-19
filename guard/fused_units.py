"""Fused OS on printers installed with install_klipper_device.sh (Creality, Flashforge, Sovol ...): after an OTA
update, add the new parts of Fused OS to this printer's own config/fused/fused.cfg, one at a time, and keep each
only if this printer's Klipper still starts with it. A part Klipper rejects is taken out again and recorded in
config/fused/install.json, so an older Klipper never stops the printer.

(On a Pi installed with install.sh, config/fused/fused.cfg is a link to the repository's file and gets new parts
directly; nothing to do here.)
"""
import json, logging, os, re, time

log = logging.getLogger("fused-units")
INC = re.compile(r"^\[include ([^\]]+)\]", re.M)


def units(text):
    return INC.findall(text or "")


def plan(local_text, repo_text, skipped):
    have, skip = set(units(local_text)), set(skipped)
    return [u for u in units(repo_text) if u not in have and u not in skip]


def _write(path, text):
    tmp = path + ".new"
    with open(tmp, "w") as f:
        f.write(text)
    os.replace(tmp, path)


class Units:
    def __init__(self, mr, data_dir, kdir, wait=90, idle_poll=60):
        self.mr, self.dir, self.kdir, self.wait, self.idle_poll = mr, data_dir, kdir, wait, idle_poll
        self.cfg = os.path.join(data_dir, "fused.cfg")
        self.report = os.path.join(data_dir, "install.json")

    def device_install(self):
        return os.path.isfile(self.cfg) and not os.path.islink(self.cfg)

    def _report(self):
        try:
            return json.load(open(self.report))
        except Exception:
            return {}

    def todo(self):
        if not self.device_install():
            return []
        rep = self._report()
        return plan(open(self.cfg).read(), open(os.path.join(self.kdir, "fused.cfg")).read(),
                    [s.get("file") for s in rep.get("skipped", [])])

    def _klippy(self):
        try:
            return (self.mr._req("/server/info") or {}).get("klippy_state", "")
        except Exception:
            return ""

    def _restart_and_wait(self):
        try:
            self.mr._req("/printer/restart", b"{}")
        except Exception as e:
            log.debug("restart: %s", e)
        t = time.time()
        time.sleep(min(3, self.wait))
        while True:
            st = self._klippy()
            if st in ("ready", "error"):
                return st == "ready"
            if time.time() - t >= self.wait:
                return False
            time.sleep(2)

    def _idle(self):
        try:
            st = self.mr.query("print_stats", "webhooks")
            return (st.get("webhooks") or {}).get("state") == "ready" and \
                (st.get("print_stats") or {}).get("state", "") not in ("printing", "paused")
        except Exception:
            return False

    def sync(self, max_wait=24 * 3600):
        new = self.todo()
        if not new:
            return {"added": [], "skipped": []}
        t = time.time()
        while not self._idle():                        # never during a print
            if time.time() - t > max_wait:
                return {"added": [], "skipped": []}
            time.sleep(self.idle_poll)
        try:
            self.mr.say("Fused OS: adding new parts after the update (%s), restarting Klipper" % ", ".join(new))
        except Exception:
            pass
        added, skipped = [], []
        for u in new:
            base = open(self.cfg).read()
            _write(self.cfg, base.rstrip("\n") + "\n[include %s]\n" % u)
            if self._restart_and_wait():
                added.append(u)
                log.info("added %s", u)
                continue
            try:
                msg = (self.mr._req("/printer/info") or {}).get("state_message", "")[:300]
            except Exception:
                msg = ""
            _write(self.cfg, base)                     # take it out again: the printer must keep working
            self._restart_and_wait()
            skipped.append({"file": u, "error": msg or "Klipper did not start with it"})
            log.warning("left out %s: %s", u, msg)
        if skipped:
            rep = self._report()
            rep["skipped"] = (rep.get("skipped") or []) + skipped
            _write(self.report, json.dumps(rep))
        try:
            self.mr.say("Fused OS: %d new part(s) added%s" % (len(added), "; %d left out (this Klipper rejected them, "
                        "see Settings)" % len(skipped) if skipped else ""))
        except Exception:
            pass
        return {"added": added, "skipped": skipped}
