# End-to-end tests against a stand-in Klipper

`mock_moonraker.py` serves the dashboard and Moonraker's API on port 7125. It parses G-code
exactly like Klipper does: a `;` cuts the line, parameters are shlex-split with `#` comments,
and SET_GCODE_VARIABLE goes through `ast.literal_eval`. It runs the real Fused macros with
Jinja and simulates a small printer.

```bash
pip install aiohttp jinja2 playwright && playwright install chromium
python3 tests/mock_moonraker.py &      # dashboard + API on http://127.0.0.1:7125
python3 tests/run_health.py &          # the real Fused Health / Watch services
python3 tests/e2e_live.py              # pop-ups, self-test wizard, config editor, settings, auto-reload
grep "GCODE ERROR" mock.log            # must be empty
```
