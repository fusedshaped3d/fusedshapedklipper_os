"""Fused Link - phone pairing and remote access for Fused OS.

Runs inside the fused-guard service. It gives the printer a permanent identity, shows a
one-time signed QR code on the dashboard's "Connect phone" page, and lets up to 3 paired
phones watch and control the printer:

  * through a Fused relay (works from anywhere, the printer only makes an outbound connection)
  * directly on the same network (LAN server on port 7130, found by printer ID, not by IP)

Pairing is tied to keys, not to IP addresses: a phone stays paired until it is removed on the
printer or unpairs itself. Everything between phone and printer is end-to-end encrypted
(NaCl box, X25519 + XSalsa20-Poly1305); the relay only forwards ciphertext.

Protocol: docs/fused_link_protocol.md
"""
import asyncio, io, base64, hashlib, hmac, json, logging, os, secrets, threading, time, urllib.parse, urllib.request

log = logging.getLogger("fused-link")
MACRO = "_FUSED_LINK"
MAX_DEVICES = 3
PAIR_TTL = 600            # seconds a QR code stays valid
LAN_PORT = 7130
VERSION = 1

try:
    import nacl.signing, nacl.public, nacl.exceptions
except Exception:          # PyNaCl can't be built on some printer boards (Creality K1/K2): use the bundled
    try:                   # pure-Python version (identical bytes, tests/test_nacl_compat.py); else the page explains
        from fused_nacl import nacl
    except Exception:
        nacl = None


def b64e(b):
    return base64.urlsafe_b64encode(b).decode().rstrip("=")


def b64d(s):
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def new_printer_id():
    a = "ABCDEFGHJKMNPQRSTUVWXYZ23456789"            # no 0/O/1/I/L: easy to read aloud
    return "FX-" + "-".join("".join(secrets.choice(a) for _ in range(4)) for _ in range(3))


def pair_string(f):
    """Canonical text that the printer signs and the app verifies (order matters)."""
    return "|".join(str(f.get(k, "")) for k in ("v", "id", "k", "c", "r", "l", "n", "e"))


def pair_uri(f):
    return "fused://pair?" + urllib.parse.urlencode(f)


def proof(secret_b64, dev):
    """Phone proves it read the QR without ever sending the secret: HMAC(secret, device key)."""
    return b64e(hmac.new(b64d(secret_b64), dev.encode(), hashlib.sha256).digest())


FILE_ROOTS = ("gcodes", "timelapse")
TL_EXT = (".mp4", ".mkv", ".webm", ".gif", ".jpg", ".jpeg", ".png")
TL_KEYS = ("enabled", "mode", "autorender", "parkhead", "parkpos", "output_framerate", "hyperlapse_cycle",
           "variable_fps", "targetlength", "constant_rate_factor", "previewimage", "saveframes")

# Allow-list of what a phone may do. 'r' = viewer and owner, 'w' = owner only.
RPC = {
    "printer.objects.query": "r", "server.files.list": "r", "server.history.list": "r",
    "server.history.totals": "r", "server.files.metadata": "r", "camera.snapshot": "r", "camera.info": "r", "server.files.thumbnail": "r",
    "server.gcode_store": "r", "printer.gcode.help": "r", "server.job_queue.status": "r",
    "machine.system_info": "r", "machine.proc_stats": "r", "machine.update.status": "r",
    "printer.photo": "r", "guard.photo": "r", "printer.objects.list": "r", "machine.device_power.devices": "r",
    "server.files.read": "r", "printer.about": "r", "printer.boards": "r", "machine.timelapse.settings": "r", "machine.timelapse.lastframeinfo": "r",
    "machine.timelapse.render": "w", "machine.timelapse.set": "w",
    "printer.print.pause": "w", "printer.print.resume": "w", "printer.print.cancel": "w",
    "printer.print.start": "w", "printer.emergency_stop": "w", "printer.gcode.script": "w",
    "guard.set": "w", "tools.set": "w", "machine.device_power.post_device": "w",
    "server.files.delete_file": "w", "server.files.upload": "w",
    "server.job_queue.post_job": "w", "server.job_queue.delete_job": "w",
    "server.job_queue.start": "w", "server.job_queue.pause": "w",
    "machine.update.full": "w", "machine.services.restart": "w",
    "fused.update.start": "w", "fused.update.progress": "r",
    "printer.restart": "w", "printer.firmware_restart": "w",
}
GCODE_EXACT = {
    "G0", "G1", "G4", "G28", "G90", "G91", "G92", "M82", "M83", "M84",
    "M104", "M105", "M106", "M107", "M109", "M114", "M115", "M117",
    "M140", "M190", "M204", "M220", "M221", "M400", "M600",
    "SET_HEATER_TEMPERATURE", "SET_FAN_SPEED", "SET_TEMPERATURE_FAN_TARGET", "SET_LED", "SET_PIN",
    "SET_VELOCITY_LIMIT", "SET_GCODE_OFFSET", "SET_PRESSURE_ADVANCE",
    "SET_INPUT_SHAPER", "SHAPER_CALIBRATE", "TURN_OFF_HEATERS",
    "PAUSE", "RESUME", "CANCEL_PRINT", "RESPOND", "STATUS",
    "GET_POSITION", "QUERY_ENDSTOPS", "QUERY_PROBE", "PROBE",
    "PROBE_CALIBRATE", "Z_OFFSET_APPLY_PROBE", "Z_OFFSET_APPLY_ENDSTOP",
    "TESTZ", "ACCEPT", "ABORT", "SAVE_CONFIG", "SCREWS_TILT_CALCULATE",
    "BED_MESH_CALIBRATE", "BED_MESH_PROFILE", "BED_MESH_CLEAR", "PID_CALIBRATE",
    "LOAD_FILAMENT", "UNLOAD_FILAMENT",
    "T0", "T1", "T2", "T3", "T4", "T5", "T6", "T7",
    # multi-material: AFC (Box Turtle, Night Owl, QuattroBox, ViViD ...) internal commands
    "CHANGE_TOOL", "LANE_UNLOAD", "TOOL_UNLOAD", "TOOL_LOAD", "SET_MATERIAL", "SET_COLOR", "SET_WEIGHT",
    "SET_MAP", "SET_SPOOL_ID", "SET_RUNOUT", "LANE_MOVE", "HUB_LOAD", "LANE_RESET", "AFC_RESUME", "AFC_STATUS",
} | {"T%d" % n for n in range(8, 24)}
GCODE_PREFIX = ("FUSED_", "EXCLUDE_OBJECT", "_FUSED_GUARD_ACK", "TIMELAPSE_", "HYPERLAPSE", "MMU_", "BT_", "AFC_")
GCODE_DENY = {"FIRMWARE_RESTART", "RESTART", "M112", "SHUTDOWN", "RUN_SHELL_COMMAND"}
SERVICES_OK = {"klipper", "moonraker", "fused-guard", "klipper_mcu"}
STATUS = {"print_stats": None, "virtual_sdcard": ["progress"], "display_status": None, "webhooks": ["state", "state_message"],
          "heater_bed": ["temperature", "target"], "extruder": ["temperature", "target", "can_extrude"],
          "toolhead": ["homed_axes", "extruder", "position", "axis_minimum", "axis_maximum"],
          "gcode_macro _FUSED_GUARD": ["state", "last_alert", "enabled", "action", "threshold", "score", "checks", "checks_cfg"],
          "gcode_macro _FUSED_DRY": ["heater", "temp", "left"],
          "gcode_macro _FUSED_PLR": ["active", "file", "z", "layer"],
          "gcode_macro _FUSED_HEALTH": ["state", "score", "alerts", "components", "due"],
          "gcode_macro _FUSED_TOOLS": ["spools", "backup", "toolmap", "cal_state"],
          "exclude_object": ["objects", "excluded_objects", "current_object"],
          "fan": ["speed"], "gcode_move": ["speed_factor", "extrude_factor", "homing_origin"], "gcode_macro _FUSED_WATCH": ["events", "heaters", "drivers"],
          "gcode_macro _FUSED_MAINT": ["usage", "tasks", "due"],
          "gcode_macro _FUSED_LED": ["brightness", "lights_off", "idle_off", "idle_leds", "idle_t"], "gcode_macro _FUSED_BACKUP": ["state", "msg", "list", "every_h"],
          "gcode_macro _FUSED_RANGE": ["state", "scan", "built", "error"]}
EVENT_TEXT = {"print_started": "Print started", "print_complete": "Print finished", "print_error": "Print failed",
              "print_cancelled": "Print cancelled", "print_paused": "Print paused", "guard_alert": "AI Guard alert",
              "klipper_error": "Printer error", "watch": "Printer warning",
              "maint_due": "Maintenance due", "first_layer": "First layer checked",
              "update_done": "Update completed", "update_failed": "Update failed", "update_available": "Update available",
              "print_progress": "Printing"}
