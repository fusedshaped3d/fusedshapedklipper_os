#!/usr/bin/env bash
# Fused OS installer (Phase 1) - run on a Klipper + Moonraker host
# (Raspberry Pi OS / Armbian / Debian with KIAUH-style ~/printer_data layout).
#   git clone https://github.com/fusedshaped3d/fusedshapedklipper_os.git ~/fused-os
#   ~/fused-os/scripts/install.sh            # dashboard on port 80
#   PORT=8888 ~/fused-os/scripts/install.sh  # or another port
#   install.sh --tailscale                   # also set up remote access (no port forwarding)
#   install.sh --kiosk                       # also start Fused Touch on the printer's touchscreen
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
CFG="$HOME/printer_data/config"
PORT="${PORT:-80}"
TAILSCALE=0; KIOSK=0
for a in "$@"; do case "$a" in --tailscale) TAILSCALE=1;; --kiosk) KIOSK=1;; esac; done
say(){ printf '\033[1;38;5;202m[fused]\033[0m %s\n' "$*"; }

[ -d "$CFG" ] || { echo "No $CFG - is Klipper/Moonraker installed?"; exit 1; }

say "Linking config pack into $CFG/fused"
mkdir -p "$CFG/fused"
mkdir -p "$CFG/fused/probes"; for f in "$REPO"/klipper/probes/*; do ln -sf "$f" "$CFG/fused/probes/"; done
for f in "$REPO"/klipper/*.cfg "$REPO"/moonraker/fused-update.conf; do ln -sf "$f" "$CFG/fused/"; done
[ -f "$CFG/fused/guard.conf" ] || cp "$REPO/guard/guard.conf" "$CFG/fused/guard.conf"
grep -q 'include fused/fused.cfg' "$CFG/printer.cfg" || sed -i '1i [include fused/fused.cfg]' "$CFG/printer.cfg"
grep -q 'include fused/fused-update.conf' "$CFG/moonraker.conf" || printf '\n[include fused/fused-update.conf]\n' >> "$CFG/moonraker.conf"
# Exclude-object support for files from any slicer: Moonraker adds the object labels on upload
if grep -q '^\[file_manager\]' "$CFG/moonraker.conf"; then
  grep -q 'enable_object_processing' "$CFG/moonraker.conf" || say "Add 'enable_object_processing: True' under [file_manager] in moonraker.conf"
else
  printf '\n[file_manager]\nenable_object_processing: True\n' >> "$CFG/moonraker.conf"
fi

grep -q '^\[job_queue\]' "$CFG/moonraker.conf" || printf '\n[job_queue]\nload_on_startup: False\n' >> "$CFG/moonraker.conf"

say "Dashboard is served from $REPO/dashboard (updates arrive with git pull)"
[ -d "$REPO/.git" ] || say "WARNING: $REPO is not a git clone - OTA updates need: git clone https://github.com/fusedshaped3d/fusedshapedklipper_os.git ~/fused-os"
[ "$REPO" = "$HOME/fused-os" ] || say "WARNING: OTA expects the repo at ~/fused-os (it is at $REPO)"
chmod o+x "$HOME" "$REPO" "$REPO/dashboard" 2>/dev/null || true   # nginx (www-data) must reach the dashboard

say "Installing Fused Guard service"
sudo apt-get install -y python3-venv nginx i2c-tools >/dev/null
[ -d "$HOME/fused-guard-env" ] || python3 -m venv "$HOME/fused-guard-env"
"$HOME/fused-guard-env/bin/pip" install -q --upgrade pip >/dev/null 2>&1 || true
# one at a time: a package that can't build here never blocks the others (fused-guard retries at start)
grep -vE '^\s*(#|$)' "$REPO/guard/requirements.txt" | sed 's/#.*//' | while read -r req; do
  "$HOME/fused-guard-env/bin/pip" install -q --upgrade "$req" || say "WARNING: could not install $req (fused-guard retries when it starts)"
