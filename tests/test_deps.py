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


# board without pip (Creality K1/K2): no install attempts; bundled stand-ins reported, nothing "failed" that has one
saved = fused_deps.have_pip
fused_deps.have_pip = lambda: False
present.clear()
calls.clear()
r = fused_deps.ensure(None, fused_deps.pip_install, lambda m: False)   # real installer path: must not run pip
check("no pip: nothing attempted", calls == [] and not r["installed"])
check("no pip: nacl/websockets/segno use the bundled copies",
      all(any(k.startswith(p) for k in r["fallback"]) for p in ("pynacl", "websockets", "segno")))
check("no pip: core packages with a fallback are not failures", not r["failed"])
fused_deps.have_pip = saved

calls.clear(); present.clear(); present.update({"websockets", "segno", "zeroconf"})
r = fused_deps.ensure({"deps_skip": "numpy, PIL, nacl"}, installer, checker)
check("deps_skip: skipped packages are never installed", calls == [])
check("deps_skip: their stand-ins are reported", "numpy>=1.24" in r["fallback"] and "pynacl>=1.5" in r["fallback"])
print("%d failed" % fails)
sys.exit(1 if fails else 0)
