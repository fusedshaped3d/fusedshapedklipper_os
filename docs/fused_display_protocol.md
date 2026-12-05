# Fused Display protocol v1

Pairs a touch-screen panel (for example the ESP32 Waveshare 7" panel) with a Fused OS printer by a short
**access code** instead of an IP address. After pairing the panel finds the printer by its permanent
printer ID, so DHCP changing the printer's IP (or the panel's) does not break anything.

Printer side: `guard/fused_display.py` (runs inside fused-guard, port **7131**, LAN only).
Panel side: panel firmware `src/core/fused_pair.*` and `src/net/fused_net_esp32.cpp`.
Tests: `tests/test_display.py`.

## On the printer
Dashboard → **Connect phone → Display** → *Show access code* (or the macro `FUSED_DISPLAY_PAIR`).
The page shows the code (`XXXX-XXXX`, 8 characters from `ABCDEFGHJKMNPQRSTUVWXYZ23456789`) and the list of
paired displays: name, **display ID**, **MAC**, **IP address**, **Wi-Fi name and signal**, firmware, board,
paired date, last seen, online state, Rename and Remove.

Limits: 4 displays. A code is single use, valid 10 minutes, and is cancelled after 5 wrong tries.

## Finding the printer
mDNS service `_fused._tcp` (same record as Fused Link), TXT `id=<printer id>`, `d=<display port>`,
`n=<printer name>`. The record is updated when the printer's IP changes (checked every 30 s).
`GET http://<ip>:7131/display/info` → `{"v":1,"id","name","time","pairing":bool}` (no auth) — used when the
user types an IP because mDNS is blocked on the network.

## Pairing
Panel: random X25519 key pair `(sk, pub)`; `code` = upper case, letters and digits only.
```
POST /display/pair
{"v":1,"display":"TP-3F9A-12C0","name","fw","model","mac","ssid","rssi",
 "pub":b64(pub),"proof":b64(HMAC-SHA256(code, "pair|<display>|<b64 pub>"))}
```
The code itself never crosses the network. Printer, if the proof matches the code it is showing:
```
200 {"ok":true,"v":1,"id":<printer id>,"name","time":<unix>,
     "pub":b64(printer ephemeral X25519 pub),
     "token":b64(key XOR HMAC-SHA256(X25519(esk, pub), "fused-display-v1|<code>")),
     "confirm":b64(HMAC-SHA256(code, "ok|<printer id>|<b64 printer pub>|<b64 panel pub>"))}
```
The panel checks `confirm` (a device that does not know the code cannot pretend to be the printer),
derives the same value and recovers the 32-byte display key. Errors: `403 {"ok":false,"code":
"expired"|"bad_code"|"locked"|"limit","msg",["tries_left"]}`, `400 bad_request`.
Display ID: `TP-` + the last 4 bytes of the panel's Wi-Fi MAC.

## Requests
Every Moonraker call goes to `http://<printer>:7131/mr/<moonraker path?query>` with
```
X-Fused-Display: <display id>
X-Fused-Time:    <unix seconds>
X-Fused-Nonce:   <8..32 random characters>
X-Fused-Sig:     b64(HMAC-SHA256(key, "<display>|<time>|<nonce>|<METHOD>|<path?query>|<b64 SHA-256(body)>"))
```
Refused with `401 {"code":"not_paired"|"bad_sig"|"clock"|"replay","time":<printer unix>}`. On `clock` the panel
adopts the printer's time and retries once. Time window ±300 s; a signature is accepted once.
Not forwarded (`403 not_allowed`): `/access/*`, `/machine/sudo/*`, `/server/database/*`, the config, logs and docs
folders (except `fused/link_pair_url.txt` and `fused/link_qr.svg`), file upload / move / copy / zip.

Extra calls (signed, not forwarded):
* `POST /mr/display/hello` `{"ssid","rssi","fw","mac","uptime"}` — heartbeat every 60 s, shown on the printer.
* `POST /mr/display/unpair` — the panel removes itself.
* `GET /mr/display/self` — `{"id","name","printer"}`.

All base64 is base64url without padding.

## Security notes
* LAN only. Requests are signed, not encrypted: someone on your Wi-Fi can see printer status, as with Moonraker
  itself, but cannot send commands, replay them, or learn the key.
* Removing a display on the printer (or *Unpair* on the panel) cuts it off on its next request.
