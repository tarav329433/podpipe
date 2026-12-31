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
INTERRUPTED = 130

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
        self.write("fake/slider", "0.9000 0\n")
        self.env = dict(os.environ, PODS_FAKE_DIR=self.fake, PODS_PORT=str(port or free_port()),
                        PODS_WAIT="30", HOME=self.fake, PATH=FAKES + os.pathsep + os.environ["PATH"])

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
        """Process ids of every engine and capture that this folder has running."""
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


class Slider(Case):
    speakers = SIX[:3]

    def setUp(self):
        super().setUp()
        self.choose()
        self.ok("vol", "40")
        self.ok("vol", "20", "Pod 2")
        self.ok("on")

    def move(self, value, muted=0):
        self.p.write("fake/slider.new", "%.4f %d\n" % (value, muted))
        os.replace(self.p.path("fake/slider.new"), self.p.path("fake/slider"))

    def volumes(self):
        return [s["volume"] for s in json.loads(self.ok("status", "--json"))["speakers"]]

    def expect(self, *volumes):
        self.wait_for(lambda: self.volumes() == list(volumes), "volumes %s, not %s" % (volumes, self.volumes()))

    def test_slider_starts_at_the_loudest_speaker_and_is_put_back(self):
        self.assertEqual(self.p.read("fake/slider"), "0.4000 0\n")
        self.assertEqual(self.volumes(), [40, 20, 40])
        self.ok("off")
        self.assertEqual(float(self.p.read("fake/slider").split()[0]), 0.9)

    def test_speakers_follow_and_keep_their_relation(self):
        self.move(0.8)
        self.expect(80, 40, 80)
        self.move(0.01)
        self.expect(1, 1, 1)  # Never rounded down to silence
        self.move(0.6)
        self.expect(60, 30, 60)

    def test_mute_and_bottom_silence_then_come_back(self):
        self.move(0.4, muted=1)
        self.expect(0, 0, 0)
        self.move(0.4)
        self.expect(40, 20, 40)
        self.move(0)
        self.expect(0, 0, 0)
        self.move(0.2)
        self.expect(20, 10, 20)

    def test_vol_moves_the_slider_and_keeps_a_new_relation(self):
        self.ok("vol", "10", "Pod 3")
        self.assertEqual(self.p.read("fake/slider"), "0.4000 0\n")
        self.ok("vol", "60", "Pod 1")
        self.assertEqual(self.p.read("fake/slider"), "0.6000 0\n")
        time.sleep(0.5)
        self.move(0.3)
        self.expect(30, 10, 5)

    def test_moves_are_saved_by_off_but_silence_is_not(self):
        self.move(0.8)
        self.expect(80, 40, 80)
        self.ok("off")
        self.assertEqual([s["volume"] for s in self.p.settings()["speakers"]], [80, 40, 80])
        self.ok("on")
        self.move(0)
        self.expect(0, 0, 0)
        self.ok("off")
        self.assertEqual([s["volume"] for s in self.p.settings()["speakers"]], [80, 40, 80])

    def test_hook_gets_the_volume_once_the_slider_settles(self):
        self.p.write("hooks/after-volume", '#!/bin/sh\necho "$1" >>fake/hook\n')
        os.chmod(self.p.path("hooks/after-volume"), 0o755)
        for value in (0.5, 0.6, 0.7):
            self.move(value)
            time.sleep(0.1)
        self.wait_for(lambda: os.path.exists(self.p.path("fake/hook")), "the hook")
        time.sleep(1)
        self.assertEqual(self.p.read("fake/hook"), "70\n")

    def test_follower_ends_with_the_capture(self):
        self.ok("off")
        self.wait_for(lambda: not self.followers(), "the follower to end")

    def followers(self):
        out = subprocess.run(["ps", "-A", "-o", "command="], stdout=subprocess.PIPE, universal_newlines=True).stdout
        return [line for line in out.splitlines() if self.p.pods + " _follow" in line]

    def test_works_without_a_volume_control(self):
        self.ok("off")
        os.remove(self.p.path("fake/slider"))
        self.ok("on")
        self.ok("vol", "33")
        self.assertEqual(self.volumes(), [33, 33, 33])
        self.ok("off")


