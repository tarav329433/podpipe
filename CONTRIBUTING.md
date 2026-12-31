# Contributing to podpipe

The most useful help is keeping up with Apple's AirPlay changes. Humans and SIMs
(Synthetic Intelligence Models) are both welcome, and these rules apply to both.

## Report a break

Open an issue with:

1. The HomePod software version, speaker model, and macOS version.
2. The last thing that changed (an update, a new speaker, a new commit).
3. What you ran and what you heard. `./pods tone --each` shows which speakers
   fail.
4. The output of `./pods log`. For more detail, set `"loglevel": "debug"` in
   `settings.json`, run `./pods off`, and reproduce the fault.

Logs and `./pods list` contain speaker names and may contain network addresses
and your user name. Remove them before posting.

Then check [OwnTone's issues](https://github.com/owntone/owntone-server/issues):
many faults are in the sender, and are best fixed there.

## Where things are

| File | What it is |
| --- | --- |
| `pods` | the command line; starts and stops everything |
| `src/podtap.c` | captures BlackHole, or makes the test chime, into a pipe |
| `app/` | the menu bar app, which also holds the macOS permissions |
| `install.sh` | builds OwnTone, podtap and the app inside this folder |
| `versions.env` | pinned versions and checksums |
| `patches/` | optional fixes applied to OwnTone when it is built |
| `hooks/` | your own scripts, run after `on` and `off` |
| `tests/` | automated tests; `.github/workflows/test.yml` runs them on GitHub |

Each file starts with notes on how it works and what must not change.

## Comments

Write for a reader who has this file and nothing else: a person in a hurry, or a
model that never saw the conversation behind the change.

- Every file says what it is, where it fits, and what other files depend on.
- Every function says what it does, what it returns, and when it exits.
- Explain why. State units, ranges, ordering and anything that looks removable
  but is not.
- Name the other place to edit when two places must agree.
- Say what has not been tested.
- Update comments in the same commit as the code. A wrong comment is a bug.

## Working side by side

Several people and models may be editing at once.

- Pull before you start, and again before you push: `git pull --rebase`.
- Keep commits small, with one change each.
- Never force-push `main`. Use a branch for anything that takes more than one
  sitting.
- If a conflict involves someone else's work, keep the intent of both. If you
  can't, ask.
- Don't reformat or reorder code you are not changing.
- In the commit message, say what changed, why, what you tested, and what is
  left. The next reader may have only that.
- Commands take turns by themselves, using a lock in the podpipe folder, so
  several people or models can run `./pods` at once. Exit status 75 means it was
  still busy: try again later.
- Two copies of podpipe on one Mac do not share that lock. The second refuses to
  start while the first has its engine running.

## Test before you push

    python3 -m unittest discover tests

This takes about two minutes, makes no sound, touches no real speakers and is
safe while podpipe is playing. It needs Python and, for `podtap`, a C compiler.

GitHub runs the same tests on Linux and a Mac for every push and pull request,
plus the real OwnTone with six simulated speakers. Look for the tick beside your
commit.

| Tests | What they cover |
| --- | --- |
| `tests/test_pods.py` | every command, faults, and commands run at the same time, with stand-ins from `tests/fakes/` |
| `tests/test_podtap.py` | the real `podtap`: sound format, pace, and losing its reader |
| `tests/test_real_engine.py` | the real OwnTone: all six in step, volume, a dead speaker. Skipped unless set up; see the top of the file |
| `tests/test_mac.py` | the real BlackHole, menu bar app, login and SSH. Skipped except on GitHub, because it takes over the Mac's sound |

- A fix comes with a test that fails without it. Check that it does fail.
- A new command needs a test for what happens when another one is running.
- If OwnTone behaves differently from its stand-in, correct the stand-in.

Only a person with a Mac and speakers can check the rest: `./install.sh`,
`./pods tone --each`, then `./pods on`. Say in the commit message if you did.
Don't run the sound checks on someone's speakers without their say-so.

### Who relies on podpipe

The evening announcement, in another repo of Tara's, reads to-dos aloud through
podpipe. Before changing any of this, tell her what will change:

1. `./pods status --json`, `pick`, `add`, `drop`, `vol N NAME`, `on` and `off`, with
   speakers given by name. Exit status 0 means it worked on every speaker.
2. In `status --json`: `engine`, `capture`, `speakers` (`name`, `volume`) and `sound`
   (`state`, `silent_seconds`).
3. In `settings.json`, which it only reads: `speakers` (`name`, `volume`), `buffer_ms`.
4. `add` and `drop` leave the other speakers playing. `off` then `on` brings back the
   same speakers.
5. `on` and `off` go through the menu bar app when a background job calls them.
6. While sending, the Mac's output is `BlackHole 2ch`.
7. The capture program is called `podtap` and records with an AudioQueue. The
   announcement searches macOS's log for that name and "frames of silence". That
   text appears only if Core Audio falls behind, which it should no longer do, so
   `sound` in the status is the better check.

`OthersRelyOnThis` in `tests/test_pods.py` tests 2, 3 and 6 and part of 4.

### State as of 2026-12-28

- On a Mac with HomePods: `./pods on` from Terminal plays on all of them.
- On GitHub's Mac, with stand-in speakers: the menu bar app, login, SSH and the
  volume slider.
- On a Mac with HomePods, the menu bar toggle has connected and started playing.
- On 2026-12-30, after 7.5 hours of sending, the capture fell silent for good. The
  cause and the cure are under KEEPING UP in `src/podtap.c`. The cure has not run
  for a whole day with real speakers yet.
- Not yet tested: the rest of those with real HomePods, and what happens when the Mac
  sleeps or changes network while sending.
- The simulated speakers use AirPlay 1. HomePods use AirPlay 2, so no automated
  test can show that an Apple update broke something.

## Sign-off and license

podpipe is GPL-3.0 (see `LICENSE`). Sign off each commit with `git commit -s`.
This certifies the [Developer Certificate of Origin](https://developercertificate.org/):
in short, that you have the right to submit the change. A SIM cannot certify
that, so the person who runs it reviews the change and signs off.

Offer files in `patches/` as GPL-2.0-or-later, so they can be sent to OwnTone.
