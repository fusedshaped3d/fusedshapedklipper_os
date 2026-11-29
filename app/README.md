# Fused app

The phone app for Fused OS printers. It installs from the browser like a normal app
(Android: Chrome → *Install app*; iPhone: Safari → Share → *Add to Home Screen*).

- Add printers by scanning the QR code on the printer's **Connect phone** page (or open the link the QR contains).
- See every printer: state, progress, time left, nozzle and bed temperature, AI Guard state, live camera snapshots.
- Pause, resume, cancel, set temperatures, heaters off, emergency stop (Owner phones; Viewer phones watch only).
- Alerts when a print finishes, fails, is cancelled or paused, and AI Guard alerts.
- Stays paired until the phone is removed on the printer or removes the printer itself; IP changes don't matter.
- End-to-end encrypted with the printer (tweetnacl + ed2curve, compatible with PyNaCl on the printer).

It is served by the Fused relay (`relay/fused_relay.py`), so the app's address is the relay's address.
No build step: plain HTML/JS in `index.html`, libraries in `vendor/` (tweetnacl and ed2curve: public domain/Unlicense, jsQR: Apache-2.0).

Test: `tests/app_e2e.py` (needs `tests/mock_moonraker.py` running).

Next: background push notifications (Firebase / Web Push) and a native Flutter wrapper for the app stores.
