# Fused Relay on Cloudflare (free, no card, no domain)

Runs the Fused relay **and** the Fused phone app on Cloudflare Workers.
You get a free address like `https://fused-relay.<your-name>.workers.dev`.

## One-time deploy (from any PC with Node.js 20+)
1. Install Node.js LTS from nodejs.org.
2. Get Fused OS and open this folder:
   ```bash
   git clone https://github.com/fusedshaped3d/fusedshapedklipper_os.git
   cd fusedshapedklipper_os/relay/cloudflare
   npm install
   npx wrangler login        # opens the browser: log in to your Cloudflare account and allow
   npx wrangler deploy
   ```
   The last line printed is your address, e.g. `https://fused-relay.pheonixlogos3d.workers.dev`.
   The first time, Cloudflare asks you to pick your free `workers.dev` subdomain.
3. Make it the default for **every** Fused OS printer: open `relay/DEFAULT_RELAY` in this repository and add your
   address on the last line, with `wss://` instead of `https://`:
   ```
   wss://fused-relay.pheonixlogos3d.workers.dev
   ```
   Commit it. The next Fused OS update brings it to all printers, yours and your customers', with no setup on them.
   Their **Connect phone** page then shows *Online from anywhere*, and the QR code opens the Fused app.
   (One printer can still use another relay with `link_relay = wss://…` in its guard.conf, or stay on Wi-Fi only with `link_relay = off`.)

## Push notifications (optional, Firebase free plan)
Create a Firebase project → Project settings → Service accounts → *Generate new private key*, then:
```bash
npx wrangler secret put FCM_SERVICE_ACCOUNT     # paste the whole JSON file
```
Never paste that key anywhere else.

## Free plan limits (check Cloudflare's current pricing page)
- Workers Free: a daily request allowance; WebSocket messages to the relay count towards it.
  Printers only send status every 2 s while a phone is watching, so a free relay suits roughly a
  few hundred printers. More than that: Workers Paid (about $5/month) or the Oracle/Docker relay (`../`).
- Camera: the app asks for a snapshot every 3 s only while the printer page is open.

## Test locally
```bash
npx wrangler dev --port 8787
FUSED_RELAY_URL=ws://127.0.0.1:8787 python3 ../../tests/link_e2e.py   # with tests/mock_moonraker.py running
FUSED_RELAY_URL=ws://127.0.0.1:8787 python3 ../../tests/app_e2e.py
```
Same protocol as `../fused_relay.py` (see `../../docs/fused_link_protocol.md`).
