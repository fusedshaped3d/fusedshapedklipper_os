import os, sys, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "guard"))
from fused_revive import Revive

class MR:
    def __init__(s): s.state="ready"; s.up=True; s.calls=[]
    def _req(s, path, data=None, timeout=10):
        if not s.up and path=="/server/info": raise OSError("refused")
        s.calls.append(path)
        if path=="/server/info": return {"klippy_state": s.state, "klippy_message": "MCU shutdown"}
        if path=="/printer/firmware_restart" and not getattr(s,"stuck",0): s.state="ready"
        return {}
    def gcode(s, g): s.calls.append("G:"+g)

class T(unittest.TestCase):
    def mk(s, **c):
        s.t=[1000.0]; s.mr=MR(); s.sv=[]
        return Revive(dict(revive_grace=8, **c), s.mr, "", sh=lambda x: s.sv.append(x), now=lambda: s.t[0])
    def test_shutdown_firmware_restart(s):
        r=s.mk(); s.mr.state="shutdown"
        s.assertIsNone(r.tick()); s.t[0]+=9
        s.assertEqual(r.tick(),"firmware_restart"); s.t[0]+=3; r.tick()
        s.assertEqual(r.last["state"],"recovered")
    def test_moonraker_down_restarts_service(s):
        r=s.mk(); s.mr.up=False; r.tick(); s.t[0]+=9
        s.assertEqual(r.tick(),"moonraker_service"); s.assertEqual(s.sv,["moonraker"])
    def test_ladder_and_cap(s):
        r=s.mk(revive_max=2); s.mr.state="error"; s.mr.stuck=1
        r.tick(); acts=[]
        for _ in range(6):
            s.t[0]+=20
            a=r.tick()
            if a: acts.append(a)
        s.assertEqual(len(acts),2); s.assertEqual(r.last["state"],"gave_up")
if __name__=="__main__": unittest.main()
