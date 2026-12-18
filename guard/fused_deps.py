"""Fused OS: make sure the Python packages the services need are installed.

Runs when fused-guard starts (after every Fused OS update, because the update restarts it).
Each missing package is installed on its own into the service's own virtualenv, so one
package that can't build on this board (onnxruntime on 32-bit Pi OS, nfcpy ...) never
blocks the others - and nobody has to SSH in to run pip by hand.
"""
import importlib, logging, os, subprocess, sys, time

log = logging.getLogger("fused-deps")

# module to import -> pip requirement. Core: the services need them.
CORE = [
    ("numpy", "numpy>=1.24"),
    ("PIL", "pillow>=10.0"),
    ("nacl", "pynacl>=1.5"),          # phone + display pairing, relay
    ("websockets", "websockets>=12.0"),
    ("segno", "segno>=1.6"),          # pairing QR code
    ("zeroconf", "zeroconf>=0.130"),  # find the printer by ID on the LAN
]
# only when the configuration asks for them
OPTIONAL = {
    "onnx": ("onnxruntime", "onnxruntime>=1.17"),
    "nfc": ("nfc", "nfcpy>=1.0.4"),
}

# a bundled pure-Python stand-in exists: a failed install only costs speed (Creality/OpenWrt boards without a compiler)
FALLBACK = {"nacl": "fused_nacl (bundled)", "websockets": "vendor/websockets", "segno": "vendor/segno",
            "zeroconf": "LAN discovery off (the app uses the relay)",
            "numpy": "camera AI off (Fused Cloud and the other services run)",
            "PIL": "camera AI off (Fused Cloud and the other services run)"}

STATUS_FILE = os.path.expanduser(os.environ.get("FUSED_DEPS_LOG", "~/printer_data/logs/fused-deps.log"))


def have(module):
    try:
        importlib.import_module(module)
        return True
    except Exception:
        return False


def have_pip():
    try:
        return subprocess.run([sys.executable, "-m", "pip", "--version"], capture_output=True, timeout=60).returncode == 0
    except Exception:
        return False


def pip_install(req, timeout=600):
    cmd = [sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check", req]
    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode == 0, (r.stderr or r.stdout).strip()[-400:]
    except Exception as e:
        return False, str(e)


def wanted(cfg=None):
    want = list(CORE)
    get = (lambda k, d="": cfg.get(k, d)) if cfg is not None else (lambda k, d="": d)
    if get("detector", "").strip().lower() == "onnx":
        want.append(OPTIONAL["onnx"])
    if get("nfc_device", "").strip():
        want.append(OPTIONAL["nfc"])
    # deps_skip = numpy, PIL   (set by install_klipper_device.sh on boards that can't build them, e.g. MIPS K1)
    skip = {m.strip() for m in get("deps_skip", "").split(",") if m.strip()}
    return [w for w in want if w[0] not in skip]


def ensure(cfg=None, installer=pip_install, checker=have):
    """Install whatever is missing. Returns {"installed": [...], "failed": {req: why}, "ok": [...]}."""
    res = {"installed": [], "failed": {}, "ok": [], "fallback": {}}
    pip_ok = None
    allw = list(CORE)
    if cfg is not None:
        allw = [w for w in allw if w not in wanted(cfg)]
        for module, req in allw:                # skipped on purpose: report the stand-in, try nothing
            if module in FALLBACK and not checker(module):
                res["fallback"][req] = FALLBACK[module]
    for module, req in wanted(cfg):
        if checker(module):
            res["ok"].append(req)
            continue
        if installer is pip_install:
            if pip_ok is None:
                pip_ok = have_pip()
            if not pip_ok:
                if module in FALLBACK:
                    res["fallback"][req] = FALLBACK[module]
                    log.info("%s not installed and no pip on this board: %s", req, FALLBACK[module])
                else:
                    res["failed"][req] = "pip is not available"
                continue
        log.warning("missing Python package %s: installing", req)
        ok, why = installer(req)
        importlib.invalidate_caches()
        if ok and checker(module):
            res["installed"].append(req)
            log.info("installed %s", req)
        elif module in FALLBACK:
            res["fallback"][req] = FALLBACK[module]
            log.warning("could not install %s, using %s", req, FALLBACK[module])
        else:
            res["failed"][req] = why or "install failed"
            log.error("could not install %s: %s", req, why)
    try:
        os.makedirs(os.path.dirname(STATUS_FILE), exist_ok=True)
        with open(STATUS_FILE, "a") as f:
            f.write("%s installed=%s failed=%s\n" % (time.strftime("%Y-%m-%d %H:%M:%S"),
                                                    ",".join(res["installed"]) or "-",
                                                    ";".join("%s: %s" % kv for kv in res["failed"].items()) or "-"))
    except Exception:
        pass
    return res
