#!/bin/sh
# Fused OS on a Klipper printer: Creality K1 / K1C / K1 Max / K1 SE, K2 / K2 Plus / K2 Pro, Ender-3 V3 KE,
# Creality Sonic Pad, Snapmaker U1, Flashforge with root, QIDI, Sovol, Elegoo, and any other printer that
# already runs Klipper + Moonraker + nginx (for Creality: after Guilouz's Creality Helper Script).
#
# ONE script, run ON THE PRINTER (plain POSIX sh: BusyBox, OpenWrt or Debian; systemd not needed):
#   - Fused OS dashboard in place of Fluidd (or Mainsail): same address, same nginx, backup kept
#   - Fused Klipper macros linked into printer_data/config/fused and included in printer.cfg
#   - Fused Guard + Fused Cloud (phone app link, Revive, print-from-layer, tools, maintenance) as a service
#     for this printer's init system: systemd, OpenWrt procd (K2) or BusyBox init.d (K1). Needs only python3:
#     packages that can't be installed here are replaced by bundled pure-Python copies. The camera AI needs
#     numpy + Pillow; where they can't be installed it switches itself off and everything else still runs.
#   - guard.conf filled in for this printer (Moonraker, folders, camera from Moonraker's webcam list)
#   - OTA updates through Moonraker where git is available; the service restarts itself after an update
#   - restarts Moonraker + Klipper and checks that Klipper still starts; if not, it takes the macros out again
#   - Fused Touch (the touchscreen UI) is OPTIONAL, like KlipperScreen: --touch, Debian boards only
# The first page of the dashboard is then the Fused OS setup: assign fans, heaters, sensors and lights.
#
#   sh install_klipper_device.sh                 install (replaces Fluidd, keeps Mainsail if present)
#   sh install_klipper_device.sh --replace mainsail
#   sh install_klipper_device.sh --touch [--rotate 90]   also Fused Touch on an attached screen (Debian/systemd)
#   sh install_klipper_device.sh --no-macros     dashboard + services, no macros
#   sh install_klipper_device.sh --remove        put Fluidd/Mainsail back and take Fused out
#   PRINTER_DATA=/path/to/printer_data sh install_klipper_device.sh   if the folder is somewhere unusual
#   FUSED_PYTHON=/path/to/python3 sh install_klipper_device.sh       use this Python for the services
set -e
REPO="$(cd "$(dirname "$0")/.." && pwd)"
# always install the newest Fused OS: update this copy first, then run the updated installer
if [ "${FUSED_PULLED:-0}" != 1 ] && [ "${NO_PULL:-0}" != 1 ] && command -v git >/dev/null 2>&1 && [ -d "$REPO/.git" ]; then
  _old="$(git -C "$REPO" rev-parse HEAD 2>/dev/null)"
  if git -C "$REPO" pull --ff-only -q 2>/dev/null; then
    _new="$(git -C "$REPO" rev-parse HEAD 2>/dev/null)"
    [ "$_old" != "$_new" ] && { echo "[fused] Updated Fused OS to $(cat "$REPO/VERSION" 2>/dev/null) - restarting the installer"; FUSED_PULLED=1 exec sh "$0" "$@"; }
  else echo "[fused] Could not download the newest Fused OS (offline?): installing version $(cat "$REPO/VERSION" 2>/dev/null)"; fi
fi
REPLACE=""; MACROS=1; REMOVE=0; CLOUD=1; TOUCH=0; ROTATE=0
ETC="${FUSED_ETC:-/etc}"          # tests point this at a scratch folder
while [ $# -gt 0 ]; do case "$1" in
  --replace) REPLACE="$2"; shift;; --no-macros) MACROS=0;; --remove) REMOVE=1;;
  --no-cloud) CLOUD=0;;           # experts only: no Fused Guard / Fused Cloud service on this printer
  --touch) TOUCH=1;; --rotate) ROTATE="$2"; shift;;
  *) echo "Unknown option $1"; exit 1;; esac; shift; done
