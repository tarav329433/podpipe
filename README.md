# podpipe

A multiple airplay device pipe and plugin for the Mac.  Mostly CL tools for now, but gui might come.  Most help is needed in keeping ahead of Airplay breaks Apple introduces to keep free software out.

Sends this Mac's sound to several HomePods at once.

    any Mac app -> BlackHole 2ch -> podtap -> named pipe -> OwnTone -> HomePods

| Part | What it does | License |
| --- | --- | --- |
| BlackHole 2ch | virtual sound output, already installed | GPL-3.0 |
| podtap (`src/podtap.c`) | copies BlackHole's sound into the pipe | GPL-3.0 (this repo) |
| OwnTone 29.4 | sends the pipe to the speakers over AirPlay | GPL-2.0-or-later |
| SwitchAudioSource | switches the Mac's sound output | MIT |

## Set up

    cd ~/Developer/podpipe
    ./install.sh
    ./pods list
    ./pods pick 1 2 3 4 5 6
    ./pods tone --each
    ./pods tone
    ./pods on

Run these from Terminal. macOS gives the engine and the capture tool Terminal's
permissions, so allow Terminal if macOS asks about the microphone, the local
network or incoming connections. BlackHole counts as a microphone; podtap opens
only that device.

A stereo pair may show as one speaker or two. A Mac or Apple TV can show in the
list too. Do not pick this Mac.

## Every day

    ./pods on
    ./pods vol 30
    ./pods vol 45 Kitchen
    ./pods off

Everything the Mac plays goes to the speakers, about 2.2 seconds late. That suits
music, not video or calls.

The Mac's volume keys and slider set the speakers while sound is being sent. The
slider stands for the loudest speaker, and the others keep their level relative to
it. Speakers can still be changed one at a time, with `./pods vol`, touch or Siri.

If the engine stops while sending, the Mac is silent because its output is still
BlackHole. `./pods off` puts it back.

## Menu bar, login and SSH

    ./pods login on      menu bar app, now and at every login
    ./pods login play    the same, and start sending whenever that app starts
    ./pods login off     undo that
    ./pods login         show which

Click the speaker symbol in the menu bar to turn sending on or off. Right-click or
Option-click it to choose speakers. Ticking one while sound is playing adds it at
once, and the others play on. From a script: `./pods add Kitchen`, `./pods drop
Kitchen`.

The first time, macOS asks on the Mac's own screen whether Podpipe may use the
microphone (BlackHole counts as one) and the local network. Allow both. It asks
again after an update that changes the app. Until the local network is allowed, no
speaker can be reached; `on` keeps trying for 30 seconds while you answer.

With the app running, every command works over SSH:

    ssh your-mac 'cd ~/Developer/podpipe && ./pods on'

Someone must be logged in at the Mac's screen; it may be locked. Without the app,
`./pods on` over SSH refuses, because macOS would record only silence.

## When something goes wrong

`./pods log` shows the end of every log. They are in `engine/`:

- `pods.log`: each command, when and from where it came (`local`, `ssh` or `app`),
  how it ended, and what interrupted it
- `app.log`: the menu bar app's permissions and errors
- `owntone.log`: the speakers
- `podtap.log`: capturing the Mac's sound; it gains a line only when something is
  odd

`./pods status` says whether sound or silence is going to the speakers. For scripts,
`status --json` has `"sound": {"state": ..., "silent_seconds": ...}`. The state is
`sound`, `silence` (perhaps nothing is playing), `stalled` (nothing is flowing: turn
podpipe off and on) or `starting`.

## Scripting

- `./pods list --json` and `./pods status --json`
- Exit status 0 means the command worked on every chosen speaker.
- Commands take turns, so scripts can run them at the same time. One that has
  waited 120 seconds gives up with exit status 75 and changes nothing. Set
  `PODS_WAIT` to wait a different number of seconds, or 0 for not at all.
- A command that was interrupted, by Ctrl-C or `./pods off`, exits with status 130.
- `./pods off` does not wait for `on` or `tone` to finish. It interrupts them.
- Executable files `hooks/after-on` and `hooks/after-off` run after those commands.
  To start Spotify with the speakers, put this in `hooks/after-on` and
  `chmod +x` it:

      #!/bin/sh
      osascript -e 'tell application "Spotify" to play'

- `hooks/after-volume` runs with the new volume, 0 to 100, once the Mac's slider
  has stopped moving.
- While it runs, OwnTone's JSON API is at `http://127.0.0.1:3789/api/`:
  https://owntone.github.io/owntone-server/json-api/

## Settings

`settings.json` (written by `pods`):

- `buffer_ms`: 2250 by default. Lower means less delay and more risk of dropouts.
- `loglevel`: `log`, or `debug` when tracking down a fault.

`speakers.conf` (create it if needed) holds OwnTone settings for one speaker. For
example, for a speaker that connects but stays silent:

    airplay "Kitchen" {
        ptp_disable = true
    }

Settings apply the next time the engine starts: `./pods off`, then `./pods on`.

## When Apple breaks it

1. `./pods tone --each` shows which speakers fail. `./pods log` shows why.
2. Look for the fault at https://github.com/owntone/owntone-server/issues
3. For a new release, edit `versions.env`. For a fix that is not released yet, save
   it as `patches/name.patch`.
4. Run `./install.sh` again.

## Contributing

See `CONTRIBUTING.md`. SIMs: also read `AGENTS.md`.

## Remove

`./pods off` and `./pods login off`, then delete this folder. The Homebrew packages stay; other software
may use them.
