#!/bin/bash
# Fused Touch: the printer's own touchscreen (replaces KlipperScreen / HelixScreen).
# Opens Fused OS full-screen at boot on any DSI, HDMI or SPI (DRM) screen, any size, landscape or portrait.
# The layout adapts to the screen by itself; only the physical rotation is set here.
#
#   ./kiosk.sh                    install (or reinstall) and start
#   ./kiosk.sh --rotate 90        turn the screen and its touch input: 0, 90, 180 or 270
#   ./kiosk.sh --output HDMI-A-1  pick the display when several are connected (default: the first one)
#   ./kiosk.sh --url http://...   show another printer (default: this one)
#   ./kiosk.sh --no-splash        keep the normal Raspberry Pi boot text (default: Fused boot animation)
#   ./kiosk.sh --status           show what is set and whether it runs
#   ./kiosk.sh --remove           stop and remove it (KlipperScreen can be enabled again)
#
# Settings live in /etc/default/fused-touch, so OTA updates of Fused OS keep them.
set -e
CONF=/etc/default/fused-touch
[ -f "$CONF" ] && . "$CONF"
ROT=${FT_ROTATE:-0}; OUT=${FT_OUTPUT:-}; URL=${FT_URL:-http://localhost/?touch=1}
while [ $# -gt 0 ]; do case "$1" in
  --no-splash) NOSPLASH=1;;
  --rotate) ROT="$2"; shift;; --output) OUT="$2"; shift;; --url) URL="$2"; shift;;
  --status) cat "$CONF" 2>/dev/null; systemctl --no-pager status fused-touch.service | head -5; exit 0;;
  --remove) sudo systemctl disable --now fused-touch.service fused-kiosk.service 2>/dev/null || true
            sudo systemctl enable getty@tty1.service >/dev/null 2>&1 || true   # the login prompt on the screen again
            sudo systemctl disable fused-touch-fix.service 2>/dev/null || true
            sudo rm -f /etc/systemd/system/fused-touch.service /usr/local/bin/fused-touch-session \
                       /etc/systemd/system/fused-touch-fix.service /usr/local/bin/fused-touch-fix; sudo systemctl daemon-reload
            echo "Fused Touch removed."; exit 0;;
  *) echo "Unknown option $1"; exit 1;; esac; shift; done
case "$ROT" in 0|90|180|270) ;; *) echo "Rotation must be 0, 90, 180 or 270"; exit 1;; esac
case "$URL" in *touch=1*) ;; *\?*) URL="$URL&touch=1";; *) URL="$URL/?touch=1";; esac

echo "== Installing the screen software (cage, Chromium, wlr-randr)"
sudo apt-get update -qq
sudo apt-get install -y cage wlr-randr seatd >/dev/null
sudo apt-get install -y chromium >/dev/null 2>&1 || sudo apt-get install -y chromium-browser >/dev/null
BIN=$(command -v chromium || command -v chromium-browser)

# Other screen UIs fight over the display: turn them off (they stay installed).
for s in KlipperScreen helixscreen fused-kiosk; do
  systemctl list-unit-files 2>/dev/null | grep -q "^$s.service" && { echo "== Turning off $s"; sudo systemctl disable --now "$s.service" || true; }
done

sudo tee "$CONF" >/dev/null <<EOF
# Fused Touch settings (kiosk.sh writes this; edit and run: sudo systemctl restart fused-touch)
FT_ROTATE=$ROT
FT_OUTPUT=$OUT
FT_URL=$URL
EOF

# The session runs inside cage: turn the panel (wlroots turns touch with it), then open the screen.
sudo tee /usr/local/bin/fused-touch-session >/dev/null <<'EOF'
#!/bin/bash
. /etc/default/fused-touch
OUT=${FT_OUTPUT:-$(wlr-randr 2>/dev/null | awk '/^[A-Za-z]/{print $1; exit}')}
[ -n "$OUT" ] && [ "${FT_ROTATE:-0}" != 0 ] && wlr-randr --output "$OUT" --transform "$FT_ROTATE" || true
# wait for the printer's web server so the screen never shows a browser error page
for i in $(seq 30); do curl -fs -o /dev/null "${FT_URL%%\?*}" && break; sleep 0.5; done
exec "$(command -v chromium || command -v chromium-browser)" --kiosk --app="$FT_URL" \
  --ozone-platform=wayland --touch-events=enabled --disable-pinch --overscroll-history-navigation=0 \
  --noerrdialogs --disable-infobars --disable-session-crashed-bubble --hide-crash-restore-bubble \
  --disable-features=Translate,TouchpadOverscrollHistoryNavigation --password-store=basic \
  --check-for-update-interval=31536000 --user-data-dir="$HOME/.config/fused-touch" \
  --disk-cache-dir=/tmp/fused-touch-cache --enable-gpu-rasterization
