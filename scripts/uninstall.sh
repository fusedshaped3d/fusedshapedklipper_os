#!/bin/sh
# Remove Fused OS from this machine, whatever installed it:
#   Raspberry Pi / Debian printers (install.sh), Creality K1/K1C/K2/K2 Plus, Snapmaker, Flashforge, Sovol, QIDI
#   and other Klipper printers (install_klipper_device.sh), helper devices (install_helper.sh), Fused Touch
#   (kiosk.sh) and the boot animation (bootsplash.sh).
#
#   sh uninstall.sh            remove Fused OS; Fluidd/Mainsail come back, Klipper keeps working.
#                              Your Fused settings (hardware names, pairing, history) are saved to
#                              printer_data/fused-backup-<date> first.
#   sh uninstall.sh --purge    also delete that backup, the Fused OS folder itself, its Python environments,
#                              and Entware if Fused OS installed it
#   sh uninstall.sh -y         don't ask before starting
#
# Plain POSIX sh: works on BusyBox (K1), OpenWrt (K2) and Debian.
PURGE=0; YES=0
for a in "$@"; do case "$a" in --purge) PURGE=1;; -y|--yes) YES=1;; -h|--help) sed -n '2,15p' "$0"; exit 0;;
  *) echo "Unknown option $a (use --purge, -y)"; exit 1;; esac; done
REPO="${FUSED_REPO:-$(cd "$(dirname "$0")/.." 2>/dev/null && pwd)}"
ETC="${FUSED_ETC:-/etc}"; LIVE=1; [ -n "${FUSED_ETC:-}" ] && LIVE=0     # tests: scratch /etc, start/stop nothing
SUDO=""; [ "$(id -u)" = 0 ] || { command -v sudo >/dev/null 2>&1 && SUDO=sudo; }
say(){ printf '\033[1;38;5;202m[fused]\033[0m %s\n' "$*"; }
MR="${MOONRAKER:-http://127.0.0.1:7125}"
PYHTTP="$(command -v python3 || true)"
post(){ if command -v curl >/dev/null 2>&1; then curl -fs -X POST "$MR$1" >/dev/null 2>&1
  elif command -v wget >/dev/null 2>&1; then wget -qO- --post-data='' "$MR$1" >/dev/null 2>&1
  elif [ -n "$PYHTTP" ]; then "$PYHTTP" -c "import sys,urllib.request;urllib.request.urlopen(urllib.request.Request(sys.argv[1],data=b'',method='POST'),timeout=30)" "$MR$1" >/dev/null 2>&1; fi; }

# --purge deletes the folder this script lives in: run from a copy
if [ "$PURGE" = 1 ] && [ -z "${FUSED_UNINST_COPY:-}" ]; then
  T="${TMPDIR:-/tmp}/fused-uninstall.$$.sh"; cp "$0" "$T" || exit 1
  FUSED_UNINST_COPY=1 FUSED_REPO="$REPO" exec sh "$T" "$@"
fi

