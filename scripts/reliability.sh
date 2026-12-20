#!/bin/bash
# Fused OS reliability pack for a Raspberry Pi (or similar) printer host.
#
#   ./reliability.sh            turn everything on (asks for sudo)
#   ./reliability.sh --status   show what is on
#   ./reliability.sh --remove   undo all of it
#
# What it does, and why (each part can be skipped: NO_WATCHDOG=1 NO_ZRAM=1 NO_LOGS=1 NO_CPU=1 NO_FSCK=1 NO_NOATIME=1):
#   watchdog   the Pi's hardware watchdog reboots it if it ever freezes (systemd pets it every few seconds)
#   zram       compressed swap in RAM instead of a swap file on the SD card: less wear, no stalls when RAM is short
#   logs       journald limited to 64 MB and written less often: the SD card lasts longer
#   cpu        Klipper gets its own CPU core and a higher priority; camera, AI and web services use the others,
#              so a busy camera or AI check can't cause "Timer too close" or a stutter
#   fsck       the file system repairs itself at boot after a power cut
#   noatime    reading a file no longer writes to the SD card
# A fully read-only root is NOT used on purpose: Klipper and Fused OS must be able to save your settings.
set -e
ROOT="${FUSED_ROOT:-}"                     # tests point this at a fake system
SUDO=sudo; [ "$(id -u)" = 0 ] && SUDO=""; [ -n "$ROOT" ] && SUDO=""
BOOT=""
for b in "$ROOT/boot/firmware" "$ROOT/boot"; do [ -f "$b/config.txt" ] && { BOOT="$b"; break; }; done
CMDLINE="${BOOT:+$BOOT/cmdline.txt}"
SD="$ROOT/etc/systemd"
MARK="# fused-reliability"
say(){ printf '%s\n' "$*"; }
have(){ command -v "$1" >/dev/null 2>&1; }
put(){ $SUDO mkdir -p "$(dirname "$1")"; printf '%s\n' "$2" | $SUDO tee "$1" >/dev/null; }
cores(){ nproc 2>/dev/null || echo 1; }

status(){
  on(){ printf '  %-9s %s\n' "$1" "$2"; }
  say "Fused reliability pack:"
  if [ -n "$BOOT" ] && grep -q '^dtparam=watchdog=on' "$BOOT/config.txt" && [ -f "$SD/system.conf.d/fused-watchdog.conf" ]; then on watchdog "on (reboots a frozen Pi after 15 s)"; else on watchdog off; fi
  if [ -f "$ROOT/etc/default/zramswap" ] && grep -q "$MARK" "$ROOT/etc/default/zramswap" 2>/dev/null || [ -f "$ROOT/etc/systemd/zram-generator.conf" ]; then on zram on; else on zram off; fi
  if [ -f "$SD/journald.conf.d/fused.conf" ]; then on logs "on (64 MB max)"; else on logs off; fi
  if [ -f "$SD/system/klipper.service.d/fused-cpu.conf" ]; then on cpu "on ($(grep -h CPUAffinity "$SD/system/klipper.service.d/fused-cpu.conf" | cut -d= -f2) for Klipper)"; else on cpu off; fi
  if [ -n "$CMDLINE" ] && grep -q 'fsck.repair=yes' "$CMDLINE"; then on fsck on; else on fsck off; fi
  if grep -qE '^[^#]\S+\s+/\s+\S+\s+\S*noatime' "$ROOT/etc/fstab" 2>/dev/null; then on noatime on; else on noatime off; fi
}

remove(){
  [ -n "$BOOT" ] && $SUDO sed -i "/^dtparam=watchdog=on $MARK\$/d" "$BOOT/config.txt"
  $SUDO rm -f "$SD/system.conf.d/fused-watchdog.conf" "$SD/journald.conf.d/fused.conf" \
              "$SD/system/klipper.service.d/fused-cpu.conf" "$ROOT/etc/systemd/zram-generator.conf.fused"
  for s in moonraker crowsnest fused-guard fused-touch; do $SUDO rm -f "$SD/system/$s.service.d/fused-cpu.conf"; done
  if [ -f "$ROOT/etc/default/zramswap" ] && grep -q "$MARK" "$ROOT/etc/default/zramswap"; then
    $SUDO rm -f "$ROOT/etc/default/zramswap"; [ -z "$ROOT" ] && $SUDO systemctl disable --now zramswap 2>/dev/null || true
    [ -z "$ROOT" ] && have dphys-swapfile && $SUDO systemctl enable --now dphys-swapfile 2>/dev/null || true
  fi
  if [ -n "$CMDLINE" ] && [ -f "$CMDLINE" ]; then
    f="$(dirname "$CMDLINE")/.fused-fsck"
    if [ -f "$f" ]; then $SUDO sed -i "s/fsck.repair=yes/$(cat "$f")/" "$CMDLINE"; $SUDO rm -f "$f"; else $SUDO sed -i 's/ fsck.repair=yes//' "$CMDLINE"; fi
  fi
  [ -f "$ROOT/etc/fstab.fused-bak" ] && $SUDO cp "$ROOT/etc/fstab.fused-bak" "$ROOT/etc/fstab"
  [ -z "$ROOT" ] && { $SUDO systemctl daemon-reload; $SUDO systemctl restart systemd-journald 2>/dev/null || true; }
  say "Reliability pack removed. Reboot to finish (sudo reboot)."
}

