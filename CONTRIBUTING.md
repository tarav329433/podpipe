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
| `install.sh` | builds OwnTone and podtap inside this folder |
| `versions.env` | pinned versions and checksums |
| `patches/` | optional fixes applied to OwnTone when it is built |
| `hooks/` | your own scripts, run after `on` and `off` |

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
- Two copies of podpipe on one Mac would fight over the same port and speakers.
  Only one should be running.

## Test before you push

| Check | Command | Needs |
| --- | --- | --- |
| Python parses | `python3 -c 'import ast; ast.parse(open("pods").read())'` | anything |
| Shell parses | `bash -n install.sh` | anything |
| C compiles | `cc -Wall -o /tmp/podtap src/podtap.c -lm` | Linux (tests `--tone` only) |
| Full build | `./install.sh` | a Mac |
| Sound | `./pods tone --each`, then `./pods on` | a Mac and speakers |

There is no automated test suite yet. Say which of these you ran. Don't run the
sound checks on someone's speakers without their say-so.

### State as of 2026-12-28

- Tested on Linux against six simulated AirPlay 1 speakers: listing, playing to
  all six in step, volume, and losing a speaker.
- On a Mac: the build succeeds and the chime runs without engine errors.
- Not yet tested: capture from BlackHole (`./pods on`), and any confirmed
  report of what real HomePods played.

## Sign-off and license

podpipe is GPL-3.0 (see `LICENSE`). Sign off each commit with `git commit -s`.
This certifies the [Developer Certificate of Origin](https://developercertificate.org/):
in short, that you have the right to submit the change. A SIM cannot certify
that, so the person who runs it reviews the change and signs off.

Offer files in `patches/` as GPL-2.0-or-later, so they can be sent to OwnTone.
