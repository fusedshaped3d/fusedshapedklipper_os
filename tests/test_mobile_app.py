#!/usr/bin/env python3
"""Comprehensive test suite for the Fused OS mobile app (app/index.html) and bridge (guard/fused_link.py)."""
import asyncio
import base64
import configparser
import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "guard"))
import fused_link  # noqa: E402


class FakeMoonraker:
    url = "http://127.0.0.1:7125"

    def __init__(self):
        self.gcodes = []
        self.reqs = []

    def _req(self, path, data=None, timeout=10):
        self.reqs.append((path, data is not None))
        return {"ok": True, "path": path}

    def query(self, *objs):
        return {
            "gcode_macro _FUSED_GUARD": {
                "checks_cfg": {"spaghetti": {"on": True, "action": "pause"}}
            },
            "gcode_macro _FUSED_TOOLS": {
                "spools": {"T0": {"type": "PLA"}}
            },
        }

    def gcode(self, script, timeout=60):
        self.gcodes.append(script)
        return {"ok": True, "gcode": script}

    def webcams(self):
        return [{"snapshot_url": "/webcam/?action=snapshot"}]


class TestFusedLinkAndMobileApp(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        cp = configparser.ConfigParser()
        cp.read_dict({"guard": {"link_relay": "off", "link_lan": "false"}})
        self.mr = FakeMoonraker()
        self.link = fused_link.Link(cp["guard"], self.mr, self.tmp)
        self.owner = {"role": "owner"}
        self.viewer = {"role": "viewer"}

    def test_status_objects_include_all_monitoring_fields(self):
        for key in (
            "gcode_macro _FUSED_GUARD",
            "gcode_macro _FUSED_HEALTH",
            "gcode_macro _FUSED_WATCH",
            "gcode_macro _FUSED_TOOLS",
            "gcode_macro _FUSED_PLR",
            "gcode_macro _FUSED_DRY",
            "exclude_object",
        ):
            self.assertIn(key, fused_link.STATUS)

    def test_rpc_error_codes_and_permissions(self):
        async def run():
            r1 = await self.link.rpc(self.owner, {"id": 1, "method": "machine.reboot"})
            self.assertEqual((r1["code"], r1["err_code"]), ("not_allowed", "FG-301"))

            r2 = await self.link.rpc(
                self.owner,
                {"id": 2, "method": "printer.gcode.script", "params": {"script": "FIRMWARE_RESTART"}},
            )
            self.assertEqual((r2["code"], r2["err_code"]), ("not_allowed", "FG-301"))

            r3 = await self.link.rpc(
                self.owner,
                {"id": 3, "method": "printer.gcode.script", "params": {"script": "G10"}},
            )
            self.assertEqual(r3["code"], "not_allowed")

            r4 = await self.link.rpc(self.viewer, {"id": 4, "method": "printer.restart"})
            self.assertEqual((r4["code"], r4["err_code"]), ("viewer", "FG-302"))

            r5 = await self.link.rpc(
                self.owner,
                {"id": 5, "method": "machine.services.restart", "params": {"service": "ssh"}},
            )
            self.assertEqual((r5["code"], r5["err_code"]), ("failed", "FG-204"))

        asyncio.run(run())

    def test_guard_set_and_printer_photo(self):
        async def run():
            r1 = await self.link.rpc(
                self.owner,
                {
                    "id": 10,
                    "method": "guard.set",
                    "params": {
                        "enabled": False,
                        "action": "notify",
                        "threshold": 0.75,
                        "checks_cfg": {"spaghetti": {"on": False, "action": "notify"}},
                    },
                },
            )
            self.assertEqual(r1["op"], "result")
            self.assertIn("SET_GCODE_VARIABLE MACRO=_FUSED_GUARD", self.mr.gcodes[-1])
            self.assertNotIn(": false", self.mr.gcodes[-1])

            r2 = await self.link.rpc(
                self.owner,
                {
                    "id": 11,
                    "method": "printer.photo.set",
                    "params": {"jpeg": base64.b64encode(b"\xff\xd8\xff\xe0").decode()},
                },
            )
            self.assertEqual(r2["op"], "error")      # the photo is set in Fused OS only; the app just shows it

            with open(os.path.join(self.link.dir, "printer_photo.jpg"), "wb") as f:   # what Fused OS saves
                f.write(b"\xff\xd8\xff\xe0")
            r3 = await self.link.rpc(self.viewer, {"id": 12, "method": "printer.photo"})
            self.assertEqual(r3["result"]["source"], "photo")

            r4 = await self.link.rpc(
                self.owner,
                {"id": 13, "method": "tools.set", "params": {"backup": True, "spools": {"T1": {"type": "PETG"}}}},
            )
            self.assertEqual(r4["op"], "result")

            r5 = await self.link.rpc(
                self.owner,
                {"id": 14, "method": "machine.device_power.post_device", "params": {"device": "printer", "action": "on"}},
            )
            self.assertEqual(r5["op"], "result")

        asyncio.run(run())

    def test_allowed_motion_and_fused_macros(self):
        async def run():
            for script in (
                "G91\nG1 X10 F3000\nG90",
                "G28",
                "M84",
                "SET_GCODE_OFFSET Z_ADJUST=0.05 MOVE=1",
                "FUSED_SELFTEST QUICK=1",
                "FUSED_PA_SCAN",
                "FUSED_DRY TEMP=55 HOURS=4",
                "M105",
                "PROBE_CALIBRATE",
                "SCREWS_TILT_CALCULATE",
            ):
                r = await self.link.rpc(
                    self.owner,
                    {"id": 20, "method": "printer.gcode.script", "params": {"script": script}},
                )
                self.assertEqual(r["op"], "result", script)

            # Dynamic macro from printer.gcode.help
            self.mr._req = lambda path, data=None, timeout=10: {"CLEAN_NOZZLE": "Clean nozzle"} if "help" in path else {"ok": True}
            await self.link.rpc(self.owner, {"id": 21, "method": "printer.gcode.help"})
            r_mac = await self.link.rpc(self.owner, {"id": 22, "method": "printer.gcode.script", "params": {"script": "CLEAN_NOZZLE"}})
            self.assertEqual(r_mac["op"], "result")

        asyncio.run(run())

    def test_app_html_syntax_and_features(self):
        html = open(os.path.join(ROOT, "app", "index.html"), encoding="utf-8").read()
        m = re.search(r"<script>([\s\S]*?)</script>", html)
        self.assertIsNotNone(m)

        # Verify JS syntax with Node.js
        proc = subprocess.run(
            ["node", "-e", "new Function(require('fs').readFileSync(0,'utf8'))"],
            input=m.group(1),
            text=True,
            capture_output=True,
        )
        self.assertEqual(proc.returncode, 0, proc.stderr)

        # Verify required UI/UX, error codes, animations, startup test, and e2e selectors
        for token in (
            "ERR_MAP",
            "FG-101",
            "FG-201",
            "FG-303",
            "raiseErr",
            "renderEpops",
            "runStartupTest",
            "healthCard",
            "calibAnimCard",
            "selfTestCard",
            "data-xpop",
            "data-oncepop",
            "data-tab",
            "upprint",
            "aitog",
            "data-heat",
            "data-sl",
            "#dprint",
            "#dno",
            "#fq",
            "tempChartSvg",
            "savecam",
            "farmtog",
            "prechk",
            "fcost",
            "bktog",
            "spset",
            "data-pwr",
            "data-pin",
            "data-mreset",
        ):
            self.assertIn(token, html, f"Missing token: {token}")


if __name__ == "__main__":
    unittest.main(verbosity=2)
