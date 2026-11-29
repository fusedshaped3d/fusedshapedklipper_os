# Fused Link protocol v1

Used by the Fused phone app (and any open-source client) to pair with and control a Fused OS printer.
Reference client: `tests/link_phone.py`. Printer side: `guard/fused_link.py`. Relay: `relay/fused_relay.py`.

## Keys and IDs
- **Printer:** `id` like `FX-7Q2M-K9PD-3HTA` + Ed25519 key pair, created once (`config/fused/identity.json`, mode 600).
- **Phone:** its own Ed25519 key pair, created once by the app. The phone's ID is its public key (base64url).
- Encryption: NaCl `Box` between the X25519 forms of the two Ed25519 keys. All encoding is base64url without padding.
- Pairing never depends on IP addresses or Wi-Fi names. A phone stays paired until it is removed on the printer or sends `unpair`.
- **Limit:** 3 phones per printer.

## Pairing QR
```
fused://pair?v=1&id=<printer id>&k=<printer ed25519 pub>&c=<one-time secret>&r=<relay wss url or empty>
            &l=<LAN host:7130 hint or empty>&n=<printer name>&e=<unix expiry>&s=<signature>
```
`s` = Ed25519 signature by `k` over `v|id|k|c|r|l|n|e`. The app must verify it and check `e`.
The code is single use and valid for 10 minutes. `c` never leaves the phone:
the phone sends `proof = base64url(HMAC-SHA256(c, phone_pub))`.

## Transport
Same messages over either path:
- **Relay:** `wss://<r>`. **LAN:** `ws://<host>:7130` (find the host by mDNS `_fused._tcp` with TXT `id=<printer id>`; `l` is only a hint).

Handshake: server sends `{"t":"challenge","nonce":N,...}`; client answers
`{"t":"hello","role":"phone","key":<phone pub>,"sig":<sign(N)>}`; server replies `{"t":"ready"}`.

Send to a printer: relay `{"t":"send","to":<printer id>,"body":B}`; LAN `{"body":B}`.
Messages from the printer arrive as relay `{"t":"from","printer":<id>,"body":B}` or directly as `B` on LAN.

## Bodies
| Body | Meaning |
|---|---|
| `{"kind":"pair","proof":P,"name":"Vignesh's Pixel","platform":"android","push":<FCM token>}` | pairing request (plain, only this one) |
| `{"kind":"pair_result","ok":true,"welcome":<box>}` / `{"ok":false,"code":"expired"\|"limit"\|"bad_proof","msg":...}` | answer |
| `{"kind":"box","box":<sealed JSON>}` | everything else, encrypted |
| `{"kind":"error","code":"not_paired"}` | phone was removed |

## Encrypted operations (inside `box`)
Phone → printer:
- `{"op":"rpc","id":1,"method":M,"params":{...}}` – allowed methods:
  read (viewer + owner): `printer.objects.query`, `server.files.list`, `server.files.metadata`, `server.history.list`, `server.history.totals`, `camera.snapshot`;
  control (owner): `printer.print.pause|resume|cancel|start`, `printer.emergency_stop`, `printer.gcode.script` (safe commands only: temperatures, fans, LEDs, speed, exclude object, pause/resume/cancel).
- `{"op":"watch","on":true}` – live status every 2 s while the app is open.
- `{"op":"push_token","token":T}`, `{"op":"unpair"}`, `{"op":"ping"}`.

Printer → phone: `{"op":"welcome",...}`, `{"op":"result","id":1,"result":...}`, `{"op":"error","id":1,"code":...}`,
`{"op":"status","data":{...}}`, `{"op":"event","event":"print_complete"|"print_error"|"print_cancelled"|"print_paused"|"guard_alert",...}`,
`{"op":"unpaired","why":...}`.

## Push notifications
When the app is closed the printer sends an encrypted event through the relay as an FCM **data-only** message
(`{"printer":<id>,"box":<sealed event>}`); the app decrypts it with its key and shows the notification.
