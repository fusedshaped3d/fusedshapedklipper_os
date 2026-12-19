#!/usr/bin/env python3
"""Fused Hardware scan - finds and identifies every part connected to the printer host.

Sources:
  USB         /sys/bus/usb/devices/*/ (vendor:product id, maker, product name) matched against a
              device table: Klipper boards, RP2040/RP2350/STM32 bootloaders, CAN adapters, USB-serial
              chips, cameras, touch screens, accelerometers, probes, NFC readers
  Serial      /dev/serial/by-id/ (Klipper boards report their chip in the name)
  Cameras     /sys/class/video4linux/ (capture devices only), compared with Moonraker's webcams
  Displays    /sys/class/drm/*/status (HDMI, DSI) and the fused-kiosk service
  I2C         /dev/i2c-* probed with i2cdetect (read-only quick mode); addresses mapped to the
              usual chips (BME280, INA226, SHT3x, PN532, LDC1612, ADXL345, LIS2DW, SSD1306, ...)
  CAN         /sys/class/net/can* state and bitrate
  Klipper     every configured part (MCUs, steppers + drivers, heaters, fans, sensors, probes,
              accelerometers, LEDs, filament sensors) with its live state
Each part gets a status: ok (found and set up), new (found but not set up: with the config to add),
missing (set up but not found), and the scan suggests what to connect for the features you lack.
"""
import glob, json, os, re, subprocess, time

USB = {  # vid:pid -> (kind, name)
    "1d50:614e": ("mcu", "Klipper board (USB)"), "1d50:606f": ("can", "CAN adapter (candleLight / Klipper USB-CAN bridge)"),
    "2e8a:0003": ("boot", "RP2040 in BOOTSEL mode"), "2e8a:000f": ("boot", "RP2350 in BOOTSEL mode"), "2e8a:000a": ("mcu", "Raspberry Pi Pico (USB serial)"),
    "2e8a:0009": ("mcu", "Raspberry Pi Pico 2 (USB serial)"), "0483:df11": ("boot", "STM32 in DFU mode"), "0483:5740": ("mcu", "STM32 USB serial"),
    "1a86:7523": ("serial", "CH340 USB-serial"), "1a86:55d4": ("serial", "CH9102 USB-serial"), "0403:6001": ("serial", "FTDI USB-serial"),
    "10c4:ea60": ("serial", "CP210x USB-serial"), "067b:2303": ("serial", "PL2303 USB-serial"), "04d8:e72b": ("probe", "Beacon eddy probe"),
    "0eef:0005": ("touch", "eGalax touch screen"), "222a:0001": ("touch", "ILITEK touch screen"), "0416:5020": ("touch", "Winbond touch screen"),
    "072f:2200": ("nfc", "ACS ACR122U NFC reader"), "04cc:2533": ("nfc", "NXP PN533 NFC reader"),
}
USB_NAME = [  # product string patterns, checked when the id is generic
    (r"cartographer", "probe", "Cartographer eddy probe"), (r"beacon", "probe", "Beacon eddy probe"), (r"eddy", "probe", "BTT Eddy probe"),
    (r"adxl|accel", "accel", "USB accelerometer"), (r"camera|webcam|uvc|video|hd pro|c9\d\d|brio|endoscope|microscope", "camera", "USB camera"),
    (r"touch", "touch", "Touch screen"), (r"pn53\d", "nfc", "PN53x NFC reader"), (r"klipper", "mcu", "Klipper board"),
]
I2C = {0x76: "BME280 / BMP280 (temperature, humidity, pressure)", 0x77: "BME280 / BME680 (temperature, humidity, air quality)",
       0x40: "INA219 / INA226 current sensor, or HTU21D", 0x41: "INA219 / INA226 current sensor", 0x44: "SHT3x humidity sensor or INA226",
       0x45: "SHT3x humidity sensor or INA226", 0x24: "PN532 NFC reader", 0x2a: "LDC1612 eddy probe", 0x2b: "LDC1612 eddy probe",
       0x53: "ADXL345 accelerometer", 0x1d: "ADXL345 accelerometer", 0x18: "LIS2DW / LIS3DH accelerometer", 0x19: "LIS2DW / LIS3DH accelerometer",
       0x68: "MPU-6050 / MPU-9250 accelerometer (or RTC)", 0x3c: "SSD1306 / SH1106 OLED display", 0x3d: "SSD1306 OLED display",
       0x48: "ADS1115 ADC", 0x33: "MLX90640 thermal camera", 0x59: "SGP40 VOC sensor", 0x70: "I2C multiplexer (TCA9548A)", 0x5a: "MLX90614 IR thermometer"}