class ChangingSpeakers(Case):
    def playing(self):
        return {s["name"]: s["volume"] for s in json.loads(self.ok("status", "--json"))["speakers"]}

    def chosen(self):
        return [c["name"] for c in json.loads(self.ok("status", "--json"))["choices"] if c["chosen"]]

    def test_add_and_drop_while_off(self):
        self.choose("1", "2")
        self.ok("vol", "33", "Pod 2")
        self.ok("add", "3", "pod 4")
        self.ok("drop", "Pod 1", "4")
        self.assertEqual(self.chosen(), ["Pod 2", "Pod 3"])
        self.ok("add", "2")  # Already chosen: nothing changes, volume included
        self.assertEqual([s["volume"] for s in self.p.settings()["speakers"]], [33, 20])
        self.ok("drop", "2", "3")  # All of them: fine while off
        code, _, err = self.p.run("on")
        self.assertEqual(code, 1)
        self.assertIn("no speakers chosen", err)

    def test_add_and_drop_while_sending_leave_the_rest_alone(self):
        self.choose("1", "2")
        self.ok("vol", "40", "Pod 1")
        self.ok("on")
        self.ok("add", "3")
        self.assertEqual(self.playing(), {"Pod 1": 40, "Pod 2": 20, "Pod 3": 20})
        self.ok("drop", "1")
        self.assertEqual(self.playing(), {"Pod 2": 20, "Pod 3": 20})
        # The loudest has gone, so the slider comes down to the next. Otherwise
        # the first touch of the slider would make the others jump
        self.assertEqual(self.p.read("fake/slider"), "0.2000 0\n")
        self.assertEqual(len(self.p.events("capture")), 1)
        self.assertEqual(self.chosen(), ["Pod 2", "Pod 3"])

    def test_the_last_one_cannot_be_dropped_while_sending(self):
        self.choose("1")
        self.ok("on")
        code, _, err = self.p.run("drop", "1")
        self.assertEqual(code, 1)
        self.assertIn("./pods off", err)
        self.assertEqual(self.chosen(), ["Pod 1"])

    def test_adding_to_a_muted_group_is_silent(self):
        self.choose("1")
        self.ok("on")
        self.p.write("fake/slider", "0.2000 1\n")
        self.wait_for(lambda: self.playing() == {"Pod 1": 0}, "mute")
        self.ok("add", "2")
        self.assertEqual(self.playing(), {"Pod 1": 0, "Pod 2": 0})
        self.assertEqual(self.p.read("fake/slider"), "0.2000 1\n")
        self.p.write("fake/slider", "0.2000 0\n")
        self.wait_for(lambda: self.playing() == {"Pod 1": 20, "Pod 2": 20}, "both to come back")

    def test_volume_zero_can_be_undone_with_the_slider(self):
        self.choose("1", "2")
        self.ok("on")
        self.ok("vol", "0")
        self.assertEqual(self.p.read("fake/slider"), "0.0000 0\n")
        time.sleep(0.5)
        self.p.write("fake/slider", "0.3000 0\n")
        self.wait_for(lambda: self.playing() == {"Pod 1": 30, "Pod 2": 30}, "sound")

    def test_this_mac_cannot_be_chosen(self):
        self.p.write("fake/computer-name", "Pod 6")
        self.assertIn("cannot be chosen", self.ok("list"))
        for args in (("pick", "6"), ("add", "Pod 6")):
            code, _, err = self.p.run(*args)
            self.assertEqual(code, 1)
            self.assertIn("loop", err)
        self.ok("pick", "all")
        self.assertEqual(self.chosen(), ["Pod %d" % n for n in range(1, 6)])
        self.assertEqual([c["name"] for c in json.loads(self.ok("status", "--json"))["choices"] if c["this_mac"]],
                         ["Pod 6"])

    def test_refused_speaker_is_not_added(self):
        self.p.write("fake/speakers.json", json.dumps(SIX[:1] + [dict(SIX[1], refuse=True)]))
        self.choose("1")
        self.ok("off")
        self.ok("on")
        code, out, _ = self.p.run("add", "2")
        self.assertEqual(code, 1)
        self.assertIn("could not use Pod 2", out)
        self.assertEqual(self.chosen(), ["Pod 1"])


class NetworkPermission(Case):
    """macOS refuses connections at once while it asks about the local network."""

    def setUp(self):
        super().setUp()
        self.choose("1", "2")
        self.p.write("fake/blocked")

    def test_the_app_keeps_trying_until_it_is_answered(self):
        on = self.p.start("on", PODS_DIRECT="1")
        self.wait_for(lambda: len(self.p.events("blocked")) > 3, "a second try")
        os.remove(self.p.path("fake/blocked"))
        out, err = on.communicate(timeout=60)
        self.assertEqual(on.returncode, 0, out + err)
        self.assertIn("local network", out)
        self.assertNotIn("could not use", out)

    def test_off_stops_the_waiting(self):
        on = self.p.start("on", PODS_DIRECT="1")
        self.wait_for(lambda: len(self.p.events("blocked")) > 3, "a second try")
        self.ok("off", PODS_WAIT="10")
        on.communicate(timeout=60)
        self.assertEqual(on.returncode, INTERRUPTED)

    def test_from_terminal_it_fails_at_once(self):
        self.assertEqual(self.p.run("on")[0], 1)
        self.assertEqual(len(self.p.events("blocked")), 2)