done
sed "s|%USER%|$USER|; s|%HOME%|$HOME|g" "$REPO/guard/fused-guard.service" | sudo tee /etc/systemd/system/fused-guard.service >/dev/null
sudo systemctl daemon-reload && sudo systemctl enable --now fused-guard
# Fused Revive: allow only "systemctl restart klipper/moonraker" without a password, for automatic recovery
SC=$(command -v systemctl)
printf '%s ALL=(root) NOPASSWD: %s restart klipper, %s restart moonraker\n' "$USER" "$SC" "$SC" | sudo tee /etc/sudoers.d/fused-revive >/dev/null
sudo chmod 440 /etc/sudoers.d/fused-revive && sudo visudo -cf /etc/sudoers.d/fused-revive >/dev/null || sudo rm -f /etc/sudoers.d/fused-revive
# Moonraker only lets update_manager restart services listed in moonraker.asvc.
# Create the file with Moonraker's defaults if it doesn't exist yet, then add fused-guard.
ASVC="$HOME/printer_data/moonraker.asvc"
if [ ! -f "$ASVC" ]; then
  mkdir -p "$(dirname "$ASVC")"
  printf '%s\n' klipper_mcu webcamd MoonCord KlipperScreen moonraker-telegram-bot moonraker-obico sonar crowsnest octoeverywhere ratos-configurator > "$ASVC"
fi
grep -qx fused-guard "$ASVC" || echo fused-guard >> "$ASVC"

say "Setting up nginx on port $PORT"
used_ports(){ grep -hoE 'listen[[:space:]]+(\[::\]:)?[0-9]+' /etc/nginx/sites-enabled/* 2>/dev/null | grep -oE '[0-9]+$' | sort -u; }
for site in mainsail fluidd; do
  f="/etc/nginx/sites-available/$site"
  if [ "$PORT" = 80 ] && [ -f "$f" ] && grep -qE 'listen[[:space:]]+(\[::\]:)?80([^0-9]|$)' "$f"; then
    NP=81; while used_ports | grep -qx "$NP"; do NP=$((NP+1)); done
    sudo cp "$f" "$f.fused-backup"
    sudo sed -i -E "s/listen([[:space:]]+)(\[::\]:)?80( default_server)?;/listen\1\2$NP;/g" "$f"
    say "$site moved to port $NP (backup: $f.fused-backup)"
  fi
done
sed "s|%HOME%|$HOME|g; s|%ROOT%|$REPO/dashboard|g; s|%PORT%|$PORT|" "$REPO/nginx/fused-ui" | sudo tee /etc/nginx/sites-available/fused-ui >/dev/null
sudo ln -sf /etc/nginx/sites-available/fused-ui /etc/nginx/sites-enabled/fused-ui
sudo nginx -t && sudo systemctl reload nginx

say "Restarting Moonraker and Klipper"
sudo systemctl restart moonraker; sleep 2; sudo systemctl restart klipper
say "Done. Open http://$(hostname -I | awk '{print $1}'):$PORT"
say "Slicer: label objects + layer-change G-code: _FUSED_PLR_SAVE LAYER={layer_num} Z={layer_z}"
if [ "$TAILSCALE" = 1 ]; then
  say "Installing Tailscale for remote access"
  curl -fsSL https://tailscale.com/install.sh | sh
  sudo tailscale up --ssh --hostname "$(hostname)"
  if ! grep -q '100.64.0.0/10' "$CFG/moonraker.conf"; then
    if grep -q '^trusted_clients:' "$CFG/moonraker.conf"; then sed -i '/^trusted_clients:/a\  100.64.0.0/10' "$CFG/moonraker.conf"
    else sed -i '/^\[authorization\]/a trusted_clients:\n  100.64.0.0/10' "$CFG/moonraker.conf"; fi
  fi
  say "Remote: install Tailscale on your phone (same account) and open http://$(hostname)"
fi
[ "$KIOSK" = 1 ] && "$REPO/scripts/kiosk.sh"
