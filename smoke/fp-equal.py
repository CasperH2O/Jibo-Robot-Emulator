#!/usr/bin/env python3
"""Check that our QEMU's short way through floating-point arithmetic changes no result.

    smoke/fp-equal.py <profile> [pairs]

Our QEMU build (qemu/patches) lets VFP add, subtract, multiply and divide take the host
processor's result directly in cases where QEMU's own softfloat would, and does the same
for NEON single-precision vector add, subtract, multiply, multiply-accumulate and
multiply-subtract. This check runs a small program in a running virtual robot twice, with
both switched off and on: it digests the results and the FPSCR status flags of those
operations over special values and pseudo-random operand pairs, single and double precision,
and as many vectors of two and four lanes, in eight states of the FPSCR (nothing raised,
inexact raised, each rounding mode, flush-to-zero, default NaN, every flag raised): `pairs`
(default 200000) in the state with only inexact raised, which is the one code is nearly
always in, and an eighth of that in each of the other seven. The digests must be equal.

What that covers: the scalar short way needs inexact raised, rounding to nearest and no
flush-to-zero, which three of the eight states have; in the other five both runs go through
softfloat. NEON arithmetic takes no rounding mode, flush-to-zero or default NaN from the
FPSCR (in AArch32 state it always computes with the standard value), so for the vectors the
eight states differ only in which status flags are raised at the start.

QEMU counts the operations that took the short way ("info jit": fp_fast and vec_fast, kept
while its switch 64 is on). They must not rise in the run with the short way off, and must
rise by at least `pairs` each in the run with it on; otherwise equal digests would say
nothing. The counters are the whole machine's, so the robot's own programs add to them.

The program is smoke/fp-equal.c, built with the cross compiler that scripts/setup fetched.
It also prints how long a run of plain vector arithmetic took each way.
Exit status 0 means the digests are equal and the short way was taken when it was on.
"""
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from robotemu import image, emulator  # noqa: E402
from robotemu.paths import SYSTEM  # noqa: E402

HERE = Path(__file__).resolve().parent
SHORT_FP = 4 | 32  # the switches (RV_F_FP and RV_F_VEC in qemu/patches)
MEASURING = 64     # RV_F_STATS: the counters of the short way are only kept while it is on
COUNTERS = ('fp_fast', 'vec_fast')   # scalar operations and vectors that took the short way
OUR_QEMU = 'build ours with qemu/build.sh'


def monitor(machine, command):
    return machine.qmp('human-monitor-command', **{'command-line': command})


def switches(machine):
    """The switches that are on, or None when this QEMU has none."""
    lines = [line for line in monitor(machine, 'info jit').splitlines() if line.startswith('RVFLAGS')]
    return int(lines[0].split()[1]) if lines else None


def set_switches(machine, value):
    """Set the switches and read them back: a run with other switches than asked for would
    compare the wrong things."""
    monitor(machine, f'rv {value}')
    now = switches(machine)
    if now != value:
        raise SystemExit(f'QEMU has the switches {now} after it was asked for {value}')


def short_way_counts(machine):
    """How often the short way was taken so far, over all processors."""
    totals = dict.fromkeys(COUNTERS, 0)
    for line in monitor(machine, 'info jit').splitlines():
        if line.startswith('RVSTATS'):
            fields = dict(field.split('=') for field in line.split()[2:])
            if not all(name in fields for name in COUNTERS):
                raise SystemExit(f'This QEMU does not count the short way: {OUR_QEMU}')
            for name in COUNTERS:
                totals[name] += int(fields[name])
    return totals


def copy_program(machine):
    """Build the program and put it in the robot's memory file system (its /tmp does not allow
    programs), a piece at a time."""
    compiler = next(SYSTEM.glob('gcc-linaro-*/bin/arm-linux-gnueabihf-gcc'))
    program = machine.run / 'fp-equal'
    subprocess.run([compiler, '-std=gnu99', '-O1', '-mcpu=cortex-a15', '-mfpu=neon-vfpv4', '-mfloat-abi=hard',
                    '-o', program, HERE / 'fp-equal.c'], check=True)
    data = program.read_bytes()
    machine.execute('rm -f /dev/shm/fp-equal')
    for start in range(0, len(data), 700):
        octal = ''.join(f'\\{byte:03o}' for byte in data[start:start + 700])
        code, out = machine.execute(f"printf '{octal}' >> /dev/shm/fp-equal")
        if code:
            raise SystemExit(f'Could not copy the program into the robot: {out}')
    machine.execute('chmod +x /dev/shm/fp-equal')


def run(machine, pairs):
    """One run of the program: its digests, the seconds its plain vector arithmetic took (or
    None), and how often the short way was taken meanwhile."""
    before = short_way_counts(machine)
    code, out = machine.execute(f'/dev/shm/fp-equal {pairs}', timeout=600)
    if code or 'digest' not in out:
        raise SystemExit(f'The program failed in the robot: {out}')
    after = short_way_counts(machine)
    took = [line.split()[1] for line in out.splitlines() if line.startswith('time ')]
    digests = '\n'.join(line for line in out.splitlines() if not line.startswith('time '))
    return digests, took[0] if took else None, {name: after[name] - before[name] for name in COUNTERS}


def main():
    machine = emulator.Emulator(image.load_profile(sys.argv[1]))
    pairs = int(sys.argv[2]) if len(sys.argv) > 2 else 200000
    if not machine.status():
        raise SystemExit('Start the virtual robot first.')
    flags = switches(machine)
    if flags is None:
        raise SystemExit(f'This QEMU has no such switch: {OUR_QEMU}')
    short_way_counts(machine)
    copy_program(machine)

    digests, taken = {}, {}
    try:
        for name, value in (('softfloat', flags & ~SHORT_FP), ('short way', flags | SHORT_FP)):
            set_switches(machine, value | MEASURING)
            digests[name], took, taken[name] = run(machine, pairs)
            print(f"info  {name}: {digests[name].splitlines()[-1]}"
                  + (f', plain vector arithmetic took {took} s' if took else '')
                  + f"; the short way was taken by {taken[name]['fp_fast']} scalar operations"
                  f" and {taken[name]['vec_fast']} vectors in the whole robot")
    finally:
        monitor(machine, f'rv {flags}')
        machine.execute('rm -f /dev/shm/fp-equal')
    same = digests['softfloat'] == digests['short way']
    print(f"{'PASS' if same else 'FAIL'}  results and status flags are the same both ways "
          f'({pairs} pairs and as many vectors in one FPSCR state, an eighth of that in each of '
          'seven others, and the special values)')
    if not same:
        for a, b in zip(digests['softfloat'].splitlines(), digests['short way'].splitlines()):
            if a != b:
                print(f'      softfloat {a}   short way {b}')
    off = not any(taken['softfloat'].values())
    print(f"{'PASS' if off else 'FAIL'}  switched off, nothing took the short way")
    on = all(count >= pairs for count in taken['short way'].values())
    print(f"{'PASS' if on else 'FAIL'}  switched on, at least {pairs} scalar operations and as many "
          'vectors took the short way')
    good = same and off and on
    print('GO' if good else 'NO-GO')
    raise SystemExit(0 if good else 1)


if __name__ == '__main__':
    main()