class SoundOrSilence(Case):
    """Everything can look healthy while only silence is sent, as on 2026-12-30."""

    def setUp(self):
        super().setUp()
        self.choose("1")

    def sound(self):
        return json.loads(self.ok("status", "--json"))["sound"]

    def test_sound_then_silence_then_sound(self):
        self.assertIsNone(self.sound())
        self.ok("on")
        self.wait_for(lambda: self.sound()["state"] == "sound", "sound")
        self.p.write("fake/quiet")
        self.wait_for(lambda: self.sound()["state"] == "silence", "silence")
        self.assertGreater(self.sound()["silent_seconds"], 3)
        self.assertIn("sound:   silence for", self.ok("status"))
        os.remove(self.p.path("fake/quiet"))
        self.wait_for(lambda: self.sound() == {"state": "sound", "silent_seconds": 0}, "sound again")

    def test_silence_from_the_start_is_counted_from_there(self):
        self.p.write("fake/quiet")
        self.ok("on")
        self.wait_for(lambda: self.sound()["state"] == "silence" and self.sound()["silent_seconds"] >= 2, "silence")
        self.assertLess(self.sound()["silent_seconds"], 60)

    def test_nothing_flowing_is_not_called_silence(self):
        self.ok("on")
        self.p.write("fake/stuck")
        self.wait_for(lambda: self.sound()["state"] == "stalled", "the stall to be noticed")

    def test_chime_makes_no_claim(self):
        tone = self.start_tone()
        self.assertIsNone(self.sound())
        tone.communicate(timeout=60)

    def test_log_of_an_earlier_run_is_kept(self):
        self.p.write("engine/podtap.log", "yesterday's fault\n")
        self.ok("on")
        self.assertIn("yesterday's fault", self.ok("log"))
        self.p.write("fake/no-capture")
        self.ok("off")
        out = self.p.run("on")[1]
        self.assertIn("told to fail", out)
        self.assertNotIn("yesterday", out)  # It explains this failure, not that one


class OthersRelyOnThis(Case):
    """See "Who relies on podpipe" in CONTRIBUTING.md. If a test here has to
    change, other people's programs have to change too: tell them first."""

    def test_status_and_settings(self):
        self.choose("1", "2")
        self.ok("vol", "33", "Pod 2")
        self.ok("on")
        state = json.loads(self.ok("status", "--json"))
        self.assertIs(state["engine"], True)
        self.assertIs(state["capture"], True)
        self.assertEqual({s["name"]: s["volume"] for s in state["speakers"]}, {"Pod 1": 20, "Pod 2": 33})
        self.assertEqual(set(state["sound"]), {"state", "silent_seconds"})
        self.assertEqual(self.p.read("fake/output"), "BlackHole 2ch")
        self.ok("list")  # Writes every default into settings.json
        self.assertEqual({s["name"]: s["volume"] for s in self.p.settings()["speakers"]}, {"Pod 1": 20, "Pod 2": 33})
        self.assertIsInstance(self.p.settings()["buffer_ms"], int)

    def test_off_then_on_brings_back_the_same_speakers(self):
        self.choose("1", "2")
        self.ok("vol", "33", "Pod 2")
        self.ok("on")
        before = json.loads(self.ok("status", "--json"))["speakers"]
        self.ok("off")
        self.ok("on")
        self.assertEqual(json.loads(self.ok("status", "--json"))["speakers"], before)

    def test_capture_program_keeps_its_name(self):
        self.choose("1")
        self.ok("on")
        self.assertTrue(os.path.basename(self.p.path("engine/usr/bin/podtap")) == "podtap")
        self.assertEqual(self.p.events("capture")[-1]["args"], ["--device", "BlackHole2ch_UID"])


