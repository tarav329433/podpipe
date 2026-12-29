"""Tests for ./pods and the lock, using the stand-ins in tests/fakes.

    python3 -m unittest discover tests        all tests
    python3 -m unittest tests/test_pods.py    only these

Safe to run at any time, on a Mac or Linux: no sound, no network speakers, no
change to the computer's sound output, and a different port from a podpipe that
is in use. Standard library only.

Each test gets its own temporary copy of the podpipe folder, laid out as
install.sh leaves it, with stand-ins in place of the built programs. Tests run
./pods as a separate process, the way users and scripts do.
"""
import json
import os
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.realpath(__file__))
REPO = os.path.dirname(HERE)
FAKES = os.path.join(HERE, "fakes")
BUSY = 75

SIX = [{"id": str(n), "name": "Pod %d" % n} for n in range(1, 7)]


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Podpipe:
    """One temporary podpipe folder."""

    def __init__(self, speakers, port=None):
        self.root = os.path.realpath(tempfile.mkdtemp(prefix="podpipe-test-"))
        self.fake = os.path.join(self.root, "fake")
        self.pods = os.path.join(self.root, "pods")
        os.makedirs(self.fake)
        os.makedirs(os.path.join(self.root, "hooks"))
        shutil.copy(os.path.join(REPO, "pods"), self.pods)
        for name in ("sbin/owntone", "bin/podtap"):
            target = os.path.join(self.root, "engine/usr", name)
            os.makedirs(os.path.dirname(target))
            shutil.copy(os.path.join(FAKES, os.path.basename(name)), target)
        self.write("fake/speakers.json", json.dumps(speakers))
        self.write("fake/output", "MacBook Pro Speakers")
        self.env = dict(os.environ, FAKE_DIR=self.fake, PODS_PORT=str(port or free_port()),
                        PODS_WAIT="30", PATH=FAKES + os.pathsep + os.environ["PATH"])

    def path(self, name):
        return os.path.join(self.root, name)

    def write(self, name, text=""):
        with open(self.path(name), "w") as f:
            f.write(text)

    def read(self, name):
        with open(self.path(name)) as f:
            return f.read()

    def start(self, *args, **env):
        """Start ./pods <args> and return without waiting for it."""
        return subprocess.Popen([sys.executable, os.path.join(FAKES, "quick"), self.pods] + list(args),
                                env=dict(self.env, **env), stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                universal_newlines=True)

    def run(self, *args, **env):
        """Run ./pods <args>. Returns (exit status, stdout, stderr)."""
        process = self.start(*args, **env)
        out, err = process.communicate(timeout=60)
        return process.returncode, out, err

    def settings(self):
        return json.loads(self.read("settings.json"))

    def events(self, kind):
        if not os.path.exists(self.path("fake/events.jsonl")):
            return []
        found = [json.loads(line) for line in self.read("fake/events.jsonl").splitlines()]
        return [e for e in found if e["event"] == kind]

    def children(self):
        """Process ids of every engine and capture this folder has running."""
        out = subprocess.run(["ps", "-A", "-o", "pid=,stat=,command="], stdout=subprocess.PIPE,
                             universal_newlines=True).stdout
        return [int(line.split()[0]) for line in out.splitlines()
                if self.path("engine/usr/") in line and not line.split()[1].startswith("Z")]

    def remove(self):
        for pid in self.children():
            os.kill(pid, signal.SIGKILL)
        shutil.rmtree(self.root)


class Case(unittest.TestCase):
    speakers = SIX

    def setUp(self):
        self.p = Podpipe(self.speakers)
        self.addCleanup(self.p.remove)

    def ok(self, *args, **env):
        """Run a command that must succeed. Returns its output."""
        code, out, err = self.p.run(*args, **env)
        self.assertEqual(code, 0, "pods %s\n%s%s" % (" ".join(args), out, err))
        return out

    def choose(self, *names):
        self.ok("list")
        self.ok("pick", *(names or ("all",)))

    def wait_for(self, check, what):
        deadline = time.monotonic() + 20
        while not check():
            if time.monotonic() > deadline:
                self.fail("timed out waiting for " + what)
            time.sleep(0.02)

    def start_tone(self):
        """Start a chime and return once it is making sound."""
        before = len(self.p.events("capture"))
        process = self.p.start("tone")
        self.wait_for(lambda: len(self.p.events("capture")) > before, "the chime")
        return process


