#!/bin/bash
# Fused OS boot animation: replaces the Raspberry Pi rainbow and scrolling boot text with the Fused logo,
# a spinning ring and a progress bar, until Fused Touch takes over the screen.
#   ./bootsplash.sh            install and turn on (takes effect at the next boot)
#   ./bootsplash.sh --remove   back to the normal boot text
#   ./bootsplash.sh --preview  show it for 8 seconds now (run on the printer's own screen, not over SSH)
set -e
REPO="$(cd "$(dirname "$0")/.." && pwd)"
BOOT=/boot/firmware; [ -f $BOOT/cmdline.txt ] || BOOT=/boot
CMD=$BOOT/cmdline.txt; CFG=$BOOT/config.txt
FLAGS="quiet splash plymouth.ignore-serial-consoles logo.nologo vt.global_cursor_default=0 loglevel=3 rd.systemd.show_status=false systemd.show_status=false udev.log_level=3 rd.udev.log_level=3 consoleblank=0"

if [ "$1" = "--remove" ]; then
  [ -f "$CMD.fused-bak" ] && sudo cp "$CMD.fused-bak" "$CMD"
  sudo systemctl enable getty@tty1.service >/dev/null 2>&1 || true
  sudo sed -i '/^disable_splash=1 # fused$/d' "$CFG"
  sudo plymouth-set-default-theme -R text 2>/dev/null || true
  echo "Boot text is back. Reboot to see it."; exit 0
fi
if [ "$1" = "--preview" ]; then
  sudo plymouthd; sudo plymouth --show-splash
  for p in 10 30 50 70 90; do sudo plymouth system-update --progress=$p; sleep 1.5; done
  sudo plymouth quit; exit 0
fi

echo "== Installing Plymouth"
sudo apt-get install -y plymouth plymouth-themes >/dev/null
echo "== Installing the Fused theme"
sudo mkdir -p /usr/share/plymouth/themes/fused
sudo cp "$REPO"/plymouth/fused/* /usr/share/plymouth/themes/fused/
sudo plymouth-set-default-theme fused
echo "== Hiding the boot text"
[ -f "$CMD.fused-bak" ] || sudo cp "$CMD" "$CMD.fused-bak"
L=$(head -n1 "$CMD" | sed 's/console=tty[0-9]*/console=tty3/')
# no console=tty in the boot line: the kernel writes to the screen by default, so send it to tty3 (not shown)
case " $L " in *" console=tty3"*) ;; *) L="$L console=tty3";; esac
for f in $FLAGS; do case " $L " in *" ${f%%=*}"*) ;; *) L="$L $f";; esac; done
echo "$L" | sudo tee "$CMD" >/dev/null
grep -q '^disable_splash=1' "$CFG" || echo 'disable_splash=1 # fused' | sudo tee -a "$CFG" >/dev/null
# the initramfs carries the theme so it shows from the first second
if grep -q '^auto_initramfs=1' "$CFG" 2>/dev/null || ls $BOOT/initramfs* >/dev/null 2>&1; then sudo update-initramfs -u >/dev/null; fi
echo "== Done. Reboot to see the Fused boot animation. Undo with: $0 --remove"
