#!/bin/bash
# Fused OS touchscreen mode: opens the dashboard full-screen on the printer's own display at boot.
# Works with DSI and HDMI screens on Raspberry Pi OS Lite / Debian (no desktop needed: uses cage).
#   ./kiosk.sh             install and enable
#   ./kiosk.sh --rotate 90 rotate the screen (0, 90, 180, 270)
#   ./kiosk.sh --remove    disable
set -e
ROT=0; [ "$1" = "--rotate" ] && ROT="$2"
if [ "$1" = "--remove" ]; then sudo systemctl disable --now fused-kiosk.service; exit 0; fi
sudo apt-get install -y cage chromium || sudo apt-get install -y cage chromium-browser
BIN=$(command -v chromium || command -v chromium-browser)
case "$ROT" in 90) TR=90;; 180) TR=180;; 270) TR=270;; *) TR=0;; esac
sudo tee /etc/systemd/system/fused-kiosk.service >/dev/null <<UNIT
[Unit]
Description=Fused OS touchscreen
After=network-online.target moonraker.service
[Service]
User=$USER
Environment=WLR_LIBINPUT_NO_DEVICES=1
PAMName=login
TTYPath=/dev/tty7
ExecStartPre=/bin/sleep 5
ExecStart=/usr/bin/cage -s -- $BIN --kiosk --noerrdialogs --disable-infobars --disable-pinch --overscroll-history-navigation=0 --check-for-update-interval=31536000 --ozone-platform=wayland http://localhost/?kiosk=1#kiosk
Restart=always
[Install]
WantedBy=graphical.target
UNIT
[ "$TR" != 0 ] && echo "Rotate the panel with: wlr-randr --output DSI-1 --transform $TR (add to the unit if needed)"
sudo systemctl daemon-reload && sudo systemctl enable --now fused-kiosk.service
echo "Touchscreen mode on. Screen sleep and big buttons are set in Settings > Touchscreen mode."