class Everyday(Case):
    def test_list_json_is_the_documented_interface(self):
        found = json.loads(self.ok("list", "--json"))
        self.assertEqual([s["name"] for s in found], [s["name"] for s in SIX])
        self.assertEqual(set(found[0]), {"number", "id", "name", "type", "chosen", "needs_pairing"})

    def test_pick_by_number_name_and_duplicate(self):
        self.choose("2", "pod 5", "2")
        self.assertEqual([s["name"] for s in self.p.settings()["speakers"]], ["Pod 2", "Pod 5"])

    def test_pick_unknown_name_changes_nothing(self):
        self.choose("1")
        before = self.p.read("settings.json")
        self.assertNotEqual(self.p.run("pick", "Garage")[0], 0)
        self.assertEqual(self.p.read("settings.json"), before)

    def test_on_then_off(self):
        self.choose()
        self.ok("on")
        self.assertEqual(self.p.read("fake/output"), "BlackHole 2ch")
        self.assertEqual(self.p.events("capture")[-1]["args"], ["--device", "BlackHole2ch_UID"])
        state = json.loads(self.ok("status", "--json"))
        self.assertEqual((state["engine"], state["capture"], state["player"], len(state["speakers"])),
                         (True, True, "play", 6))
        self.ok("off")
        self.assertEqual(self.p.read("fake/output"), "MacBook Pro Speakers")
        self.assertEqual(self.p.children(), [])

    def test_on_twice_keeps_the_first_output_and_one_capture(self):
        self.choose()
        self.ok("on")
        self.ok("on")
        self.assertEqual(len(self.p.children()), 2)
        self.ok("off")
        self.assertEqual(self.p.read("fake/output"), "MacBook Pro Speakers")

    def test_off_leaves_an_output_changed_by_hand(self):
        self.choose()
        self.ok("on")
        self.p.write("fake/output", "AirPods")
        self.ok("off")
        self.assertEqual(self.p.read("fake/output"), "AirPods")

    def test_volume_is_set_before_a_speaker_makes_sound(self):
        # The engine starts every speaker at 50, which is loud
        self.choose("1", "2")
        self.ok("vol", "15", "Pod", "2")
        self.ok("on")
        self.assertEqual({e["name"]: e["volume"] for e in self.p.events("select")},
                         {"Pod 1": 20, "Pod 2": 15})

    def test_volume_survives_off_and_picking_again(self):
        self.choose("1", "2")
        self.ok("on")
        self.ok("vol", "33")
        self.ok("off")
        self.ok("pick", "2", "3")
        self.assertEqual({s["name"]: s["volume"] for s in self.p.settings()["speakers"]},
                         {"Pod 2": 33, "Pod 3": 20})

    def test_volume_out_of_range(self):
        self.choose("1")
        for bad in ("101", "-1", "loud"):
            self.assertNotEqual(self.p.run("vol", bad)[0], 0, bad)

    def test_tone_each_plays_one_at_a_time(self):
        self.choose("1", "2", "3")
        self.ok("tone", "--each")
        self.assertEqual([e["selected"] for e in self.p.events("play")], [["Pod 1"], ["Pod 2"], ["Pod 3"]])

    def test_help_for_no_command_and_unknown_command(self):
        for args in ((), ("nonsense",)):
            code, _, err = self.p.run(*args)
            self.assertEqual(code, 1)
            self.assertIn("./pods list", err)


