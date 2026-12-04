"""AI first-layer check on synthetic frames: good layer, gappy layer, blobs outside the part, nothing printed."""
import configparser, io, os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "guard"))
import numpy as np
import fused_guard as fg
from PIL import Image


def jpeg(a):
    b = io.BytesIO(); Image.fromarray(a.astype("uint8")).save(b, "JPEG"); return b.getvalue()


class T(unittest.TestCase):
    def mk(self):
        cp = configparser.ConfigParser(); cp.read_dict({"guard": {}})
        G = fg.Guard.__new__(fg.Guard)
        G.cfg = cp["guard"]; G.img = fg.Img(); G.dir = tempfile.mkdtemp(); G.res = {"first_layer": {}}
        G.r_bed = [0.0, 0.0, 1.0, 1.0]; G.trig = []
        G.trigger = lambda c, m, st, ccfg, score=1.0: (G.trig.append(m), G.res.__setitem__(c, {"state": "alert", "msg": m}))
        fg.annotate = lambda j, box, label, ok=False: j
        rng = np.random.default_rng(1)
        G.pre = (60 + rng.normal(0, 3, (240, 320))).clip(0, 255)
        G.foot0 = np.zeros((240, 320), bool); G.foot0[80:160, 100:220] = True
        return G

    def run_case(self, paint):
        G = self.mk(); g = G.pre.copy(); paint(g)
        G.first_layer(g, jpeg(g), {}, (np.ones((240, 320), bool), G.foot0))
        return G

    def test_good(self):
        G = self.run_case(lambda g: g.__setitem__((slice(80, 160), slice(100, 220)), 200))
        self.assertEqual(G.res["first_layer"]["state"], "ok"); self.assertGreater(G.res["first_layer"]["quality"], 80)
        self.assertTrue(os.path.exists(os.path.join(G.dir, "guard_first_layer.jpg")))

    def test_gaps(self):
        def p(g):
            g[80:160:8, 100:220] = 200               # thin separated lines: most of the area empty
        G = self.run_case(p)
        self.assertEqual(G.res["first_layer"]["state"], "alert"); self.assertIn("incomplete", G.trig[0])

    def test_stray(self):
        def p(g):
            g[80:160, 100:220] = 200; g[10:70, 10:300] = 200; g[170:235, 10:300] = 200
        G = self.run_case(p)
        self.assertIn("outside the part", G.trig[0])

    def test_nothing(self):
        G = self.run_case(lambda g: None)
        self.assertIn("Nothing visible", G.trig[0])

if __name__ == "__main__": unittest.main()
