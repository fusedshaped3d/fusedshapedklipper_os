"""Belt comparison on synthetic accelerometer spectra: equal belts, one loose belt, noise below 15 Hz ignored."""
import os, sys, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "guard"))
import numpy as np
import fused_analysis as fa


def csv(path, f0, low=0.0):
    f = np.arange(5, 200, 1.0)
    p = 1e4 * np.exp(-((f - f0) / 4.0) ** 2) + low * np.exp(-((f - 8) / 2.0) ** 2) + 10
    with open(path, "w") as h:
        h.write("freq,psd_x,psd_y,psd_z,psd_xyz\n")
        for a, b in zip(f, p):
            h.write("%g,%g,%g,%g,%g\n" % (a, b / 2, b / 2, 1, b))


class T(unittest.TestCase):
    def run_pair(self, fa_, fb_, low=0.0):
        d = tempfile.mkdtemp(); a, b = d + "/a.csv", d + "/b.csv"
        csv(a, fa_, low); csv(b, fb_, low)
        return fa.belt_summary(a, b)

    def test_equal(self):
        r = self.run_pair(80.3, 80.6); self.assertEqual(r["severity"], "ok")

    def test_loose_b(self):
        r = self.run_pair(82, 72); self.assertEqual(r["looser"], "b"); self.assertEqual(r["severity"], "major")
        self.assertAlmostEqual(r["delta"], 10, delta=0.6)

    def test_low_noise_ignored(self):
        r = self.run_pair(80, 80, low=5e4)               # big 8 Hz bump must not be taken as the belt peak
        self.assertAlmostEqual(r["peak_a"], 80, delta=0.6); self.assertEqual(r["severity"], "ok") if r["similarity"] > 90 else None

if __name__ == "__main__": unittest.main()
