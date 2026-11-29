# Fused Relay

Connects Fused OS printers to the Fused phone app from anywhere, with no port forwarding.
Printers and phones connect **out** to the relay; the relay only forwards end-to-end
encrypted messages (it cannot read printer status, camera images or commands).

## Run it free on Oracle Cloud (Always Free Ampere A1)
1. Create an Always Free Ampere A1 VM (Ubuntu, 1 OCPU / 6 GB is plenty to start).
2. Open TCP 443 (and 80 for the certificate) in the VCN security list.
3. On the VM:
   ```bash
   sudo apt install -y docker.io caddy
   git clone https://github.com/fusedshaped3d/fusedshapedklipper_os.git && cd fusedshapedklipper_os
   sudo docker build -f relay/Dockerfile -t fused-relay . && sudo docker run -d --restart=always -p 127.0.0.1:8765:8765 -v fused-relay:/data --name fused-relay fused-relay
   echo 'relay.yourdomain.com { reverse_proxy 127.0.0.1:8765 }' | sudo tee /etc/caddy/Caddyfile && sudo systemctl reload caddy
   ```
   Caddy gets a free HTTPS certificate, so printers use `wss://relay.yourdomain.com`.
   (Cloudflare Tunnel works too if you don't want to open ports.)
4. On each printer, in `~/printer_data/config/fused/guard.conf`:
   ```
   link_relay = wss://relay.yourdomain.com
   ```
   and restart: `sudo systemctl restart fused-guard`.

## The Fused app
The relay also serves the Fused phone app (`../app`) at its own address, e.g. `https://relay.yourdomain.com`.
Open it on the phone and use **Add to Home screen**: it installs like a normal app.

## Push notifications (optional, free with Firebase)
Create a Firebase project, download a service-account JSON, mount it and set
`FCM_SERVICE_ACCOUNT=/data/fcm.json`. Pushes are data-only and encrypted; the app decrypts them.

## Limits built in
- max 3 phones per printer (also enforced on the printer)
- a printer ID is bound to the first key that used it (nobody can take over an ID)
- 1 MB max message, 40 messages/second per connection
- unpaired phones can only send a pairing request

## Self-hosting
Anyone can run their own relay; set `link_relay` on the printer and the relay address
is included in the pairing QR code, so the app follows it automatically.

Protocol: `../docs/fused_link_protocol.md`.
