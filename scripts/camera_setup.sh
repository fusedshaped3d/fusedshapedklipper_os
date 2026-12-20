#!/bin/bash
# Fused OS camera setup: finds the camera, configures crowsnest, Moonraker and Fused Guard, and restarts them.
#
#   ./camera_setup.sh                 detect and set up the first camera
#   ./camera_setup.sh --noir          ribbon camera without an IR filter (NoIR) or a wide-angle lens that
#                                     looks pink/purple: use the NoIR colour settings
#   ./camera_setup.sh --standard      back to the standard colour settings (a --noir choice is kept otherwise)
#   ./camera_setup.sh --rotate 180    picture upside down (also 90 / 270)
#   ./camera_setup.sh --res 1280x720  pick the resolution yourself
#   ./camera_setup.sh --status        show cameras found and the current setup
#   ./camera_setup.sh --undo          put crowsnest.conf back as it was and remove the colour setting
#
# Ribbon (CSI) cameras use crowsnest's camera-streamer; USB webcams use ustreamer. The resolution is the
# sensor's full-view mode (no cropping of a wide lens), at most 15 fps to keep the Pi free for printing.
set -e
PD="${PRINTER_DATA:-$HOME/printer_data}"
CFG="$PD/config"
ETC="${FUSED_ETC:-/etc}"
SUDO=sudo; [ "$(id -u)" = 0 ] && SUDO=""; [ -n "$FUSED_ETC" ] && SUDO=""
NOIR=keep; ROT=0; RES=""; MODE=setup
while [ $# -gt 0 ]; do
  case "$1" in
    --noir) NOIR=1 ;;
    --standard) NOIR=0 ;;
    --rotate) ROT="$2"; shift ;;
    --res) RES="$2"; shift ;;
    --status) MODE=status ;;
    --undo) MODE=undo ;;
    -h|--help) sed -n '2,15p' "$0"; exit 0 ;;
    *) echo "unknown option $1"; exit 2 ;;
  esac
  shift
done
say(){ printf '%s\n' "$*"; }
run(){ [ -n "$FUSED_ETC" ] && return 0; "$@"; }

list_csi(){ (rpicam-hello --list-cameras 2>/dev/null || libcamera-hello --list-cameras 2>/dev/null) || true; }
# first sensor: "0 : imx219 [3280x2464 10-bit RGGB] (/base/soc/i2c0mux/i2c@1/imx219@10)"
csi_line(){ list_csi | grep -E '^[[:space:]]*0 :' | head -1; }
usb_dev(){ for d in /dev/v4l/by-id/*-video-index0; do [ -e "$d" ] && { echo "$d"; return; }; done; }

full_view_mode(){        # sensor -> resolution that shows the whole picture (binned), not a crop
  case "$1" in
    imx219) echo 1640x1232 ;;   # Camera Module 2 and most 8 MP wide-angle clones
    imx708) echo 2304x1296 ;;   # Camera Module 3
    imx477|imx378) echo 2028x1520 ;;   # HQ camera
    ov5647) echo 1296x972 ;;    # Camera Module 1
    imx296) echo 1456x1088 ;;   # global shutter camera
    imx519) echo 2328x1748 ;;
    imx290|imx462|imx327) echo 1920x1080 ;;
    *) echo 1280x720 ;;
  esac
}
tuning_dir(){ for d in /usr/share/libcamera/ipa/rpi/pisp /usr/share/libcamera/ipa/rpi/vc4 /usr/share/libcamera/ipa/raspberrypi; do
  [ -d "$d" ] && { if [ "${d##*/}" = pisp ] && ! grep -qs "Raspberry Pi 5" /proc/device-tree/model; then continue; fi; echo "$d"; return; }; done; }

status(){
  say "Cameras found:"
  l=$(csi_line || true); [ -n "$l" ] && say "  ribbon: $(echo "$l" | sed 's/^[[:space:]]*//')"
  u=$(usb_dev || true); [ -n "$u" ] && say "  usb:    $u"
  [ -z "$l$u" ] && say "  none (ribbon camera: check the cable, then reboot; USB: plug it in)"
  say "crowsnest.conf:"; [ -f "$CFG/crowsnest.conf" ] && grep -E '^\s*(\[cam|mode|device|resolution|max_fps)' "$CFG/crowsnest.conf" | sed 's/^/  /' || say "  (missing)"
  f="$ETC/systemd/system/crowsnest.service.d/fused-tuning.conf"; [ -f "$f" ] && say "colour setting: $(grep -o 'TUNING_FILE=.*' "$f")"
  grep -A3 '^\[webcam' "$CFG/moonraker.conf" 2>/dev/null | sed 's/^/  /' | head -8
}

undo(){
  [ -f "$CFG/crowsnest.conf.fused-bak" ] && mv "$CFG/crowsnest.conf.fused-bak" "$CFG/crowsnest.conf" && say "crowsnest.conf restored"
  $SUDO rm -f "$ETC/systemd/system/crowsnest.service.d/fused-tuning.conf"
  run $SUDO systemctl daemon-reload; run $SUDO systemctl restart crowsnest || true
  say "Done."
}

