"""Experiment: where do clicks come from? Steady recording, then stalls."""
import array, os, sys, time, unittest
sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import test_mac as t
class X(t.BlackHole):
    def scan(self, seconds, what):
        n = int(seconds * t.RATE); prev = None; hits = []
        for k in range(0, n, 4410):
            left = array.array("h", self.pipe.read(4410 * 4))[0::2]
            if prev is not None: left.insert(0, prev)
            hits += [(round((k + i) / t.RATE, 3), left[i + 1] - left[i]) for i in range(len(left) - 1) if abs(left[i + 1] - left[i]) > 540]
            for i in range(len(left) - 1):
                if abs(left[i + 1] - left[i]) > 540 and len(hits) < 30: print('PY at', k + i, 'in chunk', i, list(left[max(0, i - 3):i + 5]), flush=True)
            prev = left[-1]
        print("SCAN %s: %d clicks %s" % (what, len(hits), hits[:12]), flush=True)
    def test_all(self):
        self.peak(0.1)
        self.scan(70, "steady 100 s"); time.sleep(0.1); print("TOTAL seen since start is in the scan above", flush=True)
        for s in ():
            time.sleep(s); self.scan(12, "after stall %d s" % s)
for n in list(vars(t.BlackHole)):
    if n.startswith("test_"): setattr(X, n, None)
del t.BlackHole, t.MenuBarApp
unittest.main(argv=["x", "X.test_all"])