# how a push shows on the phone: one notification per print that updates in place (progress -> finished),
# alerts each their own (never hidden by the next one), progress silent
PUSH_TAG = {"print_progress": "print", "print_started": "print", "print_complete": "print", "print_cancelled": "print",
            "print_paused": "print", "print_error": "print-error", "update_available": "update", "update_done": "update",
            "update_failed": "update"}
QUIET = ("print_progress",)


def _hms(sec):
    sec = int(max(0, sec)); h, m = sec // 3600, (sec % 3600) // 60
    return "%d h %02d m" % (h, m) if h else "%d m" % max(1, m)


class Store:
    """identity.json: printer ID, keys and paired phones. Kept across updates; removed by factory reset."""

    def __init__(self, path):
        self.path = path
        try:
            self.d = json.load(open(path))
        except Exception:
            self.d = {}
        changed = False
        if not self.d.get("id"):
            self.d["id"] = new_printer_id(); changed = True
        if nacl and not self.d.get("sk"):
            self.d["sk"] = b64e(bytes(nacl.signing.SigningKey.generate())); changed = True
        self.d.setdefault("devices", []); self.d.setdefault("name", "")
        if changed:
            self.save()
        if nacl:
            self.sk = nacl.signing.SigningKey(b64d(self.d["sk"]))
            self.pk = b64e(bytes(self.sk.verify_key))
            self.box_sk = self.sk.to_curve25519_private_key()

    def save(self):
        tmp = self.path + ".tmp"
        os.makedirs(os.path.dirname(self.path), exist_ok=True)
        with open(tmp, "w") as f:
            json.dump(self.d, f, indent=1)
        os.chmod(tmp, 0o600); os.replace(tmp, self.path)

    def device(self, dev):
        return next((x for x in self.d["devices"] if x["key"] == dev), None)


def resolve_relay(v):
    """link_relay in guard.conf wins; empty uses the Fused OS default relay (relay/DEFAULT_RELAY,
    updated over the air with Fused OS) so new printers work from anywhere with no setup.
    link_relay = off keeps a printer on the local network only."""
    v = (v or "").strip()
    if v.lower() in ("off", "none", "no", "false", "lan"):
        return ""
    if v:
        return v
    p = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "relay", "DEFAULT_RELAY")
    try:
        for line in open(p):
            line = line.split("#", 1)[0].strip()
            if line.startswith(("wss://", "ws://")):
                return line
    except OSError:
        pass
    return ""


