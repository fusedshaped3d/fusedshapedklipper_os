#!/usr/bin/env python3
"""Mock Moonraker + Klipper for end-to-end tests of Fused OS.

Parses G-code exactly like Klipper (';' cuts the line, extended params via shlex with '#;'
commenters, SET_GCODE_VARIABLE via ast.literal_eval), runs the real Fused macros with Jinja,
and simulates a small printer. Serves the dashboard on / and Moonraker's API on the same port.
"""
import ast, asyncio, copy, glob, json, math, os, re, shlex, sys, time
from aiohttp import web
import jinja2

ROOT = os.path.dirname(os.path.abspath(__file__))
REPO = sys.argv[1] if len(sys.argv) > 1 else os.path.dirname(ROOT)
CFGDIR = os.path.join(ROOT, "_mock_config")
LOG = []

def log(*a):
    LOG.append(" ".join(str(x) for x in a)); print(*a, flush=True)

# ---------------------------------------------------------------- macros from the Fused pack
MACROS = {}
def load_macros():
    for f in glob.glob(os.path.join(REPO, "klipper", "*.cfg")):
        sec, buf = None, []
        txt = open(f).read().split("\n")
        cur = None
        for line in txt:
            m = re.match(r"^\[(gcode_macro|delayed_gcode) ([^\]]+)\]", line)
            if m:
                cur = {"kind": m.group(1), "name": m.group(2).strip(), "vars": {}, "gcode": []}
                MACROS[cur["name"].upper()] = cur; mode = None; continue
            if line.startswith("["):
                cur = None; continue
            if not cur:
                continue
            m = re.match(r"^variable_(\w+)\s*:\s*(.*)$", line)
            if m:
                v = m.group(2).split("#")[0].strip() if not m.group(2).strip().startswith(("'", '"', "{", "[")) else m.group(2).strip()
                v = re.sub(r"\s+#.*$", "", v) if not v.startswith(("'", '"')) else v
                try:
                    cur["vars"][m.group(1)] = ast.literal_eval(v)
                except Exception:
                    try:
                        cur["vars"][m.group(1)] = ast.literal_eval(v.split("  #")[0].strip())
                    except Exception as e:
                        log("BAD VAR", cur["name"], m.group(1), v, e)
                mode = None; continue
            if re.match(r"^gcode\s*:", line):
                mode = "g"; rest = line.split(":", 1)[1].strip()
                if rest: cur["gcode"].append(rest)
                continue
            if re.match(r"^description\s*:", line):
                mode = None; continue
            if mode == "g" and (line.startswith(" ") or line.startswith("\t") or not line.strip()):
                cur["gcode"].append(line.strip() if line.strip() else "")