class Faults(Case):
    speakers = [{"id": "1", "name": "Good"}, {"id": "2", "name": "Refuses", "refuse": True},
                {"id": "3", "name": "Pairing", "pairing": True}, {"id": "4", "name": "Drops", "drops": True}]

    def test_one_refusing_speaker_does_not_stop_the_rest(self):
        self.choose("Good", "Refuses")
        code, out, _ = self.p.run("on")
        self.assertEqual(code, 1)
        self.assertIn("could not use Refuses", out)
        self.assertEqual(self.p.read("fake/output"), "BlackHole 2ch")

    def test_tone_fails_if_any_chosen_speaker_did(self):
        self.choose("Good", "Refuses")
        for args in (["tone"], ["tone", "--each"]):
            with self.subTest(args):
                code, out, _ = self.p.run(*args)
                self.assertEqual(code, 1, out)
                self.assertRegex(out, r"Good +sending")

    def test_tone_fails_if_a_chosen_speaker_is_missing(self):
        self.choose("Good", "Drops")
        self.ok("off")
        self.p.write("fake/speakers.json", json.dumps(self.speakers[:1]))
        self.assertEqual(self.p.run("tone")[0], 1)

    def test_pairing_is_explained(self):
        self.choose("Pairing")
        code, out, _ = self.p.run("on")
        self.assertEqual(code, 1)
        self.assertIn("it wants pairing", out)
        self.assertEqual(self.p.read("fake/output"), "MacBook Pro Speakers")

    def test_dropout_is_reported(self):
        self.choose("Good", "Drops")
        code, out, _ = self.p.run("on")
        self.assertEqual(code, 1)
        self.assertRegex(out, r"Drops +DROPPED OUT")

    def test_missing_speaker_is_named(self):
        self.choose("Good", "Drops")
        self.ok("off")
        self.p.write("fake/speakers.json", json.dumps(self.speakers[:1]))
        code, out, _ = self.p.run("on")
        self.assertEqual(code, 1)
        self.assertIn("not found on the network: Drops", out)

    def test_failures_leave_the_macs_sound_alone(self):
        self.choose("Good")
        for fault in ("no-blackhole", "no-capture", "no-switch"):
            with self.subTest(fault):
                self.p.write("fake/" + fault)
                self.assertEqual(self.p.run("on")[0], 1)
                self.assertEqual(self.p.read("fake/output"), "MacBook Pro Speakers")
                os.remove(self.p.path("fake/" + fault))

    def test_engine_that_dies_at_start(self):
        self.p.write("fake/crash")
        code, out, err = self.p.run("list")
        self.assertEqual(code, 1)
        self.assertIn("told to crash", out)
        self.assertIn("stopped while starting", err)

    def test_recovers_after_everything_is_killed(self):
        self.choose("Good")
        self.ok("on")
        for pid in self.p.children():
            os.kill(pid, signal.SIGKILL)
        self.ok("off")
        self.assertEqual(self.p.read("fake/output"), "MacBook Pro Speakers")
        self.ok("on")

    def test_broken_settings_are_reported_and_kept(self):
        self.p.write("settings.json", "{oops")
        code, _, err = self.p.run("list")
        self.assertEqual(code, 1)
        self.assertIn("not valid JSON", err)
        self.assertEqual(self.p.read("settings.json"), "{oops")