class Link(threading.Thread):
    def __init__(self, cfg, mr, data_dir):
        super().__init__(daemon=True, name="fused-link")
        self.cfg, self.mr, self.dir = cfg, mr, data_dir
        self.store = Store(os.path.join(data_dir, "identity.json"))
        from fused_display import Displays, PORT as DISPLAY_PORT
        self.display_port = int(cfg.get("display_port", DISPLAY_PORT) or DISPLAY_PORT) if hasattr(cfg, "get") else DISPLAY_PORT
        self.displays = Displays(self.store, self.publish_displays, mr_url=getattr(mr, "url", "http://127.0.0.1:7125"),
                                 say=getattr(mr, "say", None))
        self.relay = resolve_relay(cfg.get("link_relay", "") or "")
        self.lan = cfg.getboolean("link_lan", True) if hasattr(cfg, "getboolean") else True
        self.pending = None                       # current QR: {"c": secret, "e": expiry, "used": False}
        self.watchers = {}                        # device key -> send coroutine (live sessions)
        self.loop = None; self.relay_ws = None; self.state = "off"; self.zc = None
        self.prev_state = None; self.prev_guard = None; self.lan_ip = ""
        self._cam_url = ""; self._cam_ts = 0.0; self._snap_ts = 0.0; self._snap_b64 = ""; self._snap_cache = {}; self.cams = {}
        self._uploads = {}; self._macros_ok = set(); self._macros_ts = 0.0
        from fused_ota import Ota                 # remote OTA updates from the app (progress + completion)
        self.ota = Ota(mr, data_dir, os.path.dirname(os.path.dirname(os.path.abspath(__file__))), notify=self._notify_bg)

    def _notify_bg(self, ev):
        """Send an event to the phones from a worker thread (OTA progress runs outside the event loop)."""
        if not self.loop:
            return
        ev = dict(ev, printer=self.store.d.get("name") or self.store.d["id"], t=int(time.time()))
        try:
            asyncio.run_coroutine_threadsafe(self.notify(ev), self.loop)
        except Exception as e:
            log.debug("notify: %s", e)

    # ------------------------------------------------------------------ dashboard
    def var(self, k, v):
        from fused_guard import setvar
        try:
            setvar(self.mr, MACRO, k, v)
        except Exception as e:
            log.debug("could not set %s: %s", k, e)

    def publish_displays(self):
        v = self.displays.view()
        self.var("displays", v["displays"]); self.var("display_code", v["display_code"])
        self.var("max_displays", v["max_displays"]); self.var("display_port", self.display_port if self.lan else 0)

    def publish(self):
        d = self.store.d
        self.publish_displays()
        self.var("printer_id", d["id"]); self.var("name", d.get("name") or "")
        self.var("devices", [{k: x.get(k) for k in ("key", "name", "role", "added", "seen", "platform", "user", "email", "photo")} for x in d["devices"]])
        self.var("max_devices", MAX_DEVICES); self.var("state", self.state); self.var("relay", self.relay)
        self.var("lan", ("%s:%d" % (self.lan_ip, LAN_PORT)) if self.lan and self.lan_ip else "")
        self.var("pair", {"expires": int(self.pending["e"]), "qr": "fused/link_qr.svg", "txt": "fused/link_pair_url.txt"} if self.pending and not self.pending["used"] and self.pending["e"] > time.time() else {})
        self.var("error", "" if nacl else "PyNaCl is missing: restart fused-guard to install it (see logs/fused-deps.log)")

    def new_code(self):
        if not nacl:
            return
        if len(self.store.d["devices"]) >= MAX_DEVICES:
            self.pending = None; self.publish(); return
        c = b64e(secrets.token_bytes(16)); e = int(time.time() + PAIR_TTL)
        f = {"v": VERSION, "id": self.store.d["id"], "k": self.store.pk, "c": c, "r": self.relay,
             "l": ("%s:%d" % (self.lan_ip, LAN_PORT)) if self.lan and self.lan_ip else "", "n": self.store.d.get("name") or "", "e": e}
        f["s"] = b64e(self.store.sk.sign(pair_string(f).encode()).signature)
        self.pending = {"c": c, "e": e, "used": False}
        uri = pair_uri(f)
        qr_text = uri
        if self.relay.startswith(("wss://", "ws://")):           # any phone camera opens the Fused app straight away
            web = ("https://" if self.relay.startswith("wss://") else "http://") + self.relay.split("://", 1)[1].rstrip("/")
            qr_text = web + "/#pair=" + urllib.parse.quote(uri, safe="")
        try:
            import segno
            segno.make(qr_text, error="m").save(os.path.join(self.dir, "link_qr.svg"), kind="svg", scale=6, border=2,
                                             dark="#0b1020", light="#ffffff")
        except Exception as e:
            log.warning("QR not written: %s", e)
        with open(os.path.join(self.dir, "link_pair.txt"), "w") as fh:   # the fused:// URI, for copy/paste and tests
            fh.write(uri)
        os.chmod(os.path.join(self.dir, "link_pair.txt"), 0o600)
        with open(os.path.join(self.dir, "link_pair_url.txt"), "w") as fh:  # what the QR holds: a link to send to a phone
            fh.write(qr_text)
        os.chmod(os.path.join(self.dir, "link_pair_url.txt"), 0o600)
        self.publish()

    def handle_request(self, req):
        if req == "pair":
            self.new_code()
        elif req.startswith("remove:"):
            self.remove(req[7:], "removed on the printer")
        elif req.startswith("rename:"):
            self.store.d["name"] = req[7:][:40]; self.store.save(); self.publish()
        elif req.startswith("role:"):                       # role:<key>=owner|viewer
            k, _, r = req[5:].partition("=")
            x = self.store.device(k)
            if x and r in ("owner", "viewer"):
                x["role"] = r; self.store.save(); self.publish()
        elif req == "display_pair":                         # show a code for a touch-screen panel
            self.displays.show_code()
        elif req == "display_cancel":
            self.displays.cancel_code()
        elif req.startswith("display_remove:"):
            self.displays.remove(req[15:])
        elif req.startswith("display_rename:"):            # display_rename:<id>=<name>
            k, _, n = req[15:].partition("=")
            self.displays.rename(k, n)
        elif req == "reset":                                # factory reset of the link: new ID, no phones
            for x in list(self.store.d["devices"]):
                self.remove(x["key"], "printer was reset")
            try:
                os.remove(self.store.path)
            except Exception:
                pass
            self.store = Store(self.store.path); self.pending = None
            self.displays.store = self.store; self.store.d.setdefault("displays", []); self.displays.code = None
            self.relay_resend_hello()
            self.publish()

    def phone_photo_path(self, key):
        return os.path.join(self.dir, "phones", hashlib.sha1(key.encode()).hexdigest()[:16] + ".jpg")

    def save_phone_photo(self, key, data):
        """Store the phone's profile photo as config/fused/phones/<id>.jpg (Fused OS shows it); '' removes it."""
        path = self.phone_photo_path(key)
        raw = b""
        if data.startswith("data:image/") and ";base64," in data:
            try:
                raw = base64.b64decode(data.split(",", 1)[1])
            except Exception:
                raw = b""
        if not raw or len(raw) > 120_000 or raw[:3] != b"\xff\xd8\xff":   # small JPEGs only; anything else clears it
            try:
                os.remove(path)
            except OSError:
                pass
            return ""
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "wb") as f:
                f.write(raw)
            return "phones/%s?%d" % (os.path.basename(path), int(time.time()))
        except Exception:
            return ""

    def remove(self, key, why):
        x = self.store.device(key)
        if not x:
            return
        self.save_phone_photo(key, "")
        self.send_dev(key, {"op": "unpaired", "why": why})
        self.store.d["devices"] = [d for d in self.store.d["devices"] if d["key"] != key]
        self.store.save(); self.watchers.pop(key, None)
        self.relay_acl(); self.publish()
        log.info("phone %s removed (%s)", x.get("name"), why)

    # ------------------------------------------------------------------ crypto
    def box(self, dev):
        # the shared key is the same for every message to a phone: compute it once (was once per camera frame)
        bx = getattr(self, "_boxes", None)
        if bx is None:
            bx = self._boxes = {}
        b = bx.get(dev)
        if b is None:
            b = bx[dev] = nacl.public.Box(self.store.box_sk, nacl.signing.VerifyKey(b64d(dev)).to_curve25519_public_key())
            if len(bx) > 64:
                bx.pop(next(iter(bx)))
        return b

    def seal_bytes(self, dev, data):
        """Encrypt raw bytes (a camera JPEG) without wrapping them in JSON first: one base64, not two."""
        return b64e(bytes(self.box(dev).encrypt(data)))

    def seal(self, dev, obj):
        return b64e(bytes(self.box(dev).encrypt(json.dumps(obj).encode())))

    def open_(self, dev, blob):
        return json.loads(self.box(dev).decrypt(b64d(blob)).decode())

    # ------------------------------------------------------------------ messages from phones
    def on_pair(self, dev, body):
        """Unencrypted pairing request: {kind:'pair', name, platform, proof, push?}."""
        p = self.pending
        res = None
        if self.store.device(dev):
            res = {"ok": True, "again": True}
        elif not p or p["used"] or p["e"] < time.time():
            res = {"ok": False, "code": "expired", "msg": "This QR code has expired. Press New code on the printer."}
        elif len(self.store.d["devices"]) >= MAX_DEVICES:
            res = {"ok": False, "code": "limit", "msg": "This printer already has %d phones. Remove one on the printer first." % MAX_DEVICES}
        elif not hmac.compare_digest(str(body.get("proof", "")), proof(p["c"], dev)):
            res = {"ok": False, "code": "bad_proof", "msg": "QR code did not match. Scan it again."}
        else:
            try:
                nacl.signing.VerifyKey(b64d(dev))
            except Exception:
                return {"kind": "pair_result", "ok": False, "code": "bad_key"}
            p["used"] = True
            self.store.d["devices"].append({"key": dev, "name": str(body.get("name") or "Phone")[:40], "platform": str(body.get("platform") or "")[:16],
                                            "role": "owner", "added": int(time.time()), "seen": int(time.time()),
                                            "push": str(body.get("push") or "")[:4096]})
            self.store.save(); self.relay_acl(); self.publish()
            self.mr.say("Fused Link: %s connected" % body.get("name", "phone"))
            res = {"ok": True}
        if res.get("ok"):
            res["welcome"] = self.seal(dev, {"op": "welcome", "id": self.store.d["id"], "name": self.store.d.get("name") or "",
                                             "role": self.store.device(dev)["role"]})
        return dict(res, kind="pair_result")

    async def on_box(self, dev, blob, reply):
        x = self.store.device(dev)
        if not x:
            await reply({"kind": "error", "code": "not_paired"}); return
        try:
            m = self.open_(dev, blob)
        except Exception:
            await reply({"kind": "error", "code": "bad_box"}); return
        x["seen"] = int(time.time())
        op = m.get("op")
        if op == "rpc":
            out = await self.rpc(x, m)
            await reply({"kind": "box", "box": self.seal(dev, out)})
        elif op == "watch":
            if m.get("on", True):
                self.watchers[dev] = reply
            else:
                self.watchers.pop(dev, None)
        elif op == "cam":                           # live camera pushed to this phone
            st = self.cams.get(dev)
            if m.get("on", True):
                cfg = {"w": int(m.get("w", 960) or 960), "q": int(m.get("q", 70) or 70), "cam": max(0, int(m.get("cam", 0) or 0)), "fps": min(max(5, 30 // max(1, len(self.cams) + (0 if dev in self.cams else 1))), int(m.get("fps", 15) or 15)),
                       "win": min(4, max(1, int(m.get("win", 2) or 2))), "bin": bool(m.get("bin"))}
                if st and not st.get("on"):
                    st = None                     # stopped a moment ago (camera restart): start a fresh stream
                if st:
                    # the phone may have moved from Wi-Fi to the relay (or back): frames go out the way it asked last
                    if st.get("reply") is not reply:
                        st["ack"] = st.get("seq", 0)
                    st.update(cfg); st["ack_t"] = time.time(); st["reply"] = reply
                else:
                    st = dict(cfg, on=True, ack=0, ack_t=time.time(), reply=reply); self.cams[dev] = st
                    asyncio.ensure_future(self.cam_stream(dev, reply, st))
            elif st:
                st["on"] = False
        elif op == "camack":
            st = self.cams.get(dev)
            if st:
                st["ack"] = max(st["ack"], int(m.get("seq", 0) or 0)); st["ack_t"] = time.time()
        elif op == "push_token":
            x["push"] = str(m.get("token") or "")[:4096]; self.store.save()
        elif op == "prefs":                       # which events this phone wants as notifications
            x["mute"] = [str(e)[:24] for e in (m.get("mute") or [])][:16]; self.store.save()
        elif op == "whoami":                      # the phone's FusedCloud profile, shown in Fused OS → Connect phone
            nm = str(m.get("name") or "").strip()[:40]
            if nm:
                x["name"] = nm
            x["user"] = str(m.get("user") or "").strip()[:40]
            x["email"] = str(m.get("email") or "").strip()[:80]
            x["photo"] = self.save_phone_photo(dev, str(m.get("photo") or ""))
            self.store.save(); self.publish()
        elif op == "unpair":
            self.remove(dev, "removed on the phone")
        elif op == "ping":
            await reply({"kind": "box", "box": self.seal(dev, {"op": "pong", "t": time.time()})})

    # ---- camera: one frame, resized and recompressed on the printer (shared by snapshot RPC and the pushed stream)
    def frame(self, w=640, q=60, cam=0):
        now = time.time()
        w = min(max(int(w or 0), 0), 1920); qual = min(max(int(q or 60), 30), 92); cam = max(0, int(cam or 0))
        key = (w, qual, cam)
        hit = self._snap_cache.get(key)
        if hit and now - hit[0] < 0.06:
            return hit[1]
        if not isinstance(self._cam_url, list) or now - self._cam_ts > 60:
            cams = [w for w in self.mr.webcams() if w.get("enabled", True)]
            urls = [(c.get("snapshot_url") or "/webcam/?action=snapshot") for c in cams] or ["/webcam/?action=snapshot"]
            self._cam_url, self._cam_ts = [("http://127.0.0.1" + u) if u.startswith("/") else u for u in urls], now
        url = self._cam_url[min(cam, len(self._cam_url) - 1)]
        try:
            import fused_camfeed                                 # one shared live stream, not a snapshot per frame
            img = fused_camfeed.get(url)
        except Exception:
            self._cam_ts = 0                                     # crowsnest restarted or its address changed: look again
            raise
        if w:
            try:
                from PIL import Image
                im = Image.open(io.BytesIO(img))
                if im.width > w:
                    im.draft("RGB", (w, w)); im = im.resize((w, max(1, im.height * w // im.width)), Image.BILINEAR)
                b = io.BytesIO(); im.convert("RGB").save(b, "JPEG", quality=qual); img = b.getvalue()
            except Exception:
                pass
        b64 = base64.b64encode(img).decode()
        self._snap_cache[key] = (time.time(), b64)
        if len(self._snap_cache) > 6:
            self._snap_cache.pop(next(iter(self._snap_cache)))
        return b64

    async def cam_stream(self, dev, reply, st):
        """Push frames to one phone without waiting for a request: at most `win` frames in flight,
        the phone acknowledges each one it has shown, so a slow network gets fewer frames, never a backlog."""
        loop = asyncio.get_running_loop(); seq = 0
        try:
            while st["on"] and time.time() - st["ack_t"] < 15:
                if seq - st["ack"] >= st["win"]:
                    await asyncio.sleep(0.01); continue
                t0 = time.time()
                try:
                    jpeg = await loop.run_in_executor(None, self.frame, st["w"], st["q"], st.get("cam", 0))
                except Exception as e:
                    try:
                        await st.get("reply", reply)({"kind": "box", "box": self.seal(dev, {"op": "frame", "err": str(e)[:120]})})
                    except Exception:
                        pass
                    await asyncio.sleep(2); continue
                seq += 1; st["seq"] = seq
                try:
                    meta = {"op": "frame", "seq": seq, "cam": st.get("cam", 0), "t": time.time()}
                    if st.get("bin"):          # newer app: picture encrypted as bytes, ~25 % smaller than JSON+base64
                        meta["bin"] = 1
                        msg = {"kind": "box", "box": self.seal(dev, meta), "jb": self.seal_bytes(dev, base64.b64decode(jpeg))}
                    else:
                        meta["jpeg"] = jpeg
                        msg = {"kind": "box", "box": self.seal(dev, meta)}
                    await st.get("reply", reply)(msg)
                except Exception:
                    await asyncio.sleep(0.5)       # that way is closed: wait for the phone to ask again (it does within 8 s)
                gap = 1.0 / max(1, st["fps"]) - (time.time() - t0)
                if gap > 0:
                    await asyncio.sleep(gap)
        except Exception as e:
            log.debug("cam stream ended: %s", e)
        finally:
            if self.cams.get(dev) is st:
                self.cams.pop(dev, None)

    async def rpc(self, dev, m):
        meth, params, rid = m.get("method", ""), m.get("params") or {}, m.get("id")
        need = RPC.get(meth)
        if not need:
            return {"op": "error", "id": rid, "code": "not_allowed", "err_code": "FG-301", "msg": "%s is not available remotely" % meth}
        if need == "w" and dev.get("role") != "owner":
            return {"op": "error", "id": rid, "code": "viewer", "err_code": "FG-302", "msg": "This phone can only watch"}
        if meth == "printer.gcode.script":
            lines = [l.strip() for l in str(params.get("script", "")).splitlines() if l.strip()]
            def _ok_cmd(line):
                cmd = line.split()[0].upper()
                if cmd in GCODE_DENY:
                    return False
                if cmd in GCODE_EXACT or cmd.startswith(GCODE_PREFIX) or cmd in self._macros_ok:
                    return True
                return False
            if not lines or any(not _ok_cmd(l) for l in lines):
                return {"op": "error", "id": rid, "code": "not_allowed", "err_code": "FG-301", "msg": "Only safe commands are allowed remotely"}
        try:
            res = await asyncio.get_running_loop().run_in_executor(None, self.call, meth, params)
            return {"op": "result", "id": rid, "result": res}
        except Exception as e:
            code, msg = explain_error(e, meth)
            return {"op": "error", "id": rid, "code": "failed", "err_code": code, "msg": msg}

    def call(self, meth, p):
        q = urllib.parse.quote
        if meth == "printer.objects.query":
            objs = p.get("objects") or STATUS
            return self.mr._req("/printer/objects/query?" + "&".join(q(k) + ("=" + ",".join(v) if v else "") for k, v in objs.items()))
        if meth == "server.files.list":
            root = str(p.get("root", "gcodes"))
            if root not in FILE_ROOTS:
                raise ValueError("folder not allowed")
            return self.mr._req("/server/files/list?root=" + root)
        if meth == "server.files.read":               # timelapse videos and their preview images, in chunks
            root, path = str(p.get("root", "timelapse")), str(p.get("path", "")).lstrip("/")
            if root != "timelapse" or not path or ".." in path.split("/") or not path.lower().endswith(TL_EXT):
                raise ValueError("file not allowed")
            off, ln = max(0, int(p.get("offset", 0))), max(1, min(int(p.get("length", 512_000)), 768_000))
            req = urllib.request.Request(self.mr.url + "/server/files/timelapse/" + q(path),
                                         headers={"Range": "bytes=%d-%d" % (off, off + ln - 1)})
            with urllib.request.urlopen(req, timeout=30) as r:
                data = r.read(ln + 1)[:ln]
                cr = r.headers.get("Content-Range", "")
                size = int(cr.rsplit("/", 1)[1]) if "/" in cr and cr.rsplit("/", 1)[1].isdigit() else int(r.headers.get("Content-Length", len(data)))
                if r.status == 200 and off:            # server ignored Range: cut it ourselves
                    data = b""
            return {"data": base64.b64encode(data).decode(), "offset": off, "size": size}
        if meth == "printer.about":                   # everything the phone's "Printer" page shows
            out = {"printer_id": self.store.d.get("id", ""), "name": self.store.d.get("name") or "", "relay": self.relay or "",
                   "lan": ("%s:%d" % (self.lan_ip, LAN_PORT)) if self.lan and self.lan_ip else "",
                   "phones": len(self.store.d.get("devices", [])), "max_phones": MAX_DEVICES}
            try:
                with open(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "VERSION")) as f:
                    out["fused"] = f.read().strip()
            except Exception:
                out["fused"] = ""
            for k, path in (("printer", "/printer/info"), ("server", "/server/info"), ("system", "/machine/system_info")):
                try:
                    out[k] = self.mr._req(path)
                except Exception:
                    out[k] = {}
            try:
                objs = self.mr._req("/printer/objects/list").get("objects", [])
                mcus = [o for o in objs if o == "mcu" or o.startswith("mcu ")]
                qs = "&".join(q(m) + "=mcu_version,mcu_constants" for m in mcus) + "&configfile=settings&toolhead=axis_minimum,axis_maximum"
                st = self.mr._req("/printer/objects/query?" + qs).get("status", {})
                se = (st.get("configfile") or {}).get("settings") or {}
                out["mcus"] = [{"name": m, "version": (st.get(m) or {}).get("mcu_version", ""),
                                "chip": ((st.get(m) or {}).get("mcu_constants") or {}).get("MCU", "")} for m in mcus]
                out["kinematics"] = (se.get("printer") or {}).get("kinematics", "")
                out["max_velocity"] = (se.get("printer") or {}).get("max_velocity")
                out["max_accel"] = (se.get("printer") or {}).get("max_accel")
                out["axis_max"] = (st.get("toolhead") or {}).get("axis_maximum")
                out["axis_min"] = (st.get("toolhead") or {}).get("axis_minimum")
                out["objects"] = len(objs)
            except Exception:
                pass
            try:
                out["cameras"] = len([w for w in self.mr.webcams() if w.get("enabled", True)])
            except Exception:
                out["cameras"] = 0
            return out
        if meth == "printer.boards":
            return boards_info(self.mr)
        if meth == "machine.timelapse.settings":
            return self.mr._req("/machine/timelapse/settings")
        if meth == "machine.timelapse.lastframeinfo":
            return self.mr._req("/machine/timelapse/lastframeinfo")
        if meth == "machine.timelapse.render":
            return self.mr._req("/machine/timelapse/render", b"{}")
        if meth == "machine.timelapse.set":
            ok = {k: v for k, v in (p or {}).items() if k in TL_KEYS and isinstance(v, (bool, int, float, str))}
            if not ok:
                raise ValueError("nothing to change")
            return self.mr._req("/machine/timelapse/settings?" + "&".join(q(k) + "=" + q(str(v).lower() if isinstance(v, bool) else str(v)) for k, v in ok.items()), b"{}")
        if meth == "server.files.metadata":
            return self.mr._req("/server/files/metadata?filename=" + q(str(p.get("filename", ""))))
        if meth == "server.history.list":
            return self.mr._req("/server/history/list?limit=%d" % min(int(p.get("limit", 20)), 50))
        if meth == "server.history.totals":
            return self.mr._req("/server/history/totals")
        if meth == "guard.photo":                    # picture saved when AI Guard raised an alert / checked layer 1
            name = {"alert": "guard_alert.jpg", "first_layer": "guard_first_layer.jpg"}.get(str(p.get("which", "alert")))
            if not name:
                raise ValueError("unknown photo")
            pp = os.path.join(self.dir, name)
            if not os.path.exists(pp):
                return {"jpeg": "", "t": 0}
            with open(pp, "rb") as f:
                return {"jpeg": base64.b64encode(f.read(600_000)).decode(), "t": int(os.path.getmtime(pp))}
        if meth == "printer.photo":
            pp = os.path.join(self.dir, "printer_photo.jpg")
            if os.path.exists(pp):
                with open(pp, "rb") as f:
                    return {"jpeg": base64.b64encode(f.read(400_000)).decode(), "source": "photo"}
            return dict(self.call("camera.snapshot", {}), source="camera")
        if meth == "printer.photo.set":
            raw = base64.b64decode(str(p.get("jpeg", "")))
            if not raw or len(raw) > 400_000:
                raise ValueError("photo must be 1B–400KB")
            pp = os.path.join(self.dir, "printer_photo.jpg")
            os.makedirs(self.dir, exist_ok=True)
            with open(pp, "wb") as f:
                f.write(raw)
            return {"ok": True}
        if meth == "guard.set":
            cmds = []
            if "enabled" in p:
                cmds.append("SET_GCODE_VARIABLE MACRO=_FUSED_GUARD VARIABLE=enabled VALUE=%s" % ("True" if p["enabled"] else "False"))
            if "action" in p and p["action"] in ("pause", "notify"):
                cmds.append("SET_GCODE_VARIABLE MACRO=_FUSED_GUARD VARIABLE=action VALUE='\"%s\"'" % p["action"])
            if "threshold" in p:
                th = max(0.2, min(0.95, float(p["threshold"])))
                cmds.append("SET_GCODE_VARIABLE MACRO=_FUSED_GUARD VARIABLE=threshold VALUE=%.2f" % th)
            if "auto_off" in p:
                ao = str(p["auto_off"] or "").replace("'", "").replace('"', "")[:40]
                cmds.append("SET_GCODE_VARIABLE MACRO=_FUSED_GUARD VARIABLE=auto_off VALUE='\"%s\"'" % ao)
            if "checks_cfg" in p and isinstance(p["checks_cfg"], dict):
                cur_cfg = (self.mr.query("gcode_macro _FUSED_GUARD").get("gcode_macro _FUSED_GUARD") or {}).get("checks_cfg") or {}
                for k, v in p["checks_cfg"].items():
                    if isinstance(k, str) and k.replace("_", "").isalnum() and isinstance(v, dict):
                        cur_cfg[k] = {"on": bool(v.get("on", True)), "action": v.get("action") if v.get("action") in ("pause", "notify") else "pause"}
                cmds.append("SET_GCODE_VARIABLE MACRO=_FUSED_GUARD VARIABLE=checks_cfg VALUE=%r" % repr(cur_cfg))
            if not cmds:
                raise ValueError("nothing to update")
            return self.mr.gcode("\n".join(cmds))
        if meth == "tools.set":
            cmds = []
            if "backup" in p:
                cmds.append("SET_GCODE_VARIABLE MACRO=_FUSED_TOOLS VARIABLE=backup VALUE=%s" % ("True" if p["backup"] else "False"))
            if "spools" in p and isinstance(p["spools"], dict):
                cur_sp = (self.mr.query("gcode_macro _FUSED_TOOLS").get("gcode_macro _FUSED_TOOLS") or {}).get("spools") or {}
                for tname, info in p["spools"].items():
                    if isinstance(tname, str) and tname.startswith("T") and tname[1:].isdigit() and isinstance(info, dict):
                        cur_sp[tname] = {k: str(info.get(k, ""))[:32] for k in ("type", "color", "brand") if info.get(k) is not None}
                cmds.append("SET_GCODE_VARIABLE MACRO=_FUSED_TOOLS VARIABLE=spools VALUE=%r" % repr(cur_sp))
            if not cmds:
                raise ValueError("nothing to update")
            return self.mr.gcode("\n".join(cmds))
        if meth == "machine.device_power.post_device":
            dev = str(p.get("device", "")).strip()
            act = str(p.get("action", "")).lower()
            if not dev or act not in ("on", "off", "toggle"):
                raise ValueError("invalid power device or action")
            return self.mr._req("/machine/device_power/device?device=" + q(dev) + "&action=" + act, b"{}")
        if meth == "camera.snapshot":
            return {"jpeg": self.frame(p.get("w", 640), p.get("q", 60), p.get("cam", 0))}
        if meth == "camera.info":                     # lets the phone play the camera's own stream on the same Wi-Fi
            cams = [w for w in self.mr.webcams() if w.get("enabled", True)]; c = cams[0] if cams else {}
            return {"lan_ip": self.lan_ip or self.lan_address(),
                    "cams": [{"name": w.get("name") or "Camera %d" % (i + 1), "stream": w.get("stream_url") or "", "snapshot": w.get("snapshot_url") or "",
                              "service": w.get("service", ""), "rotation": w.get("rotation", 0)} for i, w in enumerate(cams)],
                    "stream": c.get("stream_url") or "/webcam/?action=stream",
                    "snapshot": c.get("snapshot_url") or "/webcam/?action=snapshot", "service": c.get("service", ""),
                    "rotation": c.get("rotation", 0), "flip_h": c.get("flip_horizontal", False), "flip_v": c.get("flip_vertical", False),
                    "push": True}
        if meth == "server.files.thumbnail":
            path = str(p.get("path", "")).lstrip("/")
            if not path or ".." in path.split("/") or not path.lower().endswith((".png", ".jpg", ".jpeg", ".qoi")):
                raise ValueError("bad thumbnail path")
            with urllib.request.urlopen(self.mr.url + "/server/files/gcodes/" + q(path), timeout=8) as r:
                img = r.read(300_000)
            return {"png": base64.b64encode(img).decode()}
        if meth == "printer.print.start":
            return self.mr._req("/printer/print/start?filename=" + q(str(p.get("filename", ""))), b"{}")
        if meth == "printer.gcode.script":
            return self.mr.gcode(str(p.get("script", "")), timeout=900)   # calibrations (PID, mesh, shaper) take minutes
        if meth == "server.gcode_store":
            return self.mr._req("/server/gcode_store?count=%d" % min(max(1, int(p.get("count", 50))), 200))
        if meth == "printer.gcode.help":
            hp = self.mr._req("/printer/gcode/help")
            if isinstance(hp, dict):
                self._macros_ok = {k.upper() for k in hp if k.upper() not in GCODE_DENY and not k.upper().startswith("G10")}
            return hp
        if meth == "server.job_queue.status":
            return self.mr._req("/server/job_queue/status")
        if meth == "server.job_queue.post_job":
            return self.mr._req("/server/job_queue/job", json.dumps({"filenames": [str(x) for x in (p.get("filenames") or [])]}).encode())
        if meth == "server.job_queue.delete_job":
            qs = "all=true" if p.get("all") else "&".join("job_ids=" + q(str(i)) for i in (p.get("job_ids") or []))
            req = urllib.request.Request(self.mr.url + "/server/job_queue/job?" + qs, method="DELETE")
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.loads(r.read().decode()).get("result", {})
        if meth == "server.files.delete_file":
            path = str(p.get("path", "")).lstrip("/")
            if not path or ".." in path.split("/"):
                raise ValueError("bad file path")
            root = "timelapse" if path.startswith("timelapse/") else "gcodes"
            if root == "timelapse":
                path = path[len("timelapse/"):]
                if not path.lower().endswith(TL_EXT):
                    raise ValueError("file not allowed")
            req = urllib.request.Request(self.mr.url + "/server/files/" + root + "/" + q(path), method="DELETE")
            with urllib.request.urlopen(req, timeout=10) as r:
                return json.loads(r.read().decode()).get("result", {})
        if meth == "server.files.upload":
            name = os.path.basename(str(p.get("filename", "")).strip())
            if not name or not name.lower().endswith((".gcode", ".g", ".gco")):
                raise ValueError("invalid gcode filename")
            raw = base64.b64decode(str(p.get("content", "")))
            uid = str(p.get("upload_id", ""))
            idx, tot = int(p.get("chunk_idx", 0)), int(p.get("chunk_total", 1))
            if tot > 1 and uid:
                buf = self._uploads.setdefault(uid, {})
                buf[idx] = raw
                if len(buf) < tot:
                    return {"chunk": idx + 1, "total": tot}
                raw = b"".join(buf[i] for i in range(tot))
                self._uploads.pop(uid, None)
            if len(raw) > 12_000_000:
                raise ValueError("file too large for remote upload (max 12 MB)")
            bd = "----FusedBoundary" + secrets.token_hex(8)
            body = (f"--{bd}\r\nContent-Disposition: form-data; name=\"file\"; filename=\"{name}\"\r\n"
                    f"Content-Type: application/octet-stream\r\n\r\n").encode() + raw + f"\r\n--{bd}--\r\n".encode()
            req = urllib.request.Request(self.mr.url + "/server/files/upload", data=body,
                                         headers={"Content-Type": f"multipart/form-data; boundary={bd}"})
            with urllib.request.urlopen(req, timeout=30) as r:
                return json.loads(r.read().decode()).get("result", {})
        if meth == "machine.services.restart":
            svc = str(p.get("service", "")).strip()
            if svc not in SERVICES_OK:
                raise ValueError("service not allowed")
            return self.mr._req("/machine/services/restart?service=" + q(svc), b"{}")
        if meth in ("fused.update.start", "machine.update.full"):
            # runs in the background on the printer; the phone follows it with fused.update.progress
            return self.ota.start()
        if meth == "fused.update.progress":
            return self.ota.progress()
        simple_get = {"machine.system_info": "/machine/system_info",
                      "machine.proc_stats": "/machine/proc_stats",
                      "machine.update.status": "/machine/update/status",
                      "printer.objects.list": "/printer/objects/list",
                      "machine.device_power.devices": "/machine/device_power/devices"}
        if meth in simple_get:
            return self.mr._req(simple_get[meth])
        path = {"printer.print.pause": "/printer/print/pause", "printer.print.resume": "/printer/print/resume",
                "printer.print.cancel": "/printer/print/cancel", "printer.emergency_stop": "/printer/emergency_stop",
                "server.job_queue.start": "/server/job_queue/start", "server.job_queue.pause": "/server/job_queue/pause",
                "printer.restart": "/printer/restart", "printer.firmware_restart": "/printer/firmware_restart"}[meth]
        return self.mr._req(path, b"{}")

    # ------------------------------------------------------------------ transport helpers
    def send_dev(self, dev, obj):
        """Encrypt and send to one phone over whatever path it is connected on (best effort)."""
        if not nacl or not self.loop:
            return
        msg = {"kind": "box", "box": self.seal(dev, obj)}
        r = self.watchers.get(dev)
        if r:
            asyncio.run_coroutine_threadsafe(r(msg), self.loop)
        elif self.relay_ws:
            asyncio.run_coroutine_threadsafe(self.relay_send({"t": "send", "to": dev, "body": msg}), self.loop)

    async def relay_send(self, m):
        try:
            if self.relay_ws:
                await self.relay_ws.send(json.dumps(m))
        except Exception:
            pass

    def relay_acl(self):
        if self.loop and self.relay_ws:
            asyncio.run_coroutine_threadsafe(self.relay_send({"t": "acl", "devs": [x["key"] for x in self.store.d["devices"]]}), self.loop)

    def relay_resend_hello(self):
        if self.loop and self.relay_ws:
            asyncio.run_coroutine_threadsafe(self.relay_ws.close(), self.loop)

    async def session(self, recv, send, src):
        """One authenticated phone connection (LAN). Relay messages use handle_relay instead."""
        nonce = b64e(secrets.token_bytes(24))
        await send({"t": "challenge", "nonce": nonce, "id": self.store.d["id"], "k": self.store.pk})
        hello = await recv()
        dev = hello.get("key", "")
        try:
            nacl.signing.VerifyKey(b64d(dev)).verify(nonce.encode(), b64d(hello.get("sig", "")))
        except Exception:
            await send({"t": "error", "code": "auth"}); return
        await send({"t": "ready"})

        async def reply(m):
            await send(m)
        try:
            while True:
                m = await recv()
                body = m.get("body") or {}
                if body.get("kind") == "pair":
                    await send(self.on_pair(dev, body))
                elif body.get("kind") == "box":
                    await self.on_box(dev, body.get("box", ""), reply)
        finally:
            if self.watchers.get(dev) is reply:
                self.watchers.pop(dev, None)

    async def lan_server(self):
        import websockets

        async def handler(ws):
            async def recv():
                return json.loads(await asyncio.wait_for(ws.recv(), 3600))

            async def send(m):
                await ws.send(json.dumps(m))
            try:
                await self.session(recv, send, "lan")
            except Exception:
                pass
        try:
            async with websockets.serve(handler, "0.0.0.0", LAN_PORT, max_size=4_000_000):
                log.info("LAN link on port %d", LAN_PORT)
                await asyncio.Future()
        except Exception as e:
            log.warning("LAN link not started: %s", e)

    async def relay_client(self):
        import websockets
        delay = 2
        while True:
            try:
                # a slow home upload carrying camera frames can hold a pong back for many seconds: a 10 s timeout
                # dropped the link every few minutes (app: "Connecting", camera stuck). Allow a full minute.
                async with websockets.connect(self.relay, max_size=4_000_000, ping_interval=25, ping_timeout=60,
                                              open_timeout=25, close_timeout=5) as ws:
                    ch = json.loads(await ws.recv())
                    await ws.send(json.dumps({"t": "hello", "role": "printer", "id": self.store.d["id"], "key": self.store.pk,
                                              "sig": b64e(self.store.sk.sign(ch["nonce"].encode()).signature)}))
                    ok = json.loads(await ws.recv())
                    if ok.get("t") != "ready":
                        raise RuntimeError(ok.get("code") or "relay refused")
                    self.relay_ws, self.state, delay = ws, "online", 2
                    self.relay_acl(); self.publish()
                    log.info("connected to relay %s as %s", self.relay, self.store.d["id"])
                    async for raw in ws:
                        m = json.loads(raw)
                        if m.get("t") != "from":
                            continue
                        dev, body = m.get("dev", ""), m.get("body") or {}

                        async def reply(out, dev=dev):
                            await self.relay_send({"t": "send", "to": dev, "body": out})
                        if body.get("kind") == "pair":
                            await reply(self.on_pair(dev, body))
                        elif body.get("kind") == "box":
                            asyncio.create_task(self.on_box(dev, body.get("box", ""), reply))
            except Exception as e:
                log.info("relay: %s (retry in %ds)", e, delay)
            self.relay_ws = None
            self.state = "lan" if self.lan else "off"; self.publish()
            await asyncio.sleep(delay); delay = min(delay * 2, 30)

    # ------------------------------------------------------------------ live status, events, push
    def klippy_state(self):
        """Minimal status when the full object query fails (Klipper not ready)."""
        try:
            pi = self.mr._req("/printer/info", timeout=4)
            return {"webhooks": {"state": pi.get("state", "error"), "state_message": pi.get("state_message", "")}}
        except Exception:
            try:
                si = self.mr._req("/server/info", timeout=4)
                return {"webhooks": {"state": si.get("klippy_state", "disconnected"),
                                     "state_message": "Klipper is not connected to Moonraker (%s)" % si.get("klippy_state", "?")}}
            except Exception:
                return {"webhooks": {"state": "disconnected", "state_message": "Moonraker is not responding"}}

    async def watcher(self):
        loop = asyncio.get_running_loop()
        last_sig, last_sent = None, 0.0
        while True:
            await asyncio.sleep(0.6 if self.watchers else 1.5)
            try:
                st = await loop.run_in_executor(None, self.call, "printer.objects.query", {})
                st = st.get("status", st)
            except Exception:
                # Klipper is shut down, restarting or not connected: still tell the phones its real state,
                # otherwise they keep showing old readings as "Connecting".
                st = await loop.run_in_executor(None, self.klippy_state)
                if not st:
                    continue
            sig = json.dumps(st, sort_keys=True, default=str)
            if sig != last_sig or time.time() - last_sent > 4:      # unchanged status is only a 4 s heartbeat
                last_sig, last_sent = sig, time.time()
                for dev, send in list(self.watchers.items()):
                    if self.store.device(dev):
                        try:
                            await send({"kind": "box", "box": self.seal(dev, {"op": "status", "data": st})})
                        except Exception:
                            self.watchers.pop(dev, None)
            for ev in self.events_from(st):
                await self.notify(dict(ev, printer=self.store.d.get("name") or self.store.d["id"], t=int(time.time())))

    def events_from(self, st):
        """Status changes worth a notification, like the Bambu Handy / Creality apps send."""
        out = []
        pst = st.get("print_stats") or {}
        ps, fn = pst.get("state"), pst.get("filename", "")
        g = st.get("gcode_macro _FUSED_GUARD") or {}
        ks = (st.get("webhooks") or {}).get("state")
        if self.prev_state and ps != self.prev_state:
            if ps in ("complete", "error", "cancelled", "paused"):
                out.append({"event": "print_" + ps, "file": fn, "detail": pst.get("message", "") if ps == "error" else ""})
            elif ps == "printing" and self.prev_state != "paused":
                out.append({"event": "print_started", "file": fn})
        if g.get("state") == "alert" and self.prev_guard != "alert":
            out.append({"event": "guard_alert", "detail": str(g.get("last_alert", ""))[:200]})
        prev_ks = getattr(self, "prev_ks", None)
        if prev_ks and ks != prev_ks and ks in ("shutdown", "error"):
            out.append({"event": "klipper_error", "detail": str((st.get("webhooks") or {}).get("state_message", ""))[:200]})
        evs = (st.get("gcode_macro _FUSED_WATCH") or {}).get("events") or []
        last = getattr(self, "watch_t", None)
        new = [e for e in evs if isinstance(e, dict) and e.get("time", 0) > (last or 0)]
        if last is not None:
            for e in new[-3:]:
                out.append({"event": "watch", "sev": e.get("sev", "warn"),
                            "detail": ("%s: %s - %s" % (e.get("part", ""), e.get("title", ""), e.get("detail", "")))[:200]})
        self.watch_t = max([e.get("time", 0) for e in evs if isinstance(e, dict)] + [last or 0])
        due = list((st.get("gcode_macro _FUSED_MAINT") or {}).get("due") or [])
        prev_due = getattr(self, "prev_due", None)
        if prev_due is not None:
            new_due = [d for d in due if d not in prev_due]
            if new_due:
                names = {r[0]: r[1] for r in ((st.get("gcode_macro _FUSED_MAINT") or {}).get("tasks") or []) if isinstance(r, (list, tuple)) and len(r) > 1}
                out.append({"event": "maint_due", "detail": ", ".join(names.get(d, d) for d in new_due)[:200]})
        self.prev_due = due
        fl = ((g.get("checks") or {}).get("first_layer") or {}) if isinstance(g.get("checks"), dict) else {}
        fl_t = fl.get("t") or fl.get("ts")
        if hasattr(self, "prev_fl") and fl.get("verdict") and fl_t and fl_t != self.prev_fl:
            out.append({"event": "first_layer", "detail": str(fl.get("verdict"))[:200]})
        self.prev_fl = fl_t
        # lock-screen progress: one quiet update every 5 % (replaces itself on the phone)
        if ps == "printing":
            prog = float((st.get("virtual_sdcard") or {}).get("progress") or 0)
            step = int(prog * 20)                      # every 5 %
            if step != getattr(self, "prog_step", None) and 0 < step < 20:
                self.prog_step = step
                info = pst.get("info") or {}
                dur = float(pst.get("print_duration") or 0)
                left = dur / prog * (1 - prog) if prog > 0.01 else 0
                parts = ["%d%% done" % round(prog * 100)]
                if info.get("current_layer") and info.get("total_layer"):
                    parts.append("layer %s/%s" % (info["current_layer"], info["total_layer"]))
                if left:
                    parts.append(_hms(left) + " left")
                out.append({"event": "print_progress", "file": fn, "pct": round(prog * 100), "detail": " · ".join(parts)})
        elif ps != "paused":
            self.prog_step = None
        self.prev_state, self.prev_guard, self.prev_ks = ps, g.get("state"), ks
        return out

    async def notify(self, ev):
        """Live event to connected phones + encrypted push through the relay for phones that are closed."""
        devs = self.store.d["devices"]
        for x in devs:
            if x["key"] in self.watchers:
                try:
                    await self.watchers[x["key"]]({"kind": "box", "box": self.seal(x["key"], {"op": "event", **ev})})
                except Exception:
                    pass
        if self.relay_ws:
            m = {"t": "push", "items": [{"dev": x["key"], "data": self.seal(x["key"], {"op": "event", **ev})} for x in devs
                                        if ev["event"] not in (x.get("mute") or [])],
                 "high": ev["event"] in ("print_error", "guard_alert", "klipper_error") or ev.get("sev") == "crit"}
            if self.cfg.getboolean("link_push_preview", True) if hasattr(self.cfg, "getboolean") else True:
                # a short readable line so Android can show it with the app closed (like Bambu Handy).
                # link_push_preview = false keeps pushes fully encrypted: the phone then shows "Printer update".
                m["title"] = "%s: %s" % (ev.get("printer", "Printer"), EVENT_TEXT.get(ev["event"], "Update"))
                m["body"] = (ev.get("detail") or ev.get("file") or "")[:160]
                if ev["event"] == "print_progress" and ev.get("file"):
                    m["body"] = ("%s · %s" % (ev["detail"], os.path.basename(ev["file"])))[:160]
                m["tag"] = PUSH_TAG.get(ev["event"], "%s-%d" % (ev["event"], int(time.time())))
                m["quiet"] = ev["event"] in QUIET
                if ev["event"] in ("guard_alert", "first_layer"):
                    m["body"] = (m["body"] + " · Photo in the app")[:200]
            await self.relay_send(m)

    # ------------------------------------------------------------------ main
    def lan_address(self):
        import socket
        try:
            s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM); s.connect(("10.255.255.255", 1)); ip = s.getsockname()[0]; s.close()
            return ip
        except Exception:
            return ""

    def advertise(self):
        """mDNS: phones and displays find the printer by ID on the LAN even when its IP address changes."""
        try:
            from zeroconf import Zeroconf, ServiceInfo
            import socket
            info = ServiceInfo("_fused._tcp.local.", "%s._fused._tcp.local." % self.store.d["id"],
                               addresses=[socket.inet_aton(self.lan_ip)], port=LAN_PORT,
                               properties={"id": self.store.d["id"], "k": self.store.pk, "d": str(self.display_port),
                                           "n": (self.store.d.get("name") or "")[:40]})
            if getattr(self, "zc", None):
                self.zc.update_service(info)
            else:
                self.zc = Zeroconf(); self.zc.register_service(info)
            return self.zc
        except Exception as e:
            log.info("mDNS not available (%s): the app falls back to the last known address", e)

    def check_address(self):
        """DHCP gave the printer a new IP: announce the new address so paired devices follow it."""
        if not self.lan:
            return
        ip = self.lan_address()
        if ip and ip != self.lan_ip:
            log.info("LAN address changed %s -> %s", self.lan_ip or "-", ip)
            self.lan_ip = ip
            if nacl:
                self.advertise()
            self.publish()

    async def main(self):
        self.loop = asyncio.get_running_loop()
        tasks = [self.watcher(), self.dashboard(), self._ota_resume()]
        threading.Thread(target=self.ota.auto_check, daemon=True, name="fused-ota-check").start()
        if self.lan:
            tasks.append(self.lan_server())
        if self.relay:
            tasks.append(self.relay_client())
        await asyncio.gather(*tasks)

    async def _ota_resume(self):
        await asyncio.sleep(15)                   # let the relay connect so the "completed" push reaches phones
        try:
            await asyncio.get_running_loop().run_in_executor(None, self.ota.resume)
        except Exception as e:
            log.warning("OTA resume: %s", e)

    async def dashboard(self):
        loop = asyncio.get_running_loop()
        last_pub = 0
        while True:
            try:
                v = await loop.run_in_executor(None, lambda: (self.mr.query("gcode_macro " + MACRO).get("gcode_macro " + MACRO) or {}))
                req = v.get("request") or ""
                if req:
                    self.var("request", "")
                    await loop.run_in_executor(None, self.handle_request, req)
                self.displays.tick()
                if self.pending and not self.pending["used"] and self.pending["e"] < time.time():
                    self.pending = None; self.publish()
                if time.time() - last_pub > 30:
                    last_pub = time.time()
                    await loop.run_in_executor(None, self.check_address)
                    await loop.run_in_executor(None, self.publish)
            except Exception as e:
                log.debug("dashboard poll: %s", e)
            await asyncio.sleep(1.5)

    def run(self):
        self.lan_ip = self.lan_address() if self.lan else ""
        self.state = "connecting" if self.relay else ("lan" if self.lan else "off")
        if not nacl:
            log.warning("PyNaCl missing: phone pairing disabled")
        self.publish()
        if self.lan and nacl:
            self.displays.start(self.display_port)            # touch-screen panels (LAN only)
        zc = self.advertise() if self.lan and self.lan_ip and nacl else None
        try:
            asyncio.run(self.main())
        finally:
            if zc:
                zc.close()


# ---- controller boards: model, chip, firmware, connection and live link quality ----
BOARD_NAMES = [  # (pattern seen in printer.cfg comments or the USB id, friendly name)
    (r"octopus\s*max", "BTT Octopus Max EZ"), (r"octopus\s*pro", "BTT Octopus Pro"), (r"octopus", "BTT Octopus"),
    (r"manta\s*m8p", "BTT Manta M8P"), (r"manta\s*m5p", "BTT Manta M5P"), (r"manta", "BTT Manta"), (r"kraken", "BTT Kraken"),
    (r"skr\s*mini\s*e3", "BTT SKR Mini E3"), (r"skr[\s_-]*3", "BTT SKR 3"), (r"skr\s*pro", "BTT SKR Pro"), (r"skr\s*1\.4", "BTT SKR 1.4"),
    (r"ebb\s*36", "BTT EBB36 toolhead"), (r"ebb\s*42", "BTT EBB42 toolhead"), (r"sb\s*2209", "BTT SB2209 toolhead"), (r"sb\s*2240", "BTT SB2240 toolhead"),
    (r"spider", "Fysetc Spider"), (r"catalyst", "Fysetc Catalyst"), (r"leviathan", "LDO Leviathan"), (r"nitehawk", "LDO Nitehawk toolhead"),
    (r"fly[\s_-]*super8", "Mellow Fly Super8"), (r"fly[\s_-]*sht", "Mellow Fly SHT toolhead"), (r"mks\s*robin", "MKS Robin"),
    (r"mks\s*skipr", "MKS SKIPR"), (r"creality.*4\.2\.7|v4\.2\.7", "Creality 4.2.7"), (r"cartographer", "Cartographer probe"),
    (r"beacon", "Beacon probe"), (r"u2c", "BTT U2C CAN adapter"), (r"rp2350", "RP2350 board"), (r"rp2040|pico", "Raspberry Pi Pico (RP2040)"), (r"adxl|lis2dw", "Accelerometer board")]


def _board_name(*texts):
    import re as _re
    t = " ".join(x for x in texts if x).lower()
    for pat, name in BOARD_NAMES:
        if _re.search(pat, t):
            return name
    return ""


def boards_info(mr):
    import re as _re
    objs = mr._req("/printer/objects/list").get("objects", [])
    mcus = [o for o in objs if o == "mcu" or o.startswith("mcu ")]
    tsens = [o for o in objs if o.startswith("temperature_sensor ") or o.startswith("temperature_host")]
    q = {m: ["mcu_version", "mcu_build_versions", "mcu_constants", "last_stats"] for m in mcus}
    q.update({t: ["temperature"] for t in tsens}); q["configfile"] = ["settings"]; q["webhooks"] = ["state", "state_message"]
    st = mr._req("/printer/objects/query?" + "&".join(urllib.parse.quote(k) + "=" + ",".join(v) for k, v in q.items())).get("status", {})
    se = (st.get("configfile") or {}).get("settings") or {}
    try:
        host_ver = (mr._req("/printer/info") or {}).get("software_version", "")
    except Exception:
        host_ver = ""
    head = ""
    try:                                    # board names usually sit in the comments at the top of printer.cfg
        with urllib.request.urlopen(mr.url + "/server/files/config/printer.cfg", timeout=5) as r:
            head = "\n".join(l for l in r.read(60000).decode("utf-8", "replace").splitlines() if l.lstrip().startswith("#"))
    except Exception:
        pass
    # which temperature sensor belongs to which board
    temps = {}
    for t in tsens:
        c = se.get(t) or {}
        if str(c.get("sensor_type", "")).lower() == "temperature_mcu":
            temps[str(c.get("sensor_mcu", "mcu")).strip() or "mcu"] = (st.get(t) or {}).get("temperature")
        elif str(c.get("sensor_type", "")).lower() == "temperature_host" or t.startswith("temperature_host"):
            temps["host"] = (st.get(t) or {}).get("temperature")
    ready = (st.get("webhooks") or {}).get("state") == "ready"
    hv = _re.sub(r"-dirty$", "", str(host_ver))
    out = []
    for m in mcus:
        s_ = st.get(m) or {}; c = se.get(m) or {}; k = s_.get("mcu_constants") or {}; ls = s_.get("last_stats") or {}
        short = "mcu" if m == "mcu" else m.split(" ", 1)[1]
        serial, can = str(c.get("serial", "") or ""), str(c.get("canbus_uuid", "") or "")
        if can:
            conn = "CAN bus"
        elif "klipper_host_mcu" in serial:
            conn = "Linux host (process)"
        elif "/dev/serial/by-id/usb" in serial or "usb-" in serial:
            conn = "USB"
        elif serial.startswith("/dev/tty"):
            conn = "UART (serial pins)"
        else:
            conn = "Serial" if serial else ""
        chip = str(k.get("MCU", ""))
        fw = str(s_.get("mcu_version", ""))
        fwc = _re.sub(r"-dirty$", "", fw)
        match = None if not (fwc and hv) else (fwc == hv or fwc.split("-")[0:2] == hv.split("-")[0:2])
        sec = [l for l in head.splitlines() if short.lower() in l.lower()] if short != "mcu" else []
        name = _board_name(serial, " ".join(sec)) or (_board_name(head) if m == "mcu" else "") or (
            "Raspberry Pi (host MCU)" if "klipper_host_mcu" in serial else "")
        load = ls.get("mcu_awake")
        out.append({"name": m, "label": "Main board" if m == "mcu" else short, "board": name, "chip": chip,
                    "firmware": fw, "host_version": host_ver, "fw_matches_host": match,
                    "build": str(s_.get("mcu_build_versions", "")), "clock_mhz": round(float(k.get("CLOCK_FREQ", 0) or 0) / 1e6, 1),
                    "connection": conn, "port": can or serial, "baud": c.get("baud") or c.get("canbus_speed") or None,
                    "restart_method": c.get("restart_method") or None,
                    "load_pct": round(float(load) / 5 * 100, 1) if load is not None else None,
                    "task_avg_us": round(float(ls.get("mcu_task_avg", 0)) * 1e6, 1) if ls.get("mcu_task_avg") is not None else None,
                    "retransmits": ls.get("bytes_retransmit"), "invalid": ls.get("bytes_invalid"),
                    "rtt_ms": round(float(ls.get("srtt", 0)) * 1000, 2) if ls.get("srtt") is not None else None,
                    "measured_mhz": round(float(ls.get("freq", 0) or 0) / 1e6, 3) if ls.get("freq") else None,
                    "temp": temps.get(short) if short in temps else (temps.get("mcu") if m == "mcu" else None),
                    "connected": bool(ready and ls)})
    host = {"temp": temps.get("host")}
    try:
        si = (mr._req("/machine/system_info") or {}).get("system_info", {})
        ci = si.get("cpu_info") or {}
        host.update({"model": ci.get("model") or ci.get("processor") or "", "cpus": ci.get("cpu_count"),
                     "memory_gb": round((ci.get("total_memory") or 0) / 1024 / 1024, 1) if ci.get("total_memory") else None,
                     "os": (si.get("distribution") or {}).get("name", "")})
        ps = mr._req("/machine/proc_stats") or {}
        host.update({"cpu_temp": ps.get("cpu_temp"), "load": (ps.get("system_cpu_usage") or {}).get("cpu"),
                     "mem_used_pct": round(100 * (1 - (ps.get("system_memory") or {}).get("available", 0) / max(1, (ps.get("system_memory") or {}).get("total", 1))), 0) if ps.get("system_memory") else None,
                     "throttled": (ps.get("throttled_state") or {}).get("flags") or []})
    except Exception:
        pass
    return {"klipper": {"state": (st.get("webhooks") or {}).get("state"), "message": (st.get("webhooks") or {}).get("state_message", ""), "version": host_ver},
            "boards": out, "host": host}


def explain_error(e, meth):
    """Turn a Moonraker/HTTP failure into a clear message and a stable error code for the app."""
    import re as _re
    import urllib.error
    msg = str(e)
    status = getattr(e, "status", None) or getattr(e, "code", None)
    if not isinstance(status, int):
        m = _re.search(r"HTTP Error (\d{3})", msg)
        status = int(m.group(1)) if m else None
    raw = _re.fullmatch(r"HTTP Error \d{3}:.*", msg) is not None          # no explanation from Moonraker
    if status in (502, 503, 504):
        if _re.search(r"klipp", msg, _re.I) or status == 503:
            return "FG-305", "Klipper is not ready (restarting or stopped). Try again in a moment." + ("" if raw else " (" + msg[:160] + ")")
        return "FG-305", "The printer's Moonraker service is restarting or busy (HTTP %d). Try again in a moment." % status
    if status == 404:
        return "FG-306", "Not available on this printer (%s)%s" % (meth, "" if raw else ": " + msg[:160])
    if status == 400 and not raw:
        return "FG-204", msg[:300]
    if status:
        return "FG-303", "Printer answered HTTP %d for %s%s" % (status, meth, "" if raw else ": " + msg[:160])
    if isinstance(e, (urllib.error.URLError, ConnectionError, TimeoutError)) or "timed out" in msg.lower() or "refused" in msg.lower():
        return "FG-305", "Moonraker did not answer (%s). It may be restarting." % meth
    return "FG-204", msg[:300]
