"""What only a Mac can show: BlackHole, the menu bar app, launchd and SSH.

Skipped unless PODPIPE_MAC_TEST=1. DO NOT set that on a Mac someone is using: it
plays sound into BlackHole, moves its volume, changes the sound output, and
replaces a menu bar app that is running. It is for GitHub's machines, after
install.sh has run; see .github/workflows/test.yml.

The app is the real one, but the engine and speakers behind it are the stand-ins,
since GitHub's machines have no speakers. If PODPIPE_SSH=1, "ssh localhost" must
work without a password.
"""
import array
import json
import math
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import wave

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
from test_podtap import compile_podtap  # noqa: E402
from test_pods import FAKES, REPO, SIX, Podpipe  # noqa: E402

ENABLED = sys.platform == "darwin" and os.environ.get("PODPIPE_MAC_TEST") == "1"
PODTAP = os.path.join(REPO, "engine/usr/bin/podtap")
UID = "BlackHole2ch_UID"
RATE = 44100
SHOTS = os.environ.get("PODPIPE_SCREENSHOTS")


@unittest.skipUnless(ENABLED, "changes this Mac's sound; see the top of the file")
class BlackHole(unittest.TestCase):
    """podtap with the real BlackHole. It is built from the same source as the
    installed one, plus a note of which clicks this Mac makes itself."""

    @classmethod
    def setUpClass(cls):
        folder = tempfile.mkdtemp(prefix="podpipe-mac-")
        cls.addClassCleanup(shutil.rmtree, folder)
        before = subprocess.check_output(["SwitchAudioSource", "-c", "-t", "output"], universal_newlines=True).strip()
        subprocess.check_call(["SwitchAudioSource", "-t", "output", "-s", "BlackHole 2ch"])
        cls.addClassCleanup(subprocess.call, ["SwitchAudioSource", "-t", "output", "-s", before])

        # 240 s of a 440 Hz tone at a quarter of full level
        cls.level = 8192
        path = os.path.join(folder, "tone.wav")
        one_second = array.array("h")
        for i in range(RATE):
            one_second.extend([int(cls.level * math.sin(2 * math.pi * 440 * i / RATE))] * 2)
        with wave.open(path, "wb") as f:
            f.setnchannels(2)
            f.setsampwidth(2)
            f.setframerate(RATE)
            f.writeframes(one_second.tobytes() * 240)
        cls.volume(1)
        cls.addClassCleanup(cls.volume, 1)
        player = subprocess.Popen(["afplay", path])
        cls.addClassCleanup(player.wait)
        cls.addClassCleanup(player.kill)

        pipe = os.path.join(folder, "pipe")
        os.mkfifo(pipe)
        watched = os.path.join(folder, "podtap")
        compile_podtap(watched, "tests/podtap_watched.c")
        cls.log = os.path.join(folder, "log")
        log = open(cls.log, "w")
        cls.addClassCleanup(log.close)
        cls.podtap = subprocess.Popen([watched, "--device", UID, pipe], stdout=subprocess.PIPE,
                                      stderr=log, universal_newlines=True)
        cls.addClassCleanup(cls.podtap.wait)
        cls.addClassCleanup(cls.podtap.kill)
        cls.pipe = open(pipe, "rb")
        cls.addClassCleanup(cls.pipe.close)

    @staticmethod
    def volume(value):
        return subprocess.check_output([PODTAP, "--volume", UID, str(value)], universal_newlines=True)

    def peak(self, seconds):
        data = array.array("h", self.pipe.read(int(seconds * RATE) * 4))
        return max(abs(s) for s in data)

    def test_captured_level_does_not_depend_on_the_slider(self):
        self.assertEqual(self.podtap.stdout.readline(), "1.0000 0\n")
        self.peak(2)  # Let the player start
        full = self.peak(0.5)
        self.assertGreater(full, 1000, "silence: is the microphone allowed?")
        results = {}
        for value in (0.75, 0.5, 0.25, 0.9):
            self.volume(value)
            # Never a burst, not even while the slider is moving. The sudden step
            # overshoots by a tenth or so when it is converted to 44.1 kHz; undoing
            # the wrong setting would be 6 times too loud, or more
            self.assertLess(self.peak(1), full * 1.5, value)
            results[value] = round(self.peak(0.5) / full, 3)
            line = self.podtap.stdout.readline()
            self.assertAlmostEqual(float(line.split()[0]), value, places=2)
        print("\ncaptured level by slider position, relative to full:", results)
        for value, level in results.items():
            self.assertAlmostEqual(level, 1, delta=0.05, msg=value)


    def clicks(self, seconds):
        """Jumps between neighbouring samples larger than 540, as (before, after).
        This tone's own steepest is 514."""
        found, last = [], None
        for _ in range(seconds):
            left = array.array("h", self.pipe.read(RATE * 4))[0::2]
            if last is not None:
                left.insert(0, last)
            found += [(a, b) for a, b in zip(left, left[1:]) if abs(a - b) > 540]
            last = left[-1]
        return found

    def check_no_clicks_of_ours(self, seconds, what):
        """Every click must have been there when Core Audio handed the sound over.
        See tests/podtap_watched.c. The slider must be at the top."""
        found = self.clicks(seconds)
        with open(self.log) as f:
            raw = {tuple(int(n) for n in line.split()[1:]) for line in f if line.startswith("RAW ")}
        # Rounding can differ by 1 on each side
        ours = [(a, b) for a, b in found
                if not any((a + x, b + y) in raw for x in (-1, 0, 1) for y in (-1, 0, 1))]
        print("\n%s: %d clicks from this Mac, %d of ours" % (what, len(found) - len(ours), len(ours)))
        self.assertEqual(ours, [], what)

    def test_later_a_steady_minute_without_clicks(self):
        self.volume(1)
        self.peak(2)
        self.check_no_clicks_of_ours(60, "a steady minute")

    # The two after this are how the capture went silent for good on 2026-12-30, only
    # faster. See KEEPING UP in src/podtap.c. Their names keep all three after the test
    # above, which counts podtap's lines from the start.

    def test_later_a_slow_reader(self):
        self.peak(2)
        began, taken = time.monotonic(), 0
        while time.monotonic() - began < 20:
            self.peak(0.1)
            taken += 0.1
            time.sleep(max(0, began + taken / 0.85 - time.monotonic()))
        self.assertGreater(self.peak(1), 1000)

    def test_later_a_sudden_stall(self):
        for seconds in (1, 3, 8):
            time.sleep(seconds)
            self.peak(1)  # What was in the pipe, and the jump to the present
            began = time.monotonic()
            self.assertGreater(self.peak(1), 1000, "silent after %d s" % seconds)
            # In step with real time again, not racing through or behind a backlog
            self.assertGreater(time.monotonic() - began, 0.5)
            self.check_no_clicks_of_ours(4, "after a stall of %d s" % seconds)