say(){ printf '\033[1;38;5;202m[fused]\033[0m %s\n' "$*"; }
MR="${MOONRAKER:-http://127.0.0.1:7125}"
# Moonraker calls: curl, else wget, else Python (the Creality K2 has neither curl nor wget)
PYHTTP="$(command -v python3 || true)"
post(){ if command -v curl >/dev/null 2>&1; then curl -fs -X POST "$MR$1" >/dev/null 2>&1
  elif command -v wget >/dev/null 2>&1; then wget -qO- --post-data='' "$MR$1" >/dev/null 2>&1
  else "$PYHTTP" -c "import sys,urllib.request;urllib.request.urlopen(urllib.request.Request(sys.argv[1],data=b'',method='POST'),timeout=30)" "$MR$1" >/dev/null 2>&1; fi; }
get(){ if command -v curl >/dev/null 2>&1; then curl -fs "$MR$1" 2>/dev/null
  elif command -v wget >/dev/null 2>&1; then wget -qO- "$MR$1" 2>/dev/null
  else "$PYHTTP" -c "import sys,urllib.request;sys.stdout.write(urllib.request.urlopen(sys.argv[1],timeout=30).read().decode())" "$MR$1" 2>/dev/null; fi; }
write_units(){ { echo "# Fused OS for this printer - written by install_klipper_device.sh ($(cat "$REPO/VERSION" 2>/dev/null))"
  echo "# Parts this printer's Klipper rejected are left out and listed in fused/install.json."
  set -f; for u in $1; do echo "[include $u]"; done; set +f; } > "$CFG/fused/fused.cfg.new"
  rm -f "$CFG/fused/fused.cfg"; mv "$CFG/fused/fused.cfg.new" "$CFG/fused/fused.cfg"; }
klippy_state(){ get /server/info | sed -n 's/.*"klippy_state": *"\([a-z]*\)".*/\1/p'; }
klippy_msg(){ get /printer/info | sed -n 's/.*"state_message": *"\([^"]*\)".*/\1/p' | head -c 300 | tr -d '\\' ; }
# download a URL to a file: curl, wget, else Python (stock K2 has neither)
fetch(){ if command -v curl >/dev/null 2>&1; then curl -fsSL "$1" -o "$2"
  elif command -v wget >/dev/null 2>&1; then wget -q "$1" -O "$2"
  else "$PYHTTP" -c "import sys,urllib.request;open(sys.argv[2],'wb').write(urllib.request.urlopen(sys.argv[1],timeout=120).read())" "$1" "$2"; fi; }
