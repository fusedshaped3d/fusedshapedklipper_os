"""fused_deps: missing packages are installed one by one; a failing one doesn't block the rest.

    python3 tests/test_deps.py
"""
import os, sys, tempfile
sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "guard"))
import fused_deps

fused_deps.STATUS_FILE = os.path.join(tempfile.mkdtemp(), "deps.log")
fails = 0


def check(name, cond):
    global fails
    print(("ok   " if cond else "FAIL ") + name)
    fails += 0 if cond else 1


present = {"numpy", "PIL", "websockets"}
calls = []


def checker(m):
    return m in present


def installer(req):
    calls.append(req)
    if req.startswith("onnxruntime"):
        return False, "no wheel for this platform"
    mod = {"pynacl": "nacl", "segno": "segno", "zeroconf": "zeroconf", "nfcpy": "nfc"}[req.split(">")[0]]
    present.add(mod)
    return True, ""


r = fused_deps.ensure({"detector": "v4"}, installer, checker)
check("installs only the missing core packages", sorted(c.split(">")[0] for c in calls) == ["pynacl", "segno", "zeroconf"])
check("reports them as installed", len(r["installed"]) == 3 and not r["failed"])
check("present ones are left alone", len(r["ok"]) == 3)

calls.clear()
r = fused_deps.ensure({"detector": "onnx", "nfc_device": "tty:USB0:pn532"}, installer, checker)
check("optional packages only when configured", sorted(c.split(">")[0] for c in calls) == ["nfcpy", "onnxruntime"])
check("a failing package is reported", list(r["failed"]) == ["onnxruntime>=1.17"])
check("and does not stop the others", "nfcpy>=1.0.4" in r["installed"])

calls.clear()
fused_deps.ensure(None, installer, checker)
check("second run installs nothing", calls == [])
check("status log written", os.path.getsize(fused_deps.STATUS_FILE) > 0)

print("%d failed" % fails)
sys.exit(1 if fails else 0)