EOF
sudo chmod +x /usr/local/bin/fused-touch-session

sudo tee /etc/systemd/system/fused-touch.service >/dev/null <<UNIT
[Unit]
Description=Fused Touch (printer touchscreen)
After=network-online.target moonraker.service nginx.service seatd.service systemd-user-sessions.service plymouth-start.service
Wants=seatd.service
# Keep the boot animation until Fused Touch draws (as desktop login screens do): no boot text or login prompt in between.
Conflicts=getty@tty7.service getty@tty1.service plymouth-quit.service
OnFailure=plymouth-quit.service
[Service]
User=$USER
PAMName=login
TTYPath=/dev/tty7
StandardInput=tty
Environment=XDG_RUNTIME_DIR=/run/user/$(id -u)
Environment=WLR_LIBINPUT_NO_DEVICES=1
ExecStartPre=-/usr/bin/plymouth quit --retain-splash
ExecStart=/usr/bin/cage -s -d -- /usr/local/bin/fused-touch-session
Restart=always
RestartSec=3
[Install]
WantedBy=graphical.target
UNIT
# Touch fix: on a Pi 4 the ribbon camera and the DSI screen's touch chip share one I2C bus.
# With a camera connected the touch driver can start too early, fail once (error -5) and never retry,
# so touch is dead until someone binds it by hand. This binds any touch chip left without a driver.
sudo tee /usr/local/bin/fused-touch-fix >/dev/null <<'EOF'
#!/bin/sh
# Binds touch chips the kernel gave up on at boot (edt-ft5x06, Goodix, ILI). Safe to run any time.
for try in 1 2 3 4 5 6 7 8 9 10; do
  left=0
  for dev in /sys/bus/i2c/devices/*-0038 /sys/bus/i2c/devices/*-005d /sys/bus/i2c/devices/*-0014 /sys/bus/i2c/devices/*-0041; do
    [ -e "$dev" ] || continue
    [ -e "$dev/driver" ] && continue
    id=$(basename "$dev")
    for drv in edt_ft5x06 Goodix-TS ili210x_i2c; do
      [ -e "/sys/bus/i2c/drivers/$drv/bind" ] || continue
      echo "$id" > "/sys/bus/i2c/drivers/$drv/bind" 2>/dev/null && { echo "fused-touch-fix: $id bound to $drv"; break; }
    done
    [ -e "$dev/driver" ] || left=1
  done
  [ "$left" = 0 ] && exit 0
  sleep 2
done
echo "fused-touch-fix: a touch chip still has no driver (check power and cables)"
exit 0
EOF
sudo chmod +x /usr/local/bin/fused-touch-fix
sudo tee /etc/systemd/system/fused-touch-fix.service >/dev/null <<UNIT
[Unit]
Description=Fused Touch: start the touch chip if the kernel gave up at boot (camera + DSI screen)
After=systemd-modules-load.service
Before=fused-touch.service
[Service]
Type=oneshot
ExecStartPre=/bin/sleep 3
ExecStart=/usr/local/bin/fused-touch-fix
[Install]
WantedBy=multi-user.target
UNIT
sudo usermod -aG video,input,render,tty "$USER" 2>/dev/null || true
sudo systemctl enable --now seatd.service 2>/dev/null || true
sudo systemctl set-default graphical.target >/dev/null
sudo systemctl daemon-reload
sudo systemctl enable fused-touch.service fused-touch-fix.service >/dev/null
# no login prompt on the screen (SSH still works; kiosk.sh --remove brings it back)
sudo systemctl disable getty@tty1.service >/dev/null 2>&1 || true
sudo systemctl restart fused-touch.service
[ "$NOSPLASH" = 1 ] || "$(dirname "$0")/bootsplash.sh"
echo "== Fused Touch is on. Rotation $ROT°, output ${OUT:-auto}, $URL"
echo "   Size, sleep and other screen options: on the screen under More › Screen."