# Entware: a package repository for small Linux boards. Sets EPY to a Python with numpy + Pillow, or fails.
entware_python(){
  OPT="${FUSED_OPT:-/opt}"; OPKG="$OPT/bin/opkg"; EPY="$OPT/bin/python3"
  if [ ! -x "$OPKG" ]; then
    case "$(uname -m)" in
      mips*) if [ "$("$PYHTTP" -c 'import sys;print(sys.byteorder)' 2>/dev/null)" = little ]; then EARCH=mipselsf-k3.4; else EARCH=mipssf-k3.4; fi;;
      armv7*|armv6*) EARCH=armv7sf-k3.2;; aarch64) EARCH=aarch64-k3.10;; x86_64) EARCH=x64-k3.2;; *) return 1;;
    esac
    if [ -e "$OPT" ] && [ ! -L "$OPT" ] && [ -n "$(ls -A "$OPT" 2>/dev/null)" ]; then
      say "Camera AI: $OPT is used by something else, not installing Entware there"; return 1; fi
    say "Camera AI: installing Entware ($EARCH) in $(dirname "$PD")/entware (one time, a few minutes)"
    EBASE="$(dirname "$PD")/entware"; mkdir -p "$EBASE"; touch "$EBASE/.fused-installed"   # uninstall.sh --purge removes only this one
    if [ "$OPT" = /opt ]; then [ -d /opt ] && [ ! -L /opt ] && rmdir /opt 2>/dev/null; ln -sfn "$EBASE" /opt 2>/dev/null || return 1
    else mkdir -p "$OPT"; fi
    mkdir -p "$OPT/bin" "$OPT/etc" "$OPT/lib/opkg" "$OPT/tmp" "$OPT/var/lock"
    EURL="${FUSED_ENTWARE_URL:-http://bin.entware.net/$EARCH}"
    fetch "$EURL/installer/opkg" "$OPKG" && chmod 755 "$OPKG" && fetch "$EURL/installer/opkg.conf" "$OPT/etc/opkg.conf" || { say "Camera AI: could not download Entware"; return 1; }
    # opkg downloads with wget: give it one made from Python where the board has none (stock K2)
    if ! command -v wget >/dev/null 2>&1 && [ ! -x "$OPT/bin/wget" ]; then
      printf '#!/bin/sh\n# wget for opkg, made from Python by Fused OS (this board has no wget)\nout=""; url=""\nwhile [ $# -gt 0 ]; do case "$1" in -O) out="$2"; shift;; -q|-T|--timeout=*|-t|--tries=*|-c) case "$1" in -T|-t) shift;; esac;; -*) ;; *) url="$1";; esac; shift; done\nexec %s -c "import sys,urllib.request;d=urllib.request.urlopen(sys.argv[1],timeout=120).read();(sys.stdout.buffer.write(d) if sys.argv[2] in (\\"\\",\\"-\\") else open(sys.argv[2],\\"wb\\").write(d))" "$url" "${out:--}"\n' "$PYHTTP" > "$OPT/bin/wget"
      chmod 755 "$OPT/bin/wget"
    fi
    PATH="$OPT/bin:$OPT/sbin:$PATH"; export PATH
    "$OPKG" update >/dev/null 2>&1 || { say "Camera AI: Entware package list not reachable"; return 1; }
    "$OPKG" install entware-opt >/dev/null 2>&1 || true
  fi
  PATH="$OPT/bin:$OPT/sbin:$PATH"; export PATH
  "$OPKG" update >/dev/null 2>&1 || true
  say "Camera AI: installing Python, numpy and Pillow from Entware"
  "$OPKG" install python3 python3-numpy python3-pillow >/dev/null 2>&1 || true
  "$OPKG" install python3-pip >/dev/null 2>&1 || true
  [ -x "$EPY" ] && "$EPY" -c "import numpy, PIL" >/dev/null 2>&1 || { say "Camera AI: numpy/Pillow from Entware didn't work on this board"; return 1; }
  return 0
}
# restart Klipper and wait until it is ready (0) or reports an error (1)
klipper_try(){ post /printer/restart || true; sleep 3; i=0
  while [ $i -lt 40 ]; do st="$(klippy_state)"; [ "$st" = ready ] && return 0; [ "$st" = error ] && return 1; sleep 2; i=$((i+1)); done; return 1; }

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
# which init system starts services here
INIT="${FUSED_INIT:-}"
if [ -z "$INIT" ]; then
  if [ -d /run/systemd/system ] && command -v systemctl >/dev/null 2>&1; then INIT=systemd
  elif [ -f "$ETC/rc.common" ] && { [ -x /sbin/procd ] || command -v procd >/dev/null 2>&1; }; then INIT=procd
  else INIT=busybox; fi
fi
SUDO=""; [ "$(id -u)" = 0 ] || { command -v sudo >/dev/null 2>&1 && SUDO=sudo; }
LIVE=1; [ -n "${FUSED_ETC:-}" ] && LIVE=0     # scratch /etc in tests: write the files, start nothing
say "Printer data: $PD · board: $BOARD · services: $INIT · Fused OS from: $REPO"

stop_service(){
  case "$INIT" in
    systemd) [ "$LIVE" = 1 ] && { $SUDO systemctl disable --now fused-guard 2>/dev/null || true; }
             $SUDO rm -f "$ETC/systemd/system/fused-guard.service"
             [ "$LIVE" = 1 ] && { $SUDO systemctl daemon-reload 2>/dev/null || true; } ;;
    procd)   [ -x "$ETC/init.d/fused-guard" ] && [ "$LIVE" = 1 ] && { "$ETC/init.d/fused-guard" stop || true; "$ETC/init.d/fused-guard" disable || true; }
             rm -f "$ETC/init.d/fused-guard" ;;
    busybox) [ -x "$ETC/init.d/S99fused-guard" ] && [ "$LIVE" = 1 ] && { "$ETC/init.d/S99fused-guard" stop || true; }
             rm -f "$ETC/init.d/S99fused-guard" ;;
  esac
  return 0
}