class Printer:
    def __init__(self):
        self.st = {
            "webhooks": {"state": "ready", "state_message": "Printer is ready"},
            "print_stats": {"state": "standby", "filename": "", "print_duration": 0, "filament_used": 0, "info": {"current_layer": None, "total_layer": None}},
            "virtual_sdcard": {"progress": 0, "file_position": 0, "is_active": False},
            "display_status": {"progress": 0, "message": None},
            "toolhead": {"homed_axes": "", "position": [0, 0, 0, 0], "axis_maximum": [300, 300, 280, 0], "axis_minimum": [0, 0, 0, 0], "max_accel": 10000, "extruder": "extruder", "print_time": 0, "estimated_print_time": 0},
            "gcode_move": {"speed_factor": 1.0, "extrude_factor": 1.0, "homing_origin": [0, 0, 0, 0], "gcode_position": [0, 0, 0, 0], "speed": 1500},
            "motion_report": {"live_position": [0, 0, 0, 0], "live_velocity": 0},
            "extruder": {"temperature": 24.0, "target": 0, "power": 0, "can_extrude": False, "pressure_advance": 0.04},
            "heater_bed": {"temperature": 23.0, "target": 0, "power": 0},
            "fan": {"speed": 0, "rpm": 0},
            "heater_fan hotend_fan": {"speed": 0, "rpm": 0},
            "temperature_sensor chamber": {"temperature": 25.0},
            "probe": {"last_z_result": 0, "last_query": False},
            "bed_mesh": {"profile_name": "", "probed_matrix": [[0]], "mesh_matrix": [[0]], "profiles": {}},
            "mcu": {"last_stats": {"mcu_awake": 0.04, "bytes_write": 1000, "bytes_retransmit": 0}, "mcu_version": "v0.13.0"},
            "tmc2209 stepper_x": {"drv_status": {}, "run_current": 1.2, "temperature": None},
            "tmc2209 stepper_y": {"drv_status": {}, "run_current": 1.2, "temperature": None},
            "adxl345": {}, "exclude_object": {"objects": [], "excluded_objects": [], "current_object": None},
            "output_pin beeper": {"value": 0}, "output_pin enclosure_light": {"value": 1.0},
            "configfile": {"settings": {"printer": {"kinematics": "corexy", "max_velocity": 500, "max_accel": 10000},
                "stepper_x": {"rotation_distance": 40, "microsteps": 16, "full_steps_per_rotation": 200, "position_max": 300, "step_pin": "PF13"},
                "stepper_y": {"rotation_distance": 40, "microsteps": 16, "full_steps_per_rotation": 200, "position_max": 300, "step_pin": "PG0"},
                "extruder": {"sensor_type": "Generic 3950", "max_temp": 300, "step_pin": "PF11"}, "heater_bed": {"sensor_type": "Generic 3950", "max_temp": 120},
                "mcu": {"serial": "/dev/serial/by-id/usb-Klipper_rp2350_TEST-if00"}, "output_pin beeper": {"pwm": True}, "output_pin enclosure_light": {"pwm": True},
                "tmc2209 stepper_x": {"run_current": 1.2}, "tmc2209 stepper_y": {"run_current": 1.2}, "probe": {}, "bed_mesh": {}, "adxl345": {}, "fan": {}, "heater_fan hotend_fan": {},
                "resonance_tester": {"accel_chip": "adxl345", "probe_points": "150, 150, 20"}}},
        }
        for n, m in MACROS.items():
            if m["kind"] == "gcode_macro":
                self.st["gcode_macro " + m["name"]] = copy.deepcopy(m["vars"])
        self.mcupos = {"stepper_x": 0, "stepper_y": 0, "stepper_z": 0}
        self.tmcf = {st: {"toff": 3, "hstrt": 5, "hend": 0, "tbl": 2, "pwm_freq": 1} for st in ("stepper_x", "stepper_y")}
        self.acc_on = {}
        self.responses = []; self.changed = set(); self.subs = []

    def respond(self, msg):
        self.responses.append({"message": msg, "time": time.time(), "type": "response"}); self.responses = self.responses[-1000:]
        for q in self.subs:
            q.put_nowait({"jsonrpc": "2.0", "method": "notify_gcode_response", "params": [msg]})

    def mark(self, obj):
        self.changed.add(obj)

    # ---- Klipper-exact parsing
    def run_script(self, script, depth=0):
        for line in script.split("\n"):
            line = line.strip()
            cpos = line.find(";")
            if cpos >= 0:
                line = line[:cpos]
            if not line:
                continue
            self.run_line(line, depth)

    def run_line(self, line, depth):
        m = re.match(r"^\s*([A-Za-z_][A-Za-z0-9_]*)(?:\s+|$)(.*)$", line)
        cmd = m.group(1).upper(); raw = m.group(2)
        trad = re.match(r"^[GMT]\d+$", cmd)
        params = {}
        if trad:
            for a in raw.split():
                params[a[0].upper()] = a[1:]
        else:
            s = shlex.shlex(raw, posix=True); s.whitespace_split = True; s.commenters = "#;"
            try:
                params = {k.upper(): v for k, v in (a.split("=", 1) for a in s)}
            except ValueError:
                raise Exception("Malformed command '%s'" % line)
        self.exec(cmd, params, line, depth)

    def exec(self, cmd, p, line, depth):
        st = self.st
        if cmd == "SET_GCODE_VARIABLE":
            k = "gcode_macro " + p["MACRO"]
            if k not in st:
                raise Exception("Unknown macro %s" % p["MACRO"])
            var = p["VARIABLE"]
            if var not in st[k]:
                raise Exception("Unknown gcode_macro variable '%s'" % var)
            try:
                lit = ast.literal_eval(p["VALUE"]); json.dumps(lit)
            except Exception as e:
                raise Exception("Unable to parse '%s' as a literal: %s in '%s'" % (p.get("VALUE"), e, line))
            st[k][var] = lit; self.mark(k); return
        if cmd == "RESPOND":
            msg = p.get("MSG", ""); pre = "!! " if p.get("TYPE") == "error" else "// "
            self.respond(pre + msg); return
        if cmd in MACROS and MACROS[cmd]["kind"] == "gcode_macro":
            if depth > 20: raise Exception("macro recursion")
            mac = MACROS[cmd]
            env = jinja2.Environment("{%", "%}", "{", "}")
            tpl = env.from_string("\n".join(mac["gcode"]))
            class W(dict):
                def __getattr__(s, k):
                    try: return s[k]
                    except KeyError: raise AttributeError(k)
            def wrap(o):
                if isinstance(o, dict): return W({k: wrap(v) for k, v in o.items()})
                return o
            printer = wrap(copy.deepcopy(st))
            out = tpl.render(printer=printer, params=p, rawparams=line.split(" ", 1)[1] if " " in line else "", **{"action_respond_info": lambda m: self.respond("// " + m) or ""})
            self.run_script(out, depth + 1); return
        th = st["toolhead"]
        if cmd == "G28":
            axes = [a for a in "XYZ" if a in line.upper()[3:]] or list("XYZ")
            homed = set(th["homed_axes"]) | {a.lower() for a in axes}
            th["homed_axes"] = "".join(a for a in "xyz" if a in homed)
            for a in axes:
                self.mcupos["stepper_" + a.lower()] = 100000 + int(time.time() * 0) ; th["position"]["XYZ".index(a)] = 0 if a != "Z" else 10
            self.mark("toolhead"); return
        if cmd in ("G0", "G1"):
            if "x" not in th["homed_axes"] and ("X" in p or "Y" in p):
                raise Exception("Must home axis first: %s" % line)
            for i, a in enumerate("XYZ"):
                if a in p: th["position"][i] = float(p[a])
            self.mark("toolhead"); return
        if cmd == "GET_POSITION":
            self.respond("mcu: stepper_x:%d stepper_y:%d stepper_z:%d\nstepper: stepper_x:0.0 stepper_y:0.0 stepper_z:10.0\nkinematic: X:0 Y:0 Z:10" % (self.mcupos["stepper_x"], self.mcupos["stepper_y"], self.mcupos["stepper_z"])); return
        if cmd == "SET_HEATER_TEMPERATURE":
            h = p["HEATER"]; h = "heater_bed" if h == "heater_bed" else h
            if h not in st: raise Exception("Unknown heater %s" % h)
            st[h]["target"] = float(p.get("TARGET", 0)); self.mark(h); return
        if cmd in ("M104", "M109"):
            st["extruder"]["target"] = float(p.get("S", 0)); self.mark("extruder"); return
        if cmd in ("M140", "M190"):
            st["heater_bed"]["target"] = float(p.get("S", 0)); self.mark("heater_bed"); return
        if cmd == "TURN_OFF_HEATERS":
            for h in ("extruder", "heater_bed"): st[h]["target"] = 0; self.mark(h)
            return
        if cmd in ("M106", "M107"):
            sp = float(p.get("S", 0)) / 255 if cmd == "M106" else 0
            st["fan"].update(speed=sp, rpm=sp * 6200); self.mark("fan"); return
        if cmd == "SET_FAN_SPEED":
            return
        if cmd == "PROBE":
            if "z" not in th["homed_axes"]: raise Exception("Must home before probe")
            st["probe"]["last_z_result"] = 1.502 + (len(self.responses) % 3) * 0.001; self.mark("probe"); return
        if cmd in ("QUERY_PROBE", "QUERY_ENDSTOPS", "M400", "G90", "G91", "G4", "M84", "M220", "M221", "M83", "M82", "G92", "SET_VELOCITY_LIMIT", "PAUSE", "RESUME", "SET_PIN", "SET_PRESSURE_ADVANCE", "SET_GCODE_OFFSET", "BED_MESH_PROFILE", "Z_TILT_ADJUST", "SET_KINEMATIC_POSITION", "M117", "UPDATE_DELAYED_GCODE", "SET_LED"):
            if cmd == "SET_PIN":
                k = "output_pin " + p["PIN"]
                if k in st: st[k]["value"] = float(p.get("VALUE", 0)); self.mark(k)
            if cmd == "M220":
                st["gcode_move"]["speed_factor"] = float(p.get("S", 100)) / 100; self.mark("gcode_move")
            if cmd == "QUERY_ENDSTOPS": self.respond("x:open y:open z:open")
            return
        if cmd == "BED_MESH_CALIBRATE":
            st["bed_mesh"].update(profile_name="default", probed_matrix=[[0.01, 0.04, -0.02], [0.03, 0.0, -0.05], [0.06, 0.02, 0.01]]); self.mark("bed_mesh"); return
        if cmd == "SHAPER_CALIBRATE":
            self.respond("To avoid too much smoothing with 'mzv', suggested max_accel <= 9800 mm/sec^2"); self.respond("Recommended shaper_type_x = mzv, shaper_freq_x = 58.2 Hz")
            self.respond("To avoid too much smoothing with 'ei', suggested max_accel <= 7400 mm/sec^2"); self.respond("Recommended shaper_type_y = ei, shaper_freq_y = 41.6 Hz")
            st["configfile"]["save_config_pending"] = True; self.mark("configfile"); return
        if cmd == "TEST_RESONANCES":
            self.respond("Wait for calculations.."); return
        if cmd == "PID_CALIBRATE":
            self.respond("PID parameters: pid_Kp=22.214 pid_Ki=1.083 pid_Kd=113.900"); st["configfile"]["save_config_pending"] = True; self.mark("configfile"); return
        if cmd == "ACCELEROMETER_QUERY":
            self.respond("accelerometer values (x, y, z): 120.5, -80.1, 9790.2"); return
        if cmd == "DUMP_TMC":
            f = self.tmcf.get(p.get("STEPPER", ""), {})
            self.respond("CHOPCONF: 10010053 toff=%d hstrt=%d hend=%d tbl=%d vsense=1 mres=4 intpol=1" % (f["toff"], f["hstrt"], f["hend"], f["tbl"]))
            self.respond("PWMCONF: c80d0e24 pwm_ofs=36 pwm_grad=14 pwm_freq=%d pwm_autoscale=1" % f["pwm_freq"]); return
        if cmd == "SET_TMC_FIELD":
            st_ = p.get("STEPPER", "")
            if st_ not in self.tmcf: raise Exception("Unknown stepper %s" % st_)
            self.tmcf[st_][p["FIELD"].lower()] = int(p["VALUE"]); return
        if cmd == "AUTOTUNE_TMC":
            raise Exception("Unknown command:\"AUTOTUNE_TMC\"")
        if cmd == "ACCELEROMETER_MEASURE":
            nm = p.get("NAME", "default"); chip = p.get("CHIP", "adxl345")
            if nm in self.acc_on:
                # quieter when hend/toff are near the mock motors' sweet spot (toff 5, hend 3)
                f = self.tmcf["stepper_x"]; base = 900 * (1 + .12 * abs(f["toff"] - 5) + .1 * abs(f["hend"] - 3) + .03 * abs(f["tbl"] - 2))
                import random
                with open("/tmp/%s-%s.csv" % (chip, nm), "w") as fh:
                    fh.write("#time,accel_x,accel_y,accel_z\n")
                    for i in range(400):
                        fh.write("%.4f,%.1f,%.1f,%.1f\n" % (i / 3200, random.gauss(0, base), random.gauss(0, base), 9800 + random.gauss(0, base / 2)))
                del self.acc_on[nm]
            else:
                self.acc_on[nm] = time.time()
            return
        if cmd in ("SAVE_CONFIG", "RESTART", "FIRMWARE_RESTART"):
            if cmd == "SAVE_CONFIG": st["configfile"]["save_config_pending"] = False; log("SAVE_CONFIG applied")
            self.respond("// Klipper restarting"); return
        if cmd == "M112":
            st["webhooks"].update(state="shutdown", state_message="Emergency stop"); self.mark("webhooks"); return
        raise Exception("Unknown command:\"%s\"" % cmd)

    def tick(self):
        for h in ("extruder", "heater_bed"):
            s = self.st[h]; tg = s["target"]; T = s["temperature"]
            if tg > 0:
                rate = 4.0 if h == "extruder" else 1.2
                T = min(tg + 0.3, T + rate) if T < tg else T - (T - tg) * 0.3
                s["power"] = 1.0 if T < tg - 2 else 0.35
            else:
                T = T - (T - 24) * 0.05; s["power"] = 0
            s["temperature"] = round(T, 2); self.mark(h)
        fan = self.st["heater_fan hotend_fan"]; e = self.st["extruder"]["temperature"]
        fan.update(speed=1.0 if e > 50 else 0, rpm=7100 if e > 50 else 0); self.mark("heater_fan hotend_fan")

