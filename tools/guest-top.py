#!/usr/bin/env python3
"""Processor time in the running robot, per process and per thread, over an interval.

    tools/guest-top.py <profile> [seconds] [--threads] [--top N]

Takes two snapshots of /proc/stat and every thread's stat file, `seconds` apart on the
robot's own clock (default 30), and prints each process's share of one emulated processor,
user and system time apart, then the idle share of all processors. With --threads, each
thread is a row of its own. The snapshots themselves cost the robot a little (one `cat`).
"""
import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from robotemu import image, emulator  # noqa: E402

SNAPSHOT = 'cat /proc/uptime /proc/stat /proc/[0-9]*/task/*/stat 2>/dev/null; echo ===; '


def parse(text):
    """(uptime s, cpu jiffies by kind, {thread id: (name, user, system, cpu last run on, parent pid)})."""
    lines = text.splitlines()
    uptime = float(lines[0].split()[0])
    total = [int(v) for v in next(line for line in lines if line.startswith('cpu ')).split()[1:]]
    threads = {}
    for line in lines[1:]:
        if not line[:1].isdigit() or ') ' not in line:
            continue
        tid, name = line.split(' (', 1)[0], line.split(' (', 1)[1].rsplit(') ', 1)[0]
        rest = line.rsplit(') ', 1)[1].split()
        # rest[0] is field 3 (state); utime and stime are fields 14 and 15; field 39 the cpu
        threads[int(tid)] = (name, int(rest[11]), int(rest[12]), int(rest[36]), int(rest[1]))
    return uptime, total, threads


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument('profile')
    parser.add_argument('seconds', nargs='?', type=int, default=30)
    parser.add_argument('--threads', action='store_true')
    parser.add_argument('--top', type=int, default=25)
    args = parser.parse_args()
    machine = emulator.Emulator(image.load_profile(args.profile))
    machine.require_running()
    command = (SNAPSHOT + f'sleep {args.seconds}; ' + SNAPSHOT
               + 'for p in /proc/[0-9]*; do echo "$p $(cat $p/cmdline 2>/dev/null | tr "\\0" " " | cut -c1-120)"; '
                 'cat $p/task/*/status 2>/dev/null | grep -E "^(Pid|Tgid):" | tr "\\n" " "; echo; done')
    code, out = machine.execute(command, timeout=(args.seconds + 120) * machine.timescale)
    first, second, names = out.split('===\n')
    (t0, cpu0, threads0), (t1, cpu1, threads1) = parse(first), parse(second)
    elapsed = t1 - t0
    # thread id -> process id, and process id -> command line
    owner, commands, lines = {}, {}, names.splitlines()
    for header, tasks in zip(lines[0::2], lines[1::2]):
        pid = int(header.split()[0].rsplit('/', 1)[1])
        commands[pid] = header.split(' ', 1)[1].strip() if ' ' in header else ''
        words = tasks.split()
        for index in range(0, len(words) - 3, 4):
            # status prints Tgid before Pid on this kernel; take them by label
            pair = {words[index]: int(words[index + 1]), words[index + 2]: int(words[index + 3])}
            owner[pair['Pid:']] = pair['Tgid:']
    rows = {}
    for tid, (name, user, system, cpu, _parent) in threads1.items():
        before = threads0.get(tid, (name, 0, 0, 0, 0))
        key = (owner.get(tid, tid), tid, name) if args.threads else (owner.get(tid, tid), 0, '')
        row = rows.setdefault(key, [0, 0, cpu])
        row[0] += user - before[1]
        row[1] += system - before[2]
    print(f'{elapsed:.1f} s on the robot\'s clock; share of one processor, in percent')
    print(f"{'user':>6} {'sys':>6} {'total':>6}  process" + ('  [thread, last processor]' if args.threads else ''))
    hz = 100
    shown = sorted(rows.items(), key=lambda item: -(item[1][0] + item[1][1]))
    for (pid, tid, name), (user, system, cpu) in shown[:args.top]:
        label = commands.get(pid) or threads1.get(pid, ('?',))[0]
        label = ' '.join(word.rsplit('/', 1)[-1] if index < 2 else word
                         for index, word in enumerate(label.split()))[:70]
        extra = f'  [{name} {tid}, cpu{cpu}]' if args.threads else ''
        print(f'{100 * user / hz / elapsed:6.1f} {100 * system / hz / elapsed:6.1f} '
              f'{100 * (user + system) / hz / elapsed:6.1f}  {pid} {label}{extra}')
    delta = [b - a for a, b in zip(cpu0, cpu1)]
    kinds = ('user', 'nice', 'system', 'idle', 'iowait', 'irq', 'softirq')
    whole = max(sum(delta), 1)
    print('all processors: ' + ', '.join(f'{kind} {100 * value / whole:.1f}%'
                                         for kind, value in zip(kinds, delta) if value))
    busy = sum(user + system for user, system, _ in rows.values()) / hz / elapsed
    print(f'processes together: {busy:.2f} processors; processors: {sum(delta) / hz / elapsed:.2f}')


if __name__ == '__main__':
    main()
