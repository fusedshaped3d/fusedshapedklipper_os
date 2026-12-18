# Bundled pure-Python packages

Used **only when the package isn't installed**, for example on printer boards without pip or a compiler
(Creality K1 MIPS, K2 OpenWrt). `fused_guard.py` adds this folder to the end of `sys.path`, so an installed
copy always wins.

| Package | Version | Licence | Source |
|---|---|---|---|
| websockets | 12.0 (C speed-ups removed; pure Python, Python 3.8+) | BSD-3-Clause, see `websockets/LICENSE` | https://github.com/python-websockets/websockets |
| segno | 1.6.1 (Python 3.5+) | BSD-3-Clause, see `segno/LICENSE` | https://github.com/heuer/segno |

PyNaCl has no pure-Python form; its stand-in is `guard/fused_nacl.py` (same bytes, checked by `tests/test_nacl_compat.py`).