P = None

# ---------------------------------------------------------------- RPC
def files_list(root):
    base = CFGDIR if root == "config" else os.path.join(ROOT, root)
    out = []
    for dp, dn, fn in os.walk(base, followlinks=True):
        for f in fn:
            full = os.path.join(dp, f); rel = os.path.relpath(full, base)
            out.append({"path": rel, "modified": os.path.getmtime(full), "size": os.path.getsize(full), "permissions": "rw"})
    return out

async def rpc(method, params):
    st = P.st
    if method == "server.info":
        return {"klippy_connected": True, "klippy_state": st["webhooks"]["state"], "components": ["database", "file_manager", "update_manager", "history", "job_queue", "webcam"], "moonraker_version": "v0.9.3", "api_version": [1, 5, 0]}
    if method == "server.connection.identify":
        return {"connection_id": 1}
    if method == "printer.info":
        return {"state": st["webhooks"]["state"], "state_message": st["webhooks"]["state_message"], "hostname": "printer", "software_version": "v0.13.0-mock"}
    if method == "printer.objects.list":
        return {"objects": list(st.keys())}
    if method in ("printer.objects.subscribe", "printer.objects.query"):
        objs = (params or {}).get("objects", {})
        return {"eventtime": time.time(), "status": {k: copy.deepcopy(st[k]) for k in objs if k in st}}
    if method == "printer.gcode.script":
        script = params["script"]
        try:
            await asyncio.get_event_loop().run_in_executor(None, P.run_script, script)
        except Exception as e:
            P.respond("!! " + str(e)); log("GCODE ERROR:", e, "| script:", script[:200])
            raise web.HTTPBadRequest(text=json.dumps({"error": {"code": 400, "message": str(e)}}))
        return "ok"
    if method == "server.files.list":
        return files_list(params.get("root", "gcodes"))
    if method == "server.files.get_directory":
        return {"dirs": [], "files": [], "disk_usage": {"total": 30e9, "used": 6e9, "free": 24e9}}
    if method == "server.files.copy":
        import shutil
        src = os.path.join(CFGDIR, params["source"].split("/", 1)[1]); dst = os.path.join(CFGDIR, params["dest"].split("/", 1)[1])
        os.makedirs(os.path.dirname(dst), exist_ok=True); shutil.copy(src, dst); return {"item": {"path": params["dest"]}}
    if method == "server.webcams.list":
        return {"webcams": [{"name": "cam", "service": "mjpegstreamer", "snapshot_url": "http://127.0.0.1:7125/webcam/?action=snapshot",
                             "stream_url": "http://127.0.0.1:7125/webcam/?action=stream"},
                            {"name": "nozzle", "service": "mjpegstreamer", "snapshot_url": "http://127.0.0.1:7125/webcam/?action=snapshot&cam=2",
                             "stream_url": "http://127.0.0.1:7125/webcam/?action=stream&cam=2"}]}
    if method == "machine.system_info":
        return {"system_info": {"cpu_info": {"model": "Raspberry Pi 4 Model B Rev 1.5"}, "distribution": {"name": "Debian GNU/Linux 13 (trixie)"}, "network": {"wlan0": {"ip_addresses": [{"address": "192.168.1.5"}]}},
                "available_services": ["klipper", "moonraker", "fused-guard"], "service_state": {"klipper": {"active_state": "active", "sub_state": "running"}, "moonraker": {"active_state": "active", "sub_state": "running"}, "fused-guard": {"active_state": "active", "sub_state": "running"}}}}
    if method == "machine.proc_stats":
        return {"cpu_temp": 41.0, "system_cpu_usage": {"cpu": 7}, "system_memory": {"total": 1.7e6, "used": 0.4e6, "available": 1.3e6}, "system_uptime": 3100, "throttled_state": {"bits": 0, "flags": []}}
    if method == "server.history.totals":
        return {"job_totals": {"total_jobs": 0, "total_time": 0, "total_print_time": 0, "total_filament_used": 0}}
    if method == "server.history.list":
        return {"count": 0, "jobs": []}
    if method == "machine.update.refresh":
        await asyncio.sleep(4)
        method = "machine.update.status"
    if method == "machine.update.status":
        return {"busy": False, "version_info": {"fused-os": {"configured_type": "git_repo", "version": "v0.7.0", "remote_version": "v0.7.0", "channel": "dev", "is_valid": True, "is_dirty": False, "commits_behind": []}, "klipper": {"configured_type": "git_repo", "version": "v0.13.0", "remote_version": "v0.13.0"}}}
    if method == "server.database.get_item":
        k = params["namespace"] + "/" + params["key"]
        if k not in DB: raise KeyError("Key not found")
        return {"value": DB[k]}
    if method == "server.database.post_item":
        DB[params["namespace"] + "/" + params["key"]] = params["value"]; return {"value": params["value"]}
    if method == "server.gcode_store":
        return {"gcode_store": P.responses[-(params or {}).get("count", 100):]}
    if method == "server.temperature_store":
        return {}
    if method == "server.job_queue.status":
        return {"queued_jobs": [], "queue_state": "ready"}
    raise KeyError("Method not found: " + method)

