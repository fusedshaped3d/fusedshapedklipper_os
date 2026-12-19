#!/usr/bin/env bash
# Fused OS helper device: runs the parts that are too heavy for an all-in-one printer's own board
# (Creality K1/K1C/K2, Snapmaker U1, Flashforge...) on a Raspberry Pi, mini PC or old laptop on the same network:
#   AI Guard (camera failure detection), FusedCloud phone app link + remote access, Fused Revive,
#   print from a layer (files are built here and sent to the printer), maintenance, Connect touch panels,
#   and the Fused OS dashboard + Fused Touch screen, all talking to the printer's Moonraker.
#
#   git clone https://github.com/fusedshaped3d/fusedshapedklipper_os.git ~/fused-os
#   ~/fused-os/scripts/install_helper.sh --printer 192.168.1.50      (printer's IP or name)
#   ... --printer k1c.local --kiosk                             (also show Fused Touch on this device's screen)
#   PORT=8080 ...                                                        (dashboard on another port; default 80)
#   ~/fused-os/scripts/install_helper.sh --remove
# One helper per printer (several printers: use one Pi each, or different users on one PC).
set -euo pipefail
REPO="$(cd "$(dirname "$0")/.." && pwd)"
# always install the newest Fused OS: update this copy first, then run the updated installer
if [ "${FUSED_PULLED:-0}" != 1 ] && [ "${NO_PULL:-0}" != 1 ] && command -v git >/dev/null 2>&1 && [ -d "$REPO/.git" ]; then
  _old="$(git -C "$REPO" rev-parse HEAD 2>/dev/null)"
  if git -C "$REPO" pull --ff-only -q 2>/dev/null; then
    _new="$(git -C "$REPO" rev-parse HEAD 2>/dev/null)"
    [ "$_old" != "$_new" ] && { echo "[fused] Updated Fused OS to $(cat "$REPO/VERSION" 2>/dev/null) - restarting the installer"; FUSED_PULLED=1 exec bash "$0" "$@"; }
  else echo "[fused] Could not download the newest Fused OS (offline?): installing version $(cat "$REPO/VERSION" 2>/dev/null)"; fi
fi
PRN=""; KIOSK=0; REMOVE=0; PORT="${PORT:-80}"; MPORT=7125
while [ $# -gt 0 ]; do case "$1" in
  --printer) PRN="$2"; shift;; --moonraker-port) MPORT="$2"; shift;;
  --kiosk) KIOSK=1;; --remove) REMOVE=1;; *) echo "Unknown option $1"; exit 1;; esac; shift; done
say(){ printf '\033[1;38;5;202m[fused]\033[0m %s\n' "$*"; }
DATA="$HOME/fused-helper"
if [ "$REMOVE" = 1 ]; then
  sudo systemctl disable --now fused-guard fused-helper-update.timer 2>/dev/null || true
  sudo rm -f /etc/systemd/system/fused-guard.service /etc/systemd/system/fused-helper-update.* /etc/nginx/sites-enabled/fused-ui /etc/nginx/sites-available/fused-ui
  sudo systemctl daemon-reload; sudo systemctl reload nginx 2>/dev/null || true
  say "Helper removed (settings kept in $DATA)"; exit 0
fi
[ -n "$PRN" ] || { echo "Tell me the printer: --printer <ip-or-name>"; exit 1; }
MR="http://$PRN:$MPORT"
say "Checking the printer at $MR"
curl -fs "$MR/server/info" >/dev/null || { echo "No Moonraker at $MR. Is the printer on, rooted, and Moonraker installed (Creality: Helper Script option 1)?"; exit 1; }

say "Installing packages"
sudo apt-get install -y python3-venv nginx git >/dev/null
[ -d "$HOME/fused-guard-env" ] || python3 -m venv "$HOME/fused-guard-env"
"$HOME/fused-guard-env/bin/pip" install -q --upgrade pip >/dev/null 2>&1 || true
grep -vE '^\s*(#|$)' "$REPO/guard/requirements.txt" | sed 's/#.*//' | while read -r req; do
  "$HOME/fused-guard-env/bin/pip" install -q --upgrade "$req" || say "WARNING: could not install $req (fused-guard retries when it starts)"
done

