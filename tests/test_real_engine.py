"""The real OwnTone sending AirPlay to six simulated speakers. Linux only.

Skipped unless PODPIPE_ENGINE names the folder OwnTone was installed into (the
one holding sbin/owntone). It also needs shairport-sync, an open-source AirPlay
receiver, and a running avahi-daemon. .github/workflows/test.yml sets this up.

What it adds to the quick tests: it catches a new OwnTone release that changes
its API or stops keeping speakers together, and it shows whether tests/fakes/owntone
is still telling the truth.

What it cannot show: shairport-sync here speaks AirPlay 1, while HomePods speak
AirPlay 2. Only real HomePods can show that an Apple update broke something.

It announces its speakers on the local network, so other devices may see "Test
Pod 1" to "Test Pod 6" while it runs.
"""
import array
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from test_pods import Podpipe  # noqa: E402
from test_podtap import compile_podtap  # noqa: E402

PREFIX = os.environ.get("PODPIPE_ENGINE")
SPEAKERS = 6
BYTES_PER_SECOND = 44100 * 4
# Before the sound starts, shairport-sync plays noise of 0 and -1 rather than
# true silence. Anything beyond this is the chime
QUIET = 50


def first_loud(data):
    """Index of the first sample in data (bytes) that is not quiet, or None."""
    samples = array.array("h", data)
    return next((i for i, s in enumerate(samples) if abs(s) > QUIET), None)


class Speaker:
    """One simulated speaker, recording what it plays from the first loud sample."""

    def __init__(self, folder, n):
        self.name = "Test Pod %d" % n
        self.sound = bytearray()
        self.first = None  # When the first loud sample was played
        pipe = os.path.join(folder, "%d.pipe" % n)
        config = os.path.join(folder, "%d.conf" % n)
        os.mkfifo(pipe)
        with open(config, "w") as f:
            # Applying volume can add random dither, and recordings could not be
            # compared, so it records at full level whatever volume is asked for
            f.write('general = { ignore_volume_control = "yes"; name = "%s"; port = %d; udp_port_base = %d; '
                    'airplay_device_id_offset = %d; output_backend = "pipe"; };\n'
                    'pipe = { name = "%s"; };\n' % (self.name, 5300 + 10 * n, 6300 + 100 * n, n, pipe))
        threading.Thread(target=self.record, args=(pipe,), daemon=True).start()
        self.process = subprocess.Popen(["shairport-sync", "-c", config], stdout=subprocess.DEVNULL,
                                        stderr=subprocess.DEVNULL)

    def record(self, pipe):
        while True:
            with open(pipe, "rb") as f:
                while True:
                    data = f.read(1024)  # 6 ms, always whole frames
                    if len(data) < 1024:
                        break
                    if self.first is None:
                        start = first_loud(data)
                        if start is None:
                            continue
                        self.first = time.monotonic()
                        data = data[start * 2:]
                    self.sound += data

    def forget(self):
        self.first = None
        self.sound = bytearray()

    def stop(self):
        self.process.kill()
        self.process.wait()


class RealEngine(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        if not PREFIX:
            raise unittest.SkipTest("PODPIPE_ENGINE is not set")
        if not shutil.which("shairport-sync"):
            raise unittest.SkipTest("needs shairport-sync")
        folder = tempfile.mkdtemp(prefix="podpipe-speakers-")
        cls.addClassCleanup(shutil.rmtree, folder)
        cls.pods = []
        for n in range(1, SPEAKERS + 1):
            cls.pods.append(Speaker(folder, n))
            cls.addClassCleanup(cls.pods[-1].stop)

        cls.p = Podpipe([])
        cls.addClassCleanup(cls.p.remove)
        usr = cls.p.path("engine/usr")
        shutil.rmtree(usr)
        shutil.copytree(PREFIX, usr, symlinks=True)
        os.makedirs(os.path.join(usr, "bin"), exist_ok=True)
        # There is no BlackHole here, so "on" gets the chime instead. exec -a keeps
        # the name by which ./pods recognises the process
        compile_podtap(cls.p.path("real-podtap"))
        with open(os.path.join(usr, "bin/podtap"), "w") as f:
            f.write('#!/bin/bash\nif [ "$1" = --volume ]; then exit 1; fi\n'
                    'exec -a "$0" "%s" --tone "${@: -1}"\n' % cls.p.path("real-podtap"))
        os.chmod(os.path.join(usr, "bin/podtap"), 0o755)

    def pod(self, *args):
        """Like Podpipe.run, but with the real waiting times."""
        result = subprocess.run([sys.executable, self.p.pods] + list(args), env=self.p.env,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=120,
                                universal_newlines=True)
        return result.returncode, result.stdout

    def ok(self, *args):
        code, out = self.pod(*args)
        self.assertEqual(code, 0, "pods %s\n%s\n%s" % (" ".join(args), out, self.pod("log")[1]))
        return out

    def test_six_speakers(self):
        # One long test, because the steps depend on each other
        names = [s.name for s in self.pods]
        found = [s["name"] for s in json.loads(self.ok("list", "--json"))]
        self.assertTrue(set(names) <= set(found), found)
        self.ok("pick", *names)

        with self.subTest("all six play the same sound together"):
            self.ok("tone")
            for s in self.pods:
                self.assertIsNotNone(s.first, s.name + " was silent")
            spread = max(s.first for s in self.pods) - min(s.first for s in self.pods)
            print("\nfirst sound from six speakers within %.1f ms" % (spread * 1000))
            self.assertLess(spread, 0.1)
            # Not one sample different for the first 5 s
            first = bytes(self.pods[0].sound[:5 * BYTES_PER_SECOND])
            self.assertEqual(len(first), 5 * BYTES_PER_SECOND)
            for s in self.pods[1:]:
                self.assertTrue(s.sound[:len(first)] == first, s.name + " differs")

        with self.subTest("the volume reaches the engine"):
            self.ok("vol", "35", names[1])
            self.ok("tone", "--each")
            volumes = {s["name"]: s["volume"] for s in self.p.settings()["speakers"]}
            self.assertEqual((volumes[names[0]], volumes[names[1]]), (20, 35))

        with self.subTest("speakers can come and go without disturbing the others"):
            self.ok("pick", *names[:3])
            for s in self.pods:
                s.forget()
            self.ok("on")
            self.ok("add", names[3])
            self.ok("drop", names[2])
            time.sleep(6)
            self.assertIsNotNone(self.pods[3].first, "the added speaker is silent")
            left = len(self.pods[2].sound)
            time.sleep(2)
            self.assertEqual(len(self.pods[2].sound), left, "the dropped speaker still plays")
            # The chime repeats exactly every 2 s, so any gap, skip or repeat in
            # what the others played shows as a difference from 2 s earlier
            for s in self.pods[:2]:
                sound = bytes(s.sound[:len(s.sound) // 4 * 4])
                self.assertGreater(len(sound), 10 * BYTES_PER_SECOND)
                self.assertTrue(sound[2 * BYTES_PER_SECOND:] == sound[:-2 * BYTES_PER_SECOND], s.name + " was disturbed")
            self.ok("off")
            self.ok("pick", *names)

        with self.subTest("a dead speaker is reported and the others still play"):
            self.pods[-1].stop()
            for s in self.pods:
                s.forget()
            code, out = self.pod("tone")
            self.assertEqual(code, 1, out)
            self.assertIn(names[-1], out)
            for s in self.pods[:-1]:
                self.assertIsNotNone(s.first, s.name + " was silent")

        self.ok("off")
        self.assertEqual(self.p.children(), [])


if __name__ == "__main__":
    unittest.main()