DB = {}

async def ws_handler(req):
    ws = web.WebSocketResponse(heartbeat=20); await ws.prepare(req)
    q = asyncio.Queue(); P.subs.append(q); sub = {}
    async def pump():
        while True:
            m = await q.get(); await ws.send_str(json.dumps(m))
    async def stat():
        while True:
            await asyncio.sleep(0.25)
            if sub and P.changed:
                ch = {k: copy.deepcopy(P.st[k]) for k in list(P.changed) if k in sub and k in P.st}; P.changed.clear()
                if ch: await ws.send_str(json.dumps({"jsonrpc": "2.0", "method": "notify_status_update", "params": [ch, time.time()]}))
    t1 = asyncio.create_task(pump()); t2 = asyncio.create_task(stat())
    async for msg in ws:
        try:
            m = json.loads(msg.data)
        except Exception:
            continue
        if m.get("method") == "printer.objects.subscribe":
            sub.update((m.get("params") or {}).get("objects", {}))
        try:
            r = await rpc(m.get("method"), m.get("params") or {})
            await ws.send_str(json.dumps({"jsonrpc": "2.0", "result": r, "id": m.get("id")}))
        except web.HTTPBadRequest as e:
            await ws.send_str(json.dumps({"jsonrpc": "2.0", "error": json.loads(e.text)["error"], "id": m.get("id")}))
        except Exception as e:
            await ws.send_str(json.dumps({"jsonrpc": "2.0", "error": {"code": -32601 if "Method not found" in str(e) else 400, "message": str(e)}, "id": m.get("id")}))
    t1.cancel(); t2.cancel(); P.subs.remove(q); return ws