class Locking(Case):
    def test_simultaneous_volume_changes_are_all_kept(self):
        # Without the lock these overwrite each other's settings.json
        self.choose()
        running = [self.p.start("vol", str(10 + n), "Pod %d" % n) for n in range(1, 7)]
        for process in running:
            _, err = process.communicate(timeout=60)
            self.assertEqual(process.returncode, 0, err)
        self.assertEqual({s["name"]: s["volume"] for s in self.p.settings()["speakers"]},
                         {"Pod %d" % n: 10 + n for n in range(1, 7)})

    def test_simultaneous_starts_make_one_engine_and_one_capture(self):
        self.choose()
        self.ok("off")
        running = [self.p.start("on") for _ in range(4)]
        for process in running:
            out, err = process.communicate(timeout=60)
            self.assertEqual(process.returncode, 0, out + err)
        self.assertEqual(len(self.p.children()), 2)
        self.ok("off")
        self.assertEqual(self.p.children(), [])
        self.assertEqual(self.p.read("fake/output"), "MacBook Pro Speakers")

    def test_busy_has_its_own_exit_status_and_changes_nothing(self):
        self.choose("1")
        before = self.p.read("settings.json")
        tone = self.start_tone()
        code, _, err = self.p.run("vol", "77", PODS_WAIT="0")
        self.assertEqual(code, BUSY)
        self.assertIn("tone is still running", err)
        self.assertEqual(self.p.read("settings.json"), before)
        tone.communicate(timeout=60)
        self.assertEqual(tone.returncode, 0)

    def test_a_waiting_command_says_so_then_runs(self):
        self.choose("1")
        tone = self.start_tone()
        code, _, err = self.p.run("vol", "31")
        self.assertEqual(code, 0)
        self.assertIn("waiting for tone", err)
        tone.communicate(timeout=60)
        self.assertEqual(self.p.settings()["speakers"][0]["volume"], 31)

    def test_status_and_log_do_not_wait(self):
        self.choose("1")
        tone = self.start_tone()
        self.ok("status", "--json", PODS_WAIT="0")
        self.ok("log", PODS_WAIT="0")
        self.assertIsNone(tone.poll())
        tone.communicate(timeout=60)

    def test_off_interrupts_a_chime(self):
        self.choose("1")
        tone = self.start_tone()
        self.ok("off")
        tone.communicate(timeout=60)
        self.assertNotEqual(tone.returncode, 0)
        self.assertEqual(self.p.children(), [])

    def test_interrupted_while_starting_a_process(self):
        # A process whose pid was never recorded could not be stopped by "off"
        self.choose("1")
        self.ok("off")
        for program in ("owntone", "podtap"):
            with self.subTest(program):
                self.assertEqual(self.p.run("on", INTERRUPT_SPAWN=program)[0], 1)
                self.assertNotEqual(self.p.children(), [])
                self.ok("off")
                self.assertEqual(self.p.children(), [])

    def test_off_at_any_moment_during_on_leaves_nothing_behind(self):
        self.choose("1")
        self.ok("off")
        for delay in (0, 0.1, 0.2, 0.3, 0.5, 0.8, 1.2, 1.6):
            with self.subTest(delay=delay):
                on = self.p.start("on")
                time.sleep(delay)
                self.ok("off")
                on.communicate(timeout=60)
                # If "on" had not yet taken the lock, it rightly ran after "off"
                self.ok("off")
                self.assertEqual(self.p.children(), [])
                self.assertEqual(self.p.read("fake/output"), "MacBook Pro Speakers")

    def test_lock_is_free_after_its_holder_is_killed(self):
        self.choose("1")
        tone = self.start_tone()
        tone.kill()  # SIGKILL: no chance to clean up
        tone.communicate(timeout=60)
        self.ok("vol", "44", PODS_WAIT="1")

    def test_engine_and_capture_do_not_keep_the_lock(self):
        self.choose("1")
        self.ok("on")
        self.ok("vol", "25", PODS_WAIT="0")

    def test_a_hook_can_run_pods(self):
        # It would wait for its own parent forever if the lock were still held
        self.choose("1")
        self.p.write("hooks/after-on", '#!/bin/sh\n"%s" "%s" vol 41\n' % (sys.executable, self.p.pods))
        os.chmod(self.p.path("hooks/after-on"), 0o755)
        self.ok("on", PODS_WAIT="1")
        self.assertEqual(self.p.settings()["speakers"][0]["volume"], 41)

    def test_second_copy_does_not_drive_the_first_ones_engine(self):
        self.choose("1")
        other = Podpipe(SIX, port=self.p.env["PODS_PORT"])
        self.addCleanup(other.remove)
        code, _, err = other.run("list")
        self.assertEqual(code, 1)
        self.assertIn("in use", err)

    def test_install_refuses_while_a_command_runs(self):
        # Runs only the lock step of install.sh, cut out of the real file, since
        # the rest needs a Mac and Homebrew
        script = self.lock_step()
        self.choose("1")
        tone = self.start_tone()
        busy = subprocess.run(["bash", "-c", script], cwd=self.p.root, stdout=subprocess.PIPE)
        self.assertEqual(busy.returncode, 9)
        tone.communicate(timeout=60)

    def test_commands_wait_for_install_and_off_does_not_kill_it(self):
        self.choose("1")
        self.ok("off")
        install = subprocess.Popen(["bash", "-c", self.lock_step() + "\necho locked; sleep 2; echo finished"],
                                   cwd=self.p.root, stdout=subprocess.PIPE, universal_newlines=True)
        self.assertEqual(install.stdout.readline(), "locked\n")
        code, _, err = self.p.run("off", PODS_WAIT="0")
        self.assertEqual(code, BUSY)
        self.assertIn("install.sh", err)
        self.assertEqual(install.communicate(timeout=20)[0], "finished\n")
        self.assertEqual(install.returncode, 0)

    def lock_step(self):
        with open(os.path.join(REPO, "install.sh")) as f:
            text = f.read()
        begin, end = text.index("exec 9>>.pods.lock"), text.index("# Do not replace binaries while")
        return "fail() { exit 9; }\n" + text[begin:end]


if __name__ == "__main__":
    unittest.main()
