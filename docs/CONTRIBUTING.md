# Contributing

## The clean-source rule

This repository is meant to be public, so everything in it must be publishable.

- **Write from public information only:** public binaries and images (several ship libraries
  with debug symbols), public datasheets, and what you observe on your own robot, for example a
  recording of the serial traffic to the motor boards.
- **Nothing obtained privately goes in:** not in code, comments, docs or commit messages.
- **No robot software in the repository:** no binaries, images, configuration files copied
  from a robot, voices, artwork or skills. Scripts fetch or read them on the developer's
  machine.
- **Record where protocol facts come from** in [PROVENANCE.md](PROVENANCE.md), one line per
  fact, when you add code that depends on one.
- **No secrets, no personal state:** keys, credentials, robot identities and photos stay under
  the git-ignored `data/`.

`scripts/publication-check` enforces what can be checked mechanically, in every file and in
the whole history: only text and nothing large, no keys or tokens, no home directories. On
your own machine it also looks for the identity of a robot you imported and the keys of your
virtual robots, which it reads under `data/`, and for every word you list in
`data/private-words.txt` (one per line): the place for anything that must not be named here.
Run it before you commit; CI runs it too, without what only your machine knows. Where
knowledge came from it cannot check: that stays with you.

## Workflow

- `main` always passes its smokes. One branch and pull request per phase or feature.
- `smoke/without-robot.py` runs everything that needs no robot software, the publication check
  included, in a second; CI runs the same on every push. The checks that take a profile need a
  robot's image and are run by hand: after a change to `bridge/`, `vhw/`, `kernel/` or `qemu/`,
  at least `p1-services`, `p3-body`, `realtime` and (in mode `normal`) `p2-forwarding`.
- Commit subjects start with an area: `docs:`, `kernel:`, `setup:`, `bridge:`, `fix:`.
- A tag per passed gate: `p0-boot`, `p1-services`, …
- A change that makes the emulator differ from a real robot adds a line to
  [DEVIATIONS.md](DEVIATIONS.md) in the same commit.

## Licence

MIT for everything except kernel code under `kernel/`, which is GPL-2.0 because it links into
Linux. New files in `kernel/stubs/` carry an SPDX line saying so.
