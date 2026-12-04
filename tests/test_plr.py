"""Render the power-loss recovery macros the way Klipper does and check what they would send."""
import configparser, os, re, sys, unittest
import jinja2

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "klipper")


def load(name):
    lines = []
    for l in open(os.path.join(ROOT, name), encoding="utf-8"):
        p = l.find("#")
        lines.append(l[:p] + "\n" if p >= 0 else l)
    cp = configparser.RawConfigParser(strict=False, inline_comment_prefixes=(";", "#"))
    cp.read_string("".join(lines))
    return cp


CP = load("fused_plr.cfg")
ENV = jinja2.Environment("{%", "%}", "{", "}")


def macro_vars(sec):
    import ast
    return {k[9:]: ast.literal_eval(CP.get(sec, k)) for k in CP.options(sec) if k.startswith("variable_")}


def render(sec, printer, params=None):
    out = ENV.from_string(CP.get(sec, "gcode")).render(printer=printer, params=params or {})
    return [l.strip() for l in out.splitlines() if l.strip()]


def printer(**over):
    plr = macro_vars("gcode_macro _FUSED_PLR"); plr.update(over.pop("plr", {}))
    settings = {"printer": {"kinematics": "corexy"}, "bed_mesh": {"mesh_min": [20, 20], "mesh_max": [280, 280]}}
    settings.update(over.pop("settings", {"probe": {"x_offset": 0, "y_offset": 25, "z_offset": 1.8}}))
    v = {"plr_active": True, "plr_file": "part.gcode", "plr_mesh": "default", "plr_excluded": [],
         "plr_snap": {"pos": 123456, "layer": 40, "z": 8.2, "tool": 0, "ext": 240, "bed": 80, "fan": 0.5, "abs_e": False, "e": 0, "off": [0, 0, 0.02]},
         "plr_parts_file": "part.gcode", "plr_parts": [[120, 120, 180, 180]]}
    v.update(over.pop("vars", {}))
    p = {"save_variables": {"variables": v}, "gcode_macro _FUSED_PLR": plr, "print_stats": {"state": "standby"},
         "toolhead": {"axis_minimum": {"x": 0, "y": 0, "z": -5}, "axis_maximum": {"x": 300, "y": 300, "z": 280}, "position": {"z": 0}},
         "configfile": {"settings": settings},
         "bed_mesh": {"profiles": {"default": {"points": [[0.0, 0.1], [0.2, 0.3]], "mesh_params": {"min_x": 20, "max_x": 280, "min_y": 20, "max_y": 280}}}}}
    p.update(over)
    return p