if [ "$REMOVE" = 1 ] && [ -f "$REPO/scripts/uninstall.sh" ] && [ -z "${FUSED_OLD_REMOVE:-}" ]; then
  exec sh "$REPO/scripts/uninstall.sh" -y
fi
if [ "$REMOVE" = 1 ]; then
  for r in $WEBROOTS; do [ -L "$r" ] && [ -e "$r.fused-bak" ] && { rm "$r"; mv "$r.fused-bak" "$r"; say "Restored $r"; }; done
  sed -i '/^\[include fused\/fused.cfg\]$/d' "$CFG/printer.cfg"
  sed -i '/^\[include fused\/fused-update.conf\]$/d' "$CFG/moonraker.conf" 2>/dev/null || true
  stop_service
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

# ---- 2. Klipper macros + the Moonraker settings Fused needs
mkdir -p "$CFG/fused"
if [ "$MACROS" = 1 ]; then
  mkdir -p "$CFG/fused/probes"
  for f in "$REPO"/klipper/probes/*; do [ -e "$f" ] && ln -sf "$f" "$CFG/fused/probes/"; done
  for f in "$REPO"/klipper/*.cfg; do [ "$(basename "$f")" = fused.cfg ] || ln -sf "$f" "$CFG/fused/"; done
  # this printer's own fused.cfg: every part of Fused OS. If its Klipper rejects a part, step 6 leaves only that out.
  UNITS="$(sed -n 's/^\[include \([^]]*\)\].*/\1/p' "$REPO/klipper/fused.cfg")"
  write_units "$UNITS"
  [ -f "$CFG/printer.cfg.fused-bak" ] || cp "$CFG/printer.cfg" "$CFG/printer.cfg.fused-bak"
  if ! grep -q '^\[include fused/fused.cfg\]' "$CFG/printer.cfg"; then
    { echo '[include fused/fused.cfg]'; cat "$CFG/printer.cfg"; } > "$CFG/printer.cfg.fused-tmp" && mv "$CFG/printer.cfg.fused-tmp" "$CFG/printer.cfg"
  fi
fi
[ -f "$CFG/fused/guard.conf" ] || cp "$REPO/guard/guard.conf" "$CFG/fused/guard.conf"
# objects in files from any slicer (skip a part), print queue
if grep -q '^\[file_manager\]' "$CFG/moonraker.conf"; then
  grep -q 'enable_object_processing' "$CFG/moonraker.conf" || { awk '{print} /^\[file_manager\]/{print "enable_object_processing: True"}' "$CFG/moonraker.conf" > "$CFG/moonraker.conf.fused-tmp" && mv "$CFG/moonraker.conf.fused-tmp" "$CFG/moonraker.conf"; }
else printf '\n[file_manager]\nenable_object_processing: True\n' >> "$CFG/moonraker.conf"; fi
grep -q '^\[job_queue\]' "$CFG/moonraker.conf" || printf '\n[job_queue]\nload_on_startup: False\n' >> "$CFG/moonraker.conf"

# ---- 3. OTA updates through Moonraker (needs git on the printer; fused-guard restarts itself after an update)
if command -v git >/dev/null 2>&1 && [ -d "$REPO/.git" ] && [ "${NO_OTA:-0}" != 1 ]; then
  MS="klipper"   # never fused-guard: newer Moonraker rejects it; fused-guard restarts itself after an update
  cat > "$CFG/fused/fused-update.conf" <<EOF
# Fused OS updates (written by install_klipper_device.sh)
[update_manager fused-os]
type: git_repo
channel: dev
path: $REPO
origin: https://github.com/fusedshaped3d/fusedshapedklipper_os.git
primary_branch: main
managed_services: $MS
EOF
  grep -q '^\[include fused/fused-update.conf\]' "$CFG/moonraker.conf" || printf '\n[include fused/fused-update.conf]\n' >> "$CFG/moonraker.conf"
  say "OTA: Fused OS appears under Updates in the dashboard"
else
  say "OTA not set up (no git here). Update later with: git -C $REPO pull, or copy a new release over $REPO"
fi

