# Notes for SIMs working in this repo

Read `CONTRIBUTING.md` first; all of it applies to you. Then read the notes at
the top of each file you change.

Rules that are easy to miss:

- `git pull --rebase` before editing and before pushing. Others are working here.
- Never force-push. Never commit `settings.json`, `speakers.conf` or logs.
- Do not run `./pods on`, `tone` or `vol` unless the user asks: they make sound
  in someone's home.
- Do not add a `Signed-off-by` line for a person.
- Do not report something as tested unless you ran it.