install(){
  [ -z "$ROOT" ] && $SUDO true
  if [ "${NO_WATCHDOG:-0}" != 1 ]; then
    if [ -n "$BOOT" ]; then
      grep -q '^dtparam=watchdog=on' "$BOOT/config.txt" || printf 'dtparam=watchdog=on %s\n' "$MARK" | $SUDO tee -a "$BOOT/config.txt" >/dev/null
    fi
    put "$SD/system.conf.d/fused-watchdog.conf" "$MARK
[Manager]
RuntimeWatchdogSec=15
RebootWatchdogSec=2min"
    say "== watchdog: on (a frozen Pi reboots itself)"
  fi
  if [ "${NO_ZRAM:-0}" != 1 ]; then
    if [ -z "$ROOT" ] && ! have zramswap && ! [ -f /usr/sbin/zramswap ]; then
      $SUDO apt-get install -y zram-tools >/dev/null 2>&1 || say "   (could not install zram-tools: skipping zram)"
    fi
    if [ -n "$ROOT" ] || have zramswap || [ -f /usr/sbin/zramswap ]; then
      put "$ROOT/etc/default/zramswap" "$MARK
ALGO=zstd
PERCENT=50
PRIORITY=100"
      if [ -z "$ROOT" ]; then
        have dphys-swapfile && { $SUDO dphys-swapfile swapoff 2>/dev/null || true; $SUDO systemctl disable --now dphys-swapfile 2>/dev/null || true; }
        $SUDO systemctl enable zramswap >/dev/null 2>&1 || true; $SUDO systemctl restart zramswap 2>/dev/null || true
      fi
      say "== zram: compressed swap in RAM (swap file on the SD card turned off)"
    fi
  fi
  if [ "${NO_LOGS:-0}" != 1 ]; then
    put "$SD/journald.conf.d/fused.conf" "$MARK
[Journal]
SystemMaxUse=64M
RuntimeMaxUse=32M
SyncIntervalSec=5min
MaxRetentionSec=2week"
    [ -z "$ROOT" ] && $SUDO systemctl restart systemd-journald 2>/dev/null || true
    say "== logs: 64 MB max, written every 5 min"
  fi
  if [ "${NO_CPU:-0}" != 1 ]; then
    n=$(cores)
    if [ "$n" -ge 4 ]; then
      last=$((n - 1)); rest="0-$((n - 2))"
      put "$SD/system/klipper.service.d/fused-cpu.conf" "$MARK
[Service]
CPUAffinity=$last
Nice=-10
IOSchedulingClass=best-effort
IOSchedulingPriority=0"
      for s in moonraker crowsnest fused-guard fused-touch; do
        put "$SD/system/$s.service.d/fused-cpu.conf" "$MARK
[Service]
CPUAffinity=$rest"
      done
      say "== cpu: Klipper on core $last with higher priority; camera, AI and web on cores $rest"
    else
      say "== cpu: skipped ($n cores: needs 4)"
    fi
  fi
  if [ "${NO_FSCK:-0}" != 1 ] && [ -n "$CMDLINE" ] && [ -f "$CMDLINE" ]; then
    if ! grep -q 'fsck.repair=yes' "$CMDLINE"; then
      old=$(grep -o 'fsck.repair=[a-z]*' "$CMDLINE" | head -1)
      [ -n "$old" ] && echo "$old" | $SUDO tee "$(dirname "$CMDLINE")/.fused-fsck" >/dev/null
      if [ -n "$old" ]; then $SUDO sed -i "s/$old/fsck.repair=yes/" "$CMDLINE"; else $SUDO sed -i '1 s/$/ fsck.repair=yes/' "$CMDLINE"; fi
    fi
    say "== fsck: repairs the file system at boot after a power cut"
  fi
  if [ "${NO_NOATIME:-0}" != 1 ] && [ -f "$ROOT/etc/fstab" ]; then
    if ! grep -qE '^[^#]\S+\s+/\s+\S+\s+\S*noatime' "$ROOT/etc/fstab"; then
      [ -f "$ROOT/etc/fstab.fused-bak" ] || $SUDO cp "$ROOT/etc/fstab" "$ROOT/etc/fstab.fused-bak"
      $SUDO sed -i -E 's#^([^#[:space:]]+[[:space:]]+/[[:space:]]+[^[:space:]]+[[:space:]]+)([^[:space:]]+)#\1\2,noatime#' "$ROOT/etc/fstab"
    fi
    say "== noatime: reading files no longer writes to the SD card"
  fi
  [ -z "$ROOT" ] && $SUDO systemctl daemon-reload
  say "Done. Reboot once to finish (sudo reboot). Check later with: $0 --status"
}

case "${1:-}" in
  --status) status ;;
  --remove) remove ;;
  ""|--install) install ;;
  *) say "usage: $0 [--status|--remove]"; exit 2 ;;
esac
