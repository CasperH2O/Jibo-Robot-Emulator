#!/usr/bin/env python3
"""Check that our QEMU's short way through floating-point arithmetic changes no result.

    smoke/fp-equal.py <profile> [pairs]

Our QEMU build (qemu/patches) lets VFP add, subtract, multiply and divide take the host
processor's result directly in the cases where QEMU's own softfloat would, and does the same
for NEON single-precision vector add, subtract, multiply, multiply-accumulate and
multiply-subtract. This check runs a small program in a running virtual robot twice, with
both switched off and on: it digests the results and the FPSCR status flags of those
operations over special values and `pairs` (default 200000) pseudo-random operand pairs,
single and double precision, and as many vectors of two and four lanes, in eight states of
the FPSCR (nothing raised, inexact raised, each rounding mode, flush-to-zero, default NaN).
The digests must be equal. The program is smoke/fp-equal.c, built with the cross compiler that
scripts/setup fetched. It also prints how long a run of plain vector arithmetic took each
way, which shows that the short way was taken.
Exit status 0 means the digests are equal.
"""
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from robotemu import image, emulator  # noqa: E402
from robotemu.paths import SYSTEM  # noqa: E402

HERE = Path(__file__).resolve().parent
SHORT_FP = 4 | 32  # the switches (RV_F_FP and RV_F_VEC in qemu/patches)


def main():
    machine = emulator.Emulator(image.load_profile(sys.argv[1]))
    pairs = int(sys.argv[2]) if len(sys.argv) > 2 else 200000
    if not machine.status():
        raise SystemExit('Start the virtual robot first.')

    def monitor(command):
        return machine.qmp('human-monitor-command', **{'command-line': command})

    flags = [line for line in monitor('info jit').splitlines() if line.startswith('RVFLAGS')]
    if not flags:
        raise SystemExit('This QEMU has no such switch: build ours with qemu/build.sh')
    flags = int(flags[0].split()[1])

    compiler = next(SYSTEM.glob('gcc-linaro-*/bin/arm-linux-gnueabihf-gcc'))
    program = machine.run / 'fp-equal'
    subprocess.run([compiler, '-std=gnu99', '-O1', '-mcpu=cortex-a15', '-mfpu=neon-vfpv4', '-mfloat-abi=hard',
                    '-o', program, HERE / 'fp-equal.c'], check=True)
    # Into the robot's memory file system (its /tmp does not allow programs), a piece at a time.
    data = program.read_bytes()
    machine.execute('rm -f /dev/shm/fp-equal')
    for start in range(0, len(data), 700):
        octal = ''.join(f'\\{byte:03o}' for byte in data[start:start + 700])
        code, out = machine.execute(f"printf '{octal}' >> /dev/shm/fp-equal")
        if code:
            raise SystemExit(f'Could not copy the program into the robot: {out}')
    machine.execute('chmod +x /dev/shm/fp-equal')

    digests = {}
    try:
        for name, value in (('softfloat', flags & ~SHORT_FP), ('short way', flags | SHORT_FP)):
            monitor(f'rv {value}')
            code, out = machine.execute(f'/dev/shm/fp-equal {pairs}', timeout=600)
            if code or 'digest' not in out:
                raise SystemExit(f'The program failed in the robot: {out}')
            took = [line for line in out.splitlines() if line.startswith('time ')]
            digests[name] = '\n'.join(line for line in out.splitlines() if not line.startswith('time '))
            print(f"info  {name}: {digests[name].splitlines()[-1]}"
                  + (f', plain vector arithmetic took {took[0].split()[1]} s' if took else ''))
    finally:
        monitor(f'rv {flags}')
        machine.execute('rm -f /dev/shm/fp-equal')
    same = digests['softfloat'] == digests['short way']
    print(f"{'PASS' if same else 'FAIL'}  results and status flags are the same both ways "
          f'({pairs} pairs, as many vectors, and the special values, eight FPSCR states)')
    if not same:
        for a, b in zip(digests['softfloat'].splitlines(), digests['short way'].splitlines()):
            if a != b:
                print(f'      softfloat {a}   short way {b}')
    print('GO' if same else 'NO-GO')
    raise SystemExit(0 if same else 1)


if __name__ == '__main__':
    main()