async def http_rpc(method, params):
    try:
        return web.json_response({"result": await rpc(method, params)})
    except web.HTTPBadRequest as e:
        return web.Response(status=400, text=e.text, content_type="application/json")
    except Exception as e:
        return web.Response(status=404, text=json.dumps({"error": {"code": 404, "message": str(e)}}), content_type="application/json")

async def h_gcode(req):
    body = await req.json() if req.can_read_body else {}
    return await http_rpc("printer.gcode.script", {"script": body.get("script") or req.query.get("script", "")})
async def h_query(req):
    objs = {k: None for k in req.query.keys()}
    return await http_rpc("printer.objects.query", {"objects": objs})
async def h_list(req): return await http_rpc("printer.objects.list", {})
async def h_store(req): return await http_rpc("server.gcode_store", {"count": int(req.query.get("count", 100))})
async def h_proc(req): return await http_rpc("machine.proc_stats", {})
async def h_tot(req): return await http_rpc("server.history.totals", {})
async def h_cams(req): return await http_rpc("server.webcams.list", {})
def cam_jpeg(cam="1"):
    """A 1920x1080 test frame with a moving bar and the time, so stream tests can see frames change."""
    import io
    from PIL import Image, ImageDraw
    t = time.time(); im = Image.new("RGB", (1920, 1080), (18, 22, 34) if cam == "1" else (10, 40, 30)); d = ImageDraw.Draw(im)
    x = int((t * 400) % 1920); d.rectangle([x, 400, x + 160, 680], fill=(255, 90, 20))
    d.text((40, 40), "Fused mock camera %.2f" % t, fill=(255, 255, 255))
    b = io.BytesIO(); im.save(b, "JPEG", quality=85); return b.getvalue()
