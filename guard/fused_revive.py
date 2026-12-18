#!/usr/bin/env python3
"""Fused Revive - automatic recovery from Klipper / Moonraker errors (like a Creality K2 or Bambu reboot).

Without it, a Klipper shutdown ("MCU shutdown", "Lost communication", "Timer too close", a TMC error)
or a crashed Klipper or Moonraker needs a manual FIRMWARE_RESTART or service restart. Fused Revive
watches for the stuck state and climbs a ladder, waiting after each step to see if it worked:

    1. FIRMWARE_RESTART        (Klipper state shutdown / error)
    2. RESTART                 (host software only)
    3. restart the klipper service
    4. restart the moonraker service   (also used first when Moonraker itself does not answer)

Safety: Klipper has already turned the heaters off before it shut down, and a restart does not turn
them on again. A failed print is not resumed here; Fused PLR offers that. To avoid restart loops on a
real hardware fault the number of recoveries is capped per hour (revive_max); after that Fused Revive
stops and leaves the error on screen. Settings in guard.conf: revive (true), revive_grace (seconds
to wait before acting), revive_max (per hour), revive_sudo (true: use `sudo -n systemctl`).
"""
import glob, os, shutil, json, logging, subprocess, threading, time

log = logging.getLogger("fused-revive")
LADDER = ("firmware_restart", "restart", "klipper_service", "moonraker_service")


def _bool(v, d):
    return d if v is None else str(v).strip().lower() in ("1", "true", "yes", "on")


class Revive(threading.Thread):
    def __init__(self, cfg, mr, cfgdir, sh=None, now=time.time):
        super().__init__(daemon=True, name="fused-revive")
        self.mr, self.dir, self.now = mr, cfgdir, now
        g = cfg.get
        self.enabled = _bool(g("revive", None), True)
        self.grace = float(g("revive_grace", 8)); self.maxph = int(g("revive_max", 6))
        self.sudo = _bool(g("revive_sudo", None), True)
        self.sh = sh or self._systemctl
        self.bad_since = None; self.rung = 0; self.rung_at = 0.0; self.hist = []
        self.last = {"state": "ok", "msg": "", "ts": 0}

    # -- helpers
    def _systemctl(self, svc):
        if getattr(self.mr, "remote", False) or not shutil.which("systemctl") or not os.path.isdir("/run/systemd/system"):
            # helper device, or a printer without systemd (Creality K1 BusyBox, K2 OpenWrt): restart through Moonraker,
            # or for Moonraker itself through the printer's own init script (/etc/init.d/S56moonraker_service ...)
            if not getattr(self.mr, "remote", False):
                for f in sorted(glob.glob("/etc/init.d/*%s*" % svc)):
                    if os.access(f, os.X_OK):
                        r = subprocess.run([f, "restart"], capture_output=True, text=True, timeout=90)
                        if r.returncode == 0:
                            return
            if svc == "klipper":
                try:
                    self.mr._req("/machine/services/restart?service=klipper", b"{}", timeout=30)
                except Exception:
                    self.mr._req("/printer/firmware_restart", b"{}", timeout=30)
                return
            raise RuntimeError("Moonraker is not answering and cannot be restarted from here")
        cmd = (["sudo", "-n"] if self.sudo else []) + ["systemctl", "restart", svc]
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
        if r.returncode:
            raise RuntimeError((r.stderr or r.stdout).strip()[:160])

    def probe(self):
        """-> ('ok'|'klipper_down'|'moonraker_down', message)"""
        try:
            info = self.mr._req("/server/info", timeout=5)
        except Exception as e:
            return "moonraker_down", str(e)[:120]
        st = info.get("klippy_state", "ready")
        if st == "ready":
            return "ok", ""
        if st == "startup":                    # Klipper is still starting: give it time
            return "starting", ""
        return "klipper_down", (info.get("klippy_message") or st)[:200].strip()

    def _act(self, rung):
        name = LADDER[rung]
        if name == "firmware_restart":
            self.mr._req("/printer/firmware_restart", b"{}", timeout=15)
        elif name == "restart":
            self.mr._req("/printer/restart", b"{}", timeout=15)
        elif name == "klipper_service":
            self.sh("klipper")
        else:
            self.sh("moonraker")
        return name

    def _budget(self):
        t = self.now(); self.hist = [h for h in self.hist if t - h < 3600]
        return len(self.hist) < self.maxph

    def tick(self):
        """One check; returns the action taken (or None). Separate from run() so it can be tested."""
        state, msg = self.probe(); t = self.now()
        if state in ("ok", "starting"):
            if self.bad_since is not None and state == "ok":
                self._recovered(msg)
            if state == "ok":
                self.bad_since, self.rung = None, 0
            return None
        if self.bad_since is None:
            self.bad_since, self.rung, self.rung_at, self.first_msg = t, (3 if state == "moonraker_down" else 0), 0.0, msg
            log.warning("Klipper problem detected (%s): %s", state, msg)
        if t - self.bad_since < self.grace or t - self.rung_at < self.grace * 2:
            return None
        if not self._budget():
            if self.last["state"] != "gave_up":
                self.last = {"state": "gave_up", "msg": "too many automatic restarts this hour: %s" % self.first_msg, "ts": t}
                log.error("Fused Revive stopped: %s", self.last["msg"])
            return None
        if self.rung >= len(LADDER):
            self.rung = 0
        try:
            name = self._act(self.rung)
        except Exception as e:
            name = LADDER[self.rung] + " failed: " + str(e)[:80]
        self.hist.append(t); self.rung_at = t; self.rung += 1
        self.last = {"state": "trying", "msg": "%s (%s)" % (name, self.first_msg), "ts": t}
        log.warning("Fused Revive: %s", name)
        return name

    def _recovered(self, _m):
        txt = "Fused Revive: recovered automatically after: %s" % getattr(self, "first_msg", "")
        self.last = {"state": "recovered", "msg": txt, "ts": self.now()}
        log.warning(txt)
        try:
            self.mr.gcode('RESPOND TYPE=error MSG="%s"' % txt.replace('"', "'")[:180])
        except Exception:
            pass

    def run(self):
        if not self.enabled:
            log.info("Fused Revive is off"); return
        log.info("Fused Revive on: grace %.0fs, max %d/hour", self.grace, self.maxph)
        while True:
            try:
                self.tick()
            except Exception as e:
                log.warning("revive tick: %s", e)
            time.sleep(2)
