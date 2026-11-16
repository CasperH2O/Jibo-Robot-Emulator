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

`scripts/publication-check` (P5) will enforce what can be checked mechanically.

## Workflow

- `main` always passes its smokes. One branch and pull request per phase or feature.
- Commit subjects start with an area: `docs:`, `kernel:`, `setup:`, `bridge:`, `fix:`.
- A tag per passed gate: `p0-boot`, `p1-services`, …
- A change that makes the emulator differ from a real robot adds a line to
  [DEVIATIONS.md](DEVIATIONS.md) in the same commit.

## Licence

MIT for everything except kernel code under `kernel/`, which is GPL-2.0 because it links into
Linux. New files in `kernel/stubs/` carry an SPDX line saying so.