I2C_CFG = {0x76: ("bme280", "[temperature_sensor chamber]\nsensor_type: BME280\ni2c_address: 118\ni2c_mcu: host\ni2c_bus: i2c.1"),
           0x77: ("bme280", "[temperature_sensor chamber]\nsensor_type: BME280\ni2c_address: 119\ni2c_mcu: host\ni2c_bus: i2c.1"),
           0x44: ("sht3x", "[temperature_sensor chamber]\nsensor_type: SHT3X\ni2c_mcu: host\ni2c_bus: i2c.1"),
           0x53: ("adxl345", "[adxl345]\ni2c_mcu: host\ni2c_bus: i2c.1   # or wire it to SPI for full speed"),
           0x24: ("pn532", "nfc_device = i2c:1:pn532   # in fused/guard.conf"),
           0x2a: ("ldc1612", "[probe_eddy_current btt_eddy]\nsensor_type: ldc1612\ni2c_mcu: host\ni2c_bus: i2c.1")}


def _read(p):
    try:
        return open(p).read().strip()
    except Exception:
        return ""


def _run(cmd, t=6):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=t).stdout
    except Exception:
        return ""


def scan(cfgset, objs, webcams, guard_cfg):
    out = {"time": time.time(), "parts": [], "suggest": []}
    P = out["parts"]
    def part(cat, name, status, detail="", config="", src=""):
        P.append({"cat": cat, "name": name, "status": status, "detail": detail, "config": config, "src": src})
    cfg_text = json.dumps(cfgset).lower()
    serials = {os.path.basename(p): os.path.realpath(p) for p in glob.glob("/dev/serial/by-id/*")}
    used_serial = {str(v.get("serial", "")) for k, v in cfgset.items() if k == "mcu" or k.startswith("mcu ")}
    used_can = {str(v.get("canbus_uuid", "")) for k, v in cfgset.items() if k == "mcu" or k.startswith("mcu ")}
    # ---- USB devices
    for d in glob.glob("/sys/bus/usb/devices/*"):
        vid, pid = _read(d + "/idVendor"), _read(d + "/idProduct")
        if not vid or _read(d + "/bDeviceClass") == "09":           # skip hubs
            continue
        key = "%s:%s" % (vid, pid); prod = _read(d + "/product"); mfr = _read(d + "/manufacturer")
        kind, name = USB.get(key, (None, None))
        for rx, k2, n2 in USB_NAME:
            if re.search(rx, (prod + " " + mfr).lower()):
                kind, name = (kind if kind in ("mcu", "can", "boot") and k2 == "mcu" else k2), n2 if not name or k2 != "mcu" else name
                break
        if not kind:
            continue
        label = "%s%s" % (name, (" · " + prod) if prod and prod.lower() not in name.lower() else "")
        if kind == "boot":
            part("Controller boards", label, "new", "board is waiting for firmware: build and flash Klipper (make menuconfig, make flash)", "", key)
        elif kind in ("camera", "touch", "nfc", "probe", "accel", "serial"):
            pass                                                     # reported by their own sections below
        elif kind == "can":
            part("Controller boards", label, "ok", "CAN bus adapter", "", key)
    # ---- serial boards
    for n, real in serials.items():
        m = re.search(r"Klipper_([a-z0-9]+)", n)
        chip = m.group(1) if m else ("CH340/serial" if "1a86" in n or "CH340" in n else "serial device")
        path = "/dev/serial/by-id/" + n
        if path in used_serial or real in used_serial:
            part("Controller boards", "%s board" % chip.upper(), "ok", "connected at %s" % n[:60], "", path)
        elif m:
            part("Controller boards", "%s board" % chip.upper(), "new", "Klipper is running on it but printer.cfg does not use it yet",
                 "[mcu %s]\nserial: %s" % (re.sub(r"[^a-z0-9]", "", chip)[:10] or "extra", path), path)
        else:
            part("USB devices", "USB-serial adapter (%s)" % chip, "info", n[:70], "", path)
    for k, v in cfgset.items():
        if (k == "mcu" or k.startswith("mcu ")) and v.get("serial") and v["serial"] not in serials and not os.path.exists(str(v["serial"])):
            part("Controller boards", "MCU '%s'" % (k[4:] or "mcu"), "missing", "printer.cfg points at %s but nothing is connected there" % v["serial"], "", k)
        if (k == "mcu" or k.startswith("mcu ")) and v.get("canbus_uuid"):
            part("Controller boards", "MCU '%s' (CAN)" % (k[4:] or "mcu"), "ok" if ("mcu " + k[4:] if k != "mcu" else "mcu") in objs else "missing", "CAN uuid %s" % v["canbus_uuid"], "", k)
    # ---- CAN interfaces
    for c in glob.glob("/sys/class/net/can*"):
        st = _read(c + "/operstate"); br = re.search(r"bitrate (\d+)", _run(["ip", "-details", "link", "show", os.path.basename(c)]))
        part("Controller boards", "CAN interface %s" % os.path.basename(c), "ok" if st in ("up", "unknown") else "missing",
             "state %s%s" % (st, (", %s kbit/s" % (int(br.group(1)) // 1000)) if br else ""), "", c)
    # ---- cameras
    cams_used = " ".join(json.dumps(w) for w in webcams).lower()
    seen = set()
    # ribbon (CSI) cameras: IMX219, IMX708 ... work through libcamera, so crowsnest needs camera-streamer, not ustreamer
    lc = _run(["rpicam-hello", "--list-cameras"]) or _run(["libcamera-hello", "--list-cameras"])
    for m in re.finditer(r"^\s*\d+\s*:\s*(\w+)\s*\[[^\]]*\]\s*\(([^)]+)\)", lc, re.M):
        sensor, path = m.group(1), m.group(2)
        seen.add(sensor)
        configured = bool(webcams)
        part("Cameras", "%s ribbon camera" % sensor.upper(), "ok" if configured else "new",
             path + ("" if configured else ": found, but not streaming yet (crowsnest with camera-streamer)"),
             "" if configured else "# ~/printer_data/config/crowsnest.conf\n[cam 1]\nmode: camera-streamer\nenable_rtsp: false\nport: 8080\n"
             "device: %s\nresolution: 1280x720\nmax_fps: 15" % path, path)
    for v in sorted(glob.glob("/sys/class/video4linux/video*")):
        name = _read(v + "/name"); idx = _read(v + "/index")
        if idx not in ("", "0") or name in seen or re.search(r"bcm2835|codec|isp|hevc|rpivid|pispbe|rp1-cfe|unicam", name, re.I):
            continue
        seen.add(name)
        dev = "/dev/" + os.path.basename(v)
        configured = bool(webcams) and (os.path.basename(v) in cams_used or len(webcams) >= len(seen))
        part("Cameras", name or "Camera", "ok" if configured else "new", dev + ("" if configured else ": not added to Moonraker / crowsnest yet"),
             "" if configured else "# ~/printer_data/config/crowsnest.conf\n[cam 1]\nmode: ustreamer\ndevice: %s\nresolution: 1280x720\nmax_fps: 15" % dev, dev)
    for w in webcams:
        if not seen:
            part("Cameras", "Webcam '%s'" % w.get("name", "?"), "missing", "set up in Moonraker but no camera is plugged in", "", w.get("name", ""))
    # ---- displays
    kiosk = any(os.path.exists("/etc/systemd/system/%s.service" % n) for n in ("fused-touch", "fused-kiosk"))
    for s in glob.glob("/sys/class/drm/card*-*/status"):
        if _read(s) == "connected":
            n = os.path.basename(os.path.dirname(s)).split("-", 1)[1]
            modes = _read(os.path.dirname(s) + "/modes").split("\n")[0]
            part("Displays", "%s display" % n.split("-")[0], "ok" if kiosk else "new", "%s%s" % (modes or "connected", "" if kiosk else ": not used yet"),
                 "" if kiosk else "~/fused-os/scripts/kiosk.sh   # opens Fused OS full-screen on it", n)
    for d in glob.glob("/sys/bus/usb/devices/*"):
        prod = (_read(d + "/product") + " " + _read(d + "/manufacturer")).lower()
        if "touch" in prod or "%s:%s" % (_read(d + "/idVendor"), _read(d + "/idProduct")) in ("0eef:0005", "222a:0001", "0416:5020"):
            part("Displays", "Touch panel (%s)" % _read(d + "/product"), "ok", "USB touch input", "", d)
    # ---- I2C
    for bus in sorted(glob.glob("/dev/i2c-*")):
        b = bus.rsplit("-", 1)[1]
        if b not in ("1", "3", "4", "5", "6"):
            continue
        txt = _run(["i2cdetect", "-y", "-q", b], 8)
        for line in txt.splitlines()[1:]:
            row = line.split(":")
            if len(row) < 2:
                continue
            base = int(row[0], 16)
            for i, c in enumerate(row[1].split()):
                if c not in ("--", "UU") and re.match(r"^[0-9a-f]{2}$", c):
                    a = base + i; desc = I2C.get(a, "unknown I2C device")
                    key, cfgsnip = I2C_CFG.get(a, (None, ""))
                    used = key and key in cfg_text or (a == 0x24 and "nfc_device" in json.dumps(guard_cfg))
                    part("Sensors", "%s (0x%02x, bus %s)" % (desc, a, b), "ok" if used else "new", "on the Pi's I2C" + ("" if used else ": not set up yet"), "" if used else cfgsnip, "i2c-%s-0x%02x" % (b, a))
    # ---- Klipper parts
    for k, v in cfgset.items():
        t = k.split(" ")[0]; nm = k.split(" ", 1)[1] if " " in k else k
        if t.startswith("stepper_") or t == "extruder" or re.match(r"extruder\d+$", t):
            drv = next((dk.split(" ")[0].upper() for dk in cfgset if dk.endswith(" " + k) and dk.startswith("tmc")), "driver")
            cur = next((cfgset[dk].get("run_current") for dk in cfgset if dk.endswith(" " + k) and dk.startswith("tmc")), None)
            if t.startswith("stepper_") or "step_pin" in v:
                part("Motors & drivers", k, "ok", "%s%s · %s mm/rev · %sx" % (drv, " %.2f A" % float(cur) if cur else "", v.get("rotation_distance", "?"), v.get("microsteps", "?")), "", k)
        if t in ("extruder",) or re.match(r"extruder\d+$", t) or t in ("heater_bed", "heater_generic"):
            part("Heaters", k, "ok", "%s · max %s °C" % (v.get("sensor_type", "?"), v.get("max_temp", "?")), "", k)
        if t in ("fan", "heater_fan", "controller_fan", "fan_generic", "temperature_fan"):
            part("Fans", k, "ok", "speed sensor" if v.get("tachometer_pin") else "no speed sensor (add tachometer_pin for fan checks)", "", k)
        if t in ("temperature_sensor",):
            part("Sensors", k, "ok", v.get("sensor_type", ""), "", k)
        if t in ("probe", "bltouch", "probe_eddy_current", "cartographer", "beacon", "smart_effector"):
            part("Probes & accelerometers", k, "ok", t, "", k)
        if t in ("adxl345", "lis2dw", "lis3dh", "mpu9250", "icm20948"):
            part("Probes & accelerometers", k, "ok", t.upper(), "", k)
        if t in ("filament_switch_sensor", "filament_motion_sensor", "hall_filament_width_sensor"):
            part("Sensors", k, "ok", t.replace("_", " "), "", k)
        if t in ("neopixel", "led", "dotstar", "pca9632"):
            part("Lights", k, "ok", "%s LED%s" % (v.get("chain_count", 1), "s" if str(v.get("chain_count", 1)) != "1" else ""), "", k)
    # ---- suggestions: features you could unlock
    has = lambda *ts: any(k.split(" ")[0] in ts for k in cfgset)
    if not has("probe", "bltouch", "probe_eddy_current", "cartographer", "beacon"):
        out["suggest"].append({"part": "Bed probe", "why": "bed mesh, Z offset, probe repeatability", "config": "[probe] or an eddy probe (templates in fused/probes/)"})
    if not has("adxl345", "lis2dw", "lis3dh", "mpu9250", "icm20948"):
        out["suggest"].append({"part": "Accelerometer", "why": "input shaper, belt check, motor vibration trend", "config": "[adxl345] + [resonance_tester]"})
    if not any(k.startswith("temperature_sensor chamber") for k in cfgset):
        out["suggest"].append({"part": "Chamber sensor (BME280)", "why": "heater model accuracy, filament humidity", "config": I2C_CFG[0x76][1]})
    if not has("filament_switch_sensor", "filament_motion_sensor"):
        out["suggest"].append({"part": "Filament sensor per tool", "why": "runout and backup spool", "config": "[filament_switch_sensor t0]\nswitch_pin: ^<pin>\nrunout_gcode: FUSED_RUNOUT TOOL=0"})
    if not any(p["cat"] == "Cameras" for p in P):
        out["suggest"].append({"part": "USB camera", "why": "AI Guard, timelapse, plate checks", "config": "plug it in and run the scan again"})
    out["counts"] = {s: sum(p["status"] == s for p in P) for s in ("ok", "new", "missing")}
    return out