class ThroughTheApp(Case):
    """What the menu bar app does for other processes. Its _agent is run here
    without the app; tests/test_app.py runs the real app on a Mac."""

    def setUp(self):
        super().setUp()
        self.choose("1")
        self.ok("off")
        self.agent = self.start_agent()
        self.addCleanup(lambda: self.agent.communicate(timeout=20))

    def start_agent(self):
        agent = subprocess.Popen([sys.executable, self.p.pods, "_agent"], env=dict(self.p.env, FROM_APP="1"),
                                 stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.wait_for(lambda: json.loads(self.ok("status", "--json"))["app"], "the agent")
        return agent

    def test_commands_run_there_with_output_and_status_here(self):
        # The hook shows whose environment the command ran in
        self.p.write("hooks/after-on", '#!/bin/sh\necho "app=$FROM_APP"\n')
        os.chmod(self.p.path("hooks/after-on"), 0o755)
        out = self.ok("on", SSH_CONNECTION="1.2.3.4 5 6.7.8.9 22")
        self.assertIn("sending, volume 20", out)
        self.assertIn("app=1", out)
        self.assertRegex(self.p.read("engine/pods.log"), r"\[ssh\] on -> 0 ")
        self.assertEqual(len(json.loads(self.ok("list", "--json"))), 6)
        self.p.write("fake/no-blackhole")
        code, _, err = self.p.run("on")
        self.assertEqual(code, 1)
        self.assertIn("is missing", err)
        self.ok("off")
        self.assertEqual(self.p.children(), [])

    def test_waiting_limit_is_the_callers(self):
        tone = self.start_tone()
        self.assertEqual(self.p.run("list", PODS_WAIT="0")[0], BUSY)
        self.ok("off")  # Interrupts it, through the agent too
        tone.communicate(timeout=60)
        self.assertNotEqual(tone.returncode, 0)

    def test_interrupting_the_caller_interrupts_the_command(self):
        for how in (signal.SIGINT, signal.SIGKILL):  # Ctrl-C; a dropped SSH connection
            with self.subTest(how):
                tone = self.start_tone()
                tone.send_signal(how)
                tone.communicate(timeout=60)
                self.ok("vol", "20", PODS_WAIT="10")  # The lock is free again
                running = [p for p in self.p.children()]
                self.assertEqual(len(running), 1, "only the engine")

    def test_agent_ends_with_the_app_and_sound_goes_on(self):
        self.ok("on")
        self.agent.communicate(timeout=20)
        self.assertEqual(len(self.p.children()), 2)
        self.ok("off")  # Directly, now that there is no app

    def test_agent_refuses_other_commands(self):
        s = socket.socket(socket.AF_UNIX)
        self.addCleanup(s.close)
        here = os.getcwd()
        os.chdir(self.p.path("engine"))
        s.connect("agent.sock")
        self.assertEqual(os.stat("agent.sock").st_mode & 0o077, 0)  # This user only
        os.chdir(here)
        socket.send_fds(s, [b'{"args": ["_agent"]}'], [1, 2])
        self.assertEqual(s.recv(10), b"")
        self.ok("list")  # And it still works


class Login(Case):
    def test_ssh_without_the_app_explains_itself(self):
        self.choose("1")
        code, _, err = self.p.run("on", SSH_CONNECTION="1.2.3.4 5 6.7.8.9 22")
        self.assertEqual(code, 1)
        self.assertIn("login on", err)
        self.assertEqual(self.p.read("fake/output"), "MacBook Pro Speakers")

    def test_login_needs_the_app_to_be_built(self):
        code, _, err = self.p.run("login", "on")
        self.assertEqual(code, 1)
        self.assertIn("install.sh", err)

    def test_start_after_a_shutdown_puts_the_sound_back(self):
        self.choose("1")
        self.ok("on")
        for pid in self.p.children():
            os.kill(pid, signal.SIGKILL)
        self.ok("_resume")
        self.assertEqual(self.p.read("fake/output"), "MacBook Pro Speakers")
        self.assertEqual(self.p.children(), [])

    def test_start_sends_if_asked_to(self):
        self.choose("1")
        self.p.write("settings.json", json.dumps(dict(self.p.settings(), play_at_login=True)))
        self.ok("_resume")
        self.assertEqual(self.p.read("fake/output"), "BlackHole 2ch")
        captures = len(self.p.events("capture"))
        self.ok("_resume")  # The app restarted: leave the sound alone
        self.assertEqual(len(self.p.events("capture")), captures)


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

    def test_status_answers_while_the_engine_is_starting_or_stopping(self):
        # The process is there, but nothing answers: here, because of the port
        self.choose("1")
        state = json.loads(self.ok("status", "--json", PODS_PORT=str(free_port())))
        self.assertEqual((state["engine"], state["player"], state["speakers"]), (True, "not ready", []))

    def test_off_interrupts_a_chime(self):
        self.choose("1")
        tone = self.start_tone()
        self.ok("off")
        tone.communicate(timeout=60)
        self.assertEqual(tone.returncode, INTERRUPTED)
        self.assertEqual(self.p.children(), [])
        self.assertRegex(self.p.read("engine/pods.log"), r"off interrupts tone \(process \d+\)\n.*tone -> interrupted")

    def test_interrupted_while_starting_a_process(self):
        # A process whose pid was never recorded could not be stopped by "off"
        self.choose("1")
        self.ok("off")
        for program in ("owntone", "podtap"):
            with self.subTest(program):
                self.assertEqual(self.p.run("on", INTERRUPT_SPAWN=program)[0], INTERRUPTED)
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
