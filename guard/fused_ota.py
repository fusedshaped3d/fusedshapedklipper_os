"""Remote OTA updates started from the Fused Cloud app, from anywhere in the world.

The phone only sends "start" and then asks for progress. All the work runs here on the printer, so a phone
that loses signal, closes the app or goes through the relay does not break the update.

Order: Klipper and other extensions, then Moonraker (it restarts itself, we wait for it), then Fused OS last
(this service restarts with the new version and finishes the job from the saved state file).
Installs without git (Creality K2 from a zip) update Fused OS from the GitHub zip instead.

State file: <data_dir>/fused_ota.json, read by the phone through fused.update.progress.
"""
import json, logging, os, threading, time, urllib.error, urllib.parse

log = logging.getLogger("fused-ota")
EST = {"klipper": 150, "moonraker": 90, "fused-os": 60, "system": 300}   # rough seconds, for a moving progress bar
LATE = ("moonraker", "fused-os")                                          # these restart services: do them last


class Ota:
    def __init__(self, mr, data_dir, repo, notify=None, printing=None):
        self.mr, self.repo = mr, repo
        self.path = os.path.join(data_dir, "fused_ota.json")
        self.notify = notify or (lambda ev: None)
        self.printing = printing or self._printing
        self.lock = threading.Lock()
        self.job = self._load()
        self.cur = None                       # (step index, start time, estimate) while a step runs

    # ---------------------------------------------------------------- state
    def _load(self):
        try:
            with open(self.path) as f:
                return json.load(f)
        except Exception:
            return {"state": "idle"}

    def _save(self):
        tmp = self.path + ".tmp"
        with open(tmp, "w") as f:
            json.dump(self.job, f)
        os.replace(tmp, self.path)

    def _set(self, **kw):
        with self.lock:
            self.job.update(kw)
            self.job["t"] = time.time()
            self._save()
        self._publish()

    def _publish(self):
        """Mirror the job into Moonraker's database (namespace fused, key ota) so the printer's own screens,
        the Fused dashboard and Fused Touch, open the same update pop-up when the app starts an update."""
        try:
            body = json.dumps({"namespace": "fused", "key": "ota", "value": self.progress()}).encode()
            self.mr._req("/server/database/item", body, timeout=5)
        except Exception as e:                 # Moonraker restarting during its own update: next tick catches up
            log.debug("publish: %s", e)

    def _ticker(self):
        while self.job.get("state") == "running":
            time.sleep(2)
            self._publish()
        self._publish()

    def _step(self, i, state, msg=""):
        with self.lock:
            self.job["steps"][i]["state"] = state
            if msg:
                self.job["steps"][i]["msg"] = msg[:200]
            self.job["t"] = time.time()
            self._save()
        self._publish()

    def progress(self):
        """What the phone shows: state, percent, the step running and a short message."""
        with self.lock:
            j = dict(self.job)
            steps = j.get("steps") or []
        if steps:
            done = sum(1 for s in steps if s["state"] in ("done", "skipped"))
            part = 0.0
            if self.cur and j.get("state") == "running":
                i, t0, est = self.cur
                part = min(0.9, (time.time() - t0) / max(est, 1))
            pct = 100 if j.get("state") == "done" else int((done + part) / len(steps) * 100)
            j["pct"] = max(0, min(100, pct))
        else:
            j["pct"] = 100 if j.get("state") == "done" else (2 if j.get("state") == "running" else 0)
        j["version"] = self._local_version()
        return j

    # ---------------------------------------------------------------- helpers
    def _local_version(self):
        try:
            return open(os.path.join(self.repo, "VERSION")).read().strip()
        except Exception:
            return ""

    def _git(self):
        return os.path.isdir(os.path.join(self.repo, ".git"))

    def _printing(self):
        try:
            st = self.mr.query("print_stats")
            return (st.get("print_stats") or {}).get("state", "") in ("printing", "paused")
        except Exception:
            return False

    def _status(self, refresh=False):
        if refresh:
            for path in ("/machine/update/refresh", "/machine/update/status?refresh=true"):
                try:
                    self.mr._req(path, b"{}" if path.endswith("refresh") else None, timeout=120)
                    break
                except Exception as e:
                    log.debug("refresh %s: %s", path, e)
        return (self.mr._req("/machine/update/status", timeout=30) or {}).get("version_info") or {}

    def _wait_moonraker(self, secs=240):
        end = time.time() + secs
        time.sleep(5)
        while time.time() < end:
            try:
                self.mr._req("/server/info", timeout=5)
                return True
            except Exception:
                time.sleep(3)
        return False

    def _upgrade(self, name):
        """Moonraker 0.9+: /machine/update/upgrade?name=..  Older: /machine/update/{klipper,moonraker,client}."""
        q = urllib.parse.quote(name)
        tries = ["/machine/update/upgrade?name=" + q]
        tries.append("/machine/update/" + name if name in ("klipper", "moonraker", "system") else "/machine/update/client?name=" + q)
        last = None
        for path in tries:
            try:
                return self.mr._req(path, b"{}", timeout=1800)
            except Exception as e:
                code = getattr(e, "code", None)
                if code == 404:
                    last = e
                    continue
                if name == "moonraker" and code is None:
                    return None                    # Moonraker restarted itself mid-request: checked afterwards
                raise
        raise last or RuntimeError("update not supported")

    # ---------------------------------------------------------------- plan + run
    def plan(self):
        """[(name, from, to)] for everything with an update, in a safe order."""
        if not self._git():
            from fused_selfupdate import RAW_VERSION, vtuple
            import urllib.request
            remote = urllib.request.urlopen(RAW_VERSION, timeout=30).read().decode().strip()
            have = self._local_version()
            return [("fused-os", have, remote)] if vtuple(remote) > vtuple(have) else []
        vi = self._status(refresh=True)
        out = []
        for name, v in vi.items():
            if not isinstance(v, dict):
                continue
            if name == "system":
                continue                           # OS packages: long and needs care, left to the Updates page
            frm, to = v.get("version") or "", v.get("remote_version") or ""
            dirty = name == "fused-os" and (v.get("is_dirty") or v.get("is_valid") is False)
            if (frm and to and frm != to) or dirty:
                out.append((name, frm, to))
        out.sort(key=lambda x: (x[0] in LATE, LATE.index(x[0]) if x[0] in LATE else 0, x[0] != "klipper", x[0]))
        return out

    def start(self, by=None):
        """Answers at once: checking GitHub for updates can take a minute or two, longer than a phone waits."""
        with self.lock:
            busy = self.job.get("state") == "running" and time.time() - self.job.get("t", 0) < 1800
        if busy:
            return self.progress()
        if self.printing():
            raise ValueError("The printer is printing: update after the print finishes")
        self.job = {"state": "running", "started": time.time(), "msg": "Checking for updates", "steps": [],
                    "by": by or "app", "announced": self.job.get("announced", "")}
        self._set()
        threading.Thread(target=self._plan_and_run, daemon=True, name="fused-ota").start()
        threading.Thread(target=self._ticker, daemon=True, name="fused-ota-pub").start()
        return self.progress()

    def _plan_and_run(self):
        try:
            p = self.plan()
        except Exception as e:
            log.warning("OTA check failed: %s", e)
            return self._fail("Could not check for updates: %s" % e)
        if not p:
            self._set(state="done", steps=[], msg="Already up to date", finished=time.time())
            self.notify({"event": "update_done", "detail": "Already up to date"})
            return
        with self.lock:
            self.job["steps"] = [{"name": n, "from": f, "to": t, "state": "waiting"} for n, f, t in p]
        self._set(msg="Starting update")
        self._run()

    def _run(self):
        steps = self.job["steps"]
        try:
            for i, s in enumerate(steps):
                if s["state"] in ("done", "skipped"):
                    continue
                name = s["name"]
                self.cur = (i, time.time(), EST.get(name, 60))
                self._step(i, "running")
                self._set(msg="Updating %s" % name)
                if name == "fused-os" and not self._git():
                    self._zip_update(i)
                    return                         # the service restarts; resume() finishes the job
                if name == "fused-os":
                    v = self._status().get("fused-os") or {}
                    if v.get("is_dirty") or v.get("is_valid") is False:
                        self._set(msg="Fused OS had local changes: resetting them")
                        try:
                            self.mr._req("/machine/update/recover?name=fused-os&hard=false", b"{}", timeout=600)
                        except Exception as e:
                            log.warning("recover fused-os: %s", e)
                    self._set(pending_version=s.get("to") or "", pending_from=self._local_version())
                self._upgrade(name)
                if name == "moonraker":
                    self._set(msg="Moonraker is restarting")
                    if not self._wait_moonraker():
                        raise RuntimeError("Moonraker did not come back after its update")
                self._step(i, "done")
            self.cur = None
            self._finish()
        except Exception as e:
            self.cur = None
            log.warning("OTA failed: %s", e)
            self._fail(str(e))

    def _zip_update(self, i):
        from fused_selfupdate import ZIP_URL, install_zip
        import urllib.request
        self._set(msg="Downloading Fused OS", pending_from=self._local_version())
        data = urllib.request.urlopen(ZIP_URL, timeout=300).read()
        self._set(msg="Installing Fused OS")
        new = install_zip(data, self.repo)
        self._step(i, "done")
        self._set(pending_version=new, msg="Restarting Fused services")
        time.sleep(3)
        os._exit(0)                                # the service manager starts the new version

    def _finish(self):
        names = ", ".join("%s %s" % (s["name"], s.get("to") or "") for s in self.job.get("steps") or [])
        self._set(state="done", finished=time.time(), msg="Update completed: " + names if names else "Update completed")
        self.notify({"event": "update_done", "detail": self.job["msg"][:200]})

    def _fail(self, why):
        for i, s in enumerate(self.job.get("steps") or []):
            if s["state"] == "running":
                self._step(i, "failed", why)
        self._set(state="failed", finished=time.time(), msg=why[:240])
        self.notify({"event": "update_failed", "detail": why[:200]})

    # ---------------------------------------------------------------- automatic update check
    def auto_check(self, first=180, fused_every=3600, all_every=6 * 3600):
        """Moonraker only checks GitHub every few weeks unless someone presses "Check for updates", so new versions
        never showed by themselves. Check here instead: Fused OS every hour, everything every 6 h, only when idle.
        Only CHECKS: installing always waits for someone to press Update (app, dashboard or touchscreen)."""
        time.sleep(first)
        last_all = 0.0
        while True:
            try:
                if self.job.get("state") != "running" and not self.printing():
                    full = time.time() - last_all > all_every
                    path = "/machine/update/refresh" if full else "/machine/update/refresh?name=fused-os"
                    try:
                        self.mr._req(path, b"{}", timeout=180)
                        if full:
                            last_all = time.time()
                    except Exception as e:
                        log.debug("update check %s: %s", path, e)
                    self._announce()
            except Exception as e:
                log.debug("auto check: %s", e)
            time.sleep(fused_every)

    def _announce(self):
        """Tell the phones once per new version (push notification "Update available")."""
        if not self._git():
            from fused_selfupdate import RAW_VERSION, vtuple
            import urllib.request
            remote = urllib.request.urlopen(RAW_VERSION, timeout=30).read().decode().strip()
            avail = {"fused-os": remote} if vtuple(remote) > vtuple(self._local_version()) else {}
        else:
            vi = self._status()
            avail = {n: v.get("remote_version") for n, v in vi.items() if isinstance(v, dict) and n != "system"
                     and v.get("version") and v.get("remote_version") and v["version"] != v["remote_version"]}
        sig = ",".join("%s=%s" % kv for kv in sorted(avail.items()))
        with self.lock:
            seen = self.job.get("announced", "")
        if avail and sig != seen:
            self._set(announced=sig)
            names = {"fused-os": "Fused OS", "klipper": "Klipper", "moonraker": "Moonraker"}
            self.notify({"event": "update_available",
                         "detail": ", ".join("%s %s" % (names.get(n, n), v) for n, v in sorted(avail.items()))[:200]})
        return avail

    def resume(self):
        """Called when this service starts. A job that was updating Fused OS restarted us: finish it."""
        j = self.job
        if j.get("state") != "running":
            return
        steps = j.get("steps") or []
        if not steps:
            return self._fail("The update was interrupted while checking for updates: tap Update now again")
        fo = [i for i, s in enumerate(steps) if s["name"] == "fused-os"]
        if fo and steps[fo[0]]["state"] in ("running", "done"):
            now = self._local_version()
            if now and now != j.get("pending_from"):
                self._step(fo[0], "done")
            else:
                return self._fail("Fused OS did not change version (still %s)" % now)
            rest = [s for s in steps if s["state"] not in ("done", "skipped")]
            if not rest:
                return self._finish()
        if time.time() - j.get("t", 0) > 1800:
            return self._fail("The update was interrupted")
        threading.Thread(target=self._run, daemon=True, name="fused-ota").start()
        threading.Thread(target=self._ticker, daemon=True, name="fused-ota-pub").start()