async def h_snap(req):
    return web.Response(body=cam_jpeg(req.query.get("cam", "1")), content_type="image/jpeg")
async def h_flist(req): return await http_rpc("server.files.list", dict(req.query))
async def h_hlist(req): return await http_rpc("server.history.list", dict(req.query))
async def h_meta(req):
    f = req.query.get("filename", "")
    return web.json_response({"result": {"filename": f, "estimated_time": 5400, "filament_weight_total": 42.5, "layer_height": 0.2,
                                         "slicer": "OrcaSlicer", "filament_type": "PLA", "object_height": 30, "thumbnails": []}})
async def h_file_get(req):
    root, path = req.match_info["root"], req.match_info["path"]
    base = CFGDIR if root == "config" else os.path.join(ROOT, root)
    f = os.path.join(base, path)
    if not os.path.isfile(f): return web.Response(status=404, text="not found")
    return web.FileResponse(f)
async def h_upload(req):
    data = await req.post(); root = data.get("root", "gcodes"); sub = data.get("path", ""); fobj = data["file"]
    base = CFGDIR if root == "config" else os.path.join(ROOT, root)
    dest = os.path.join(base, sub, fobj.filename)
    if os.path.islink(dest):
        real = os.path.realpath(dest)
        log("UPLOAD into symlink ->", real)
    os.makedirs(os.path.dirname(dest), exist_ok=True)
    open(dest, "wb").write(fobj.file.read()); log("UPLOAD", root, sub, fobj.filename)
    return web.json_response({"result": {"item": {"path": os.path.join(sub, fobj.filename), "root": root}, "action": "create_file"}})

