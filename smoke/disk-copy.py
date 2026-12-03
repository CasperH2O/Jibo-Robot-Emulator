#!/usr/bin/env python3
"""Check of the copy that snapshots and restores are made with (robotemu/disk.py), without a robot.

    smoke/disk-copy.py

Makes a sparse file whose stretches of data have odd lengths and small gaps between them, as a
robot's disk has, and checks that the copy is the same file, byte for byte: through the path a
snapshot takes, and with the source opened through readers of several buffer sizes (the copy
must not depend on what a reader has read ahead). Also that the copy is still sparse, and that
a copy that fails leaves nothing behind. Uses a temporary directory, removed afterwards.
"""
import hashlib
import os
import random
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from robotemu import disk  # noqa: E402

SIZE = 6 << 20
BUFFERS = (0, 512, 4096, 8192, 65536, 131072, 1 << 20, -1)  # -1: whatever this Python chooses
checks = []


def check(name, ok, detail=''):
    checks.append(bool(ok))
    print(f"{'PASS' if ok else 'FAIL'}  {name}{'  (' + str(detail) + ')' if detail != '' else ''}", flush=True)


def digest(path):
    with path.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def sparse_file(path):
    """Data in stretches of one to seven blocks with holes of one to three between them, a
    stretch that ends in the middle of a block, and a hole at the end."""
    chooser = random.Random(1)
    with path.open('wb') as handle:
        handle.truncate(SIZE)
        at = 0
        while at < SIZE - (1 << 20):
            length = chooser.choice((1, 3, 5, 7)) * 4096 - chooser.choice((0, 0, 0, 1000))
            handle.seek(at)
            handle.write(chooser.randbytes(length))
            at += -(-length // 4096) * 4096 + chooser.choice((1, 2, 3)) * 4096


def main():
    with tempfile.TemporaryDirectory(prefix='robot-emu-disk-copy-') as work:
        work = Path(work)
        source, copy = work / 'source.img', work / 'copy.img'
        sparse_file(source)
        wanted = digest(source)
        holes = source.stat().st_blocks * 512 < SIZE
        if not holes:
            print('SKIP  this file system keeps no holes: the copies are compared, their sparseness is not')

        disk._copy_disk(source, copy)
        check('a copy made the way a snapshot is made is the same file', digest(copy) == wanted)
        check('and has its name only, with no partial file beside it',
              sorted(path.name for path in work.iterdir()) == ['copy.img', 'source.img'])
        if holes:
            check('the copy is sparse too', copy.stat().st_blocks <= source.stat().st_blocks + 64,
                  f'{copy.stat().st_blocks} blocks against {source.stat().st_blocks}')

        different = []
        for buffering in BUFFERS:
            with open(source, 'rb', buffering=buffering) as src, copy.open('wb') as dst:
                if buffering:
                    src.read(100)  # a reader that has read ahead, and stands somewhere
                disk._copy_extents(src, dst)
            if digest(copy) != wanted:
                different.append(buffering)
        check(f'the copy is the same whatever the reader\'s buffer ({len(BUFFERS)} sizes)', not different, different or '')

        empty, whole = work / 'empty.img', work / 'whole.img'
        with empty.open('wb') as handle:
            handle.truncate(1 << 20)
        whole.write_bytes(os.urandom(300000))
        disk._copy_disk(empty, copy)
        check('a file that is one hole is copied as one', copy.stat().st_size == 1 << 20 and digest(copy) == digest(empty))
        disk._copy_disk(whole, copy)
        check('a file without holes, of an odd length, is copied whole', digest(copy) == digest(whole))

        # A copy that cannot get its name: something that is no file has it.
        taken = work / 'taken.img'
        (taken / 'kept').mkdir(parents=True)
        try:
            disk._copy_disk(whole, taken)
            failed = False
        except OSError:
            failed = True
        check('a copy that fails leaves no part of itself behind, and what had its name as it was',
              failed and (taken / 'kept').is_dir() and not (work / 'taken.img.part').exists())
    print('GO' if all(checks) else 'NO-GO')
    return 0 if all(checks) else 1


if __name__ == '__main__':
    sys.exit(main())
