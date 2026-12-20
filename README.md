# Fused OS

![Fused OS — Klipper Printer OS](docs/images/fused-os-banner.jpg)

**A Klipper-based 3D printer OS by [PHEONIXLOGOS 3D](https://pheonixlogos3d.in)** — one dashboard for the browser, tablet, and printer's touchscreen, a phone app with worldwide remote access (Fused Cloud Panel & Fused Link), AI Guard v4 failure detection, automatic recovery (Fused Revive), multi-toolchanger & MMU/AFC support, and power-loss recovery.

Current version: see [`VERSION`](VERSION) · Phone app: [download the latest APK](https://github.com/fusedshaped3d/fusedshapedklipper_os/releases/download/app-latest/Fused-app.apk) · Cloud Panel: [`https://fused-relay.vignesh.workers.dev`](https://fused-relay.vignesh.workers.dev)

---

## Contents
- [What Fused OS does](#what-fused-os-does)
- [Detailed Feature Guide](#detailed-feature-guide)
- [Repository structure](#repository-structure)
- [New printer: install step by step](#new-printer-install-step-by-step)
- [Other Klipper printers: Creality K1 / K1C / K2 Plus, Snapmaker U1, Flashforge, QIDI and more](#other-klipper-printers-creality-k1--k1c--k2-plus-snapmaker-u1-flashforge-qidi-and-more)
- [Uninstall: remove Fused OS from any printer](#uninstall-remove-fused-os-from-any-printer)
- [Fused Touch: the printer's touchscreen](#fused-touch-the-printers-touchscreen)
- [Dashboard across All Platforms](#dashboard-across-all-platforms-desktop-tablet-kiosk--mobile)
- [Fused Cloud Panel & Fused Link](#fused-cloud-panel--fused-link-app--relay)
- [Calibration, Bed Mesh & Printer Movement](#calibration-bed-mesh--printer-movement-klipperfused_calibcfg)
- [Fused Guard (v4 Vision & Predictive Health)](#fused-guard-v4-vision--predictive-health)
- [Technical details and changelog](#v0180---connect-display-pair-touch-screen-panels-by-access-code)

## What Fused OS does

| Area | Features |
|---|---|
| **Dashboard** | Browser and touchscreen UI (port 80), live temperatures and motion, files, history, console, macros, update check, pop-ups for every error and detection |
| **Phone app** | live camera, status, controls, files, start print and upload G-code from the phone, console, calibration, AI Guard, notifications with the app closed, works from anywhere (no port forwarding) |
| **AI Guard** | Camera + sensor fusion: spaghetti, clogs, plate moved, foreign object, AI first-layer score, detachment, layer shift, camera frozen, extruder stall; pauses and sends the photo to the app |
| **Smart maintenance** | Reminders from real use: print hours, km travelled, metres of filament, abrasive filament, hot-end hours, prints, tool changes |
| **Watch & Health** | Heater thermal models (detached heater, stuck MOSFET, loose thermistor), TMC driver faults, skipped steps, wear forecasting, self-test |
| **Fused Revive** | Automatic recovery: firmware restart, Klipper and Moonraker restart after a shutdown or crash, no SSH needed |
| **Power-loss recovery** | Saves every layer in one atomic write; resumes at the exact layer with the saved Z, E, offsets, tool, mesh and excluded objects |
| **Calibration** | Input shaper, belt tension with animated results, motor noise tuning (TMC), PID, bed mesh, screws tilt, Z offset, mandatory first-time setup wizard |
| **Multi-tool / multi-colour** | Toolchanger (up to 8 tools), spools, backup spool on runout; full Happy Hare and AFC support (ERCF, Box Turtle, Tradrack, EMU, ViViD, Night Owl, QuattroBox, Angry Beaver, 3MS, KMS); auto-detects CFS, ACE, extra nozzles, fans, filament sensors and heaters |
| **Updates** | Printer: OTA from the Updates page. Phone: one-tap "Update now" inside the app |

## Detailed Feature Guide

### 1. Dashboard, 3D Preview & Multi-Platform UI
- **Adaptive Nova interface (`dashboard/index.html`):** Auto-discovers Klipper objects from Moonraker (`extruder`..`extruderN`, `toolchanger`, heaters, fans, LEDs, `exclude_object`, macros) and builds the UI dynamically—no manual dashboard config needed.
- **Four form factors out of the box:** 2/3-column **Desktop** layout, **Tablet** collapsible icon rail (`761–1180 px`), **Touchscreen Kiosk** (`#kiosk`, `scripts/kiosk.sh`), and **Mobile** bottom-bar layout.
- **Live 3D G-code preview (`#preview`) & Thumbnail progress:** Parses G-code in a background thread, renders the model in each tool's filament colour, ghosts unprinted layers, tracks the live nozzle, highlights excluded objects in red, and fills the job thumbnail upward as the print progresses.
- **Print Farm (`#printers`):** Monitor and switch between multiple Klipper printers (Fused OS, Mainsail, or Fluidd) from one screen with live camera feeds and custom printer models.
- **Built-in Demo Mode:** Opening `dashboard/index.html` offline runs a simulated 8-tool toolchanger with live printing, Guard alerts, PLR, and calibration demos.

### 2. Fused Link, Fused Cloud Panel & Phone App (`app/`, `relay/`)
- **Zero-port-forwarding remote access:** Printers and phones connect *outbound* to the Fused Relay (`relay/cloudflare/` on Cloudflare Workers or `relay/fused_relay.py` in Docker), or directly over LAN on port `7130` via mDNS.
- **End-to-end encryption:** Uses `Ed25519` identity keys and sealed `NaCl` boxes (`tweetnacl` + `ed2curve` in JS, `PyNaCl` on the printer). The relay never sees printer status, camera frames, or commands.
- **QR pairing & roles:** One-time signed QR codes (`fused://pair` or `https://<relay>/#pair=...`, valid 10 minutes) pair up to **3 phones per printer** with **Owner** (full control) or **Viewer** (read-only) permissions.
- **Phone App (`app/` & Android APK):** Installable PWA & native APK with **Live / Files / History / Controls** tabs, camera snapshots, G-code upload/start, presets, timelapse playback/download, emergency stop confirmation, and encrypted **Firebase (FCM)** push notifications while the app is closed.
- **Connect Display (`v0.18.0`):** Pair up to **4 touchscreen panels** using a one-time access code (e.g. `K7Q2-M9PD`) over mDNS with signed requests (`docs/fused_display_protocol.md`)—no static IP required.

### 3. AI Guard v4, Evidence Fusion & Machine Behaviour (`guard/`)
- **Camera quality gating (`guard/fused_vision.py`):** Grades brightness (`dark_level`), sharpness (`blur_ratio`), and frozen frames before scoring so poor lighting never causes false pauses.
- **192-zone background model + toolhead masking:** Learns normal appearance per zone, masks out the moving toolhead using live Klipper coordinates, and requires `3 of 5` abnormal frames before triggering.
- **Full print-failure coverage:**
  - *Pre-print (`FUSED_GUARD_PREFLIGHT`):* Missing/moved build plate (FFT phase correlation), wrong plate type, and foreign objects.
  - *In-print:* Spaghetti/blobs (high-entropy tangled edges), AI first-layer coverage/stray-plastic score, detached/air printing, purge-chute fill, and optional **YOLO11n ONNX** (`guard/train/train_guard_model.py`).
- **Evidence fusion & fast confirmation:** Combines rising camera spaghetti scores with extruder heater-load drops to catch clogs/air-printing faster, polling every `1 s` when a score rises.
- **One-tap alert feedback:** Alert modals include the snapshot, detection box, confidence %, and **Cancel print / Watch camera / False alarm, resume / Resume** (false alarms adapt sensitivity and relearn the scene).

### 4. 1 Hz Fault Watch, Predictive Health & Self-Test (`guard/fused_watch.py`, `guard/fused_health.py`)
- **Online heater thermal models:** Learns `dT/dt = a·power − b·(T − ambient)` via recursive least squares (RLS) per heater to detect loose cartridges, stuck MOSFETs (triggers `M112`), ageing heaters, missing silicone socks, loose thermistors, frozen sensors, and bad PID tuning.
- **Motor & driver watch:** Monitors TMC `ola`/`olb` (open coil), short-circuit flags, over-temperature (`otpw`/`ot`), StallGuard load trends, and skipped steps (`FUSED_STEP_REF` / `FUSED_STEP_CHECK`).
- **Predictive wear forecasting:** Builds per-printer baselines (median & MAD), detects slow drift with CUSUM and Mahalanobis distance, and forecasts remaining hours via Theil-Sen + Mann-Kendall.
- **Guided Self-Test (`FUSED_SELFTEST`):** Runs **Prepare → Calibrations → Live Checklist → Results & Fixes** across controllers, sensors, camera, homing repeatability, motors, probe/mesh, tach fans, accelerometer, tool pickups, and heaters.

### 5. Fused Revive & Atomic Power-Loss Recovery (`klipper/fused_plr.cfg`)
- **Fused Revive (`guard/fused_revive.py`):** Automatically recovers from Klipper shutdowns or Moonraker crashes (`FIRMWARE_RESTART` → `RESTART` → `systemctl restart`) up to `revive_max` times/hour, keeping heaters off for safety.
- **Atomic Power-Loss Recovery:** Writes layer state (`plr_snap`: file, byte offset, Z, E, tool, offsets, mesh profile, excluded objects) in a single atomic operation. On resume (`FUSED_PLR_RESUME`), it homes X/Y, **re-probes Z beside the print** (compensating for beds that drop when unpowered), purges, and restarts at the exact interrupted layer.

### 6. Multi-Toolchanger, Smart Preheat, NFC & MMU/AFC (`klipper/fused_tools.cfg`)
- **Up to 8 tools:** Per-tool status cards, print hours, change counts, filament usage, heat-up time tracking, and nozzle wear bars.
- **Camera tool offsets (`FUSED_TOOL_CAL`):** Uses an upward-facing USB microscope (`nozzle_cam_url`) with gradient-voting circle detection and `0.5 mm` calibration moves to measure X/Y offsets automatically.
- **Smart preheat & backup spool:** Look-ahead indexing preheats the next tool just in time, drops idle tools to standby, turns off unused tools, and automatically switches to a matching material/colour tool on runout (`FUSED_RUNOUT`).
- **OpenSpool NFC (`guard/fused_nfc.py`):** Read and write OpenSpool NFC tags via a PN532 reader.
- **MMU / AFC support:** Integrates with Happy Hare and AFC units (ERCF, Box Turtle, Tradrack, EMU, ViViD, Night Owl, QuattroBox, Angry Beaver, 3MS, KMS) with 3D spool lanes, filament-path diagrams, and automatic colour matching.

### 7. Calibration, Bed Mesh, Motor Noise & Tuning (`klipper/fused_calib.cfg`)
- **Mandatory/on-demand Full Setup:** Runs checks → leveling → belts → motor noise → input shaper → PID → bed mesh → tool offsets in one guided pass, backing up `printer.cfg` before saving.
- **Resonance Lab (`#resonance`) & Motor Noise (`FUSED_MOTOR_NOISE`):** Plots X/Y frequency responses, compares CoreXY/bed-slinger/delta belt tension (`FUSED_BELT_TEST`), and sweeps TMC chopper settings against accelerometer vibration to save the quietest profile (`FUSED_MOTOR_NOISE_UNDO` to revert).
- **Bed Mesh (`#heightmap`) & Tuning (`#tuning`):** Supports `FUSED_MESH MODE=adaptive|rapid|full`, 3D height maps, eddy-probe templates (`klipper/probes/`), and in-browser test-print G-code generators (PA lines, flow, temp tower, max flow, retraction, XY skew) with result calculators.

### 8. Smart Maintenance, Status LEDs & Filament Dryer
- **Usage-based maintenance:** Tracks print hours, X/Y travel (km), filament (m), abrasive filament, hot-end hours above 250 °C, prints, and tool changes, alerting when the first threshold is reached (`FUSED_MAINT_DONE`, `FUSED_MAINT_STATUS`).
- **Status LEDs (`klipper/fused_led.cfg`) & Dryer (`klipper/fused_dry.cfg`):** Progress-bar/tool-colour LED modes with idle auto-off and automatic wake-up, plus built-in filament dryer presets (PLA, PETG, TPU, PA/PC, PVA).

### 9. Architecture: Custom-Built vs. External Integrations
- **Built in this repository:** The Nova dashboard & 3D previewer (`dashboard/`), Fused phone app (`app/`), Python & Cloudflare relays (`relay/`), all `fused-guard` AI/physics/health/link modules (`guard/`), the Klipper macro pack (`klipper/`), and the mock Klipper/Moonraker E2E test suite (`tests/`).
- **External base & optional plugins:** Runs on **Klipper** and **Moonraker** (keeping Mainsail/Fluidd on port 81) and auto-detects **klipper-toolchanger**, **Happy Hare / AFC**, **klipper_tmc_autotune**, **Crowsnest**, **Spoolman**, **Tailscale**, and **Firebase (FCM)** when installed.

## Repository structure

```text
fused-os/
├── VERSION                         Current release version
├── app/                            Fused Phone App (installable PWA & Android wrapper)
│   ├── index.html                  Mobile UI (QR pairing, live cams, temps, E-stop)
│   ├── icon.svg                    App icon
│   ├── manifest.webmanifest        PWA manifest (Android & iOS Home Screen)
│   ├── sw.js                       Service worker
│   ├── README.md                   App overview & testing notes
│   └── vendor/                     nacl-fast.min.js, ed2curve.min.js, jsQR.js (+ licenses)
├── dashboard/                      Fused Web & Kiosk UI (Nova theme, served on port 80)
│   ├── index.html                  Full Klipper dashboard & demo mode
│   ├── icon.svg                    Dashboard icon
│   ├── manifest.webmanifest        PWA manifest
│   └── sw.js                       Service worker
├── docs/
│   ├── fused_link_protocol.md      Fused Link E2E encrypted protocol specification
│   └── images/                     README & UI screenshots
├── guard/                          fused-guard Python service
│   ├── fused_guard.py              Core guard daemon & check runner
│   ├── fused_vision.py             AI Guard v4 (192-zone grid, camera health, toolhead mask)
│   ├── fused_behaviour.py          Machine behaviour model (fans, heaters, electronics)
│   ├── fused_link.py               Fused Link pairing, LAN listener (port 7130) & relay client
│   ├── fused_hw.py                 Hardware scanner (USB/CAN/I2C, cameras, displays)
│   ├── fused_analysis.py           Resonance, belt-tension & vibration sweep analysis
│   ├── fused_health.py             Self-test & predictive wear model (MAD, CUSUM, Theil-Sen)
│   ├── fused_watch.py              1 Hz heater RLS & TMC motor fault detection
│   ├── fused_tools.py              Camera nozzle-offset calibration & PA scan
│   ├── fused_nfc.py                OpenSpool PN532 NFC reader/writer
│   ├── guard.conf                  Default configuration template
│   ├── fused-guard.service         systemd unit
│   ├── requirements.txt            Python dependencies (incl. pynacl, websockets, segno, zeroconf)
│   └── train/train_guard_model.py  Optional YOLO11n ONNX training script
├── klipper/                        Config pack: include fused/fused.cfg from printer.cfg
│   ├── fused.cfg                   Entry point (includes all modules below)
│   ├── fused_plr.cfg               Power-loss recovery
│   ├── fused_guard.cfg             AI Guard state & triggers
│   ├── fused_led.cfg               Status lighting & idle auto-off
│   ├── fused_calib.cfg             Resonance, belts, vibration sweeps
│   ├── fused_tools.cfg             Toolchanger: offsets, smart preheat, spools, backup spool, mesh
│   ├── fused_health.cfg            Self-test & predictive maintenance
│   ├── fused_watch.cfg             Motor & heater fault detection
│   ├── fused_link.cfg              Fused Link macro & state integration
│   ├── fused_dry.cfg               Filament dryer (optional)
│   └── probes/                     btt_eddy.cfg.example, cartographer.cfg.example
├── moonraker/                      fused-update.conf (OTA), fused-notify.conf (notifier)
├── nginx/fused-ui                  Serves dashboard on port 80 (Mainsail/Fluidd on 81)
├── relay/                          Fused Link Relay & Fused Cloud Panel
│   ├── fused_relay.py              Self-hosted Python WebSocket relay + app server
│   ├── Dockerfile                  Container image for Oracle Cloud / VPS hosting
│   ├── README.md                   Oracle Cloud Always Free + Docker + Caddy guide
│   └── cloudflare/                 Cloudflare Workers relay (free *.workers.dev + Durable Objects)
│       ├── src/index.js            Worker + Hub Durable Object (Ed25519, ACL, FCM push)
│       ├── wrangler.toml           Wrangler config & static app asset binding
│       ├── package.json            Scripts (dev, deploy) & wrangler v4 dependency
│       └── README.md               One-time Cloudflare deploy & secret guide
├── scripts/                        install.sh, kiosk.sh
└── tests/                          Simulated Klipper & E2E test suite
    ├── mock_moonraker.py           Stand-in Klipper/Moonraker API + Jinja macro parser
    ├── run_health.py               Runs real Fused Health & Watch services against mock
    ├── e2e_live.py                 Playwright browser E2E (self-test, editor, pop-ups)
    ├── link_e2e.py                 22-check Fused Link relay & pairing E2E test
    ├── link_phone.py               Reference CLI phone client
    ├── app_e2e.py                  Mobile browser PWA E2E test
    ├── guard_eval.py               Synthetic benchmark for AI Guard v3 vs v4
    ├── check_macros.py             Klipper-accurate G-code macro syntax validator
    └── README.md                   Test runner instructions
```

## New printer: install step by step

You need: a Raspberry Pi (3B+, 4 or 5) or similar Linux board, a microSD card (16 GB+), the printer's control board, and optionally a USB or Pi camera.

**Step 1 — Flash the operating system.**
Open [Raspberry Pi Imager](https://www.raspberrypi.com/software/), choose *Raspberry Pi OS Lite (64-bit)*, and in the settings set a hostname (for example `fused`), your Wi-Fi, a user name and password, and turn on SSH. Write the card, put it in the Pi and power it on.

**Step 2 — Connect to the Pi.** From a computer on the same Wi-Fi:
```bash
ssh <user>@fused.local
```

**Step 3 — Install Klipper, Moonraker and Mainsail** with KIAUH (choose *Install* → Klipper, Moonraker, Mainsail, Crowsnest for the camera):
```bash
sudo apt update && sudo apt install -y git
git clone https://github.com/dw-0/kiauh.git && ./kiauh/kiauh.sh
```

**Step 4 — Flash Klipper firmware to the printer board.**
```bash
cd ~/klipper && make menuconfig     # pick your board's MCU, e.g. RP2040/RP2350 or STM32
make
```
Copy `out/klipper.bin` / `klipper.uf2` to the board as its manual describes (for RP2040/RP2350: hold BOOTSEL, plug in USB, `make flash FLASH_DEVICE=2e8a:000f`). Then find the serial path with `ls /dev/serial/by-id/` and put it in `printer.cfg` under `[mcu] serial:`.

**Step 5 — Set up `printer.cfg`** for your printer (steppers, heaters, probe, fans). Start from your printer's or board's example config. For a toolchanger, also install [klipper-toolchanger](https://github.com/viesturz/klipper-toolchanger) and add `[toolchanger]` and `[tool T0]`…`[tool T7]`.

**Step 6 — Install Fused OS:**
```bash
git clone https://github.com/fusedshaped3d/fusedshapedklipper_os.git ~/fused-os
~/fused-os/scripts/install.sh        # optional: --kiosk for a touchscreen, --tailscale for VPN access
```
The installer links the config pack into `~/printer_data/config/fused/`, adds `[include fused/fused.cfg]` to `printer.cfg`, serves the dashboard on port 80 (Mainsail moves to port 81), installs the `fused-guard` service, allows Fused Revive to restart Klipper/Moonraker, and registers OTA updates.

**Step 7 — Open the dashboard** at `http://fused.local/` (or the Pi's IP address). The **first-time setup wizard** starts by itself: self-test, homing, PID, bed mesh, input shaper, belts and motor noise. Finish it (or skip and run it later from Calibration).

**Step 8 — Set up your slicer** (see [Slicer setup](#slicer-setup)) and the phone app (below).

**Step 9 — Keep it updated:** dashboard → *Updates* → *Check for updates* → *Update*. The phone app updates itself from inside the app.

## Other Klipper printers: Creality K1 / K1C / K2 Plus, Snapmaker U1, Flashforge, QIDI and more

**One script, run on the printer, installs Fused OS and Fused Cloud.** It works on all-in-one Klipper printers whose board is built in, and on any other Klipper + Moonraker printer:
- Creality K1, K1C, K1 Max, K1 SE, K2, K2 Plus, K2 Pro, Ender-3 V3 KE and the Sonic Pad
- Snapmaker U1
- Flashforge Adventurer 5M / 5M Pro with a root Klipper mod
- QIDI (Q1 Pro, Plus4, X-Max 3 …), Sovol SV06/SV07/SV08, Elegoo Neptune 4, Voron, RatRig and other Debian-based Klipper printers

| Always installed | Optional |
|---|---|
| **Fused OS**: the dashboard in place of Fluidd/Mainsail (same address), Fused macros (print setup, print from a layer, tools, power-loss recovery, calibration), skip-a-part for every slicer, print queue, OTA updates | **Fused Touch** on a screen attached to the printer (`--touch`), like installing KlipperScreen. Debian boards only. |
| **Fused Cloud**: FusedCloud phone app pairing and remote access, Fused Revive, print-from-a-layer file building, tool and maintenance services. Runs as a service on the printer | **Helper device** (`scripts/install_helper.sh`) only if the camera AI can't run on the board itself |

The printer's settings are filled in automatically: Moonraker address, folders, the camera (read from Moonraker's webcam list), the service for the printer's start-up system, and the Klipper and Moonraker settings Fused needs.

**Camera AI on Creality K1/K1C and K2/K2 Plus too:** pip can't build numpy and Pillow on these boards, but Entware (a package repository for small Linux boards) has them ready-made for both chips (K1: MIPS, K2: ARMv7). The installer uses Entware when it's already there (the Creality Helper Script can install it), or sets it up in `<printer folder>/entware`, then runs Fused Guard on Entware's Python with numpy and Pillow. That is the **same camera AI code as on a Raspberry Pi**, so the accuracy is the same, tested identical on Python 3.14 + numpy 2 (the versions Entware has). On boards with under 600 MB of memory it checks the camera every 5 s instead of 3 s. Fused Cloud works even without Entware, using the pure-Python copies bundled in `guard/` (`fused_nacl.py`, `guard/vendor/`). If Entware can't be set up, the camera AI switches itself off, says so on the dashboard, and everything else keeps running; then a helper device adds it.

> **Status:** these installers have been tested on simulated K1 (BusyBox), K2 (OpenWrt procd) and Debian/systemd printer layouts, not yet on real Creality, Snapmaker or Flashforge machines. Rooting and replacing the stock web interface may affect your warranty, and a Creality firmware update can overwrite the setup. To go back, see [Uninstall](#uninstall-remove-fused-os-from-any-printer).

### Creality K1 / K1C / K1 Max / K1 SE / Ender-3 V3 KE
1. **Root:** on the printer's screen, Settings › Root account › accept. Wait for the countdown, then SSH in as `root` (the password is shown on the screen).
2. **Moonraker + nginx:** install Guilouz's Creality Helper Script, then choose *Install › Moonraker and Nginx*. Also install *Fluidd* (Fused OS takes its place and keeps it as a backup):
   ```sh
   git clone --depth 1 https://github.com/Guilouz/Creality-Helper-Script.git /usr/data/helper-script
   sh /usr/data/helper-script/helper.sh
   ```
3. **Fused OS + Fused Cloud, one command:**
   ```sh
   cd /usr/data && { [ -d fused-os ] && git -C fused-os pull --ff-only || git clone --depth 1 https://github.com/fusedshaped3d/fusedshapedklipper_os.git fused-os; } && sh fused-os/scripts/install_klipper_device.sh
   ```
   The same command installs the first time and updates to the newest version later (run it again any time).
4. Open `http://<printer-ip>:4408`, the old Fluidd address. The first-time setup opens (see below). Mainsail at `:4409` is left as it was.

### Creality K2 / K2 Plus / K2 Pro
1. Root the printer as Creality describes for the K2 series, then SSH in as `root`.
2. Install Moonraker extensions, nginx and Fluidd with the [K2 Plus Helper Script](https://sw3defy.github.io/Creality-Helper-Script-Wiki-K2-Plus/).
3. Fused OS + Fused Cloud. The stock K2 has no git, curl or wget, so this command downloads with Python (it installs the first time and updates to the newest version when run again):
   ```sh
   python3 -c "import urllib.request,zipfile,io,shutil,os;d='/mnt/UDISK';z=zipfile.ZipFile(io.BytesIO(urllib.request.urlopen('https://github.com/fusedshaped3d/fusedshapedklipper_os/archive/refs/heads/main.zip').read()));shutil.rmtree(d+'/fused-os.new',True);z.extractall(d+'/fused-os.new');shutil.rmtree(d+'/fused-os',True);os.rename(d+'/fused-os.new/fusedshapedklipper_os-main',d+'/fused-os')" && sh /mnt/UDISK/fused-os/scripts/install_klipper_device.sh
   ```
   Without git, Moonraker can't update Fused OS, so Fused Guard does: every 6 hours it checks GitHub and, while the printer is idle, installs the newest version and keeps the previous one as `fused-os.prev` (`auto_update = false` in `config/fused/guard.conf` turns this off).

### Snapmaker U1, Flashforge, QIDI, Sovol, Elegoo and other Klipper printers
1. Get root/SSH access (QIDI, Sovol and Elegoo give it out of the box; Flashforge needs a root mod).
2. Clone Fused OS into a folder that survives reboots (on Debian printers: `~/fused-os`).
3. Run:
   ```sh
   sh <that folder>/scripts/install_klipper_device.sh            # Fused OS + Fused Cloud
   sh <that folder>/scripts/install_klipper_device.sh --touch    # plus Fused Touch on the printer's screen (optional)
   ```

The installer finds `printer_data` and the Fluidd/Mainsail folder by itself. If it can't, set `PRINTER_DATA=/path/to/printer_data`. Use `--replace mainsail` to take Mainsail's place instead of Fluidd's. A Raspberry Pi printer built from scratch uses `scripts/install.sh` (see [New printer](#new-printer-install-step-by-step)).

### What the installer does
- **Always the newest version:** it first updates its own copy of Fused OS (`git pull`) and restarts itself on the new version. The Python packages are installed or upgraded to their newest versions. After that, OTA updates keep Fused Guard, Fused Cloud and the dashboard current. Use `NO_PULL=1` to install exactly the copy you have.
- **Dashboard:** puts Fused OS where Fluidd (or Mainsail) was, through the printer's existing nginx. The old folder is kept as `<folder>.fused-bak`.
- **Macros:** links the Fused macros into `printer_data/config/fused` and adds `[include fused/fused.cfg]` to `printer.cfg` (backup: `printer.cfg.fused-bak`). Turns on Moonraker's object processing (skip a part works with every slicer) and the print queue. `--no-macros` skips this.
- **Fused Guard + Fused Cloud service**, for whichever start-up system the printer has:

  | Printer | Start-up system | Service |
  |---|---|---|
  | Creality K1 family | BusyBox | `/etc/init.d/S99fused-guard` |
  | Creality K2, Sonic Pad | OpenWrt procd | `/etc/init.d/fused-guard` |
  | QIDI, Sovol, Elegoo, Voron, Pi | systemd | `fused-guard.service` |

  Python packages are installed one at a time where `pip` exists. Ones that can't be installed fall back to the bundled copies. Log: `printer_data/logs/fused-guard.log`.
- **Settings:** fills in `config/fused/guard.conf` for this printer: Moonraker, folders, camera, and which packages to skip on this board.
- **OTA updates:** adds Fused OS to Moonraker's update manager when the printer has `git`. After an update the service restarts itself, also on printers without systemd.
- **Every feature this printer's Klipper accepts, nothing it rejects:** the installer writes the printer's own `config/fused/fused.cfg` with every part of Fused OS and restarts Klipper. Printer makers often ship an older Klipper (Creality K1/K1C, Flashforge) that may reject a part, for example `[exclude_object]` or one macro. When that happens the installer tests the parts one at a time (about 10 s each) and keeps every part that loads, so the phone app, Fused Guard and the rest keep working. Only the rejected parts are left out, each with Klipper's message, in `config/fused/install.json` and in Settings › Fused OS on this printer. After an OTA update, Fused Guard adds new parts the same way. If Klipper doesn't start even without Fused OS, the problem is in `printer.cfg` itself and the installer takes Fused out again.
- **`--remove`** runs the full uninstall (`scripts/uninstall.sh`): Fluidd/Mainsail back, service removed, every Fused line out of the config, settings backed up. `--no-cloud` (experts only) leaves out the service.

### First-time setup: hardware, Z motors and leveling
On every printer the first page is the Fused OS setup, like HelixScreen's setup:
1. **Your hardware.** Fused OS reads `printer.cfg` and lists every fan, heater, temperature sensor and light, including RGB/neopixel strips and several fans of the same kind. It guesses what each one is. You confirm or change it (*fan 1 is the auxiliary fan, fan 2 the exhaust…*) and can give each a name. Every screen, the printer picture and the app use these names. Change them later under Settings › Hardware or on Fused Touch.
2. **Z motors and leveling.** Fused OS counts the Z motors and picks the right leveling:

   | Z motors | Typical printers | Leveling the setup runs |
   |---|---|---|
   | 1 | Creality K1 / K1C, Ender-3 | none needed: the bed mesh does it (`SCREWS_TILT_CALCULATE` if `[screws_tilt_adjust]` is set) |
   | 2 | Creality K2 Plus, dual-Z gantries | `Z_TILT_ADJUST` |
   | 3 | Voron Trident, RatRig V-Core | `Z_TILT_ADJUST` |
   | 4 | Voron 2.4 (flying gantry) | `QUAD_GANTRY_LEVEL` (`Z_TILT_ADJUST` for a 4-screw moving bed) |
   | delta | FLSUN etc. | none (deltas use `DELTA_CALIBRATE`) |

   It also points out config mistakes: `[quad_gantry_level]` on a printer without 4 Z motors, `[z_tilt]` on a single-motor printer, or `z_positions` with the wrong number of lines. When several Z motors have no leveling section, the report includes a `[z_tilt]` / `[quad_gantry_level]` example sized to your bed. Leveling needs a bed probe.
3. **Before you start** checks, then the self-test and calibration run, and the results are saved in one go (printer.cfg is backed up first).

### Printer pictures and real photos
The setup page, Settings › This printer, the dashboard and Fused Touch show a picture of the printer. Fused OS picks it from `printer.cfg`; tap the printer's name (*Change*) to choose from 100+ models by maker. The choice is saved on the printer, so every screen and browser shows the same one.

To use **real photos** (your own, or ones whose owner allows sharing; they are published with Fused OS):
```bash
pip install rembg onnxruntime pillow
python3 scripts/add_printer_photo.py --list                                    # printer ids
python3 scripts/add_printer_photo.py k1c.jpg --id creality_k1c --source "Photo: PHEONIXLOGOS 3D"
python3 scripts/add_printer_photo.py --dir ~/printer-photos --source "..."     # files named <id>.jpg
```
The script removes the background, trims and scales the photo, saves it as WebP and registers it. Sources are listed in `dashboard/printers/PHOTOS.md`. Photos replace the HelixScreen renders for those printers; printers can also be added with `--name` and `--maker`.

### Helper device: AI for printers whose board is too small
On a Raspberry Pi (2 GB+), mini PC or old laptop running Debian, Ubuntu or Raspberry Pi OS, on the same network as the printer:
```bash
git clone https://github.com/fusedshaped3d/fusedshapedklipper_os.git ~/fused-os
~/fused-os/scripts/install_helper.sh --printer 192.168.1.50          # the printer's IP or name
~/fused-os/scripts/install_helper.sh --printer 192.168.1.50 --kiosk  # also show Fused Touch on this device's screen
```
This runs Fused Guard with the camera AI against the printer's Moonraker, serves the dashboard on port 80 and updates itself every night. If the printer already runs Fused Cloud (from the installer above), the helper notices and adds only the camera AI, so the phone app stays paired with the printer (`link = false` in `~/fused-helper/guard.conf`).

- **Print from a layer:** the helper downloads the G-code from the printer, builds the new file and uploads it back before starting.
- **Fused Revive:** restarts Klipper through Moonraker.

Remove with `sh ~/fused-os/scripts/uninstall.sh` (see [Uninstall](#uninstall-remove-fused-os-from-any-printer)).

### What does not work on these printers yet
- **Fused Touch on Creality's or Snapmaker's own built-in screen.** These screens are driven by small native programs, not a browser. The printer keeps its own screen; use the dashboard, the app, or Fused Touch on a phone or tablet (`http://<printer-ip>:4408/?touch=1`).
- **Power-loss recovery** depends on the printer's Klipper and board. It works when the Fused macros load; otherwise Creality's own power-loss feature stays as it was.

## Camera setup (one command)

Finds your camera and sets up crowsnest, Moonraker's webcam, and Fused Guard's camera address. It then restarts them:
```sh
~/fused-os/scripts/camera_setup.sh                # detect and set up
~/fused-os/scripts/camera_setup.sh --noir         # picture pink/purple: NoIR or wide-angle ribbon camera
~/fused-os/scripts/camera_setup.sh --rotate 180   # upside down
~/fused-os/scripts/camera_setup.sh --status       # what was found and how it is set up
~/fused-os/scripts/camera_setup.sh --undo         # put crowsnest.conf back
```
- A ribbon camera uses crowsnest's camera-streamer at the sensor's full-view resolution (IMX219: 1640×1232, so a 130° lens isn't cropped).
- A USB webcam uses ustreamer.
- Both run at 15 fps at most. The old `crowsnest.conf` is kept as `crowsnest.conf.fused-bak`.

## Reliability pack (Raspberry Pi)

One command makes the printer's Pi sturdier:
```sh
~/fused-os/scripts/reliability.sh            # turn on, then: sudo reboot
~/fused-os/scripts/reliability.sh --status   # what is on
~/fused-os/scripts/reliability.sh --remove   # undo everything
```
| Part | What it does |
|---|---|
| watchdog | The Pi's hardware watchdog reboots it by itself if it ever freezes |
| zram | Compressed swap in RAM instead of a swap file on the SD card: less wear |
| logs | System logs limited to 64 MB and written every 5 minutes |
| cpu | Klipper gets its own CPU core and higher priority; camera, AI and web use the other cores (4-core boards) |
| fsck | The file system repairs itself at boot after a power cut |
| noatime | Reading a file no longer writes to the SD card |

Skip a part with `NO_WATCHDOG=1`, `NO_ZRAM=1`, `NO_LOGS=1`, `NO_CPU=1`, `NO_FSCK=1` or `NO_NOATIME=1`. A fully read-only system is not used on purpose, because Klipper and Fused OS must be able to save your settings.

## Uninstall: remove Fused OS from any printer
One script removes everything Fused OS added, on every kind of machine. Fluidd/Mainsail come back at the same address, and Klipper keeps working with your own `printer.cfg` (calibration values Klipper saved stay).

| Machine | Command (run on that machine, over SSH) |
|---|---|
| Raspberry Pi / Debian printers (Voron, RatRig, Sovol, QIDI, Elegoo, own builds) | `sh ~/fused-os/scripts/uninstall.sh` |
| Creality K1 / K1C / K1 Max / Ender-3 V3 KE | `sh /usr/data/fused-os/scripts/uninstall.sh` |
| Creality K2 / K2 Plus / K2 Pro | `sh /mnt/UDISK/fused-os/scripts/uninstall.sh` |
| Snapmaker, Flashforge and other Klipper printers | `sh <Fused OS folder>/scripts/uninstall.sh` |
| Helper device (Pi / PC next to the printer) | `sh ~/fused-os/scripts/uninstall.sh` |

Add `--purge` to also delete the Fused OS folder, its Python environments, the saved settings backup, and Entware if Fused OS installed it. Add `-y` to skip the question. For example, to remove everything from a K1C:
```sh
sh /usr/data/fused-os/scripts/uninstall.sh --purge -y
```

What it removes:
- **Services:** fused-guard (systemd, OpenWrt procd or BusyBox), Fused Touch, the helper's update timer, and the sudo rules for Fused Revive.
- **Web:** the Fused OS dashboard. Fluidd/Mainsail come back: Creality's web folders from their `.fused-bak` backup, and on a Pi the nginx site is removed and Mainsail/Fluidd go back to their old port.
- **Config:** only Fused's own `[include fused/...]` lines in `printer.cfg` and `moonraker.conf`, and `config/fused`. Your Fused settings (hardware names, phone pairing, history, install report) are first copied to `printer_data/fused-backup-<date>`, so a later reinstall can use them. `--purge` deletes them.
- **Extras:** the Fused boot animation (normal boot text again) and Fused's Python environment.
- **Entware:** removed with `--purge` only if Fused OS installed it for the camera AI. An Entware that the Creality Helper Script or you installed is never touched.

Then Moonraker and Klipper restart. Moonraker settings that Fused turned on (`enable_object_processing`, `[job_queue]`) stay, because they're harmless and other interfaces use them too. To get Fused OS back later, run the same install command again. The older removal options (`install_klipper_device.sh --remove`, `install_helper.sh --remove`, `kiosk.sh --remove` for Fused Touch only, `bootsplash.sh --remove` for the boot animation only) still work; the first now runs this full uninstall.

## Fused Touch: the printer's touchscreen

**Fused Touch is optional**, like KlipperScreen: install it only if the printer has a screen you want to use (`install.sh --kiosk`, `kiosk.sh`, or `install_klipper_device.sh --touch`). Fused OS and Fused Cloud work without it.

Fused Touch replaces KlipperScreen and HelixScreen. It is a full-screen, finger-first screen built into Fused OS, so it runs on the same printer connection as the dashboard and the FusedCloud app. It shares their print setup, layer-range printing, Fused Guard, Revive, tool data, alerts and phone pairing.

**Any screen, any orientation.** Every size is worked out from the screen itself. The shorter usable side sets one unit, and every button, text and gap is a multiple of it. Landscape screens get a side bar; portrait screens get a bottom bar. Tested at 480×272, 480×800, 800×480, 1024×600, 1280×720, 720×1280 and 1920×1080. Buttons never go below about 5.5 units (about 9 mm). No keyboard is needed: everything uses steppers, presets and lists.

**Buttons follow your printer.** Fused Touch reads Klipper's objects and macros. A button appears only when the hardware or macro behind it exists:

| Shown when the printer has | Feature |
|---|---|
| more than one extruder / `[toolchanger]` | Tools page (T0–T7 with spool colour, material, temperature, pick up) |
| `[quad_gantry_level]`, `[z_tilt]`, `[bed_mesh]`, `[screws_tilt_adjust]`, a probe, `[resonance_tester]` | matching entries in Calibrate |
| `[exclude_object]` with 2+ parts | Skip a part, on a tappable map of the plate |
| `LOAD_FILAMENT` / `UNLOAD_FILAMENT` macros | Load and Unload buttons |
| `[firmware_retraction]` | Retraction in Tune |
| LEDs or light pins, `[power]` devices in Moonraker | Light and power cards |
| fans, heaters, a chamber sensor, filament sensors | their cards, chips and warnings |
| a camera | live view while printing (otherwise the model picture) |
| Happy Hare `[mmu]` (ERCF, Tradrack, 3MS, Night Owl, ViViD…) or AFC `[AFC]` (Box Turtle, Night Owl, QuattroBox…) | Filament unit: gate/lane grid, load, eject, select, check, unload, home/prep, recover/resume, material and colour per gate |
| Spoolman in moonraker.conf | Spools with weight left, spool in use, New spool wizard, spool per gate |
| Fused Link | FusedCloud app pairing with QR code |
| your own macros | Macros list |

**Pages**
- **Home:** while printing, camera or model with a progress ring, layer, time left, finish time and filament used. It also has Pause/Stop, speed modes (Silent 50 %, Normal, Sport 150 %, Ludicrous 170 %), Tune and Skip a part. When idle: Print a file, Home, Preheat, Load filament, Calibrate, Light, Camera, Phone app and recent files.
- **Print:** thumbnails, newest first, plus history. Tapping a file opens the full-screen print setup, with filament check, whole print, continue on the part, print a section, speed, Guard and the "plate is clean" check.
- **Control:** temperatures (±1/±10, Off, material presets), move (jog with steps of 0.1–50 mm, home, motors off, live Z offset), fans, lights and power devices.
- **Tools / Filament:** the multi-colour unit, if there is one: every gate with colour, material, tool and grams left. Tap a gate to load, eject, select, check, change its material or colour, or pick its spool. Below that: Spoolman's spool in use, every tool, load/unload and filament sensors. On a single-extruder printer this tab is called Filament.
- **Spoolman (More › Spoolman):** all spools with what is left, and the spool in use. **New spool** needs no keyboard: pick the material, colour and size and it is added to Spoolman. The filament type is reused if it exists. Picking a spool for a gate also sets the gate's material and colour.
- **Live graph:** Control › Temperature shows the last minutes of every heater that is on, with dashed targets. The same graph appears in the setup wizard while PID tuning runs.
- **Setup wizard:** shown on first start (and More › Setup):
  - welcome and text size
  - what was found in printer.cfg (tools, probe, QGL/Z tilt, mesh, input shaper, MMU, Spoolman, camera, lights, fans, sensors)
  - self-test
  - calibrations in the right order (home, QGL/Z tilt, nozzle and bed PID, mesh, input shaper)
  - phone pairing
- **More:**
  - FusedCloud app (QR pairing, printer ID, status, paired phones)
  - Calibrate, Print history and Macros
  - Software update (OTA)
  - AI Guard, Self-test and Maintenance
  - Full Fused OS
  - Restart firmware
  - Screen settings: size, sleep, camera or model picture
- **Always:** the STOP button (emergency stop, with confirmation) and a screen lock (hold to unlock) are on every page. A full-screen error page with Restart firmware appears when Klipper stops. The screen sleeps (black) after the set time; the first tap only wakes it.

### Install on the printer

1. Connect the screen.
   - **HDMI:** plug it in.
   - **DSI:** official 7" and similar screens work out of the box on Raspberry Pi OS Bookworm. For others, add the panel's overlay to `/boot/firmware/config.txt` as the maker says (for example `dtoverlay=vc4-kms-dsi-7inch`) and reboot.
   - **SPI (3.5" etc.):** use a DRM driver (`panel-mipi-dbi` or the maker's KMS driver), not the old fbtft framebuffer.
2. Install Fused OS as above, then turn the screen on. Either:
   ```bash
   ~/fused-os/scripts/install.sh --kiosk     # during install
   ~/fused-os/scripts/kiosk.sh               # or any time later
   ```
   This installs `cage` (a minimal Wayland kiosk), Chromium and `wlr-randr`, turns off KlipperScreen/HelixScreen if present, and starts `fused-touch.service` at boot.
3. If the screen is mounted sideways or upside down:
   ```bash
   ~/fused-os/scripts/kiosk.sh --rotate 90           # 0, 90, 180, 270; the touch input turns with it
   ~/fused-os/scripts/kiosk.sh --output HDMI-A-1     # only if several displays are connected
   ```
   The layout switches between landscape and portrait by itself.
4. Check it with `~/fused-os/scripts/kiosk.sh --status`. To go back, run `kiosk.sh --remove`, then re-enable KlipperScreen if you want it.

`kiosk.sh` also installs the Fused boot animation (Plymouth), so the printer shows the Fused logo instead of Linux boot text from power-on until the touchscreen appears. To keep the boot text, use `kiosk.sh --no-splash`; to undo it, run `bootsplash.sh --remove`. To preview it on the screen, run `bootsplash.sh --preview`.

Settings are kept in `/etc/default/fused-touch`, so updates never reset them. Any phone, tablet or browser can also open `http://fused.local/?touch=1`. The dashboard has a switch under Settings › Touchscreen mode.

### Updates (OTA)
The screen is part of Fused OS, so **More › Software update** (or the dashboard's Updates page, or the phone app) updates the screen along with everything else. After an update the screen notices the new version within two minutes and restarts itself, but only when no print is running. Until then, More shows "Screen x.y ready".

### Printer pictures
The printer images in `dashboard/printers/` (and their marker positions and identification rules) come from [HelixScreen](https://github.com/prestonbrown/helixscreen) and are distributed under GPL-3.0 as separate files; see `dashboard/printers/README.md`. Printer names and product imagery belong to their makers.

### Compared with HelixScreen
Fused Touch covers HelixScreen's everyday features: an adaptive layout for any resolution and rotation; motion, temperature presets, fans, speed, flow and Z offset; exclude objects with a plate map; bed mesh, QGL, Z tilt, screws, input shaper and PID calibration; firmware retraction; power devices; LEDs; print history; thumbnails; screen sleep; in-app updates; and toolchangers. The full dashboard (**More › Full Fused OS**) adds the 3D bed mesh, temperature graphs, belt tuning, timelapse settings, console and spool data. Since v0.21 it also has Happy Hare and AFC filament units, Spoolman with a spool wizard, live temperature graphs and a first-run setup wizard. Not in Fused Touch yet: Anycubic ACE and Creality CFS units, 3D G-code preview on the screen, a drag-and-drop widget dashboard, Bluetooth label printers, sound alerts, and languages other than English.

## Phone app: install, pair, use

**Install (Android).** On the phone, download [Fused-app.apk](https://github.com/fusedshaped3d/fusedshapedklipper_os/releases/download/app-latest/Fused-app.apk), open it and allow *Install unknown apps* when Android asks. iPhone and other phones: open the printer's relay page in the browser and use *Add to Home Screen* (works as a web app; notifications only while it is open).

**Pair with a printer.**
1. On the printer dashboard, open **Connect phone**. A QR code appears.
2. In the app, tap **+** and scan the code (or paste the pairing link).
3. Done. Up to 3 phones per printer; the first one is the owner, others can be set to watch-only.

No accounts, keys, router settings or port forwarding are needed: the app connects through the built-in Fused relay with end-to-end encryption, on Wi-Fi or mobile data, anywhere in the world.

**Using the app** (bottom bar):

| Tab | What you can do |
|---|---|
| **Live** | Live camera (adapts to your connection), progress, layer, time left, temperatures, pause / resume / cancel, exclude objects, detected hardware (multi-colour system, extra nozzles, fans, filament sensors) |
| **Files** | Browse and search G-code with thumbnails, start a print, upload G-code from the phone (up to 12 MB), upload & print, print queue |
| **Control** | Temperatures and material presets, filament type picker, jog X/Y/Z and home, Z-offset babystep, extrude / retract, load / unload / change filament, speed, flow and fans, lights, toolchanger and spools, filament dryer, power plugs, power-loss recovery, timelapse, emergency stop |
| **AI & Calib** | AI Guard on/off and per-check settings, alerts and false-alarm feedback, full calibration session, input shaper, belts, PID, mesh, console with history and macros |
| **History** | Past prints, time and filament used |
| **System** | Host info, services, updates, restart Klipper / Moonraker / firmware |

**Status tag** on each printer: *Printing, Heating, Hot, Busy, Idle, Paused, Finished, Failed, Error, Offline*. When a printer is switched off it shows **Offline** and its controls lock; when it comes back it reconnects and unlocks by itself.

**Notifications**: print started / finished / failed / paused, AI Guard alerts and hardware faults arrive even with the app closed (Android). Change them in the app's notification settings.

**App updates**: when a new version is out, the app shows **Update now** on the home screen. Tap it, then tap *Install* in Android's screen. Printers and settings are kept. (If you installed a test build from before v0.17, uninstall it once; after that every update installs in place.)

## Multi-colour units (MMU / AFC)

Fused OS recognises the unit by itself and shows it in the dashboard (**Filament & colours**) and in the app (**Control** and **Live**):

| Software | Units | What you can do |
|---|---|---|
| **Happy Hare** (`[mmu]`) | ERCF, Tradrack, EMU, BTT ViViD, Night Owl, QuattroBox, Angry Beaver, 3MS, KMS, Box Turtle and other Happy Hare units (name read from `mmu_machine`) | Gate grid with colour, material and tool, load / select / eject / check / preload a gate, edit material, colour, name, temperature, Spoolman ID, availability, tool → gate map, home, unload, check all gates, unlock / recover / resume after an MMU pause |
| **AFC** (`[AFC]`) | Box Turtle, Night Owl, QuattroBox, ViViD and other AFC units | Lane grid with colour, material, weight and tool, load (CHANGE_TOOL) / eject (LANE_UNLOAD) a lane, edit material, colour, weight, Spoolman ID, tool map, prep lanes, unload tool, resume after an AFC error |

Errors from the unit pop up with their own codes (MM-101 … MM-108). From the phone, MMU commands go through the same encrypted link and owner-only permissions as every other control.

## Slicer setup

- Turn on **Label objects** (exclude object works for every slicer; the installer turns on Moonraker's object processing).
- After-layer-change G-code: `_FUSED_PLR_SAVE LAYER={layer_num} Z={layer_z}` (power-loss recovery).
- End of `PRINT_END` and `CANCEL_PRINT`: `FUSED_PLR_CLEAR`.
- Optional (skipped-step check): `FUSED_STEP_REF` right after `G28` in `PRINT_START`, and `FUSED_STEP_CHECK` before `M84` in `PRINT_END`.

## Troubleshooting

| Problem | What to do |
|---|---|
| "MCU shutdown" / "Klipper error" | Fused Revive restarts the firmware, then Klipper and Moonraker automatically within ~10 s. If it gives up (more than 6 times in an hour), there is a real hardware fault: check wiring, the thermistor and the USB cable. |
| Printer shows Offline in the app | Check the printer is on and has internet. It reconnects by itself; pull down / reopen the app to retry at once. |
| Camera black in the app | Check the camera works in the dashboard (Crowsnest). The app uses the first camera in Moonraker. |
| Touchscreen goes black when a ribbon camera is connected (Pi 4) | Both auto-detect over the same connection at boot. In `/boot/firmware/config.txt` set `camera_auto_detect=0` and `display_auto_detect=0`, then add `dtoverlay=vc4-kms-dsi-7inch` and `dtoverlay=imx219` (your sensor) and reboot. Ribbon cameras need crowsnest `mode: camera-streamer`. |
| Power cut during a print | Power on, open Control → **Power-loss Recovery** → *Resume print*. Make sure the part is still stuck to the bed. |
| App update says "Allow install unknown apps" | Allow it for Fused once in Android settings, go back and tap Update now again. |
| Update shows version 0.0.0 on the printer | The repository needs a release tag for the version (for example `v0.17.0`). |

---

In `fused_led.cfg`, set `variable_led`, `variable_count` and `variable_idle_leds` to match your LEDs. You can also change them from the Lights page.

## Dashboard across All Platforms (Desktop, Tablet, Kiosk & Mobile)

Fused OS adapts automatically to every screen size: 2/3-column **Desktop**, **Tablet** icon rail (`761–1180 px`), dedicated **Touchscreen Kiosk** (`#kiosk`, `scripts/kiosk.sh`), and **Mobile** bottom navigation bar.

| Desktop Dashboard (Widescreen) | Tablet Icon-Rail Layout (`761–1180 px`) |
|---|---|
| ![Fused OS Real Dashboard UI (Demo 8-Tool Toolchanger)](docs/images/real-dashboard-ui.png) | ![Fused OS Tablet Dashboard](docs/images/real-dashboard-tablet.png) |

| Touchscreen Kiosk (`#kiosk` 800×480) | Mobile Dashboard (Phone & Bottom Bar) |
|---|---|
| ![Fused OS Kiosk Touchscreen](docs/images/real-dashboard-kiosk.png) | ![Fused OS Mobile Dashboard UI](docs/images/real-dashboard-mobile.png) |

Dark **Nova** futuristic app bar with Upload & print, emergency stop, and a power menu (firmware restart, Klipper / Moonraker restart, reboot, shutdown). A grouped side drawer (**Print**, **Tools & material**, **Camera & AI**, **Calibration**, **Machine & care**, **System**) collapses to an icon rail on tablets (761–1180 px) and becomes a slide-out menu on phones.

The dashboard is two columns of collapsible panels. Use **Edit layout** to move, swap or hide panels; the layout is saved on each device.

| Panel | What it does |
|---|---|
| Status | Job thumbnail, progress, speed, flow, filament, layer, time left and ETA, pause/resume/cancel, Guard and recovery status, recent files when idle |
| Printer | Live drawing of the toolchanger, or your own photo |
| Tools | Tool strip with temperatures and filament colours; tap to change tool |
| Toolhead | X/Y/Z position, jog cross with step sizes, homing (warns on unhomed axes), QGL / Z-tilt / mesh, Z-offset babystep and save, speed and flow factors |
| Extruder | Tool select, extrude/retract with length and speed, cold-extrude lock, load/unload macros |
| Temperatures | Table of every heater, thermostat fan and sensor with targets, presets, and a 10-minute graph (tap a colour dot to show or hide a line) |
| Miscellaneous | Fans, output pins (PWM slider or on/off), LEDs, filament sensors, status lighting, LED effects |
| Macros, Console, Webcam | As in Mainsail |

### New in v0.4

- **AI Guard v2** (`guard/fused_guard.py`). Each check can be switched on or off and set to pause or notify. There's an alert history, plus reference and last-alert photos.
  - **Camera checks:**
    - spaghetti and blobs
    - **build plate moved or missing** (phase correlation against an empty-plate photo)
    - **foreign objects or old prints** on the plate before printing
    - **first layer missing**
    - **detached part or air printing** (print area stops changing)
    - experimental **layer shift**
  - **Sensor checks:** stalled fans (tachometer), weak or runaway heaters, TMC over-temperature, host/MCU/chamber limits, filament runout.
  - Add `FUSED_GUARD_PREFLIGHT` to PRINT_START so every print begins with a plate check, and capture the empty plate once with `FUSED_GUARD_REFERENCE`.
- **Resonance lab:** `guard/fused_analysis.py` reads Klipper's CSV files from /tmp and writes summaries to `config/fused/analysis/`. The dashboard draws:
  - frequency response per axis, with every shaper curve and the peaks marked
  - a **CoreXY belt-tension comparison** (`FUSED_BELT_TEST`): similarity %, peak difference and which belt to adjust
  - a **motor vibration vs speed sweep** (`FUSED_VIBRATION_SWEEP AXIS=X`): speeds to avoid and the quietest speeds
- **Filament & colours:** a multi-colour unit page for Happy Hare (ERCF, Tradrack and similar).

  ![Filament & Colours](docs/images/real-page-filament.png)
  - 3D spool lanes with colour, material, status and Spoolman weight, and a live filament-path diagram
  - load, unload, eject, check and select per lane, plus a tool-to-lane map and endless spool
  - **colour matching before a multi-colour print** (picks the closest lane by colour and material)
- **Sensors & Assist:**
  - every sensor in one view: heaters, humidity and pressure, filament width, door switches, fan RPM, driver temps, MCU load, host load, Moonraker sensors, power devices
  - a **Fused Assist health score** with rule-based diagnosis and one-tap fixes
- **Tuning & test prints:**
  - in-browser G-code generators with 3D preview and upload: pressure-advance lines, flow squares, temperature tower, max volumetric flow, retraction towers, XY skew square
  - result calculators for each test
  - live pressure advance per extruder and firmware retraction
  - extruder rotation-distance calculator that can write printer.cfg
  - skew correction
- **Look:**
  - themes: Graphite, Midnight, OLED black, Carbon, Light; compact density, text size, reduce-motion switch
  - 3-column dashboard on wide screens
  - phone bottom bar, phone-landscape icon rail, safe areas for notched phones
  - panel and page animations
  - a rotatable **3D printer model** whose part grows with the print and whose docked tools show their filament colour

### New in v0.3

- **3D preview:** a G-code viewer that runs in a background thread.

  ![3D G-code Preview](docs/images/real-page-preview.png)
  - Colour by tool, feature or height; layer slider; top, front, side and 3D views.
  - During a print it greys out the part not printed yet, follows the nozzle, and shows excluded objects in red.
  - The Status panel can show the same live 3D model instead of the thumbnail.
- **Thumbnail progress:** the job thumbnail fills with colour from the bottom as the print advances, with a glowing line at the current height.
- **File details:** tap any file to see:
  - thumbnail and 3D model
  - slicer, time, filament length and weight
  - filament types and names, layer height and count, object height, nozzle, first-layer temperatures
  - tool-change count, and the tools used with their filament colours
  - Print, Preheat and Delete buttons
- **Lights page:**
  - live status-bar strip
  - printing mode (progress bar in tool colour, tool colour, or white) and brightness
  - state previews
  - **turn lights off after idle** (30 s to 1 h, per light), with automatic wake-up
- **Calibration page:**
  - Z offset values (live, probe, endstop, pending), with a paper-test helper for PROBE_CALIBRATE and Z_ENDSTOP_CALIBRATE
  - probe accuracy history with standard deviation ratings
  - quad gantry level and Z tilt: range against tolerance, and corrections per motor
  - bed-screw tramming with turn amounts
  - toolchanger tool offsets, PID tuning
  - a "results waiting for SAVE_CONFIG" banner
- **Height map page:** 3D mesh surface, value grid, flatness statistics, adaptive meshing, and profile load, save and remove.
- **Input shaper & motors page:**
  - current shaper values; accelerometer check and noise test
  - calibration results per axis, comparing vibration, smoothing and max acceleration, with one-tap Use
  - setting the shaper by hand
  - kinematics and live speed/acceleration limits with Apply and Reset
  - stepper resolution
  - TMC drivers: StealthChop or SpreadCycle per motor, run current, temperature and fault flags
  - Silent / Balanced / Performance noise presets, and autotune buttons when installed
- **App bar:** a thin progress line, percentage, layer and ETA, a lights-off chip, and progress in the browser tab title.

Pages: Tools, Webcam & Guard, Console, G-code files (thumbnails, search, print, delete, upload), History (totals and jobs), Objects, Recovery, Updates, Machine (system stats and a config file editor with Save & restart), Settings (connection, accent colour, printer photo, e-stop confirm, layout reset).

## How the dashboard builds itself

When it starts, the dashboard reads Moonraker's `printer.objects.list` and sorts every object it finds:

| Klipper object | Dashboard |
|---|---|
| `extruder`, `extruder1…N`, `toolchanger` | Tools page, one card per tool, active tool tracking |
| `heater_bed`, `heater_generic` | Temperatures |
| `fan`, `fan_generic`, `temperature_fan` | Fans with controls |
| `heater_fan`, `controller_fan` | Fans, read-only (automatic) |
| `neopixel`, `dotstar`, `led`, `pca9533/9632`, `led_effect` | Lights, colour, white channel, effects |
| `temperature_sensor` | Sensors chips + Guard health checks |
| `filament_switch/motion_sensor` | Guard sensor checks |
| `exclude_object` | Objects plate map |
| `gcode_macro *` (not starting with `_`) | Console macro buttons |

If you add a fan or tool in printer.cfg, it appears in the dashboard after a Klipper restart, with no dashboard change.

## Fused Guard (v4 Vision & Predictive Health)

`guard/fused_guard.py` runs continuously on the printer's host, combining **camera vision**, **learned machine behaviour**, **1 Hz heater/motor fault watch**, and **multi-channel notifications** across the dashboard and Fused Phone App:

1. **AI Guard v4 Camera Vision (`guard/fused_vision.py`):**
   - **Frame quality grading:** Checks brightness (`dark_level`), focus/sharpness (`blur_ratio`), and frozen camera feeds before scoring so bad frames never trigger false alarms.
   - **192-zone learned background & toolhead masking:** Splits the bed into 192 regions that learn their normal appearance, masks out the moving toolhead from its live Klipper coordinates, and requires an anomaly to persist across `3 of 5` frames (`persist_need` / `persist_window`).
   - **Multi-cue checks:** Detects spaghetti/blobs (high-entropy tangled edges vs straight printed walls), moved/missing build plate (FFT phase correlation), wrong plate type, foreign objects before print start (`FUSED_GUARD_PREFLIGHT`), missing first layer, detached/air printing, and purge-chute fill.
2. **Machine Behaviour & 1 Hz Fault Watch (`guard/fused_behaviour.py`, `guard/fused_watch.py`):**
   - Learns normal fan RPMs, heater hold power, and electronics temperatures per operating state, flagging drifting fans, missing heater socks, partial clogs, loose cartridges, stuck MOSFETs, and TMC driver faults.
3. **Dashboard Alert Pop-up & One-Tap Feedback:**
   - When a check crosses its threshold, `_FUSED_GUARD_TRIGGER` pauses (or notifies) and opens the **AI Guard Alert** modal on the dashboard with the live snapshot, bounding box, confidence %, and four actions: **Cancel print**, **Watch camera**, **False alarm, resume** (lowers sensitivity slightly for that check and relearns the scene), and **Resume**.
4. **Sensors & Assist (`#sensors`) and Phone App Notifications:**
   - The **Sensors & Assist** panel aggregates every heater, thermistor, humidity/pressure sensor, fan tachometer, and driver temperature into a live health score.
   - Alerts are pushed in real time over **Fused Link** (`guard/fused_link.py`) as in-app toasts, persistent **Alerts** cards, sound/vibration, and encrypted **Firebase Cloud Messaging (FCM)** pushes when the phone app is closed.

| AI Guard & Camera Panel (`#webcam`) | Dashboard Alert Pop-up (`Spaghetti or blob`) |
|---|---|
| ![AI Guard & Camera](docs/images/real-page-guard.png) | ![AI Guard Alert Pop-up](docs/images/real-guard-alert-popup.png) |

| Sensors & Assist Panel (`#sensors`) | Fused Phone App Alert & Toast Notification |
|---|---|
| ![Sensors & Assist](docs/images/real-page-sensors.png) | ![Fused App Guard Alert](docs/images/real-app-guard-alert.png) |

### Algorithms and source files

| Check | Algorithm | File |
|---|---|---|
| Camera geometry | Homography (DLT, solved with SVD) from the 4 bed corners you tap in the dashboard; object footprints projected from `exclude_object` polygons | `guard/fused_guard.py` (`homography`, `Guard.geometry`, `poly_mask`) |
| Spaghetti / blobs | Fine-edge density on a lighting-normalised frame, scored only **outside** the parts' footprint, against a baseline learned in the first layers; EMA smoothing plus N-frame confirmation | `fused_guard.py` (`norm`, `grad`, spaghetti check) |
| Spaghetti (ML, optional) | YOLO11n object detector exported to ONNX, run with onnxruntime on the CPU | `guard/train/train_guard_model.py` (training), `fused_guard.py` (`detector = onnx`) |
| Plate moved / missing | Phase correlation (FFT) of the plate edge against the empty-plate reference; peak position = shift, peak height = match | `fused_guard.py` (`shift`) |
| Wrong plate type | Best match against `guard_ref_<plate>.jpg` references | `fused_guard.py` (`plate_type`) |
| Foreign object | Gradient-difference against the aligned reference inside the bed mask (ignores lighting changes) | `fused_guard.py` (`gchanged`) |
| First layer / detached | Change in the print area at layer 2 and every 10 layers | `fused_guard.py` |
| Air printing / clog | Heater-power drop below the learned extrusion load while E moves | `fused_guard.py` (`extrusion`) |
| Purge chute | Fill change in a set ROI | `fused_guard.py` |
| Door, fans, heaters, drivers | Door switch, fan tachometers, heater power vs temperature trend, TMC flags | `fused_guard.py` |
| Nozzle centre (tool offsets) | Gradient-direction voting over a radius range (Hough-style), sub-pixel centroid, 2x2 camera matrix from 0.5 mm moves | `guard/fused_tools.py` (`nozzle_center`, `toolcal`) |
| Pressure advance scan | Homography resampling of the plate, integrated-contrast line width, error at speed changes | `fused_tools.py` (`pa_scan`) |
| Heater faults | Online thermal model (RLS), frozen healthy reference, rule set above | `guard/fused_watch.py` (`HeaterModel`, `Watch.heater`) |
| Motor faults | TMC flag persistence, StallGuard load, step-counter comparison after re-homing | `fused_watch.py` (`Watch.driver`, `Watch.stepcheck`) |
| Wear prediction | Median/MAD baseline, robust z, CUSUM, Theil-Sen + Mann-Kendall forecast, Mahalanobis | `guard/fused_health.py` (`analyse`, `mahalanobis_components`) |
| Resonance, belts, vibration | Welch PSD peaks, belt-path cosine similarity, RMS vs speed | `guard/fused_analysis.py` |

### Accuracy, honestly

The camera checks have been tested on synthetic images only (no false alarm on a 1.4x brightness change; spaghetti score 0 while a part grows, 0.4-0.7 once spaghetti appears). Before trusting auto-pause:
1. mark the bed corners and save a reference per plate;
2. run 5-10 prints with every camera check on **notify** and watch the scores;
3. tune the thresholds in `guard.conf`;
4. for the best spaghetti accuracy, train the YOLO model with `train_guard_model.py` on a public dataset plus 100-300 photos from your own camera, then set `detector = onnx`.

## Fused Cloud Panel & Fused Link (`app/` & `relay/`)

![Fused Cloud Panel on Cloudflare Workers](docs/images/fused-cloud-panel.jpg)

**Fused Cloud Panel** is the hosted control & relay endpoint powered by Cloudflare Workers (`relay/cloudflare/`) and the installable **Fused Phone App** (`app/`), letting you monitor and control your Klipper printers from anywhere with zero port forwarding and end-to-end encryption:

- **Fused Cloud Panel / Relay URL:** [`https://fused-relay.vignesh.workers.dev`](https://fused-relay.vignesh.workers.dev) (WebSocket relay: `wss://fused-relay.vignesh.workers.dev`)
- **Zero-knowledge E2E encryption:** Printers and phones authenticate with Ed25519 keys and exchange sealed NaCl boxes (`tweetnacl` + `ed2curve` in the browser, `PyNaCl` on the printer). The relay only forwards ciphertext—it cannot read printer status, camera snapshots, or commands.
- **Instant QR pairing:** Point `link_relay` in `~/printer_data/config/fused/guard.conf` to your relay and restart `fused-guard`. Scanning the **Connect phone** QR code with any phone camera opens the Fused Cloud Panel / app and pairs automatically (up to 3 phones per printer, Owner/Viewer roles).
- **Deploy your own on Cloudflare (free plan, no card, no domain):**
  ```bash
  cd relay/cloudflare
  npm install
  npx wrangler login
  npx wrangler deploy
  ```
  See [relay/cloudflare/README.md](relay/cloudflare/README.md) for optional Firebase push notifications (`FCM_SERVICE_ACCOUNT`) and free-plan limits, or [relay/README.md](relay/README.md) to self-host with Docker + Caddy on Oracle Cloud Always Free.

### Connection Process: Real OS & App Screens (Step by Step)

![Fused Link Connection Steps — Fused OS to Fused App](docs/images/fused-link-connection-steps.gif)

1. **On Fused OS (`#link` — Connect phone):** Open **System → Connect phone**, click **Show pairing code** to generate a one-time signed QR code (valid for 10 minutes), and verify **Online from anywhere** (via `link_relay` in `guard.conf`).
2. **On the Fused Phone App (`app/`):** Enter your phone's name (shown on the printer) and tap **Add printer**.
3. **Scan QR or paste link:** Scan the printer's QR code with your phone camera (or paste the `fused://pair?...` link). End-to-end NaCl keys are exchanged automatically.
4. **Fleet & alerts:** View every paired printer's live state, progress ring, temperatures, and AI Guard / print alerts from anywhere.
5. **Access & control:** Open any printer for live camera snapshots, nozzle/bed temperature targets, Pause / Resume / Cancel, Heaters off, and Emergency stop (Owner role; Viewer role watches only).

| 1. Fused OS (`#link`) | 2. App: Name & Add | 3. App: Scan QR |
|---|---|---|
| ![Fused OS Connect Phone](docs/images/real-page-link.png) | ![Fused App Onboarding](docs/images/real-app-ui.png) | ![Fused App QR Scanner](docs/images/real-app-qr.png) |

| 4. App: Fleet & Alerts | 5. App: Live Control | 6. App: E-Stop Confirm |
|---|---|---|
| ![Fused App Printers & Alerts](docs/images/real-app-printers.png) | ![Fused App Live Control](docs/images/real-app-control.png) | ![Fused App Emergency Stop](docs/images/real-app-estop.png) |

### Print Farm & Multi-Printer Fleet (`#printers`)

![Print Farm Multi-Printer View](docs/images/real-page-printers.png)

## Calibration, Bed Mesh & Printer Movement (`klipper/fused_calib.cfg`)

Fused OS unifies probing, leveling, kinematics, and vibration tuning across the printer's Klipper config (`klipper/fused_calib.cfg`, `guard/fused_analysis.py`, `guard/fused_tools.py`) and the live dashboard/app controls:

- **Z Offset & Leveling (`#calibration`):** Live Z babystepping (`-0.05` / `-0.01` / `+0.01` / `+0.05 mm`) with `Save`, guided `PROBE_CALIBRATE` / `Z_ENDSTOP_CALIBRATE` paper test, probe repeatability (`PROBE_ACCURACY` standard deviation), Quad Gantry Level / Z-tilt motor corrections, bed-screw tramming, and per-tool X/Y/Z offsets (including camera-based `FUSED_TOOL_CAL`).
- **3D Bed Mesh (`#heightmap`):** Interactive 3D height map and numeric grid with flatness range, min/max/std-dev stats, profile load/save/remove, and `FUSED_MESH MODE=adaptive|rapid|full` (plus eddy-probe templates in `klipper/probes/`).
- **Kinematics, Input Shaper & Motor Noise (`#motion`):** Live CoreXY/Cartesian velocity, acceleration, min-cruise-ratio, and square-corner-velocity limits (`Apply` / `Reset`), per-axis `mzv` / `ei` input shaper tuning, and per-driver TMC `StealthChop` vs `SpreadCycle` switches with `Silent` / `Balanced` / `Performance` presets.
- **Resonance Lab (`#resonance`):** Accelerometer (`ADXL345`, `LIS2DW`, etc.) frequency response curves, CoreXY belt-tension similarity (`FUSED_BELT_TEST`), and motor vibration-vs-speed sweeps (`FUSED_VIBRATION_SWEEP`).
- **Printer & App Movement:** Jog X/Y/Z (`0.1`–`100 mm`), home axes, and adjust speed/flow modes (`Silent 50%`, `Normal 100%`, `Sport 150%`, `Ludicrous 170%`) from the dashboard Toolhead panel, or pause/cancel/emergency-stop remotely from the Fused Phone App.

| Z Offset, Leveling & Tool Offsets (`#calibration`) | 3D Bed Mesh Height Map (`#heightmap`) |
|---|---|
| ![Calibration Page](docs/images/real-page-calib.png) | ![Bed Mesh Page](docs/images/real-page-mesh.png) |

| Input Shaping, Kinematics & TMC Motors (`#motion`) | Resonance Lab & Belt Tension (`#resonance`) |
|---|---|
| ![Input Shaper & Motors](docs/images/real-page-motion.png) | ![Resonance Lab](docs/images/real-page-resonance.png) |

## v0.29.6 - Ribbon cameras (IMX219, IMX708) in the hardware scan
- The hardware scan finds Raspberry Pi ribbon (CSI) cameras through libcamera and suggests the right crowsnest setup (`mode: camera-streamer` with the camera's libcamera path) instead of `ustreamer`, which only works with USB webcams.
- The scan now sees Fused Touch (`fused-touch.service`) and no longer reports the touchscreen as "not used yet".
- Troubleshooting: a DSI touchscreen (BTT PI TFT50, official 7") and a ribbon camera on a Raspberry Pi 4 can stop each other working when both are left to auto-detect. Set both explicitly in `/boot/firmware/config.txt`: `camera_auto_detect=0`, `display_auto_detect=0`, `dtoverlay=vc4-kms-v3d`, `dtoverlay=vc4-kms-dsi-7inch`, `dtoverlay=imx219`.

## v0.29.5 - Boot: only the Fused animation, no boot text
- The boot animation now stays on until Fused Touch draws its first screen, as desktop login screens do. Before, the system closed the animation before Fused Touch started, and the login prompt and boot text showed in between.
- The login prompt is no longer shown on the printer's screen (SSH works as before; `kiosk.sh --remove` or the uninstall brings it back).
- Kernel messages go to a hidden console even when the boot line has no `console=tty1` entry, and early udev messages are silenced too.
- **To get this on a printer that already has Fused Touch:**
  ```sh
  cd ~/fused-os && git pull && ~/fused-os/scripts/kiosk.sh && sudo reboot
  ```

## v0.29.4 - Fix: Moonraker "managed_services ... invalid value 'fused-guard'"
- Newer Moonraker accepts only `klipper`, `moonraker` or the update entry's own name in `managed_services`, and rejects `fused-guard`, which also stops Fused OS updates. The update entry now lists only `klipper`. Fused Guard restarts itself when an update changes `VERSION` (it has done this since v0.28 on every init system), so nothing is lost.
- Printers installed with `install.sh` (Pi) get the fix with the update. Printers installed with `install_klipper_device.sh` keep their own copy of the file, and Fused Guard now rewrites it and restarts Moonraker by itself.
- **Fix it now on a printer showing the warning** (Moonraker can't update Fused OS while the warning is there):
  ```sh
  cd ~/fused-os && git pull && sudo systemctl restart moonraker
  ```
  Creality K1/K1C: `cd /usr/data/fused-os && git pull`, then restart Moonraker from Fluidd/the dashboard (or reboot).

## v0.29.3 - Fused Touch Control: one screen per tab, value pop-ups
- **No scrolling:** Temperature, Move and Fans & power each fit on one screen at every size tested (800×480, 1024×600, 480×800, 1280×720, 480×272), also with 8 tool heads or 16 fans/lights/outputs; tiles go compact when there are many.
- **Temperature:** a tile per heater (active tool marked), the graph sized to the space left, and *Heaters off* / preheat shortcuts.
- **Move:** the jog pad fills its half, with the position (unhomed axes marked), step sizes, Home all / Motors off, and live Z offset while printing or extrude/retract when idle.
- **Fans & power:** compact tiles for fans (the fan icon spins with the speed), lights, outputs and power devices; automatic fans are shown read-only.
- **Value pop-up** for fans, heaters and adjustable outputs: it opens with an animation and has an animated icon (spinning fan, glowing heater), −/+ steps, a slider, presets (PLA/PETG/… or 0–100%) and a tap-to-type keypad. **OK applies and closes; ✕, Cancel or tapping outside closes without changing anything.** Tapping inside a pop-up no longer closes it.

## v0.29.2 - Fused Touch printing screen, rebuilt
- **Progress always on top:** percentage, time left, elapsed, finish time, filament and the next job in the queue; nothing hides behind the buttons any more.
- **Live strip:** speed (mm/s and %), flow (mm³/s and %), acceleration and Z offset. Tap it for Tune.
- **Control tiles:** nozzle, bed and chamber temperature (tap to set), part fan (tap to set) and an on/off switch for each light.
- **Slim button bar:** Pause/Resume, Tune, More, Cancel at a normal size; in portrait the icon sits above the label so nothing is cut off.
- The printer picture with markers is gone from this screen; the left panel shows the camera or the file's picture. Checked on 800×480, 1024×600, 480×800 and 390×844.

## v0.29.1 - Uninstall from any printer
- **`scripts/uninstall.sh`** removes Fused OS from a Raspberry Pi / Debian printer, Creality K1/K1C/K2/K2 Plus, Snapmaker, Flashforge, Sovol, QIDI or a helper device: services for every init system, the dashboard (Fluidd/Mainsail restored, nginx ports back), Fused's config lines, Fused Touch, the boot animation and the Python environment. Settings are backed up first. `--purge` also deletes the folder, the backup and an Entware that Fused installed; `-y` skips the question. Tested on simulated K1 and Raspberry Pi layouts.
- `install_klipper_device.sh --remove` now runs the full uninstall.

## v0.29.0 - Full camera AI on Creality K1/K1C and K2/K2 Plus
- **Fused Guard's camera AI now runs on the printer itself** on boards where pip can't build numpy/Pillow: the installer uses Entware's ready-made Python + numpy + Pillow (installed if missing; MIPS for the K1 family, ARMv7 for the K2 family). It is the same detector code, so the accuracy is the same: identical results on Python 3.14 + numpy 2 (39/40 failures caught, 0/40 false alarms on the synthetic benchmark `tests/guard_eval.py`).
- Fused Cloud passes the full 28-check end-to-end test on Python 3.14 with only the bundled packages.
- Boards with little memory check the camera every 5 s. Packages from Entware are never "upgraded" through pip (no hour-long source builds). A `wget` made from Python lets Entware install on boards that have none (stock K2).
- The same applies to any small-board Klipper printer (Flashforge with a root mod and others); Debian printers keep using pip.

## v0.28.4 - Creality K2 Plus without git, curl or wget
- The installer talks to Moonraker with Python when curl and wget are missing (stock K2/K2 Plus).
- New install/update command for the K2 that downloads with Python.
- Installs without git update themselves from GitHub (`guard/fused_selfupdate.py`): checked every 6 hours, installed only while idle, previous version kept, incomplete downloads rejected (`tests/test_selfupdate.py`).

## v0.28.3 - Setup page on every printer
- The dashboard's first-time setup opens on every printer whose hardware isn't set up yet, also when the printer's Klipper rejected Fused's health macro (some Creality/Flashforge firmware). It then covers your hardware and printer picture, says why the automatic checks can't run there, and ends with *Finish setup*.

## v0.28.2 - Every feature on Creality K1/K1C, Flashforge, Sovol and DIY Klipper printers
- **No more "needs Fused OS 0.11":** on printers whose own Klipper rejected one Fused part, the old installer took all of them out, which also removed the phone app link and Fused Guard status. Now it keeps every part that loads and leaves out only the rejected ones. The four standard sections (`exclude_object`, `pause_resume`, `display_status`, `respond`) have their own files, so each is tested separately.
- After OTA updates, Fused Guard adds new parts on these printers one at a time and takes back any that Klipper rejects (`guard/fused_units.py`, `tests/test_units.py`).
- The dashboard explains why a feature is missing (a rejected part with Klipper's message, macros not loaded, or service not answering) instead of naming a version. New Settings card: *Fused OS on this printer* (version, Fused Cloud, camera AI, parts left out).
- Installer: BusyBox-safe edits of printer.cfg/moonraker.conf; the report `config/fused/install.json`; one command that installs or updates.

## v0.28.1 - Printer picker, still pictures, photo import, always-newest installers
- **Printer picker:** tap the printer's name on the setup page (or Settings › This printer) to choose its model from a photo grid with maker tabs and search. The choice is saved on the printer (`hardware.json`), so every screen shows the same printer.
- The setup picture is now a still image: no scan line, dots or floating.
- **Real photos:** `scripts/add_printer_photo.py` removes the background, trims and registers a printer photo, for one printer or a whole folder; sources go into `dashboard/printers/PHOTOS.md`.
- **Installers always install the newest Fused OS:** `install_klipper_device.sh`, `install_helper.sh` and `install.sh` update themselves first and upgrade Fused Guard's Python packages. The helper's nightly update upgrades them too.

## v0.28.0 - One-script install with Fused Cloud, hardware setup, Z motors and leveling
- **One script installs Fused OS and Fused Cloud on the printer** (`install_klipper_device.sh`): Creality K1/K1C/K2 Plus, Snapmaker U1, Flashforge, QIDI, Sovol, Elegoo and others. It sets up a service for BusyBox (K1), OpenWrt procd (K2) or systemd, and fills in the printer's settings and camera.
- **Works without pip or a compiler:** pure-Python encryption (`guard/fused_nacl.py`, byte-identical to PyNaCl) plus bundled `websockets` and `segno`. Pairing, encryption and QR codes pass the full 28-check end-to-end test this way. Without numpy the camera AI switches itself off and everything else runs.
- The service restarts itself after an OTA update, also without systemd. Fused Revive restarts Moonraker through the printer's own init script on Creality.
- **Fused Touch is optional**, like KlipperScreen (`--touch`).
- **First-time setup, step 1: your hardware.** Every fan, heater, sensor and light (RGB strips, multiple fans) is listed and guessed; you confirm, change and name them. New editor with tabs, role pickers, live values and a fixed Save bar. It's shared by the dashboard, Fused Touch and the printer picture.
- **Z motors and leveling:** 1 Z motor (K1C): no gantry leveling, mesh only; 2–3 (K2 Plus, Trident): Z tilt; 4 (Voron 2.4): quad gantry level; delta: none. Config mistakes are flagged and missing sections come with an example. Same rules in the setup run (`guard/fused_zlevel.py`), the Calibration page and Fused Touch; `tests/test_zlevel.py` checks both copies.
- **New setup page:** the detected printer's real picture with a scanning animation, hardware and Z-motor tiles, numbered steps, and a solid footer. Checked for overflowing or overlapping text from 320×568 phones to 1920×1080 (`tests/hw_setup.py`).
- Fixes: during first-time setup, starting a print opened the print dialog instead of being blocked; the setup results were lost if the page reloaded; a duplicate include in `fused.cfg`.

## v0.27.0 - Creality, Snapmaker and other Klipper printers
- **New `scripts/install_klipper_device.sh`** for all-in-one Klipper printers (Creality K1/K1C/K1 Max/K2/K2 Plus, Ender-3 V3 KE, Sonic Pad, Snapmaker U1 and others):
  - puts the Fused OS dashboard in place of Fluidd or Mainsail, and adds the Fused macros and OTA updates
  - checks that Klipper still starts, and takes the macros out again if not
  - `--remove` restores everything
  - plain POSIX `sh`: works with BusyBox, needs no apt or systemd
- **New `scripts/install_helper.sh`**: a Raspberry Pi or PC runs AI Guard, the FusedCloud app link, Revive, print-from-layer, maintenance and the dashboard for a printer whose own board is too small.
- **Fused Guard remote mode:** when `moonraker` in guard.conf points to another machine, print-from-layer downloads the source file and uploads the result through Moonraker, and Revive restarts Klipper through Moonraker instead of `systemctl`. Revive also uses Moonraker on printers without systemd. New test: `tests/test_remote.py`.
- README: step-by-step install for Creality K1 family, K2 family, Snapmaker U1 and other Klipper printers.

## v0.26.0 - Layout fixes, hardware assignment, cleaner markers
- **No more cut or spilling text** on any screen size. A new test, `tests/touch_layout_audit.py`, opens about 35 screens at six sizes (480×272 to 1280×720, landscape and portrait) and fails if any text leaves its box, a badge covers text, or a box runs off the screen. It reports 0 problems. Fixed:
  - button labels breaking letter by letter ("0.1 mm", "100%", "Normal", "−0.05")
  - list subtitles and badges overlapping
  - a calibration list that could collapse to one letter wide
  - material buttons on narrow temperature cards
  - Hardware options running off the card
- **Hardware assignment** (like HelixScreen's setup steps): More › Hardware lets you choose the bed heater, chamber heater, chamber temperature sensor, part cooling fan, hotend fan, chamber/filter fan, exhaust fan and light. Each is guessed from printer.cfg names and can be changed. It is saved on the printer (`config/fused/touch_roles.json`). The printer picture's chips, Home tiles and the Fans page follow it. Filament sensors can be switched on and off there too.
- **Markers:** chips on the printer picture are ordered top to bottom by where their point is, so leader lines don't cross. The real picture is always used (generic CoreXY or delta when the model isn't recognised); the drawing only when chosen.
- **Notices** on the printer screen show as a small banner at the top centre, never over buttons or STOP.

## v0.25.0 - Print Status screen and real printer pictures
- **Print Status screen** while printing, laid out after HelixScreen's:
  - model card (thumbnail or camera, layer, filament used)
  - printer card: a picture of the printer with live chips on dashed leader lines (light, chamber, part fan, nozzle and bed with heater power and ✓ at target), plus the speed and flow card
  - bottom bar: percent, time left, progress, elapsed time and finish clock, loaded filament, "Up next"
  - buttons: Pause, Tune, More, Cancel
- **Real printer pictures.** 88 printer images (Voron, Creality, QIDI, Anycubic, Sovol, RatRig, Elegoo and more) with marker positions, and the printer-identification rules for 111 models, from HelixScreen (GPL-3.0, see `dashboard/printers/README.md`). The picture is picked automatically from printer.cfg, or chosen under More › Screen › Choose printer.
- **Your own printer photo:** upload it in the dashboard (Settings › Touchscreen › Printer photo), then on the screen tap the nozzle, fan, bed corners, chamber and light once (More › Screen › Use my photo). The chips then sit on your own machine.
- Where there is no picture, a new 3D-style drawing of the printer is used, built from printer.cfg (frame type, tool docks, filament unit).

## v0.24.0 - HelixScreen-style status chips and filament path
- **Heater tiles show state:** red while heating, green at target, amber if a heater drifts during a print, with heater power % in the corner. Tap any one to set it.
- **Live speed and flow tile** while printing (mm/s and mm³/s, from Klipper's motion report).
- **Print overlay:** time elapsed, finish clock, and "Up next" from the job queue.
- **Filament path view** for Happy Hare and AFC units: spools in the box with material, lines merging into the hub and buffer, then the toolhead. The loaded lane is drawn in its colour and animates while loading or unloading. Tap a spool to edit that gate. The selected lane's spool and weight show below.
- Taps are never lost to a live redraw: the screen pauses updating for a moment while a finger is down.

## v0.23.0 - Printer picture, auto-switching, finished screen, calibration screen, animations
- **Live printer picture** (our own drawing, built from printer.cfg): CoreXY, bed-slinger or delta frame, tool docks with spool colours for toolchangers, a filament unit box with its gates. The toolhead moves with the real position, the bed and nozzle glow as they heat, and the part grows with the print. Home switches between Printer, Camera and Model.
- **Print start jumps to Home**, wherever it was started (this screen, the dashboard or the phone app).
- **Print finished / failed / cancelled screen**: picture, time, filament and layer, with Print again and Plate is clear.
- **Calibration screen** for every calibration started from the screen: animated, shows the current step, time and live printer messages, a live graph during PID, and "See the bed map" after a mesh. Emergency stop is always there.
- Page transitions, pop-up sheets and button presses are animated (turned off when the system asks for reduced motion).

## v0.22.0 - Bambu-style Home, keypad, boot animation
- **Bambu Lab-style Home** on Fused Touch:
  - large camera (or model) with the print name, progress, layer and time left on top of it
  - big tiles for nozzle, bed, chamber, part fan, light and speed (or Home)
  - Pause/Stop/Skip, or Print/Load/Calibrate when idle
  - the filament strip (unit gates, tools or the Spoolman spool) along the bottom
- **Quick set and number keypad.** Tap a temperature tile for ±5/±10, Off and material presets. Tap the big number to type an exact value. The keypad also works for fan %, speed % and flow %, and is limited to each heater's `max_temp`.
- **Boot animation** (`scripts/bootsplash.sh`, installed by `kiosk.sh`). The Raspberry Pi rainbow and scrolling boot text are replaced by the Fused logo, a spinning ring and a progress bar. The screen's own starting page uses the same look, so boot → Fused Touch is seamless. Undo with `bootsplash.sh --remove`; keep the boot text with `kiosk.sh --no-splash`.
- More HelixScreen features:
  - light/dark theme and sound alerts (print done, error, filament out, paused)
  - clock screensaver with print progress
  - LED colour presets
  - 2D bed-mesh heat map with flatness
  - console with quick commands
  - timelapse switch

## v0.21.1 - Fused Touch portrait fix
- On narrow portrait screens (for example a BTT PI TFT50 turned to 480×800) the print stats show as 2×2 instead of a squeezed row of four.

## v0.21.0 - Fused Touch: filament units, Spoolman, live graphs, setup wizard
- **Filament units on the screen:** Happy Hare (ERCF, Tradrack, 3MS, Night Owl, ViViD and others) and AFC (Box Turtle, Night Owl, QuattroBox and others). Gate/lane grid; load, eject, select, check, unload, home/prep, recover/resume; material and colour per gate.
- **Spoolman:** spool list with weight left, choose the spool in use, a no-keyboard New spool wizard (material → colour → size), and a spool per gate (sets the gate's material and colour too).
- **Live temperature graph** on Control › Temperature and in the setup wizard during PID.
- **First-run setup wizard** on the screen: text size, detected hardware, self-test, calibrations in order, phone pairing.
- The demo printer now answers Spoolman list/create calls and stores a gate's spool ID.

## v0.20.0 - Fused Touch, the printer's own touchscreen
- New full-screen touch interface (replaces KlipperScreen/HelixScreen). It adapts to any resolution and to landscape or portrait, and shows only the features the printer's config supports. See [Fused Touch](#fused-touch-the-printers-touchscreen).
- New pages and tools on it:
  - FusedCloud pairing with QR code
  - Skip-a-part plate map
  - Tune (speed, flow, Z offset, pressure advance, retraction)
  - print history, power devices, macros, calibrations and OTA update
  - screen lock, sleep, emergency stop, error page
- Dialogs, including print setup, become full-screen on the touchscreen, with the Start button pinned to the bottom.
- `scripts/kiosk.sh` rewritten:
  - rotation of the screen and touch input, output choice, and a status command
  - settings in `/etc/default/fused-touch`, kept across updates
  - turns off other screen UIs and waits for the web server before opening
- The screen restarts itself after an OTA update once the printer is idle.

## v0.19.1 - Safe start for "Continue on the part"
- The slicer's start G-code no longer runs when continuing on a part: it could home Z or probe in the middle of the bed and hit the part. A safe start replaces it (see *Continue on the part* below). The part outline now comes from the slicer's object list, so the start G-code's purge line no longer counts as the part.
- Temperatures given only to `PRINT_START` (e.g. `PRINT_START EXTRUDER=220 BED=60`) are restored.

## v0.19.0 - Print setup before every print, print a layer range, new app look

- **Print setup screen (Fused OS and the app).** Every print start (file list, file details, Print again, Upload & print) opens one screen first:
  - the file: thumbnail, time, filament, layers, height, slicer
  - **Filament per tool**: what the file needs (type, colour, temperature, length) against what is loaded; a mismatch is flagged
  - **Checks**: tools the printer doesn't have, fits the bed, height, hotend and bed temperature limits, nozzle size, acceleration, labelled objects, AI Guard, self-test due
  - **What to print**: whole print, *Continue on the part* or *Print a section* (below)
  - **Options**: speed mode (Silent 50 %, Normal, Sport 150 %, Ludicrous 170 %), AI Guard, timelapse, and "the plate is clean" must be ticked to start
- **Print a layer range** (`guard/fused_range.py`, `klipper/fused_range.cfg`). A new file is written to `gcodes/fused_range/`; the original is untouched.
  - *Continue on the part*: after a failed or stopped print, continue on the part still on the plate from any layer. The slicer's start G-code (homing Z, probing, adaptive mesh, purge line: all of which could hit the part) is **replaced by a safe start** (`FUSED_RANGE_START`): heat the bed, go up, home X/Y, measure Z with the probe at a spot at least `z_clear` from the part (or use an off-bed Z endstop, or trust the height if Z was still homed), load the bed mesh, purge in the corner. Then the tool, every tool's temperature (also from `PRINT_START EXTRUDER=… BED=…`), fan, speed/flow, pressure advance and acceleration are put back as they were at that layer. It uses the power-loss recovery settings (`_FUSED_PLR`: `z_lift`, `z_recover`, `z_clear`, `probe_xy`, `purge_x/y`).
  - *Print a section* ("Z cut"): print layers A–B as a new piece on an empty plate. Every height is moved down so layer A prints as the first layer, at half speed for adhesion. Test the top of a tall model, reprint a broken part, or split a model that is too tall.
  - *Stop after layer B* works with both; the slicer's end G-code still runs.
  - Layers are found from `SET_PRINT_STATS_INFO`, `;LAYER_CHANGE`/`;Z:` (Orca, Prusa, Bambu), `;LAYER:` (Cura), or from Z moves for any other file. Console: `FUSED_PRINT_RANGE FILE=part.gcode FROM=120 TO=200 MODE=resume|cut`.
  - Tests: `tests/test_range.py` (Orca with absolute and relative E and a toolchanger, Cura, plain G-code; a simulated run checks the nozzle never moves sideways below the part).
- **FusedCloud app, new look.** One calm surface colour and border, readable numbers, toggles for every switch, solid bottom bar, labelled fields. Fixed: the camera quality control stretched into a tall bar over the picture; the printer name was shown twice; "App update available" covered every page (it is now a card on the home screen); background reads such as the print queue no longer pop up "FG-306 Not available".

## v0.18.0 - Connect display: pair touch-screen panels by access code
- **Connect phone → Display** (new tab next to Phone): *Show access code* gives a one-time code like `K7Q2-M9PD`. Type it on the touch panel (Home → Klipper / Fused OS → *Pair Fused OS printer*). **No IP address needed**: the panel finds the printer by its permanent printer ID over mDNS, and finds it again by itself when the printer's IP changes.
- The **Displays** list shows every paired panel: name, **display ID** (`TP-xxxx-xxxx`), **MAC address**, **IP address**, **Wi-Fi name and signal**, firmware, board, paired date, last seen and online state, with **Rename** and **Remove**. Removing a display cuts it off on its next request.
- Security: the code never crosses the network (HMAC proof + X25519 key agreement), works once, expires after 10 minutes and locks after 5 wrong tries. Every request from a display is signed (time + nonce + body hash), so copied or replayed requests are refused. Displays can't reach `/access`, `/machine/sudo`, the database or your config files. Up to 4 displays.
- The printer re-announces itself on the network when DHCP gives it a new IP (phones and displays follow).
- Protocol: [docs/fused_display_protocol.md](docs/fused_display_protocol.md). Tests: `python3 tests/test_display.py`.

## v0.17.3 - New branding, safe Z after a power cut, boards, speed-aware time, timelapse

- **New logos**: Fused OS and the **FusedCloud** app each have their own logo. It is used for browser and install icons, the Android launcher, the headers, the loading screen and the first-run screen.
- **Power-loss recovery: Z is re-measured.** A heavy CoreXY bed (Trident, V0) can slide down while the motors are unpowered, so the saved height is wrong. On resume, Fused OS homes X/Y and probes **beside the print**, at the spot farthest from every part (part outlines are saved during the print). It then sets the true Z and reports how far it had moved. Other modes: Z endstop off the bed, or trust. Settings survive restarts (`FUSED_PLR_SET`). There is an optional power-sense + UPS mode that pauses and holds on a power cut and resumes by itself. Hardware options are in [docs/power_loss.md](docs/power_loss.md).
- **Boards & electronics**: board model, chip, clock, firmware (with a warning when it differs from Klipper on the host), USB/UART/CAN connection, round-trip time, resent bytes, temperature and the host computer. In the app: Settings › Boards. In Fused OS: the Machine page.
- **Print time follows speed changes**: the time left, finish time and total combine the slicer estimate, the measured pace and the current speed. Each speed mode shows its predicted time.
- **Exclude object** is enabled from `fused.cfg`. The app tells you when a file has no labelled objects.
- **Timelapse in the app**: list, play, save to the phone gallery, share, recording settings. In Fused OS: download, share and copy link.
- **FusedCloud accounts (optional)**: sign in with Google, GitHub or username + email + password (email verification link). Set your name, username and photo; Fused OS → Connect phone shows each phone's photo, name, @username and login email. Setup: [docs/accounts.md](docs/accounts.md).
- **Printer information** with a copyable full Printer ID (app and Fused OS); the app's printer photo now comes only from Fused OS.
- **Belt test follows the printer type** (CoreXY A/B, bed slinger X/Y, delta towers), with matching animations.
- Added or removed fans, nozzles, sensors and boards are detected after a Klipper restart, in the app and in Fused OS.
- Fixes: `_FUSED_MAINT` console spam (the macro file was never included); Back button on Fused OS sub-pages; confirmations and pop-ups always on top; Z offset **Save** now really stores the offset.

## v0.17.0 - Auto-recovery, one-tap app update, hardware auto-detection, faster remote view

- **Fused Revive** (`guard/fused_revive.py`): after a Klipper shutdown, a crashed Klipper or a dead Moonraker the printer recovers by itself, like a Creality K2 or Bambu: FIRMWARE_RESTART, then RESTART, then the klipper and moonraker services. Capped at `revive_max` (6) per hour so a real hardware fault cannot loop; heaters stay off after a restart. Settings in `guard.conf`: `revive`, `revive_grace`, `revive_max`, `revive_sudo` (needs passwordless `sudo systemctl`, as on MainsailOS/Raspberry Pi OS).
- **Power-loss recovery**: every layer is saved in one single write (`plr_snap`), so a power cut can never leave values from two layers; the Z lift before homing is clamped so it never goes out of range; the step-check reference is renewed after resuming (no false "skipped steps"). Old saves are still resumed.
- **One-tap app update** (Android): the app checks the `app-latest` release, shows "Update now", downloads the APK inside the app and opens Android's installer. For updates to install over the old app, the APK must always be signed with the same key: add the repository secrets `ANDROID_KEYSTORE_B64` and `ANDROID_KEYSTORE_PASS` once (steps in `app/android/README.md`), then uninstall the old test app one last time.
- **App**: new bottom navigation and design layer, QR scanner without the play-button overlay, filament type picker (preheats), power-loss recovery and timelapse cards, offline detection (printer switched off shows Offline, controls lock, unlock automatically when it is back), accurate status tag (Printing, Heating, Hot, Busy, Idle, Paused, Error, Offline), automatic detection of multi-material systems (AFC, MMU/ERCF, CFS, ACE, toolchanger), extra nozzles, extra fans, filament sensors and extra heaters.
- **MMU / AFC**: Happy Hare and AFC units with a gate/lane grid, load, eject and filament editing in the dashboard and the app.
- **Error codes**: about 50 unique codes with short descriptions (APP, UPD, LK, UP, KL, RV, PLR, MM); the app's startup self-check now runs silently and only shows a coded pop-up when something fails.
- **Pause with a photo**: spaghetti, clogs (heater load and extruder stall now pause by default), first-layer problems, plate and foreign-object alerts pause the print; the pop-up in the app shows the camera photo, and the push notification says a photo is waiting.
- **AI first-layer check**: after layer 1 the plate is compared with the picture taken before the print. With bed corners set, the slicer's object outlines tell where plastic must be: coverage (gaps, under-extrusion, not sticking), plastic outside the part (blobs, strings, part dragged) and line fill give a 0-100 score. A bad layer pauses the print; a good one sends a short report with the photo. Tune with `first_layer_cov`, `first_layer_stray`, `first_layer_thr` in `guard.conf`.
- **Smart maintenance from real use** (`guard/fused_maint.py`, `fused_maint.cfg`): counts print hours, X/Y travel (km), filament (m), abrasive filament (CF/GF…), hours above 250 °C, prints and tool changes. Tasks are due at whichever limit comes first (e.g. rails: 200 h or 100 km or 90 days; nozzle: 300 h or 2.5 km filament or 300 m abrasive). Shown on the dashboard's Maintenance page and in the app (System → Maintenance, with a Done button); a push notification when something becomes due. `FUSED_MAINT_DONE TASK=rails` and `FUSED_MAINT_STATUS` work from the console.
- **Faster remote view**: status is sent every 0.6 s and only when it changed; camera frames are resized and recompressed on the printer, two frames travel at once, and quality adapts to the connection.

## v0.16.0 - Motor noise tuning, belt and shaper result pop-ups, mandatory first-time setup

- **Motor noise tuning** (`FUSED_MOTOR_NOISE`, also a step of the full calibration): measures X/Y motor vibration at several speeds with the accelerometer, tries a safe grid of TMC chopper settings (through TMC Autotune when it is installed, raw fields otherwise, pwm_freq in stealthChop), rejects any setting that raises a driver fault or loses steps, and saves the quietest to `config/fused/motor_noise.cfg`. Result card with before/after bars, a speed chart and speeds to avoid, on the Calibration page and in the Resonance lab; **Undo** goes back (`FUSED_MOTOR_NOISE_UNDO`). Run current, microsteps, sense resistor, stealthChop threshold and homing are never changed.
- **Belt check pop-up**: after a belt test, a verdict (matched / a little loose / much looser), which belt to tighten and about how far (¼, ½ or 1 turn), with an animated CoreXY drawing.
- **Input shaper pop-up**: after SHAPER_CALIBRATE, the shaper per axis, the recommended max acceleration against yours, **Save to printer** and **Set max_accel** (written to printer.cfg after a backup: `FUSED_SET_MAX_ACCEL`).
- **Mandatory first-time setup**: on a new install, or after **Factory reset** (Settings, `FUSED_FACTORY_RESET CONFIRM=1`), a full-screen setup runs every check and calibration this printer supports, in order: checks → leveling → belts → motor noise → input shaper → PID → bed mesh → tool offsets. Printing is blocked until it finishes. A failed step never stops the run; steps that depend on it are skipped with the reason; a Klipper shutdown is recovered with a firmware restart. Everything that passed is saved with **one** SAVE_CONFIG, after printer.cfg is backed up to `~/fused_backups/`, with **Restore previous** on the result screen. Experts can skip it.
- Calibration page: **Full setup** runs the same thing again at any time.
- Pop-up text comes from one translation table (`I18N`), ready for Tamil and Hindi.

## v0.15.0 - Phone app like Bambu Handy: files, history, controls, notifications with the app closed

- App tabs **Live / Files / History / Controls**, all working remotely through the relay (any network) or on the same Wi-Fi:
  - Live: camera, progress, layer, time left, temperatures, speed, fan, AI Guard. A Guard alert shows *False alarm, resume* / *Cancel* / *Dismiss*.
  - Files: every G-code with thumbnail, print time and filament; tap to start a print.
  - History: past prints with status, and totals.
  - Controls: temperatures and presets (PLA/PETG/ABS/TPU), speed, flow, part fan, lights, emergency stop.
- **Notifications with the app closed** (Android APK + Firebase): print started, finished, paused, cancelled, failed, AI Guard alerts, printer errors and hardware warnings from Fused Watch. Each can be switched off per phone.
- Pushes carry a short readable line so Android can show them while the app is closed; `link_push_preview = false` in guard.conf keeps them fully encrypted.
- **Built-in relay**: printers use the Fused OS default relay (`relay/DEFAULT_RELAY`, delivered by OTA) when `link_relay` is empty, so new users get remote access with no setup. `link_relay = off` keeps a printer on Wi-Fi only.
- The QR code works with the app's scanner whether it is a `fused://` code or a relay `https://…#pair=` link.

## v0.14.0 - Pop-ups for every error and detection, smarter detection, Android APK

- **Pop-ups instead of console-only messages**: Klipper errors and shutdowns, failed commands, and every Fused Watch, Health, Guard and Tools detection now open a pop-up with a link to the right page. Closing one keeps it closed (the same message stays quiet for 10 minutes; repeats show a ×N counter). Close all, and Esc closes the newest.
- **Evidence fusion**: when the camera AI's spaghetti score is rising and the extruder heater load drops at the same time (no plastic flowing), the alert confirms one frame sooner, and says both signals agree.
- **Fast confirmation**: while the spaghetti score is rising, Guard looks every second instead of every 3 s, so real failures are caught about 3 times faster without extra false alarms.
- **Camera offline / frozen**: the camera going dark or a frozen picture during a print is reported (AI checks pause, sensor checks keep running) and its return is announced.
- **Print stall**: a print that stops moving on for 10 minutes while nothing is heating (stuck macro, host or firmware) alerts you (`stall_minutes` in guard.conf).
- **Android APK**: GitHub Actions builds the phone app as an installable APK (release *app-latest*). See `app/android/README.md`.

## v0.13.1 - Visible update check

- **Check for updates** now shows a live panel: a spinning icon, an animated progress bar, the steps (printer, GitHub, system packages, versions), a seconds counter and Moonraker's own messages.
- The check no longer fails after 30 s: it waits up to 3 minutes, which a slow apt update needs.
- A toast says "up to date" or how many updates are available, and the page shows when it last checked.
- The update list shows a loading skeleton instead of "Update manager not available" while it loads.

## v0.13.0 - Cloudflare relay and a tidier menu
- **Relay on Cloudflare Workers** (`relay/cloudflare/`): free plan, no card and no domain needed (`*.workers.dev`). Same protocol as the Python relay: Ed25519 sign-in, printer ID bound to its key, 3 phones per printer, end-to-end encrypted messages, rate limits, optional Firebase push (secret `FCM_SERVICE_ACCOUNT`). Serves the Fused app from the same address. Deploy with `npx wrangler deploy`; guide in `relay/cloudflare/README.md`. Both relays pass `tests/link_e2e.py` (22/22) and `tests/app_e2e.py`.
- **Grouped side menu:** Print, Tools & material, Camera & AI, Calibration, Machine & care, System; each group folds away and remembers it. Clearer names (Bed mesh, Print farm, Z offset & leveling).
- **Tablet layout:** 761–1180 px wide screens get an icon rail; the menu button opens the full grouped menu over the page. The top bar drops the printer name and job chip when space is short, so nothing overlaps.
- **Phone:** the slide-out menu no longer hides behind the bottom bar.

## v0.12.0 - Fused app
- **Fused phone app** (`app/`): installs from the browser on Android and iPhone, served by the Fused relay. Add printers by scanning the Connect phone QR (camera, or open the link), printer list with live state and progress, printer page with camera snapshots, temperatures, AI Guard state, Pause / Resume / Cancel, set nozzle and bed, heaters off, emergency stop with confirmation, alerts list and notifications while open. Owner/Viewer roles respected; removed on the printer → disappears from the app.
- **QR opens the app from any camera:** with a relay set, the pairing QR is an `https://<relay>/#pair=…` link, so the phone's normal camera opens the app and pairs.
- Relay serves the app on the same address (security headers, no directory escape); Docker image includes it.
- Test: `tests/app_e2e.py` (mobile browser: pair, live status, set temperature, reload keeps pairing, removal).

## v0.11.0 - Fused Link (phone pairing and remote access)

![Connect Phone / Fused Link](docs/images/real-page-link.png)
- **Connect phone page:** a one-time, signed pairing QR code (expires after 10 minutes, works once), printer ID, connection status and the list of paired phones with Owner/Viewer role and Remove.
- **Permanent pairing:** every printer gets its own ID (`FX-XXXX-XXXX-XXXX`) and key pair on first start. Phones are paired by key, not by IP address or Wi-Fi name, so they stay connected when the printer's address changes, until they are removed on the printer or in the app.
- **Max 3 phones per printer**, enforced by the printer and by the relay.
- **End-to-end encrypted:** phone and printer talk through sealed NaCl boxes; the relay only forwards ciphertext. Remote commands are limited to an allow-list (status, camera snapshot, files, pause/resume/cancel/start, emergency stop, safe G-code like temperatures, fans, LEDs and speed). Viewers can only watch.
- **Two paths:** from anywhere through a Fused relay (`link_relay` in guard.conf), or directly on the same Wi-Fi (port 7130, found by printer ID over mDNS).
- **Push-ready:** print finished / failed / cancelled / paused and AI Guard alerts are sent live to open apps and, through the relay, as encrypted Firebase pushes to closed apps.
- **Relay server** (`relay/`): open source, Docker image, free hosting guide for Oracle Cloud Always Free + Firebase. Anyone can self-host and point printers to it.
- **Protocol** for the Fused app and other clients: `docs/fused_link_protocol.md`; reference client `tests/link_phone.py`; end-to-end test `tests/link_e2e.py` (22 checks).
- Older installs: `fused_link.cfg` is included with a glob and linked automatically by fused-guard, so the update can't stop Klipper from starting. New Python packages (pynacl, websockets, segno, zeroconf) install with the update.
- The Fused phone app itself is the next step (v1.0); until then the protocol and reference client are ready for it.

## v0.9.4
- **Self-test homes once.** The homing check used to home all axes, then re-home X and Y three times each just to measure scatter, then twice more for the skipped-step test. It now homes once and measures scatter from the next X/Y home (the one the skipped-step test needs anyway): from 9 homes down to 2 (1 in quick mode).
- **Tool steps only on toolchangers.** "Tool pickups" and "Tool offsets (camera)" no longer appear in the self-test on single-tool printers; tool offsets still need a nozzle camera.

## v0.9.3
- **Fix: Moonraker warning "managed_services ... invalid value 'fused-guard'".** Moonraker only restarts services listed in `~/printer_data/moonraker.asvc`. The installer added `fused-guard` only if that file already existed; it now creates the file with Moonraker's default list when it's missing and always adds `fused-guard`. (Superseded in v0.29.4: newer Moonraker rejects `fused-guard` there no matter what, so the entry now lists only `klipper`.)

## v0.9.2
- **New default look: Nova.** A futuristic dark theme: deep-space background with a faint grid and soft colour glows, glass panels with thin glowing edges, neon accent on the active page and selected buttons, glowing progress bars and status pills, display font for page titles, monospaced glowing numbers. The old themes are still under Setup → Theme. Falls back to solid panels on browsers without blur support and respects reduced-motion.
- **Fix: "Later" on the self-test reminder.** Choosing a reminder time closed the window but left the reminder banner on the dashboard. The banner now disappears until the chosen time.

## v0.9.1
- **Fix: dashboard blinking / reloading by itself.** The Fused services save their data (health, behaviour, watch, tools) inside the config folder. Every save made Moonraker send a "file list changed" message, and the dashboard treated it as a new G-code upload: it re-fetched the file list and rebuilt the whole page, replaying the panel fade-in each time. Now only changes in the G-code folder refresh the file list, the dashboard updates its recent-files list in place, and the panel fade-in plays only when you open a page, not on refreshes.

## v0.9.0
- **AI Guard v4** (`guard/fused_vision.py`): grades every frame first (light, focus, frozen camera) and skips frames it can't trust; splits the plate into 192 areas that each learn their normal look; ignores the moving toolhead; an area must stay abnormal in 3 of 5 frames; tangled shapes (spaghetti, blobs) score high while straight printed walls don't. On the synthetic benchmark (`tests/guard_eval.py`: 40 normal prints with light changes, hands, glare and a moving toolhead, plus 40 failures) v4 caught 39/40 failures with 0 false alarms; v3 caught 3/40. Real-camera results depend on the camera, light and angle.
- **Alert window**: a Guard alert now opens a window with the snapshot, the detection box, how sure it is and what to do: Resume, False alarm (the AI gets slightly less sensitive for that check and relearns the scene), Cancel print, Watch camera. Sound and vibration on phones.
- **Live overlay** on the AI Guard camera: the areas being watched and the detection box; camera health (light, focus).
- **Machine behaviour** (`guard/fused_behaviour.py`): learns this printer's normal fan speeds, heater power and electronics temperature in each situation and warns about lasting changes: a fan slowing down or wobbling, a hotend or bed needing more power (sock missing, draft, ageing heater), a hotend using less power while printing (partial clog), electronics running warmer. Shown on the Health page.

## v0.8.1
- Self-test never hangs: if a step errors, the service ends the test with the reason instead of leaving it "running"; a test left running by a crash is cleared on start; requests are picked up within 2 s.
- The self-test window notices when the Fused service stops answering and offers Restart Fused service / End test now, with the SSH commands to see why.
- Stop test works: the confirm box now shows above the self-test window, and the test always ends within 10 s.

## v0.8.0
- Fix: Klipper halted with "Error loading template FUSED_GUARD_PREFLIGHT" ('#' in a macro). `tests/check_macros.py` now parses every macro the way Klipper does.
- Updates: a progress window saves your dashboard settings to the printer and backs up printer.cfg to config/backups, then shows download → install → restart → check → done, with what changed. It survives the page reloading and keeps an update history.
- Printers: addresses are cleaned up (192.168.1.50, host:7125, ws:// or Mainsail links all work); duplicates and this printer are refused; Remove asks first and can be undone; edit the address; offline printers time out after 4 s and say why; Open uses a new tab; demo printers no longer appear on a real printer.
- Dashboard: system macros hidden (toggle to show), friendlier macro names and search; idle tool heaters fold into one row; console moved left so columns balance.

## v0.7.2
- "Remind me later" on reminders: choose when it comes back (default 1 h, 4 h, tomorrow). Snoozed reminders stay as a small card on Dashboard and Health.
- Settings → Reminders & pop-ups: edit the Later choices, how soon a closed pop-up returns, the gap between pop-ups, which pop-ups and notices are on, self-test interval, and reset snoozes.

## v0.7.1 fixes

- **Self-test results now reach the dashboard on real printers.** Klipper cuts a G-code line at any `;` and rejects values containing apostrophes. The self-test request used `;` separators, and results contained text like "Pi's", so Klipper rejected them. Every value sent to Klipper now goes through one encoder (`klit` in `guard/fused_guard.py`, `klit` in the dashboard) that escapes `; # ' "` and special characters. Messages are cleaned the same way, and file and plate names in macros are encoded safely.
- **One pop-up manager.**
  - Only critical problems interrupt you, grouped into one pop-up.
  - Warnings become a notice plus a badge on Health.
  - Nothing pops up while you type or edit, in the first 15 s, or within 90 s of another pop-up.
  - "Later" keeps it quiet for days.
  - The wizard does not reopen after you close it.
- **Config editor.**
  - Click a file to open it.
  - Line numbers, line and column position, an "Unsaved" marker, and a warning before discarding changes.
  - Ctrl+S saves.
  - The Fused pack files in `fused/` open read-only, because they come with OTA updates; put your changes in printer.cfg.
- **No manual reloads.**
  - The page reloads itself when a new Fused OS version lands (OTA or git pull).
  - After a Klipper restart, objects, files and lists refresh.
  - Pending SAVE_CONFIG values show one "Save & restart" banner.
- **Self-test.**
  - Auto fans (hotend, controller) are checked while hot, so "0 rpm" on a cold printer is no longer a failure.
  - A hotend fan that does not spin while hot fails.
  - Missing optional parts no longer count as a warning.
  - Klipper's own error text is shown instead of "HTTP Error 400".
- **Tests:** `tests/` holds a stand-in Klipper/Moonraker and a browser test of the live path.

## New in v0.7

- **Self-test wizard** (Health page, or the pop-up on first boot):
  1. Prepare: a checklist plus Quick or Full test.
  2. Optional calibrations, or "Full calibration" for everything this printer supports: gantry leveling, input shaper, belt check, PID for every tool and the bed, bed mesh, and camera tool offsets.
  3. Live animated checklist. A failed check shows why and the test carries on with the next one. A homing failure skips only the moves that need homing.
  4. Results: a "What to fix" list with steps, "Not connected" parts with where to connect them and the config to add, Retest (one item or all failed), and Save & restart for new calibration values.
  - The Sensor inventory step runs first. Macros: `FUSED_SELFTEST QUICK= STEPS= CALIB=`, `FUSED_SELFTEST_STOP`.
- **Hardware scan** (Machine page, `guard/fused_hw.py`): finds controller boards (USB/serial/CAN), cameras, displays, touch panels, I2C sensors, and every Klipper motor, heater, fan, probe and light. It marks each one as working, not set up (with the config to add) or not found.
- **Machine page:** system tiles (CPU, temperature, memory, storage, network, under-voltage), services with restart buttons, host reboot/shutdown, log downloads, and config files grouped by folder with search, download, backup and old backups hidden.
- **Live print panel:** the real model building up in its filament colours, layer, time left, ETA and filament. Print speed modes: Silent 50 %, Normal 100 %, Sport 150 %, Ludicrous 170 % (Silent also halves acceleration). When idle it becomes a "Ready to print" checklist with tool colours and quick actions.
- **Printers page:** a model library (all Vorons, E3NG, RatRig, toolchangers, Sovol, Qidi, rooted Creality, Elegoo, Snapmaker U1, custom layouts). Detect reads a printer's name and layout and picks the model. Cards show each printer's camera live or your own photo.
- **Maintenance:** tasks grouped by area with how-to steps, due in hours or days, done-with-note service log, snooze, edit, filters, nozzle wear per tool, a daily reminder pop-up, and clocks that start at install.
- **Toolhead and Miscellaneous panels:** aligned jog pad, toggle switches, beeper button, light switch plus brightness, cleaner LED rows.
- **Removed:** Quote & cost.

## New in v0.6

**Toolchanger (`#tools`)**

![Toolchanger 8-Tool Control & Offsets](docs/images/real-page-tools.png)
- Camera tool offsets (`FUSED_TOOL_CAL`): a USB microscope looks up at the nozzles. Each nozzle centre is found by gradient voting (a Hough-style circle finder), and a 0.5 mm move measures camera scale and rotation. In simulation it recovered offsets to within 5 µm; real accuracy depends on your camera, focus and lighting.
- Smart preheat: indexes every tool change in the file, measures the print rate, and heats each tool just in time. Idle tools drop to standby, and tools the file never uses again turn off. Each tool's heat-up time is learned.
- Per-tool stats: print hours, changes, filament, heat-up time, nozzle wear.

**Filament**
- OpenSpool NFC tags through a PN532 reader (`guard/fused_nfc.py`). Tag a spool to a tool, or write a tag.
- Backup spool: `FUSED_RUNOUT` switches to another tool loaded with the same material and colour. Set the slicer's change-filament G-code to `FUSED_T T=[next_extruder]`.

**Calibration**
- `FUSED_MESH MODE=adaptive|rapid|full` and eddy-probe templates in `klipper/probes/`.
- Pressure advance from the camera (`FUSED_PA_SCAN`, beta): looks at the plate from above through the bed homography and measures line width. It needs at least 6 px/mm; below that the result is flagged as low confidence.

**Self-test and predictive maintenance** (`guard/fused_health.py`, `klipper/fused_health.cfg`)

![Health & Self-Test](docs/images/real-page-health.png)

**How Self-Test Works & How to Use It (All Platforms):**
- **Open from any device:** Go to **Machine & care → Health & self-test** (`#health`) on Desktop, Tablet, Mobile, or Kiosk touchscreen, or run `FUSED_SELFTEST` (`QUICK=1` for fast checks, `FUSED_SELFTEST_STOP` to abort safely within 10 s).
- **4-step guided flow:** **Prepare** (checklist + Quick/Full mode) → **Optional Calibrations** (QGL/Z-tilt, input shaper, belt check, PID, bed mesh, camera tool offsets) → **Live Checklist** (continues past individual failures; homing failure skips only motion steps) → **Results & Fixes** ("What to fix" steps, "Not connected" config snippets, per-item **Retest**, and **Save & restart**).
- **Automated wear forecasting:** Every metric builds a per-printer baseline (median & MAD), tracks drift with CUSUM and Mahalanobis distance, forecasts hours remaining via Theil-Sen + Mann-Kendall, and surfaces reminders across the dashboard and Fused Phone App.
- `FUSED_SELFTEST` (full) or `QUICK=1`. Offered on first boot and every N print hours (Health page). Checks controllers, host throttling, sensors, filament sensors, camera, homing repeatability, motors and drivers, probe and mesh drift, fans with tachometers, accelerometer, every tool pickup, and heaters.
- Fused Health model, per metric:
  1. robust baseline from your own printer (median and MAD)
  2. robust z-score
  3. CUSUM drift detection
  4. Theil-Sen trend with a Mann-Kendall test, giving a wear forecast in print hours
  5. Mahalanobis distance per part
  6. pop-up alerts, with "Schedule service" adding the job to Maintenance
- Simulated tests:
  - no false warnings on 200 stable fan histories
  - a wearing fan bearing flagged after a 3.5 % speed drop
  - a lost heater sock flagged at once

**Motor and heater fault detection** (`guard/fused_watch.py`, `klipper/fused_watch.cfg`). Checks run every second. Klipper's own protections stay on.

Heaters: each one gets a thermal model, dT/dt = a·power − b·(T − ambient), learned online (recursive least squares), plus a frozen copy of how it behaved when healthy.

| Fault | How it is detected | Action |
|---|---|---|
| Heater loose / cartridge failing / thermistor out of block | 15 s at full power, rising < 25 % of the healthy model's prediction | heater off + pause (`heater_action`) |
| Stuck MOSFET / SSR | rising > 0.4 °C/s for 20 s with the heater off | emergency stop M112 (`mosfet_action`) |
| Weaker heater | heat-up rate < 60 % of when new | warning + wear trend |
| More heat loss (sock, fan, draft) | power needed to hold > 1.6× normal | warning + wear trend |
| Loose thermistor plug | spike of more than 5 °C that comes straight back | warning |
| Frozen sensor | reading unchanged 30 s while the power changes | critical warning |
| Bad PID tuning | swing over ±1.8 °C for 90 s at a steady target | warning with the PID_CALIBRATE command |

Motors:

| Fault | How it is detected |
|---|---|
| Open coil or broken wire | TMC ola/olb while moving |
| Short circuit | s2ga/s2gb/s2vsa/s2vsb |
| Driver overheating | otpw/ot and driver temperature |
| Motor load trend (binding, dry rails, worn idler) | StallGuard sg_result while moving |
| Skipped steps | `FUSED_STEP_REF` after G28 in PRINT_START and `FUSED_STEP_CHECK` before M84 in PRINT_END: re-homes X/Y and compares the raw step counters. The full self-test adds a stress test of 30 fast zig-zags at max acceleration. |

Simulated hotend results:
- the loose cartridge was caught 14 s after it slipped (heater off, pause)
- the stuck MOSFET stopped the printer 19 s in
- the ageing cartridge, lost sock, loose thermistor and bad PID were each identified
- no false alarms in 20 × 40-minute prints with random temperature changes and the part fan raising heat loss by up to 35 %

**Business and access**
- Quote & cost page: price a print from its G-code, with per-kg material prices, electricity, machine time, failure allowance, margin and GST. Copy the quote or print it to PDF.
- Maintenance planner: tasks by print hours or days, stored in Moonraker's database.
- Error help: an offline explainer for common Klipper errors. Optionally asks Claude with your own API key.
- Install as an app: `manifest.webmanifest`, `sw.js`.
- Remote access: `install.sh --tailscale`.
- Touchscreen mode: `?kiosk=1`, `scripts/kiosk.sh`.

**Previews**
- Thumbnails are rendered from the G-code itself in each tool's filament colour. Files without a slicer thumbnail get one too.
- The status card shows the real model building up live: printed part in colour, the rest ghosted, a glow at the nozzle.

## New in v0.5

- Guard v3 cards: plate type, air printing / clog, purge chute, door; bed-corner calibration; per-plate references; "how it decides" table
- Alert sound in the browser; printer buzzer (`beeper`)
- After-print auto power off (host shutdown or a Moonraker power device)
- Self-test on the Sensors page: controllers, sensors, fans with tachometers, filament sensors, probe, endstops, optional heater test
- Filament dryer (`fused_dry.cfg`, needs a `[heater_generic dryer]`)
- Print queue panel (Moonraker `[job_queue]`), "Add to queue" in file details
- Printers page: several Klipper printers at once
- Phone notifications through Moonraker's notifier (`moonraker/fused-notify.conf`)

## Power-loss recovery

On every layer change, the slicer calls `_FUSED_PLR_SAVE`. It stores the file name, byte position, Z, tool, temperatures and fan speed in `fused_variables.cfg`. After a reboot, `_FUSED_PLR_BOOT` reports the interrupted job, and the dashboard shows the resume screen.

`FUSED_PLR_RESUME Z_ADJUST= PURGE=` then:
1. heats the bed
2. sets the saved Z without homing it, lifts, and homes X/Y
3. picks and heats the saved tool
4. purges at `purge_x/purge_y`
5. restarts the file at the saved byte, which reprints the interrupted layer from its start

Since v0.3 the save also records:
- relative or absolute extrusion and the E position
- the X/Y/Z G-code offsets (babystep and tool offsets)
- the bed-mesh profile
- the excluded objects

All of them are restored on resume. File names with spaces work.

Limits:
- If the bed or gantry drops when power is off (some Z setups do), use Z_ADJUST.
- File names with quote characters aren't supported.

## OTA updates

One Moonraker `git_repo` entry, `fused-os`, updates the dashboard, the Klipper macro pack and the services together. It installs new Python packages and restarts fused-guard and Klipper. Use the Updates page in the dashboard (it refuses while printing) or Mainsail's Machine page.

- **Publish an update:** commit and push to `main`. Every printer on the `dev` channel sees it on the next check.
- **Stable releases:** set `channel: stable` in `fused-update.conf`, then tag releases (`git tag v0.6.1 && git push --tags`). Printers then only take tagged versions.
- **Roll back:** on the Pi, `cd ~/fused-os && git checkout v0.6.0 && sudo systemctl restart fused-guard klipper`.
- **The clone must stay clean:** don't edit files inside `~/fused-os`. Your own settings live in `~/printer_data/config/fused/guard.conf` and in printer.cfg, which updates never touch.

## Demo mode

Open `dashboard/index.html` anywhere off the printer and it runs a simulated 8-tool toolchanger. The demo includes tool changes, fans, LEDs, objects, Guard alerts, power-loss recovery and updates.

On the printer, the dashboard connects to Moonraker by itself. From another device, set the address in Setup.

## Roadmap

- **Phase 1 (this):** dashboard, config pack, Guard pipeline, PLR, OTA through Moonraker.
- **Phase 2:**
  - touchscreen kiosk (Chromium on the DSI/HDMI screen, auto-start, screen sleep)
  - Lottie motion icons
  - 3D printer model view
  - per-tool offset calibration UI
  - filament database
  - print history and statistics
  - file manager with thumbnails
- **Phase 3:**
  - trained Guard ONNX model and phone push notifications
  - UPS/GPIO power-fail save mid-layer
  - Fused OS image (pi-gen/Armbian build), with RAUC A/B system updates and rollback
- **Phase 4:** docs site, the extra features you approve.

## Testing & verification (`tests/`)

The `tests/` directory includes a full stand-in Klipper/Moonraker server (`tests/mock_moonraker.py`) and automated suites covering macros, AI Guard vision, Fused Link relays, and the phone/desktop UIs:

```bash
pip install aiohttp jinja2 playwright && playwright install chromium
python3 tests/check_macros.py          # Validate Klipper macro syntax
python3 tests/guard_eval.py            # Synthetic benchmark for AI Guard v3 vs v4
python3 tests/mock_moonraker.py &      # Stand-in Klipper/Moonraker on :7125
python3 tests/run_health.py &          # Real Fused Health / Watch services
python3 tests/e2e_live.py              # Desktop dashboard E2E (Playwright)
python3 tests/link_e2e.py              # 22-check Fused Link relay E2E
python3 tests/app_e2e.py               # Mobile Fused app E2E
```

See [tests/README.md](tests/README.md) and [docs/fused_link_protocol.md](docs/fused_link_protocol.md) for details.

## Licence note

Klipper and Moonraker are GPL-3.0. Fused OS talks to them through their public APIs. If you ship an OS image that bundles them, publish the source of everything GPL in that image.### v0.37.0
- **Live print progress on the lock screen.** While printing, the printer sends a silent notification every 5 %, for example "v1: Printing · 45% done · layer 90/200 · 55 m left · benchy.gcode".
  - It updates in place instead of stacking up. "Print finished", cancelled or paused replaces it with sound.
  - Errors and AI Guard alerts are high priority and each gets its own notification, so one never hides another (before, every notification from a printer replaced the previous one).
  - All notifications are marked public, so the lock screen shows the full text.
  - New Android channel "Live print progress" (no sound or vibration). You can switch progress off in the app under Settings › Notifications.
  - **Redeploy the relay** for this: `cd relay/cloudflare && npx wrangler deploy`.
- **Android back gesture stays inside the app:** an open question, then Settings, then the printer page, then the list of all printers. Only from that list does back leave the app (before, back from a printer closed the app).

### v0.36.2
- The "Electronics … is warmer than normal" warning (Fused Watch) now uses the same fixed safe ranges as Fused Health: Pi up to 60 °C, mainboard up to 65 °C, toolhead board up to 70 °C. A Pi running a little warmer than its usual (for example 48 °C) is no longer a warning. When one is too hot, the message shows the temperature and its normal range.

### v0.36.1
- **App no longer disconnects and reconnects by itself.** The Wi-Fi/relay check every 45 s switched paths after a single slow answer, then switched back on the next check. Each switch reconnected and restarted the camera.
  - Now a working connection is never dropped because of one check. The app moves to the relay only when the Wi-Fi link has really stopped, and back to Wi-Fi after two good checks in a row.
- The printer's Connection card in the app lists **recent connection events** with the time and the reason: Wi-Fi/relay switches, closed connections, the printer going offline on the relay. That makes any remaining drops easy to trace.

### v0.36.0
- **Faster camera in the Fused Cloud app away from home.**
  - **Smaller frames:** the picture is encrypted as bytes instead of being wrapped in JSON and base64 twice, so each frame is about 25 % smaller. Older apps still get the old format.
  - **Less work per frame:** the printer computes each phone's encryption key once instead of for every frame.
  - **Quicker start on the relay:** 720 px at first, growing when the link keeps up.
  - In the local test the camera went from about 12 to 17 frames a second on the same link.
- **Relay near you:** the Cloudflare relay hub is pinned to a region (`RELAY_REGION`, default `apac` for India and Asia-Pacific). Every camera frame and status update travels a shorter way. Redeploy: `cd relay/cloudflare && npx wrangler deploy`. Printers and phones reconnect by themselves, with no re-pairing.

### v0.35.4
- Every Fused OS version is now tagged on GitHub automatically (`.github/workflows/tag-version.yml`), so Moonraker's update manager and the Updates page show the real version (`v0.35.4`) instead of `v0.15.0-123`.

### v0.35.3
- **Camera stays fast everywhere while Fused Guard runs.** Each phone watching through the app made the printer request a camera snapshot up to 15 times a second, and the AI requested more while printing. On a ribbon camera that fights the live stream: Fluidd, Mainsail and Fused OS dropped to about one frame a minute.
  - Now Fused Guard opens the camera's live stream **once**, like one more viewer, and shares the newest picture with the phone app, the AI checks and alert photos (`guard/fused_camfeed.py`).
  - Idle with no phone watching: the stream is closed after 20 s, so the camera is left alone.
  - Printing: the AI checks keep running from the same shared stream, with no extra load on the camera.
  - If the stream can't be read, it falls back to snapshots, at most two a second for the whole service.
  - Tests in `tests/test_camfeed.py`: three viewers asking 15 times a second each produced one stream connection and no snapshots.

### v0.35.2
- **Remote connection stays up.** The printer's link to the cloud relay dropped every few minutes with "keepalive ping timeout". It gave up after 10 s without an answer, and camera frames on a slow home upload delay the answer longer than that. The app then showed "Connecting" and the camera stopped. Now it waits up to 60 s (pings every 25 s, 25 s to connect).

### v0.35.1
- **Per-tool input shaper (toolchangers).** Each tool weighs differently, so each can have its own shaper. Store a tool's result once with `FUSED_TOOL_SHAPER TOOL=3 FREQ_X=58.4 TYPE_X=mzv FREQ_Y=44.2 TYPE_Y=ei` (numbers from `SHAPER_CALIBRATE` with that tool picked up), or on the dashboard's Tools page (Input shaper per tool).
  - Every tool change applies that tool's shaper within a second. Tools without their own values go back to the `[input_shaper]` section.
  - Kept across restarts. `CLEAR=1` removes a tool's values and `LIST=1` shows them all.

### v0.35.0
- **Automatic config backups with restore.** When the printer is idle, the whole config folder (printer.cfg, macros, Moonraker and Fused settings) is saved as a zip in `config/fused_backups`.
  - The default is every day, keeping the last 14. You can choose every 12 h, every day, every 2 days, every week or off.
  - **Back up now** copies are kept too (last 10).
  - **Restore** saves the current config first ("Before a restore"), puts the backup back and restarts Klipper. It also restarts Moonraker if `moonraker.conf` changed. It refuses during a print.
  - Symlinks, such as `config/fused` pointing into the Fused OS folder, are left out and never written through, so a restore can't change Fused OS itself. Unsafe paths in a zip are ignored.
  - Available on the dashboard (System › Backups, with Download), Fused Touch (More › Backups) and the Fused Cloud app (Settings › System & updates).
  - Commands: `FUSED_BACKUP`, `FUSED_BACKUP RESTORE=<name> CONFIRM=1`, `FUSED_BACKUP DELETE=<name>`, `FUSED_BACKUP EVERY=<hours>`.
  - New files `klipper/fused_backup.cfg` and `guard/fused_backup.py`, with tests in `tests/test_backup.py`.

### v0.34.0
- **Reliability pack** `scripts/reliability.sh`: hardware watchdog, zram swap, smaller and less frequent logs, Klipper on its own CPU core with higher priority, file system repair after a power cut, and noatime. It has `--status` and `--remove`, and the uninstaller removes it too.
- **Camera setup** `scripts/camera_setup.sh`: one command finds a ribbon or USB camera and writes `crowsnest.conf` (camera-streamer at the full-view resolution). It sets Moonraker's `[webcam]` and Fused Guard's camera address. It has `--noir` for pink pictures, `--rotate`, `--status` and `--undo`.

### v0.33.2
- Camera fix: when the app stopped and immediately restarted the camera (Retry, a quality change, a network switch), the printer could reuse the stopped stream and send nothing. The app then fell back to slow single pictures. Now a fresh stream starts every time.

### v0.33.1
- **Faster relay.** The Cloudflare relay keeps its routing in memory: who is paired with which printer, and where each printer and phone is connected. Before, every message (each camera frame) read the database and scanned every open connection. The tables are rebuilt automatically after the relay wakes from sleep.
- **Relay health check:** `https://<your relay>/health` answers `{ok, printers_online, phones_online}`, on both the Cloudflare and the self-hosted Python relay. The app shows it on each printer's Connection card ("Relay status"), so "Connecting" away from home can be told apart from a relay that is down.
- **Deploy the relay change:** `cd relay/cloudflare && npx wrangler deploy`.
- New test `tests/relay_hub_test.mjs` (Node 22). It covers routing, refusing unpaired phones, rebuilding after hibernation, a reconnecting printer and the health endpoint.

### v0.33.0
- **Fused Cloud now works away from home.** Before, a printer paired on Wi-Fi was always reached by its local address, so on mobile data or another network nothing worked.
  - Now the app uses the direct Wi-Fi link when the phone is on the printer's network (fastest), and switches by itself to the worldwide relay when it isn't. It goes back to Wi-Fi when that is reachable again.
  - It re-checks every 45 s, when the network changes, and when you return to the app.
- **Live camera through the relay without stalls.**
  - The app no longer waits on a picture that can't finish loading, which stopped the stream after a network change.
  - The printer sends frames over the phone's current path, not the old Wi-Fi socket.
  - Away from home the app goes straight to the relay camera instead of first trying the Wi-Fi one.
  - The printer's Wi-Fi link accepts large "Sharp" frames (4 MB limit, was 512 KB).
- New end-to-end test `tests/app_route_e2e.py`: pair on Wi-Fi, leave (relay: live status and about 12 fps camera), come back (Wi-Fi again).

### v0.32.2
- **Camera heals itself (app and Fused OS).** No endless "Loading camera…" and no page refresh needed.
  - App: if no frame arrives for 8 s the camera restarts. It re-checks the fast connection methods after falling back to the slow one, restarts when you come back to the app, and has a **Retry now** button.
  - Dashboard and Fused Touch: a broken or frozen stream (same picture for 12 s) reconnects by itself, including after the screen or tab was asleep.
  - Printer: waits up to 6 s for a camera picture (camera-streamer's first frame is slow) and looks up the camera address again after a failure.
- **New versions show by themselves.** The printer checks GitHub every hour for Fused OS and every 6 hours for everything, only when idle, and only checks, never installs.
  - The dashboard and touchscreen show "Update available" once per new version.
  - The app shows the update card and gets a push notification.
  - Installing still only happens when you press Update.

### v0.32.1
- Idle lights: the lights also wake when **any motor** is switched on (jogging, homing, a move), not only for prints and heaters. Fans alone don't wake them. The idle timer only starts once the motors are off too.
- Lights you switch off yourself during a print stay off. They come back at the next wake-up, for example when the next print starts. Only lights the idle timer turned off are switched back on straight away.

### v0.32.0
- **Idle lights-off, everywhere.** After the time you choose, the printer's lights turn off, but only when the printer is truly idle: not printing, not paused, no error, no AI Guard alert, heaters off and no G-code running (homing, calibration, moves). They come back on by themselves when the printer wakes up.
- Covers every light by default: all LEDs and neopixels, plus `output_pin` lights such as a chamber light (any pin whose name contains light, lamp, led or chamber). You can also pick specific lights.
- Set the time in three places: the Fused dashboard (Lights page), Fused Touch (More › Lights off when idle) and the Fused Cloud app (Control › Lights). The choices go from Never and 1 minute up to 2 hours.
- Settings survive restarts (`save_variables`). New macro: `FUSED_LIGHTS_IDLE MINUTES=10 LIGHTS=all`.

### v0.31.4
- Fused Health uses **fixed safe temperature ranges**. A reading inside its normal range is never an alert, however far it moved from the learned baseline:

  | Part | Normal | Warm (watch) | Hot (warning) | Too hot (fail) |
  |---|---|---|---|---|
  | Raspberry Pi / host | 15–60 °C | 60–70 °C | 70–80 °C | 80 °C+ (throttling) |
  | Mainboard MCU | up to 65 °C | 65–75 °C | 75–85 °C | 85 °C+ |
  | Toolhead board (EBB, SB2209/2240, Nitehawk, SHT) | up to 70 °C | 70–80 °C | 80–90 °C | 90 °C+ |
  | MCU load | under 30 % | 30–50 % | 50–70 % | 70 %+ |
  | TMC driver | up to 85 °C | 85–100 °C | 100–115 °C | 115 °C+ |

- New health metrics for board temperature sensors. A `[temperature_sensor]` is recognised by its `sensor_type` (`temperature_host`, `temperature_mcu`) or its name (`ebb36`, `rpi`, `octopus` …).
- Alerts now show the normal range, for example "Load 90.6 % (normal under 30 %)", instead of the learned average. The dashboard's sensor checks and the CPU temperature bar use the same ranges.

### v0.31.3
- An update started from the Fused Cloud app now opens an **update pop-up on the printer's own screens**, the Fused dashboard and Fused Touch. It shows the same steps, percentage and old → new versions as the app.
  - At the end it shows **Update completed** with the new version. After a Fused OS update the screen reloads itself after 8 seconds.
  - **Hide** keeps the update running in the background. Starting a print is blocked until the update finishes.
- The printer mirrors the update progress into Moonraker's database (namespace `fused`, key `ota`). The screens read it there, including after a reload or on a screen opened mid-update.

### v0.31.2
- Lights fix: Klipper showed "The value 'status_bar' is not valid for LED" on printers without a `[neopixel status_bar]` (for example only `[neopixel hotend_rgb]`). The status bar macros now check the LED exists, and otherwise stay off quietly. They never address more LEDs than the chain has.
- Lights page: new **Status bar LED** picker listing your LEDs, or None. Choosing one sets the LED count automatically. If the configured LED is missing, the page says so.

### v0.31.1
- App OTA fix: on the printer, "Update now" answers at once and checks GitHub in the background. Before, that check could take longer than the 45 s the app waits, so the update looked like it never started. The card shows "Checking for updates" while the check runs.
- Printers still on older Fused OS: when the printer refuses the update (for example "Repo is dirty", or a print running), the app now shows the printer's own reason and what to do. Before, it hid the error and kept showing progress. If the printer never starts updating within 90 s, the app says so instead of waiting 30 minutes.

### v0.31.0
- **Remote OTA updates with progress (Fused Cloud app).** "Update now" works from anywhere through the relay. The printer runs the update itself, in a safe order: Klipper and other extensions first, then Moonraker (Fused OS waits for it to come back), then Fused OS last.
  - The app shows a progress bar with a percentage and every part with its old → new version. While services restart it shows "reconnecting".
  - At the end it shows **✓ Update completed** with the new version. If it fails, it shows why and offers **Retry**.
  - A push notification arrives even when the app is closed (`update_done` / `update_failed`).
  - If Fused OS restarts itself during the update, it finishes the job when it starts again. The app also picks up an update that is already running, for example one started from another phone.
  - A Fused OS folder with local changes (Moonraker's "Repo is dirty") is reset before updating, so it doesn't get stuck.
  - Printers installed without git (Creality K2 zip installs) update from the GitHub zip the same way.
  - The update refuses to start while the printer is printing. OS packages ("system") stay on the Updates page.
- Printers still on older Fused OS fall back to the old update call, with rough progress.
- New `guard/fused_ota.py` with tests (`tests/test_ota.py`).

### v0.30.0
- New **Cameras** page (Camera & AI in the menu): every camera Moonraker knows about, side by side. If none is connected, the page shows how to add one.
- **Full view:** tap any camera (on the Cameras page, the dashboard panel, the Guard page or Fused Touch) to open it full screen. Switch cameras with ◀ ▶, the arrow keys or a swipe. The full-screen button fills the whole display. Close with ✕ or Esc. Closing stops the stream so the Pi isn't decoding it in the background.
- Fused Touch: the Camera tile opens the full view, and says "Cameras" when more than one is connected.

### v0.29.8
- Error explainer: Klipper's `I2C request to addr … reports error START_NACK` is now explained, with the common sensor addresses (42 = LDC1612 eddy probe such as BTT Eddy or Cartographer).

### v0.29.7
- Touch fix for a Raspberry Pi 4 with a ribbon camera and a DSI screen (such as the BTT PI TFT50). They share one I2C bus, so with the camera connected the touch driver could fail at boot (`edt_ft5x06 … error -5`) and touch stayed dead. `kiosk.sh` now installs `fused-touch-fix.service`, which binds the touch chip again after boot. `kiosk.sh --remove` removes it.