PDS=""
for d in ${PRINTER_DATA:-} /usr/data/printer_data /mnt/UDISK/printer_data "$HOME/printer_data" /root/printer_data /home/*/printer_data; do
  [ -d "$d/config" ] || continue
  d="$(cd "$d" && pwd)"; case " $PDS " in *" $d "*) ;; *) PDS="$PDS $d";; esac
done
say "Fused OS uninstall · folder: $REPO · printer data:${PDS:- none found}"
[ "$PURGE" = 1 ] && say "--purge: the Fused OS folder, its Python environments, saved settings and Entware (if Fused installed it) are deleted too"
if [ "$YES" != 1 ] && [ -t 0 ]; then printf 'Remove Fused OS now? [y/N] '; read -r ans; case "$ans" in y|Y|yes) ;; *) echo "Nothing changed."; exit 0;; esac; fi

# ---- 1. services
if [ "$LIVE" = 1 ] && command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then
  for s in fused-guard fused-touch fused-kiosk fused-helper-update.timer fused-helper-update; do $SUDO systemctl disable --now "$s" >/dev/null 2>&1 || true; done
fi
for f in "$ETC/init.d/fused-guard" "$ETC/init.d/S99fused-guard"; do
  [ -f "$f" ] || continue
  if [ "$LIVE" = 1 ]; then "$f" stop >/dev/null 2>&1 || true; "$f" disable >/dev/null 2>&1 || true; fi
  $SUDO rm -f "$f"; say "Removed service $(basename "$f")"
done
[ "$LIVE" = 1 ] && { pkill -f "fused-guard-run.sh" 2>/dev/null; pkill -f "guard/fused_guard.py" 2>/dev/null; } || true
for f in systemd/system/fused-guard.service systemd/system/fused-touch.service systemd/system/fused-kiosk.service \
         systemd/system/fused-helper-update.service systemd/system/fused-helper-update.timer \
         sudoers.d/fused-revive sudoers.d/fused-helper default/fused-touch; do
  [ -e "$ETC/$f" ] && { $SUDO rm -f "$ETC/$f"; say "Removed $ETC/$f"; }
done
$SUDO rm -f /usr/local/bin/fused-touch-session 2>/dev/null
$SUDO rm -f /usr/local/bin/fused-touch-fix /etc/systemd/system/fused-touch-fix.service 2>/dev/null
[ "$LIVE" = 1 ] && [ -x "$(dirname "$0")/reliability.sh" ] && ls /etc/systemd/system.conf.d/fused-watchdog.conf >/dev/null 2>&1 && "$(dirname "$0")/reliability.sh" --remove >/dev/null 2>&1 || true
[ "$LIVE" = 1 ] && command -v systemctl >/dev/null 2>&1 && $SUDO systemctl daemon-reload >/dev/null 2>&1 || true
[ "$LIVE" = 1 ] && [ -d /run/systemd/system ] && $SUDO systemctl enable getty@tty1.service >/dev/null 2>&1 || true   # Fused Touch hid the login prompt

# ---- 2. web: Fluidd/Mainsail back
for r in ${FUSED_WEB_ROOTS:-/usr/data/fluidd /usr/data/mainsail /mnt/UDISK/fluidd /mnt/UDISK/mainsail /usr/share/fluidd /usr/share/mainsail $HOME/fluidd $HOME/mainsail /home/*/fluidd /home/*/mainsail}; do
  if [ -L "$r" ] && [ -e "$r.fused-bak" ]; then rm -f "$r"; mv "$r.fused-bak" "$r"; say "Restored $r"; fi
done
NG="$ETC/nginx"
if [ -e "$NG/sites-available/fused-ui" ] || [ -L "$NG/sites-enabled/fused-ui" ]; then
  $SUDO rm -f "$NG/sites-enabled/fused-ui" "$NG/sites-available/fused-ui"; say "Removed the Fused OS nginx site"
  for f in "$NG"/sites-available/*.fused-backup; do
    [ -e "$f" ] || continue; $SUDO mv -f "$f" "${f%.fused-backup}"; say "Restored $(basename "${f%.fused-backup}") on its old port"
  done
  [ "$LIVE" = 1 ] && command -v nginx >/dev/null 2>&1 && { $SUDO nginx -t >/dev/null 2>&1 && $SUDO systemctl reload nginx 2>/dev/null || $SUDO nginx -s reload 2>/dev/null; } || true
fi

# ---- 3. Klipper / Moonraker config (only Fused's own lines; calibration results Klipper saved stay)
STAMP="$(date +%Y%m%d-%H%M%S)"
for PD in $PDS; do
  CFG="$PD/config"
  for f in "$CFG"/printer*.cfg; do
    [ -f "$f" ] || continue
    grep -q '^\[include fused/' "$f" && { sed -i '/^\[include fused\//d' "$f"; say "Took Fused out of $(basename "$f")"; }
  done
  [ -f "$CFG/moonraker.conf" ] && grep -q '^\[include fused/' "$CFG/moonraker.conf" && { sed -i '/^\[include fused\//d' "$CFG/moonraker.conf"; say "Took Fused out of moonraker.conf"; }
  [ -f "$PD/moonraker.asvc" ] && sed -i '/^fused-guard$/d' "$PD/moonraker.asvc"
  if [ -d "$CFG/fused" ]; then
    if [ "$PURGE" = 1 ]; then rm -rf "$CFG/fused"; say "Deleted $CFG/fused"
    else
      B="$PD/fused-backup-$STAMP"; mkdir -p "$B"
      for f in "$CFG"/fused/*; do [ -f "$f" ] && [ ! -L "$f" ] && cp -p "$f" "$B/" 2>/dev/null; done
      rm -rf "$CFG/fused"; say "Fused settings saved to $B, $CFG/fused removed"
    fi
  fi
  rm -f "$CFG/printer.cfg.fused-tmp" "$CFG/moonraker.conf.fused-tmp"
  [ "$PURGE" = 1 ] && rm -rf "$PD"/fused-backup-* "$(dirname "$PD")/fused-guard-env" "$CFG/printer.cfg.fused-bak"
done

# ---- 4. Fused Touch, boot animation, helper data
if [ -d /usr/share/plymouth/themes/fused ] && [ -f "$REPO/scripts/bootsplash.sh" ] && [ "$LIVE" = 1 ]; then
  sh "$REPO/scripts/bootsplash.sh" --remove >/dev/null 2>&1 && say "Boot animation removed (normal boot text again)"
fi
for v in "$HOME/fused-guard-env"; do [ -d "$v" ] && { rm -rf "$v"; say "Removed $v"; }; done
[ -d "$HOME/fused-helper" ] && { if [ "$PURGE" = 1 ]; then rm -rf "$HOME/fused-helper"; say "Deleted helper data"; else say "Helper settings kept in $HOME/fused-helper (--purge deletes them)"; fi; }

# ---- 5. Entware: only when Fused OS installed it (other tools may use an Entware the Helper Script set up)
OPT="${FUSED_OPT:-/opt}"
EB="$(readlink "$OPT" 2>/dev/null || true)"
if [ -n "$EB" ] && [ -f "$EB/.fused-installed" ]; then
  if [ "$PURGE" = 1 ]; then rm -rf "$EB"; rm -f "$OPT"; say "Removed Entware (installed by Fused OS for the camera AI)"
  else say "Entware (installed by Fused OS for the camera AI) kept in $EB; --purge removes it"; fi
fi

# ---- 6. restart Moonraker + Klipper so they run without Fused
if [ "$LIVE" = 1 ]; then
  say "Restarting Moonraker and Klipper"
  if command -v systemctl >/dev/null 2>&1 && [ -d /run/systemd/system ]; then $SUDO systemctl restart moonraker 2>/dev/null; sleep 3; $SUDO systemctl restart klipper 2>/dev/null
  else post /server/restart; sleep 6; post /printer/restart; fi
fi

# ---- 7. the Fused OS folder itself
if [ "$PURGE" = 1 ] && [ -d "$REPO" ] && [ -f "$REPO/VERSION" ] && [ -d "$REPO/guard" ]; then
  rm -rf "$REPO" "$REPO.prev" "$(dirname "$REPO")/.$(basename "$REPO")-new"; say "Deleted $REPO"
fi
say "Fused OS is removed. Open the printer's address as before (Fluidd/Mainsail)."
[ "$PURGE" = 1 ] || say "To reinstall: run the install command again. To delete everything that's left: sh $REPO/scripts/uninstall.sh --purge"
[ -n "${FUSED_UNINST_COPY:-}" ] && rm -f "$0"
exit 0