async def sim():
    while True:
        await asyncio.sleep(1); P.tick()

def main():
    global P
    load_macros(); P = Printer()
    os.makedirs(CFGDIR, exist_ok=True)
    if not os.path.exists(os.path.join(CFGDIR, "printer.cfg")):
        open(os.path.join(CFGDIR, "printer.cfg"), "w").write("[include fused/fused.cfg]\n[printer]\nkinematics: corexy\nmax_velocity: 500\nmax_accel: 10000\n")
    fd = os.path.join(CFGDIR, "fused")
    if not os.path.exists(fd):
        os.makedirs(fd)
        for f in glob.glob(os.path.join(REPO, "klipper", "*.cfg")):
            os.symlink(f, os.path.join(fd, os.path.basename(f)))
    app = web.Application(client_max_size=64 * 1024 * 1024)
    app.router.add_get("/websocket", ws_handler)
    app.router.add_post("/printer/gcode/script", h_gcode); app.router.add_get("/printer/gcode/script", h_gcode)
    app.router.add_get("/printer/objects/query", h_query); app.router.add_get("/printer/objects/list", h_list)
    app.router.add_get("/server/gcode_store", h_store); app.router.add_get("/machine/proc_stats", h_proc)
    app.router.add_get("/server/history/totals", h_tot); app.router.add_get("/server/webcams/list", h_cams); app.router.add_get("/webcam/", h_snap)
    app.router.add_get("/server/files/list", h_flist); app.router.add_get("/server/files/metadata", h_meta); app.router.add_get("/server/history/list", h_hlist)
    app.router.add_post("/server/files/upload", h_upload); app.router.add_get("/server/files/{root}/{path:.*}", h_file_get)
    app.router.add_get("/", lambda r: web.FileResponse(os.path.join(REPO, "dashboard", "index.html")))
    app.router.add_static("/", os.path.join(REPO, "dashboard"))
    async def on_start(app): app["sim"] = asyncio.create_task(sim())
    app.on_startup.append(on_start)
    web.run_app(app, host="127.0.0.1", port=7125, print=None)

if __name__ == "__main__":
    main()
