#!/bin/sh
# Fused OS on an all-in-one Klipper printer: Creality K1 / K1C / K1 Max / K1 SE, K2 / K2 Plus / K2 Pro,
# Ender-3 V3 KE, Creality Sonic Pad, Snapmaker U1, Flashforge with root, and any other printer that already
# runs Klipper + Moonraker + nginx (for example after Guilouz's Creality Helper Script).
#
# What it does ON THE PRINTER (plain POSIX sh: works with BusyBox, no apt, no systemd):
#   - puts the Fused OS dashboard in place of Fluidd (or Mainsail): same address, same nginx, backup kept
#   - links the Fused Klipper macros into printer_data/config/fused and includes them
#   - adds the Fused OS updater to Moonraker (OTA) where the printer's Moonraker supports it
#   - restarts Moonraker + Klipper and checks that Klipper still starts; if not, it takes the macros out again
# The AI, the FusedCloud app link and other services run on a helper device (scripts/install_helper.sh).
#
#   sh install_klipper_device.sh                 install (replaces Fluidd, keeps Mainsail if present)
#   sh install_klipper_device.sh --replace mainsail
#   sh install_klipper_device.sh --no-macros     dashboard only
#   sh install_klipper_device.sh --remove        put Fluidd/Mainsail back and take Fused out
#   PRINTER_DATA=/path/to/printer_data sh install_klipper_device.sh   if the folder is somewhere unusual
set -e
REPO="$(cd "$(dirname "$0")/.." && pwd)"
REPLACE=""; MACROS=1; REMOVE=0
while [ $# -gt 0 ]; do case "$1" in
  --replace) REPLACE="$2"; shift;; --no-macros) MACROS=0;; --remove) REMOVE=1;;
  *) echo "Unknown option $1"; exit 1;; esac; shift; done
say(){ printf '\033[1;38;5;202m[fused]\033[0m %s\n' "$*"; }
MR="${MOONRAKER:-http://127.0.0.1:7125}"
post(){ if command -v curl >/dev/null 2>&1; then curl -fs -X POST "$MR$1" >/dev/null 2>&1; else wget -qO- --post-data='' "$MR$1" >/dev/null 2>&1; fi; }
get(){ if command -v curl >/dev/null 2>&1; then curl -fs "$MR$1" 2>/dev/null; else wget -qO- "$MR$1" 2>/dev/null; fi; }