setup(){
  l=$(csi_line || true); kind=""; dev=""; sensor=""
  if [ -n "$l" ]; then
    kind=csi; sensor=$(echo "$l" | awk '{print $3}'); dev=$(echo "$l" | grep -o '(/[^)]*)' | tr -d '()')
  else
    dev=$(usb_dev || true); [ -n "$dev" ] && kind=usb
  fi
  if [ -z "$kind" ]; then
    say "No camera found."
    say "  Ribbon camera: power off, check the cable (blue side to the board's clips), set camera_auto_detect=1 in"
    say "  /boot/firmware/config.txt (or dtoverlay=<sensor>), reboot, then run this again."
    exit 1
  fi
  [ -n "$RES" ] || RES=$([ "$kind" = csi ] && full_view_mode "$sensor" || echo 1280x720)
  say "== Camera: $([ "$kind" = csi ] && echo "ribbon $sensor" || echo "USB") at $RES ($dev)"
  if ! [ -f "$CFG/crowsnest.conf" ] && ! command -v crowsnest >/dev/null 2>&1 && [ -z "$FUSED_ETC" ] && ! systemctl list-unit-files 2>/dev/null | grep -q '^crowsnest'; then
    say "crowsnest is not installed. Install it with KIAUH (Install > Crowsnest; answer yes to camera-streamer"
    say "for a ribbon camera), then run this again."
    exit 1
  fi
  mkdir -p "$CFG"
  [ -f "$CFG/crowsnest.conf" ] && [ ! -f "$CFG/crowsnest.conf.fused-bak" ] && cp "$CFG/crowsnest.conf" "$CFG/crowsnest.conf.fused-bak"
  head=""
  if [ -f "$CFG/crowsnest.conf" ]; then head=$(awk '/^\[cam /{exit} {print}' "$CFG/crowsnest.conf"); fi
  [ -n "$(printf '%s' "$head" | grep '^\[crowsnest\]')" ] || head="[crowsnest]
log_path: $PD/logs/crowsnest.log
log_level: verbose
delete_log: false
no_proxy: false
"
  if [ "$kind" = csi ]; then
    cam="[cam 1]
mode: camera-streamer          # ribbon camera (set up by Fused OS camera_setup.sh)
enable_rtsp: false
rtsp_port: 8554
port: 8080
device: $dev
resolution: $RES
max_fps: 15"
  else
    cam="[cam 1]
mode: ustreamer                # USB webcam (set up by Fused OS camera_setup.sh)
port: 8080
device: $dev
resolution: $RES
max_fps: 15"
  fi
  printf '%s\n%s\n' "$head" "$cam" > "$CFG/crowsnest.conf"
  say "== crowsnest.conf written (old one kept as crowsnest.conf.fused-bak)"

  if [ "$kind" = csi ]; then
    td=$(tuning_dir || true); f="$ETC/systemd/system/crowsnest.service.d/fused-tuning.conf"
    if [ "$NOIR" = 1 ] && [ -n "$td$FUSED_ETC" ]; then
      tf="${td:-/usr/share/libcamera/ipa/rpi/vc4}/${sensor}_noir.json"
      $SUDO mkdir -p "$(dirname "$f")"
      printf '[Service]\nEnvironment=LIBCAMERA_RPI_TUNING_FILE=%s\n' "$tf" | $SUDO tee "$f" >/dev/null
      say "== colours: NoIR / wide-angle settings ($tf)"
    elif [ -f "$f" ] && [ "$NOIR" = 0 ]; then   # only when asked (--standard)
      $SUDO rm -f "$f"; say "== colours: standard"
    fi
  fi

  # Moonraker [webcam]: the dashboard, the phone app and the AI all read the camera from here
  if [ -f "$CFG/moonraker.conf" ]; then
    if [ "$kind" = csi ]; then su="/webcam/stream"; ss="/webcam/snapshot"; else su="/webcam/?action=stream"; ss="/webcam/?action=snapshot"; fi
    if grep -q '^\[webcam' "$CFG/moonraker.conf"; then
      python3 - "$CFG/moonraker.conf" "$su" "$ss" "$ROT" <<'PY'
import re, sys
p, su, ss, rot = sys.argv[1:]
t = open(p).read()
m = re.search(r'^\[webcam[^\]]*\][^\[]*', t, re.M)
sec = m.group(0)
def setk(sec, k, v):
    if re.search(r'^%s\s*:' % k, sec, re.M):
        return re.sub(r'^%s\s*:.*$' % k, '%s: %s' % (k, v), sec, flags=re.M)
    return sec.rstrip('\n') + '\n%s: %s\n' % (k, v) + ('\n' if sec.endswith('\n\n') else '')
for k, v in (("stream_url", su), ("snapshot_url", ss), ("rotation", rot)):
    sec = setk(sec, k, v)
open(p, 'w').write(t[:m.start()] + sec + t[m.end():])
PY
    else
      printf '\n[webcam printer]\nservice: mjpegstreamer-adaptive\nstream_url: %s\nsnapshot_url: %s\nrotation: %s\n' "$su" "$ss" "$ROT" >> "$CFG/moonraker.conf"
    fi
    say "== Moonraker webcam: $su (rotation $ROT)"
  fi
  # Fused Guard AI reads frames from the snapshot address
  g="$CFG/fused/guard.conf"
  if [ -f "$g" ] && [ ! -L "$g" ]; then
    if grep -q '^snapshot_url' "$g"; then sed -i "s#^snapshot_url.*#snapshot_url = http://127.0.0.1/webcam/snapshot#" "$g"
    else printf 'snapshot_url = http://127.0.0.1/webcam/snapshot\n' >> "$g"; fi
  fi
  run $SUDO systemctl daemon-reload
  run $SUDO systemctl restart crowsnest || true
  run $SUDO systemctl restart moonraker || true
  run $SUDO systemctl restart fused-guard 2>/dev/null || true
  say "Done. Open http://<printer>/webcam/snapshot to check the picture."
  [ "$kind" = csi ] && [ "$NOIR" != 1 ] && ! [ -f "$ETC/systemd/system/crowsnest.service.d/fused-tuning.conf" ] && say "Picture pink or purple? Run again with --noir."
  return 0
}

case "$MODE" in status) status ;; undo) undo ;; *) setup ;; esac