@unittest.skipUnless(ENABLED, "replaces a running menu bar app; see the top of the file")
class MenuBarApp(unittest.TestCase):
    def setUp(self):
        self.p = Podpipe(SIX)
        self.addCleanup(self.p.remove)
        shutil.copytree(os.path.join(REPO, "engine/Podpipe.app"), self.p.path("engine/Podpipe.app"), symlinks=True)
        # launchd starts the app without our environment; "login" passes on PATH
        # and PODS_ settings, which is all the stand-ins need
        self.addCleanup(self.p.run, "login", "off")
        self.ok("list")
        self.ok("pick", "all")
        self.ok("off")

    def ok(self, *args, **env):
        code, out, err = self.p.run(*args, **env)
        log = self.p.read("engine/app.log") if os.path.exists(self.p.path("engine/app.log")) else ""
        self.assertEqual(code, 0, "pods %s\n%s%s%s" % (" ".join(args), out, err, log))
        return out

    def status(self):
        return json.loads(self.ok("status", "--json"))

    def wait_for(self, check, what):
        for _ in range(100):
            if check():
                return
            time.sleep(0.2)
        self.fail("timed out waiting for " + what)

    def shot(self, name):
        if SHOTS:
            os.makedirs(SHOTS, exist_ok=True)
            subprocess.call(["screencapture", "-x", os.path.join(SHOTS, name + ".png")])

    def test_login_on_command_and_off(self):
        self.assertIn("app:      running", self.ok("login", "on"))
        self.assertEqual((self.status()["app"], self.status()["login"]), (True, "on"))
        time.sleep(3)
        self.shot("off")
        # As over SSH, where only the app can do this
        self.ok("on", SSH_CONNECTION="1.2.3.4 5 6.7.8.9 22")
        capture = int(self.p.read("engine/podtap.pid"))
        self.assertEqual(self.responsible_for(capture), self.p.path("engine/Podpipe.app/Contents/MacOS/Podpipe"))
        time.sleep(4)
        self.shot("on")
        self.ok("login", "play")  # Must not restart the app or the sound
        self.assertEqual(int(self.p.read("engine/podtap.pid")), capture)
        self.assertEqual(self.status()["login"], "play")
        self.ok("login", "off")
        self.wait_for(lambda: not self.status()["app"], "the app to end")
        self.assertTrue(self.status()["capture"])
        self.ok("off")

    def responsible_for(self, pid):
        """The app whose permissions macOS applies to this process."""
        out = subprocess.run(["sudo", "launchctl", "procinfo", str(pid)], stdout=subprocess.PIPE,
                             stderr=subprocess.STDOUT, universal_newlines=True).stdout
        return next((line.split(" = ", 1)[1] for line in out.splitlines()
                     if line.strip().startswith("responsible path")), out[-500:])

    def allow_microphone(self):
        """Answer macOS's question the way a person would, if it is asked."""
        script = '''
            tell application "System Events"
              set seen to ""
              repeat with p in (every process whose visible is true or background only is true)
                try
                  repeat with w in windows of p
                    set found to name of every button of w
                    set seen to seen & (name of p) & ": " & (found as text) & linefeed
                    if found contains "Allow" then
                      click button "Allow" of w
                      return "allowed"
                    end if
                  end repeat
                end try
              end repeat
              return seen
            end tell'''
        for _ in range(5):
            out = subprocess.run(["osascript", "-e", script], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                 universal_newlines=True).stdout
            print("\nprompt:", out.strip(), "| log:", self.p.read("engine/app.log").strip())
            if "microphone is" in self.p.read("engine/app.log"):
                return
            time.sleep(1)

    def test_sending_starts_with_the_app(self):
        self.ok("login", "play")
        self.allow_microphone()
        self.wait_for(lambda: self.status()["capture"], "sound at login")

    def test_crash_brings_the_app_back(self):
        self.ok("login", "on")
        subprocess.check_call(["pkill", "-9", "-f", self.p.path("engine/Podpipe.app")])
        self.wait_for(lambda: self.status()["app"], "the app to come back")

    def test_click_toggles(self):
        self.ok("login", "on")
        time.sleep(3)
        click = ('tell application "System Events" to tell (first process whose bundle identifier is '
                 '"io.github.tarav329433.podpipe") to click menu bar item 1 of menu bar %d')
        result = subprocess.run(["osascript", "-e", click % 1], stderr=subprocess.PIPE, universal_newlines=True)
        if result.returncode:
            result = subprocess.run(["osascript", "-e", click % 2], stderr=subprocess.PIPE, universal_newlines=True)
        if result.returncode:
            self.skipTest("clicking is not allowed here: " + result.stderr)
        self.wait_for(lambda: self.status()["capture"], "the click to turn it on")

    PROCESS = ('tell application "System Events" to tell (first process whose bundle identifier is '
               '"io.github.tarav329433.podpipe") to ')

    def ask(self, what):
        """Ask System Events about the app. "" if it cannot tell."""
        return subprocess.run(["osascript", "-e", self.PROCESS + what], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, universal_newlines=True).stdout.strip()

    def mouse(self, kind, element):
        """Click in the middle of an element, given in System Events' words."""
        x, y, w, h = [int(n) for n in (self.ask("get position of " + element) + ", "
                                       + self.ask("get size of " + element)).split(", ")]
        subprocess.check_call([self.clicker, kind, str(x + w // 2), str(y + h // 2)])

    def test_menu_chooses_speakers(self):
        self.clicker = self.p.path("mouse")
        subprocess.check_call(["swiftc", "-o", self.clicker, os.path.join(REPO, "tests/mouse.swift")])
        self.ok("pick", "1", "2")
        self.ok("login", "on")
        self.allow_microphone()
        time.sleep(3)
        icon = "menu bar item 1 of menu bar 1"
        if not self.ask("get position of " + icon):
            icon = "menu bar item 1 of menu bar 2"
        menu = "menu 1 of " + icon

        def chosen():
            return [c["name"] for c in self.status()["choices"] if c["chosen"]]

        for kind in ("right", "option"):
            self.mouse(kind, icon)
            time.sleep(1)
            print("\n%s-click menu: %s" % (kind, self.ask("get name of every menu item of " + menu)))
            print("inside: %s" % self.ask("get entire contents of " + menu)[:1500])
            self.shot("menu-" + kind)
            self.assertTrue(self.ask("get name of every menu item of " + menu), "no menu after a %s-click" % kind)
            # Escape
            subprocess.call(["osascript", "-e", 'tell application "System Events" to key code 53'])
            time.sleep(1)
        self.assertFalse(self.status()["capture"], "opening the menu must not start sound")

        # Two choices in one visit: the menu has to stay open
        self.mouse("right", icon)
        time.sleep(1)
        for name in ("Pod 3", "Pod 1"):
            box = next('checkbox 1 of menu item %d of %s' % (n, menu) for n in range(1, 30)
                       if name in self.ask("get name of checkbox 1 of menu item %d of %s" % (n, menu)))
            self.mouse("left", box)
            time.sleep(2)
        self.shot("menu-chosen")
        self.wait_for(lambda: chosen() == ["Pod 2", "Pod 3"], "the choices, not %s" % chosen())
        subprocess.call(["osascript", "-e", 'tell application "System Events" to key code 53'])
        time.sleep(1)

        # A second click while it is still connecting must not turn it off again
        self.mouse("left", icon)
        time.sleep(0.5)
        self.mouse("left", icon)
        self.wait_for(lambda: self.status()["capture"], "sound")
        time.sleep(8)
        self.assertEqual([s["name"] for s in self.status()["speakers"]], ["Pod 2", "Pod 3"])
        self.assertNotIn("failed", self.p.read("engine/app.log"))

    @unittest.skipUnless(os.environ.get("PODPIPE_SSH") == "1", "needs ssh localhost")
    def test_over_real_ssh(self):
        settings = " ".join("%s='%s'" % (k, self.p.env[k]) for k in ("PODS_FAKE_DIR", "PODS_PORT", "HOME"))
        ssh = ["ssh", "-o", "StrictHostKeyChecking=no", "-o", "BatchMode=yes", "localhost",
               "%s PATH='%s':$PATH /usr/bin/python3 '%s' " % (settings, FAKES, self.p.pods)]

        def remote(command):
            result = subprocess.run(ssh[:-1] + [ssh[-1] + command], stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, universal_newlines=True, timeout=90)
            self.assertEqual(result.returncode, 0, result.stdout)
            return result.stdout

        # Everything from SSH, the first start of the app included
        self.assertIn("app:      running", remote("login on"))
        self.assertIn("sending", remote("on"))
        capture = int(self.p.read("engine/podtap.pid"))
        self.assertEqual(self.responsible_for(capture), self.p.path("engine/Podpipe.app/Contents/MacOS/Podpipe"))
        remote("off")
        self.assertEqual(self.p.children(), [])


if __name__ == "__main__":
    unittest.main()
