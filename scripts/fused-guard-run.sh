#!/bin/sh
# Keeps Fused Guard (AI + Fused Cloud link + Revive + all Fused services) running on printers without systemd
# (Creality K1/K2 BusyBox and OpenWrt, Flashforge with root ...). Restarts it if it stops or after an OTA update.
# Settings come from fused-guard.env next to this printer's guard.conf (written by install_klipper_device.sh).
#
#   fused-guard-run.sh /path/to/printer_data/config/fused/fused-guard.env
ENVF="$1"
[ -f "$ENVF" ] || { echo "usage: $0 <fused-guard.env>"; exit 1; }
. "$ENVF"
export FUSED_DEPS_LOG
mkdir -p "$(dirname "$FUSED_LOG")"
while true; do
  # keep the log small on boards with little flash
  [ -f "$FUSED_LOG" ] && [ "$(wc -c < "$FUSED_LOG")" -gt 2000000 ] && mv -f "$FUSED_LOG" "$FUSED_LOG.1"
  "$FUSED_PY" "$FUSED_REPO/guard/fused_guard.py" "$FUSED_CONF" >> "$FUSED_LOG" 2>&1
  echo "$(date '+%Y-%m-%d %H:%M:%S') fused-guard stopped (code $?), starting again in 10 s" >> "$FUSED_LOG"
  sleep 10
done