say "Settings in $DATA"
mkdir -p "$DATA"
[ -f "$DATA/guard.conf" ] || cp "$REPO/guard/guard.conf" "$DATA/guard.conf"
setc(){ # setc key value  -> set or add "key = value" in the [guard] section of guard.conf
  if grep -qE "^\s*#?\s*$1\s*=" "$DATA/guard.conf"; then sed -i -E "s|^\s*#?\s*$1\s*=.*|$1 = $2|" "$DATA/guard.conf"; else printf '%s = %s\n' "$1" "$2" >> "$DATA/guard.conf"; fi; }
setc moonraker "$MR"
setc data_dir "$DATA"
# the printer's camera, as seen from here
SNAP="$(curl -fs "$MR/server/webcams/list" | python3 -c 'import json,sys
w=[c for c in json.load(sys.stdin)["result"].get("webcams",[]) if c.get("enabled",True)]
print(w[0].get("snapshot_url","") if w else "")' 2>/dev/null || true)"
if [ -n "$SNAP" ]; then case "$SNAP" in http*) ;; *) SNAP="http://$PRN${SNAP#.}";; esac; setc snapshot_url "$SNAP"; say "Camera: $SNAP"; else say "No camera found on the printer (AI Guard needs one)"; fi
# the printer already runs Fused Cloud itself (install_klipper_device.sh): the phone app pairs with the printer
if curl -fs "http://$PRN:$MPORT/server/files/config/fused/fused-guard.env" >/dev/null 2>&1; then
  setc link false; say "The printer runs Fused Cloud itself: this helper adds the camera AI only"
else setc link true; fi

say "Fused Guard service (AI, app link, Revive, print from a layer)"
sed "s|%USER%|$USER|; s|%HOME%|$HOME|g; s|$HOME/printer_data/config/fused/guard.conf|$DATA/guard.conf|; s|^After=moonraker.service|After=network-online.target|; s|^Wants=moonraker.service|Wants=network-online.target|" \
  "$REPO/guard/fused-guard.service" | sudo tee /etc/systemd/system/fused-guard.service >/dev/null

say "Dashboard on port $PORT, connected to the printer"
sed "s|%HOME%|$HOME|g; s|%ROOT%|$REPO/dashboard|g; s|%PORT%|$PORT|; s|server 127.0.0.1:7125;|server $PRN:$MPORT;|; s|proxy_pass http://127.0.0.1:8080/;|proxy_pass http://$PRN/webcam/;|" \
  "$REPO/nginx/fused-ui" | sudo tee /etc/nginx/sites-available/fused-ui >/dev/null
sudo ln -sf /etc/nginx/sites-available/fused-ui /etc/nginx/sites-enabled/fused-ui
[ "$PORT" = 80 ] && sudo rm -f /etc/nginx/sites-enabled/default
chmod o+x "$HOME" "$REPO" "$REPO/dashboard" 2>/dev/null || true
sudo nginx -t && sudo systemctl reload nginx

say "Daily updates for the helper (the printer's own Fused files update through its Moonraker)"
sudo tee /etc/systemd/system/fused-helper-update.service >/dev/null <<EOF
[Unit]
Description=Fused OS helper update
[Service]
Type=oneshot
User=$USER
ExecStart=/bin/sh -c 'git -C $REPO pull --ff-only -q && $HOME/fused-guard-env/bin/pip install -q --upgrade -r $REPO/guard/requirements.txt; sudo -n systemctl restart fused-guard'
EOF
sudo tee /etc/systemd/system/fused-helper-update.timer >/dev/null <<EOF
[Unit]
Description=Fused OS helper update, daily at 4:00
[Timer]
OnCalendar=*-*-* 04:00:00
Persistent=true
[Install]
WantedBy=timers.target
EOF
printf '%s ALL=(root) NOPASSWD: %s restart fused-guard\n' "$USER" "$(command -v systemctl)" | sudo tee /etc/sudoers.d/fused-helper >/dev/null
sudo chmod 440 /etc/sudoers.d/fused-helper && sudo visudo -cf /etc/sudoers.d/fused-helper >/dev/null || sudo rm -f /etc/sudoers.d/fused-helper
sudo systemctl daemon-reload
sudo systemctl enable --now fused-guard fused-helper-update.timer >/dev/null

[ "$KIOSK" = 1 ] && "$REPO/scripts/kiosk.sh" --url "http://localhost:$PORT/?touch=1"
IP="$(hostname -I 2>/dev/null | awk '{print $1}')"
say "Done. Dashboard: http://${IP:-this-device}:$PORT  ·  Fused Touch: http://${IP:-this-device}:$PORT/?touch=1"
say "Pair the FusedCloud app: open the dashboard › Settings › FusedCloud app (or More › FusedCloud app on Fused Touch)."
