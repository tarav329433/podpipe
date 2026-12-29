# Notes for SIMs working in this repo

Read `CONTRIBUTING.md` first; all of it applies to you. Then read the notes at
the top of each file you change.

Rules that are easy to miss:

- `git pull --rebase` before editing and before pushing. Others are working here.
- Never force-push. Never commit `settings.json`, `speakers.conf` or logs.
- Do not run `./pods on`, `tone` or `vol` unless the user asks: they make sound
  in someone's home.
- Do not add a `Signed-off-by` line for a person.
- Run `python3 -m unittest discover tests` before every push. It is silent and
  safe at any time.
- Never set `PODPIPE_MAC_TEST` on someone's Mac. Those tests take over its sound.
- Change `app/` only when you must: each new build makes macOS ask its user for
  permission again.
- `./pods` exit status 75 means another command is running. Wait and retry; never
  delete `.pods.lock`, and never kill the other command.
- Do not report something as tested unless you ran it.