# ---- 4. Fused Guard + Fused Cloud on the printer (always installed: it is part of Fused OS)
if [ "$CLOUD" = 1 ]; then
  mkdir -p "$PD/logs"
  GC="$CFG/fused/guard.conf"
  # Python: given, else a venv next to printer_data (sees the system packages), else the system python3
  PY="${FUSED_PYTHON:-}"
  if [ -z "$PY" ]; then
    command -v python3 >/dev/null 2>&1 || { echo "python3 not found. Moonraker runs on Python: set FUSED_PYTHON=/path/to/python3"; exit 1; }
    VENV="$(dirname "$PD")/fused-guard-env"
    [ -x "$VENV/bin/python" ] || python3 -m venv --system-site-packages "$VENV" >/dev/null 2>&1 || rm -rf "$VENV"
    if [ -x "$VENV/bin/python" ]; then PY="$VENV/bin/python"; else PY="$(command -v python3)"; fi
  fi
  PYV="$("$PY" -c 'import sys;print("%d.%d"%sys.version_info[:2])' 2>/dev/null || true)"
  case "$PYV" in 3.[0-7]|"") echo "Fused Guard needs Python 3.8 or newer (found ${PYV:-none} at $PY)"; exit 1;; esac
  # boards that can't build numpy / Pillow / PyNaCl: don't try. Bundled stand-ins; camera AI off.
  SKIP="${FUSED_DEPS_SKIP-}"
  if [ -z "${FUSED_DEPS_SKIP+x}" ]; then
    case "$(uname -m)" in
      mips*) SKIP="numpy, PIL, nacl";;
      armv7*) [ "$INIT" = systemd ] || SKIP="numpy, PIL, nacl";;   # OpenWrt K2 / Sonic Pad: no wheels, no compiler
    esac
  fi
  # Camera AI on small boards (Creality K1/K1C = MIPS, K2/K2 Plus = ARMv7): pip can't build numpy/Pillow there,
  # but Entware has them ready-made. Run Fused Guard on Entware's Python: the same camera AI as on a Pi.
  case ", $SKIP," in *", numpy,"*)
    if [ "${FUSED_ENTWARE:-1}" = 1 ] && entware_python; then
      PY="$EPY"; SKIP=""; PIPSKIP="numpy, PIL"; PYV="$("$PY" -c 'import sys;print("%d.%d"%sys.version_info[:2])')"
      say "Camera AI: on, with Entware's Python $PYV + numpy + Pillow"
    fi;;
  esac
  if [ "${NO_PIP:-0}" != 1 ] && "$PY" -m pip --version >/dev/null 2>&1; then
    say "Installing Python packages for Fused Guard (one at a time; a failing one is replaced by a bundled copy)"
    while read -r req; do
      case "$req" in ""|\#*) continue;; esac
      mod="$(echo "$req" | sed 's/[<>=].*//')"
      case "$mod" in pillow) mod=PIL;; pynacl) mod=nacl;; esac
      case ", $SKIP, ${PIPSKIP:-}," in *", $mod,"*) continue;; esac
            "$PY" -m pip install -q --upgrade --disable-pip-version-check "$req" >/dev/null 2>&1 \
        || say "  $req not installed here (fine: a bundled copy is used or that feature stays off)"
    done < "$REPO/guard/requirements.txt"
  else
    say "No pip for $PY: Fused Cloud uses the bundled pure-Python packages"
  fi
  # fill in guard.conf for this printer (only the keys that depend on where things are)
  setk(){ if grep -q "^$1 *=" "$GC"; then sed -i "s|^$1 *=.*|$1 = $2|" "$GC"; else printf '%s = %s\n' "$1" "$2" >> "$GC"; fi; }
  setk moonraker "$MR"
  setk data_dir "$CFG/fused"
  setk model "$REPO/guard/models/fused_guard.onnx"
  setk deps_skip "$SKIP"
  MEMK="$(sed -n 's/^MemTotal: *\([0-9]*\).*/\1/p' /proc/meminfo 2>/dev/null)"
  if [ -n "$MEMK" ] && [ "$MEMK" -lt 600000 ] && [ -z "$SKIP" ]; then setk interval 5; say "Small memory (${MEMK} kB): the camera is checked every 5 s"; fi
  [ "$INIT" = systemd ] || setk revive_sudo false
  if ! grep -q '^snapshot_url *= *[a-z/]' "$GC"; then
    SNAP="$(get /server/webcams/list | tr ',' '\n' | sed -n 's/.*"snapshot_url": *"\([^"]*\)".*/\1/p' | head -n1)"
    case "$SNAP" in http*) setk snapshot_url "$SNAP";; /*) setk snapshot_url "http://127.0.0.1$SNAP";; esac
    [ -n "$SNAP" ] && say "Camera found: $SNAP"
  fi
  cat > "$CFG/fused/fused-guard.env" <<EOF
# written by install_klipper_device.sh
FUSED_PY="$PY"
FUSED_REPO="$REPO"
FUSED_CONF="$GC"
FUSED_LOG="$PD/logs/fused-guard.log"
FUSED_DEPS_LOG="$PD/logs/fused-deps.log"
EOF
  chmod +x "$REPO/scripts/fused-guard-run.sh"
  RUN="$REPO/scripts/fused-guard-run.sh $CFG/fused/fused-guard.env"
  case "$INIT" in
    systemd)
      $SUDO mkdir -p "$ETC/systemd/system"
      $SUDO tee "$ETC/systemd/system/fused-guard.service" >/dev/null <<EOF
[Unit]
Description=Fused Guard + Fused Cloud (Fused OS)
After=moonraker.service
Wants=moonraker.service

[Service]
Type=simple
User=$(id -un)
Environment=FUSED_DEPS_LOG=$PD/logs/fused-deps.log
ExecStart=$PY $REPO/guard/fused_guard.py $GC
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
EOF
      if [ "$LIVE" = 1 ]; then
        $SUDO systemctl daemon-reload && $SUDO systemctl enable fused-guard >/dev/null 2>&1 && $SUDO systemctl restart fused-guard
      fi
      ASVC="$PD/moonraker.asvc"; [ -f "$ASVC" ] && { grep -qx fused-guard "$ASVC" || echo fused-guard >> "$ASVC"; } ;;
    procd)
      mkdir -p "$ETC/init.d"
      cat > "$ETC/init.d/fused-guard" <<EOF
#!/bin/sh /etc/rc.common
# Fused Guard + Fused Cloud (Fused OS) - written by install_klipper_device.sh
START=99
STOP=10
USE_PROCD=1
start_service() {
	procd_open_instance
	procd_set_param command /bin/sh $RUN
	procd_set_param respawn 3600 10 0
	procd_close_instance
}
EOF
      chmod +x "$ETC/init.d/fused-guard"
      [ "$LIVE" = 1 ] && { "$ETC/init.d/fused-guard" enable; "$ETC/init.d/fused-guard" restart; } ;;
    busybox)
      mkdir -p "$ETC/init.d"
      cat > "$ETC/init.d/S99fused-guard" <<EOF
#!/bin/sh
# Fused Guard + Fused Cloud (Fused OS) - written by install_klipper_device.sh. Started at boot by rcS.
PIDF=/var/run/fused-guard.pid
start(){ [ -f \$PIDF ] && kill -0 "\$(cat \$PIDF)" 2>/dev/null && return 0
         nohup /bin/sh $RUN >/dev/null 2>&1 &
         echo \$! > \$PIDF; }
stop(){ if [ -f \$PIDF ]; then kill "\$(cat \$PIDF)" 2>/dev/null; rm -f \$PIDF; fi
        pkill -f "$REPO/guard/fused_guard.py" 2>/dev/null; return 0; }
case "\$1" in start) start;; stop) stop;; restart|reload) stop; sleep 1; start;;
  status) [ -f \$PIDF ] && kill -0 "\$(cat \$PIDF)" 2>/dev/null && echo running || echo stopped;;
  *) echo "Usage: \$0 {start|stop|restart|status}";; esac
EOF
      chmod +x "$ETC/init.d/S99fused-guard"
      [ "$LIVE" = 1 ] && "$ETC/init.d/S99fused-guard" restart ;;
  esac
  say "Fused Guard + Fused Cloud run as a $INIT service (log: $PD/logs/fused-guard.log)"
  case ", $SKIP," in *", numpy,"*)
    say "Camera AI is off: numpy and Pillow could not be installed (no Entware). Fused Cloud and everything else run."
    say "For AI Guard add a helper device: scripts/install_helper.sh --printer <this printer's IP>";; esac
fi

# ---- 5. Fused Touch: optional, like KlipperScreen (a Debian board with a screen: Pi, CB1, QIDI, Sovol ...)
if [ "$TOUCH" = 1 ]; then
  if [ "$INIT" = systemd ] && command -v apt-get >/dev/null 2>&1; then
    FT_URL="http://localhost/?touch=1"; [ "$REPLACE" = fluidd ] && FT_URL="http://localhost:4408/?touch=1"
    bash "$REPO/scripts/kiosk.sh" --rotate "$ROTATE" --url "${FUSED_TOUCH_URL:-$FT_URL}" \
      || say "Fused Touch could not be set up (the rest of Fused OS is fine)"
  else
    say "Fused Touch needs a Debian board with systemd. This printer keeps its own screen; use the app or the dashboard."
  fi
fi

# ---- 6. restart, and keep every part of Fused OS this printer's Klipper accepts
SKIPPED=""; ALLERR=""
[ "${NO_RESTART:-0}" = 1 ] && { say "Done (no restart). Open http://<printer-ip>:<$REPLACE port>"; exit 0; }
say "Restarting Moonraker and Klipper"
post /server/restart || true; sleep 6
if [ "$MACROS" = 1 ] && ! klipper_try; then
  ALLERR="$(klippy_msg)"
  say "This printer's Klipper didn't accept all of Fused OS: ${ALLERR:-unknown error}"
  say "Testing the parts one at a time and keeping every part that works (about 10 s each)"
  write_units ""
  if ! klipper_try; then
    say "Klipper doesn't start even without Fused OS: the problem is in printer.cfg itself. Taking Fused out of it."
    sed -i '/^\[include fused\/fused.cfg\]$/d' "$CFG/printer.cfg"; post /printer/restart || true; exit 2
  fi
  KEEP=""; set -f
  for u in $UNITS; do
    write_units "$KEEP $u"
    if klipper_try; then KEEP="$KEEP $u"; say "  ok    $u"
    else m="$(klippy_msg)"; SKIPPED="$SKIPPED$u|$m;"; say "  left out $u: $m"; write_units "$KEEP"; fi
  done
  set +f; write_units "$KEEP"; klipper_try || true
fi
# report for the dashboard (Settings > Fused status) and for support
{ printf '{"repo":"%s","version":"%s","date":"%s","board":"%s","init":"%s","python":"%s","ai":%s,"cloud":%s,"klipper_error":"%s","skipped":[' \
    "$REPO" "$(cat "$REPO/VERSION" 2>/dev/null)" "$(date '+%Y-%m-%d %H:%M')" "$BOARD" "$INIT" "${PYV:-}" \
    "$(case ", ${SKIP:-}," in *", numpy,"*) echo false;; *) echo true;; esac)" "$([ "$CLOUD" = 1 ] && echo true || echo false)" \
    "$(echo "$ALLERR" | tr -d '"')"
  first=1; IFS=';'; for e in $SKIPPED; do [ -n "$e" ] || continue; [ $first = 1 ] || printf ','; first=0
    printf '{"file":"%s","error":"%s"}' "${e%%|*}" "$(echo "${e#*|}" | tr -d '"')"; done; unset IFS
  printf ']}\n'; } > "$CFG/fused/install.json"
[ -n "$SKIPPED" ] && say "Fused OS runs. Left out because this Klipper rejected them: $(echo "$SKIPPED" | tr ';' '\n' | sed 's/|.*//' | tr '\n' ' ')(see fused/install.json; a newer Klipper fixes this)"
say "Done. Open the printer's web address on the port $REPLACE used (Creality: Fluidd :4408, Mainsail :4409)."
say "The first page is the Fused OS setup: assign every fan, heater, sensor and light, then the checks run."
[ "$CLOUD" = 1 ] && say "FusedCloud app: the setup's Phone step (and Settings > Phone app) shows the pairing QR code."
exit 0
