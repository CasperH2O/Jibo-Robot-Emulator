# Contributing

## The clean-source rule

This repository is meant to be public, so everything in it must be publishable.

- **Write from public information only:** public binaries and images (several ship libraries
  with debug symbols), public datasheets, and what you observe on your own robot, for example a
  recording of the serial traffic to the motor boards.
- **Nothing obtained privately goes in:** not in code, comments, docs or commit messages.
- **No robot software in the repository:** no binaries, images, configuration files copied
  from a robot, voices, artwork or skills. Scripts fetch or read them on the developer's
  machine. The one exception is a screenshot of the emulator's page for the documents
  (`docs/img/`), which may show what the robot draws on its screen.
- **Record where protocol facts come from** in [PROVENANCE.md](PROVENANCE.md), one line per
  fact, when you add code that depends on one.
- **No secrets, no personal state:** keys, credentials, robot identities and photos stay under
  the git-ignored `data/`.

`scripts/publication-check` enforces what can be checked mechanically. It reads every file git
tracks and every new file git would add, as they are in your working tree, and every earlier
version of every file, every commit message, the names of files in the tree and in the
history, the names of branches and tags, and what a tag says: the history is published with
the repository. It fails on a file that is not text or is large, a file named like a key or a
robot's state, a key or a token, a path into a home directory, a link in a document that leads
nowhere, and a file in `kernel/patches/`, `kernel/stubs/` or `qemu/patches/` without its licence
line (see Licence). On your own machine it also looks for the identity of a robot you imported
and the keys of your virtual robots, which it reads under `data/` (an imported image whose
identity cannot be read is a failure), and for every word you list in `data/private-words.txt`
(one per line): the place for anything that must not be named here. A value shorter than six
characters cannot be told from ordinary text; the check says which kinds it left out. A
finding names the place and the kind, never the text that was found. Run it before you
commit. Where knowledge came from it cannot check: that stays with you.

## Workflow

- Work is committed on `main`, which always passes its checks. No tags are used.
- `smoke/without-robot.py` runs everything that needs no robot software, in about ten seconds: it
  checks that every Python file, shell script, settings file and page script is well formed,
  runs the seven checks that need no robot (`cloud-gateway`, `gl-state`, `page-layers`,
  `strip-identity`, `bootloader`,
  `board-flash`, `disk-copy`) and `scripts/publication-check`, shows what any of them skipped,
  and gives up on one that has not ended after 120 s. It needs a git checkout, with `git`,
  `bash` and `openssl` (and `node` for the page scripts, e2fsprogs for `strip-identity`, and Chrome
  or Chromium, or `BROWSER` naming one, for `page-layers`; without them it skips those and says so).
  Run it before every commit. [CHECKS.md](CHECKS.md) lists every check. The checks that take a profile need a robot's image and are run
  by hand: after a change to `bridge/`, `vhw/`, `kernel/` or `qemu/`, at least `p1-services`,
  `p3-body`, `realtime` and (in mode `normal`) `p2-forwarding`.
- A change gets a code review before it is called done, by a reviewer who was not given the
  author's view of it. Every finding is checked against the code before it is acted on. The
  checks' results do not replace the review.
- Commit subjects start with an area: `docs:`, `kernel:`, `setup:`, `bridge:`, `fix:`.
- A change that makes the emulator differ from a real robot adds a line to
  [DEVIATIONS.md](DEVIATIONS.md) in the same commit.
- `kernel/build.sh` applies `kernel/patches/` to the unpacked Linux source once. A changed
  patch does not apply over its earlier version: the build stops with "does not apply". Remove
  `data/system/linux-3.10.104` and run `scripts/setup` to unpack it afresh. `qemu/build.sh`
  notices a changed patch itself and unpacks QEMU afresh.

## Licence

MIT, see [LICENSE](../LICENSE), except two kinds of change to other projects' code:

- `kernel/patches/` and `kernel/stubs/` are changes to and additions for Linux, and are
  GPL-2.0, as Linux is. Each file carries the line `SPDX-License-Identifier: GPL-2.0`: a patch
  at the top of its description, a source file in its first comment.
- `qemu/patches/` are changes to QEMU, and are GPL-2.0-or-later. Each patch carries the line
  `SPDX-License-Identifier: GPL-2.0-or-later` in its description, and so does each file a
  patch adds. A change to QEMU goes into a new numbered patch, made against the source with
  the earlier ones applied.

The text of the GPL is in [LICENSES/GPL-2.0.txt](../LICENSES/GPL-2.0.txt).
`kernel/build.sh`, `kernel/config.fragment` and `qemu/build.sh` are MIT, and say so in an SPDX
line. `scripts/publication-check` fails on a file under those three directories without its
line.
