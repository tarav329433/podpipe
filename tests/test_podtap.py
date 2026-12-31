"""Tests for src/podtap.c. Compiles it into a temporary folder; makes no sound.

Needs a C compiler. On a Mac this also compiles and links the capture half
against Apple's frameworks, but it does not record: that needs BlackHole and
microphone permission, so it is checked by hand with ./pods on.
"""
import array
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.realpath(__file__)))
RATE = 44100


def compile_podtap(target, source="src/podtap.c"):
    command = ["cc", "-O2", "-Wall", "-Werror", "-o", target, os.path.join(REPO, source)]
    if sys.platform == "darwin":
        command += ["-framework", "AudioToolbox", "-framework", "CoreAudio", "-framework", "CoreFoundation"]
    else:
        command += ["-lm", "-lpthread"]
    subprocess.run(command, check=True)


@unittest.skipUnless(shutil.which("cc"), "needs a C compiler")
class Podtap(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.folder = tempfile.mkdtemp(prefix="podtap-test-")
        cls.addClassCleanup(shutil.rmtree, cls.folder)
        cls.program = os.path.join(cls.folder, "podtap")
        compile_podtap(cls.program)

    def tone(self):
        pipe = os.path.join(self.folder, self.id())
        os.mkfifo(pipe)
        process = subprocess.Popen([self.program, "--tone", pipe])
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        return pipe, process

    @staticmethod
    def read_frames(f, seconds):
        """Returns (left, right) sample lists."""
        samples = array.array("h", f.read(int(seconds * RATE) * 4))
        return samples[0::2], samples[1::2]

    def test_chime_format_pitch_level_and_pace(self):
        pipe, _ = self.tone()
        with open(pipe, "rb") as f:
            self.read_frames(f, 0.5)  # Past any start-up burst
            began = time.monotonic()
            self.read_frames(f, 1.5)
            took = time.monotonic() - began
            left, right = self.read_frames(f, 0.2)  # Exactly 2 s in: the first note
        self.assertEqual(left, right)
        self.assertTrue(4000 < max(left) < 24000, max(left))
        rising = sum(1 for a, b in zip(left, left[1:]) if a < 0 <= b)
        self.assertAlmostEqual(rising / 0.2, 659, delta=10)
        # Real time, not as fast as possible. Wide, because test machines stall
        self.assertTrue(1.2 < took < 2.5, took)

    def test_survives_a_reader_that_leaves_and_stays_frame_aligned(self):
        pipe, process = self.tone()
        for _ in range(5):
            with open(pipe, "rb", buffering=0) as f:
                f.read(1001)  # Leave in the middle of a frame
            # Let podtap notice. If a new reader came before its next write, it
            # would get what the kernel had kept, from the middle of a frame.
            # podtap cannot prevent that; OwnTone reads whole frames
            time.sleep(0.1)
        with open(pipe, "rb") as f:
            left, right = self.read_frames(f, 2)
        self.assertIsNone(process.poll())
        self.assertTrue(any(left))
        self.assertEqual(left, right)

    def test_refuses_to_write_into_an_ordinary_file(self):
        path = os.path.join(self.folder, "ordinary")
        with open(path, "w") as f:
            f.write("keep")
        result = subprocess.run([self.program, "--tone", path], stderr=subprocess.PIPE, timeout=20)
        self.assertEqual(result.returncode, 1)
        self.assertIn(b"not a named pipe", result.stderr)
        with open(path) as f:
            self.assertEqual(f.read(), "keep")

    def backlog_program(self):
        program = os.path.join(self.folder, "backlog")
        if not os.path.exists(program):
            compile_podtap(program, "tests/test_backlog.c")
        return program

    def test_writer_through_a_stall_and_a_new_reader(self):
        pipe, state = os.path.join(self.folder, "live"), os.path.join(self.folder, "state")
        os.mkfifo(pipe)
        process = subprocess.Popen([self.backlog_program(), "--live", state, pipe], stderr=subprocess.PIPE,
                                   universal_newlines=True)
        self.addCleanup(process.stderr.close)
        self.addCleanup(process.wait)
        self.addCleanup(process.kill)
        for _ in range(2):  # The second time as after a restart of OwnTone
            with open(pipe, "rb") as f:
                self.read_frames(f, 1)
                time.sleep(3)
                self.read_frames(f, 1)  # What was in the pipe, and the skip
                left, right = self.read_frames(f, 1)
                began = time.monotonic()
                self.read_frames(f, 1)
                self.assertGreater(time.monotonic() - began, 0.6)  # Real time, no backlog
            self.assertGreater(max(left), 8000)
            self.assertEqual(list(left), [-s for s in right])
            self.assertLess(max(abs(a - b) for a, b in zip(left, left[1:])), 520)
        with open(state) as f:
            now, sound, start = [int(n) for n in f.read().split()]
        self.assertLessEqual(abs(time.time() - now), 2)
        self.assertLessEqual(now - sound, 1)
        self.assertLess(start, now)
        process.kill()
        self.assertIn("skipped", process.stderr.read())

    def test_backlog_through_drift_and_stalls(self):
        program = self.backlog_program()
        result = subprocess.run([program], stdout=subprocess.PIPE, universal_newlines=True, timeout=120)
        self.assertEqual(result.returncode, 0, "\n" + result.stdout)

    def test_wrong_arguments(self):
        result = subprocess.run([self.program], stderr=subprocess.PIPE, timeout=20)
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"usage:", result.stderr)


if __name__ == "__main__":
    unittest.main()
