import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "guard"))
import fused_maint as fm

class MR:
    url = "http://x"
    def __init__(s): s.out = []
    def gcode(s, g): s.out.append(g)
    def say(s, m, err=False): s.out.append(m)
    def _req(s, *a, **k): return {}

class T(unittest.TestCase):
    def test_usage_and_due(self):
        t = [0.0]; m = fm.Maint({}, MR(), "", now=lambda: t[0])
        m.db_get = lambda k: None; m.db_set = lambda k, v: None
        m.load()
        st = {"print_stats": {"state": "printing", "filament_used": 0}, "motion_report": {"live_velocity": 200.0},
              "extruder": {"temperature": 260}, "toolhead": {"extruder": "extruder"},
              "gcode_macro _FUSED_TOOLS": {"spools": {"T0": {"type": "PA-CF"}}}}
        for i in range(3601):                       # one hour at 200 mm/s, 0.5 mm/s filament
            t[0] = i; st["print_stats"]["filament_used"] = i * 0.5; m.sample(st)
        self.assertAlmostEqual(m.usage["km"], 0.72, 2)
        self.assertAlmostEqual(m.usage["m"], 1.8, 1)
        self.assertAlmostEqual(m.usage["ab"], 1.8, 1)
        self.assertAlmostEqual(m.usage["hot"], 1.0, 2)
        st["print_stats"]["state"] = "complete"; m.sample(st)
        self.assertEqual(m.usage["pr"], 1)
        m.usage["km"] += 200                         # rails (100 km) and belts (150 km) now due
        rows, due = m.evaluate()
        self.assertIn("rails", due); self.assertIn("belts", due); self.assertNotIn("nozzle", due)
        m.done("rails"); rows, due = m.evaluate()
        self.assertNotIn("rails", due)

    def test_old_records_count_from_now(self):
        m = fm.Maint({}, MR(), ""); m.usage["km"] = 999
        mt = {"tasks": [{"id": "rails", "n": "Rails", "h": 200, "d": 90}], "done": {"rails": {"h": 0, "t": m.now()}}}
        m.merge_defaults(mt); m.mt = mt
        self.assertEqual(mt["tasks"][0]["km"], 100)
        self.assertNotIn("rails", m.evaluate()[1])

    def test_missing_macro_is_not_spammed(self):
        t = [100.0]; mr = MR(); mr.query = lambda *a: {"print_stats": {"state": "standby"}}
        m = fm.Maint({}, mr, "", now=lambda: t[0]); m.db_get = lambda k: None; m.db_set = lambda k, v: None
        for i in range(120):
            t[0] += 1; m.step()
        self.assertFalse([g for g in mr.out if "SET_GCODE_VARIABLE" in g])

    def test_publish_only_on_change(self):
        t = [100.0]; mr = MR(); st = {"print_stats": {"state": "standby"}, "gcode_macro _FUSED_MAINT": {"request": ""}}
        mr.query = lambda *a: st
        m = fm.Maint({}, mr, "", now=lambda: t[0]); m.db_get = lambda k: None; m.db_set = lambda k, v: None; m.hours = lambda: None
        for i in range(300):
            t[0] += 1; m.step()
        n = len([g for g in mr.out if "SET_GCODE_VARIABLE" in g])
        self.assertLessEqual(n, 6)          # startup publish (+ one settle-in), then nothing while idle (was every second)

if __name__ == "__main__": unittest.main()