class PLR(unittest.TestCase):
    def test_probe_beside_print(self):
        g = render("gcode_macro FUSED_PLR_RESUME", printer())
        i = g.index("G28 X Y"); j = next(k for k, l in enumerate(g) if l.startswith("PROBE"))
        self.assertLess(i, j, "X/Y are homed before probing")
        mv = next(l for l in g[i:j] if l.startswith("G1 X"))
        x, y = map(float, re.findall(r"[XY](-?[\d.]+)", mv))
        # both the nozzle and the probe (25 mm behind it) stay at least z_clear away from the part 120..180
        for px, py in ((x, y), (x, y + 25)):
            dx = max(120 - px, 0, px - 180); dy = max(120 - py, 0, py - 180)
            self.assertGreaterEqual((dx * dx + dy * dy) ** 0.5, 25)
        self.assertTrue(any(l.startswith("_FUSED_PLR_ZSET") for l in g))
        self.assertIn("M24", g)

    def test_no_safe_spot_stops_before_printing(self):
        g = render("gcode_macro FUSED_PLR_RESUME", printer(plr={"z_recover": "probe"}, vars={"plr_parts": [[0, 0, 300, 300]]}))
        self.assertFalse(any(l.startswith("PROBE") for l in g))
        self.assertNotIn("M24", g)
        self.assertTrue(any("no safe spot" in l for l in g))

    def test_trust_mode_keeps_old_behaviour(self):
        g = render("gcode_macro FUSED_PLR_RESUME", printer(plr={"z_recover": "trust"}))
        self.assertFalse(any(l.startswith("PROBE") or l == "G28 Z" for l in g))
        self.assertTrue(any(l.startswith("SET_KINEMATIC_POSITION Z=8.2") for l in g))
        self.assertIn("M24", g)

    def test_endstop_mode(self):
        g = render("gcode_macro FUSED_PLR_RESUME", printer(plr={"z_recover": "auto", "z_endstop_off_bed": True}, settings={}))
        self.assertIn("G28 Z", g); self.assertIn("M24", g)

    def test_auto_without_probe_warns(self):
        g = render("gcode_macro FUSED_PLR_RESUME", printer(settings={}))
        self.assertTrue(any("using the saved Z height" in l for l in g)); self.assertIn("M24", g)

    def test_zset_measures_the_drop(self):
        # probe started at Z=279.5 (assumed), triggered after travelling down to 179.5 -> moved 100 mm.
        # real nozzle height at trigger = 1.8 + mesh(~0.15) ; expected height before probing was 11.2
        p = printer(); p["toolhead"]["position"]["z"] = 179.5
        g = render("gcode_macro _FUSED_PLR_ZSET", p, {"X": "150", "Y": "150", "ZO": "1.8", "START": "279.5", "EXPECT": "11.2"})
        kz = float(re.search(r"SET_KINEMATIC_POSITION Z=([\d.]+)", " ".join(g)).group(1))
        self.assertAlmostEqual(kz, 1.95, 2)
        drop = float(re.search(r"plr_zdrop VALUE=(-?[\d.]+)", " ".join(g)).group(1))
        self.assertAlmostEqual(drop, 1.95 + 100 - 11.2, 1)
        self.assertTrue(any("had moved" in l for l in g))

    def test_power_lost_holds_and_back_resumes(self):
        p = printer(); p["print_stats"]["state"] = "printing"; p["toolhead"]["extruder"] = "extruder"
        p["extruder"] = {"target": 240}; p["heater_bed"] = {"target": 80}
        g = render("gcode_macro _FUSED_POWER_LOST", p)
        self.assertIn("PAUSE", g); self.assertIn("M104 S0", g)
        p["print_stats"]["state"] = "paused"; p["gcode_macro _FUSED_POWER_LOST"] = {"held": True, "ext": 240, "bed": 80, "tool": "extruder"}
        g = render("gcode_macro _FUSED_POWER_BACK", p)
        self.assertIn("M190 S80", g); self.assertEqual(g[-1], "RESUME")

    def test_save_records_part_outlines_once(self):
        p = printer(vars={"plr_parts_file": "", "plr_file": "part.gcode"})
        p["print_stats"] = {"state": "printing", "filename": "part.gcode", "print_duration": 100}
        p["toolhead"]["extruder"] = "extruder"; p["extruder"] = {"target": 240}; p["heater_bed"] = {"target": 80}
        p["fan"] = {"speed": 0.5}; p["virtual_sdcard"] = {"file_position": 1000}
        p["gcode_move"] = {"absolute_extrude": False, "gcode_position": {"z": 2, "e": 0}, "homing_origin": {"x": 0, "y": 0, "z": 0}}
        p["bed_mesh"]["profile_name"] = "default"
        p["exclude_object"] = {"objects": [{"name": "A", "polygon": [[10, 20], [30, 20], [30, 50], [10, 50]]}, {"name": "B", "center": [100, 100]}], "excluded_objects": []}
        g = render("gcode_macro _FUSED_PLR_SAVE", p, {"LAYER": "3", "Z": "0.8"})
        line = next(l for l in g if "plr_parts VALUE" in l)
        self.assertIn("[10, 20, 30, 50]", line.replace(".0", "")); self.assertIn("[90, 90, 110, 110]", line.replace(".0", ""))
        p["save_variables"]["variables"]["plr_parts_file"] = "part.gcode"
        self.assertFalse(any("plr_parts VALUE" in l for l in render("gcode_macro _FUSED_PLR_SAVE", p, {"LAYER": "4", "Z": "1.0"})))

    def test_saved_settings_override_defaults_and_persist(self):
        g = render("gcode_macro FUSED_PLR_RESUME", printer(vars={"plr_cfg": {"z_recover": "trust"}}))
        self.assertFalse(any(l.startswith("PROBE") for l in g))
        g = render("gcode_macro FUSED_PLR_SET", printer(), {"Z_RECOVER": "probe", "Z_CLEAR": "30", "UPS_HOLD": "0"})
        self.assertIn('SET_GCODE_VARIABLE MACRO=_FUSED_PLR VARIABLE=z_recover VALUE="probe"', g)
        sv = next(l for l in g if l.startswith("SAVE_VARIABLE VARIABLE=plr_cfg"))
        import ast
        self.assertEqual(ast.literal_eval(sv.split("VALUE=", 1)[1].strip('"')), {"z_recover": "probe", "z_clear": 30.0, "ups_hold": False})
        g = render("gcode_macro FUSED_PLR_SET", printer(), {"Z_RECOVER": "sideways"})
        self.assertTrue(any("must be" in l for l in g))


if __name__ == "__main__":
    unittest.main()