# ---- where things are on this printer
PD="${PRINTER_DATA:-}"
if [ -z "$PD" ]; then
  for d in /usr/data/printer_data /mnt/UDISK/printer_data "$HOME/printer_data" /root/printer_data /home/*/printer_data; do
    [ -f "$d/config/printer.cfg" ] && { PD="$d"; break; }
  done
fi
[ -n "$PD" ] && [ -f "$PD/config/printer.cfg" ] || { echo "printer_data/config/printer.cfg not found. Set PRINTER_DATA=/path/to/printer_data"; exit 1; }
CFG="$PD/config"
WEBROOTS="${FUSED_WEB_ROOTS:-/usr/data/fluidd /usr/data/mainsail /mnt/UDISK/fluidd /mnt/UDISK/mainsail /usr/share/fluidd /usr/share/mainsail $HOME/fluidd $HOME/mainsail /home/*/fluidd /home/*/mainsail}"
pickroot(){ for r in $WEBROOTS; do case "$r" in *"$1"*) [ -e "$r" ] && { echo "$r"; return; };; esac; done; }
case "$(uname -m)" in mips*) BOARD="MIPS (Creality K1 family)";; armv7*) BOARD="ARMv7 (Creality K2 / Sonic Pad)";; aarch64) BOARD="ARM64";; *) BOARD="$(uname -m)";; esac
say "Printer data: $PD · board: $BOARD · Fused OS from: $REPO"

if [ "$REMOVE" = 1 ]; then
  for r in $WEBROOTS; do [ -L "$r" ] && [ -e "$r.fused-bak" ] && { rm "$r"; mv "$r.fused-bak" "$r"; say "Restored $r"; }; done
  sed -i '/^\[include fused\/fused.cfg\]$/d' "$CFG/printer.cfg"
  sed -i '/^\[include fused\/fused-update.conf\]$/d' "$CFG/moonraker.conf" 2>/dev/null || true
  rm -rf "$CFG/fused"
  post /server/restart || true; sleep 4; post /printer/restart || true
  say "Fused OS removed. Fluidd/Mainsail are back."; exit 0
fi

# ---- 1. dashboard in place of Fluidd or Mainsail
[ -n "$REPLACE" ] || { [ -n "$(pickroot fluidd)" ] && REPLACE=fluidd || REPLACE=mainsail; }
ROOT="$(pickroot "$REPLACE")"
if [ -z "$ROOT" ]; then
  echo "No $REPLACE web folder found. Install Moonraker + nginx + $REPLACE first (Creality: Helper Script option 1, then 2)."; exit 1
fi
if [ -L "$ROOT" ]; then
  say "$ROOT already points to Fused OS"
else
  [ -e "$ROOT.fused-bak" ] && rm -rf "$ROOT.fused-bak"
  mv "$ROOT" "$ROOT.fused-bak"
  ln -s "$REPO/dashboard" "$ROOT"
  say "Fused OS dashboard is now at the address $REPLACE used (backup: $ROOT.fused-bak)"
fi
chmod o+rx "$REPO" "$REPO/dashboard" 2>/dev/null || true

# ---- 2. Klipper macros
if [ "$MACROS" = 1 ]; then
  mkdir -p "$CFG/fused/probes"
  for f in "$REPO"/klipper/probes/*; do [ -e "$f" ] && ln -sf "$f" "$CFG/fused/probes/"; done
  for f in "$REPO"/klipper/*.cfg; do ln -sf "$f" "$CFG/fused/"; done
  [ -f "$CFG/fused/guard.conf" ] || cp "$REPO/guard/guard.conf" "$CFG/fused/guard.conf"
  cp "$CFG/printer.cfg" "$CFG/printer.cfg.fused-bak"
  grep -q '^\[include fused/fused.cfg\]' "$CFG/printer.cfg" || sed -i '1i [include fused/fused.cfg]' "$CFG/printer.cfg"
fi
# Moonraker: objects in files from any slicer (skip a part), print queue
if grep -q '^\[file_manager\]' "$CFG/moonraker.conf"; then
  grep -q 'enable_object_processing' "$CFG/moonraker.conf" || sed -i '/^\[file_manager\]/a enable_object_processing: True' "$CFG/moonraker.conf"
else printf '\n[file_manager]\nenable_object_processing: True\n' >> "$CFG/moonraker.conf"; fi
grep -q '^\[job_queue\]' "$CFG/moonraker.conf" || printf '\n[job_queue]\nload_on_startup: False\n' >> "$CFG/moonraker.conf"

# ---- 3. OTA updates through Moonraker (needs git on the printer)
if command -v git >/dev/null 2>&1 && [ -d "$REPO/.git" ] && [ "${NO_OTA:-0}" != 1 ]; then
  cat > "$CFG/fused/fused-update.conf" <<EOF
# Fused OS updates on an all-in-one printer (written by install_klipper_device.sh)
[update_manager fused-os]
type: git_repo
channel: dev
path: $REPO
origin: https://github.com/fusedshaped3d/fusedshapedklipper_os.git
primary_branch: main
managed_services: klipper
EOF
  grep -q '^\[include fused/fused-update.conf\]' "$CFG/moonraker.conf" || printf '\n[include fused/fused-update.conf]\n' >> "$CFG/moonraker.conf"
  say "OTA: Fused OS appears under Updates in the dashboard"
else
  say "OTA not set up (no git here). Update later with: git -C $REPO pull, or copy a new release over $REPO"
fi

# ---- 4. restart and make sure Klipper still starts
[ "${NO_RESTART:-0}" = 1 ] && { say "Done (no restart). Open http://<printer-ip>:<$REPLACE port>"; exit 0; }
say "Restarting Moonraker and Klipper"
post /server/restart || true; sleep 6; post /printer/restart || true
i=0; st=""
while [ $i -lt 30 ]; do sleep 2; i=$((i+1)); st="$(get /server/info | sed -n 's/.*"klippy_state": *"\([a-z]*\)".*/\1/p')"; [ "$st" = ready ] && break; [ "$st" = error ] && break; done
if [ "$st" != ready ] && [ "$MACROS" = 1 ]; then
  msg="$(get /printer/info | sed -n 's/.*"state_message": *"\([^"]*\)".*/\1/p' | head -c 300)"
  say "Klipper did not start with the Fused macros: ${msg:-$st}"
  say "Taking the macros out again so the printer works (dashboard stays). Details: $CFG/klippy.log"
  sed -i '/^\[include fused\/fused.cfg\]$/d' "$CFG/printer.cfg"; post /printer/restart || true
  exit 2
fi
say "Done. Open the printer's web address on the port $REPLACE used (Creality: Fluidd :4408, Mainsail :4409)."
say "For AI Guard, the FusedCloud phone app and remote monitoring, set up a helper device: scripts/install_helper.sh"
