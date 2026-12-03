#!/usr/bin/env python3
"""One measurement interval of the running virtual robot: host and guest side by side.

    tools/rvmeasure.py <profile> SECONDS [LABEL]

Needs our QEMU build (qemu/build.sh), which counts what the virtual processors do. Prints, per
virtual processor: its share of a host core, the time it spent running guest code, waiting
for QEMU's big lock, and asleep in wait-for-interrupt (a processor that has nothing to do), and
the rates of the counters (see qemu/patches; the blocks the short lookup finds are counted with the
jump cache's); then the robot's own view of the same seconds:
processors busy, process switches, interrupts. And which places in QEMU took the big lock.
Appends one JSON line to data/robots/<profile>/run/rvmeasure.jsonl.

QEMU keeps the times, the places of the big lock and the counts of the short floating-point ways
only while its measuring switch (64) is on, which costs some speed: this tool turns it on for the
interval and puts the switches back as they were, also when it is interrupted.

The robot's clock and ours are the same at time scale 1; at another scale the "robot" figures
are per second of the robot's own clock.
"""
import contextlib
import json
import os
import re
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from robotemu import image, emulator  # noqa: E402

TICK = os.sysconf('SC_CLK_TCK')
COUNTERS = ('jc_hit', 'ht_hit', 'fast_hit', 'translate', 'tlb_flush_work', 'tlb_flush_ctxid', 'tlb_flush_page',
            'tlb_fill', 'mmio', 'irq', 'bql_taken', 'bql_w0', 'bql_w1', 'bql_w2', 'bql_w3', 'fp_fast', 'vec_fast')
MEASURING = 64  # the run-time switch that makes QEMU keep its times


class Meter:
    def __init__(self, machine):
        self.m = machine
        machine.require_running()
        self.pid = machine.pid()
        self.bridge = int((machine.run / 'bridge.pid').read_text())
        self.names = {c['thread-id']: c['cpu-index'] for c in machine.qmp('query-cpus-fast')}

    def host(self):
        out = {}
        for task in Path(f'/proc/{self.pid}/task').iterdir():
            f = task.joinpath('stat').read_text().rsplit(') ', 1)[1].split()
            key = self.names.get(int(task.name), 16 if int(task.name) == self.pid else None)
            if key is not None:
                out[key] = (int(f[11]) + int(f[12])) / TICK
        f = Path(f'/proc/{self.bridge}/stat').read_text().rsplit(') ', 1)[1].split()
        out['bridge'] = (int(f[11]) + int(f[12])) / TICK
        return out

    def monitor(self, command):
        return self.m.qmp('human-monitor-command', **{'command-line': command})

    def switches(self):
        """The number of QEMU's run-time switches; None from a build that has none."""
        found = re.search(r'^RVFLAGS (\d+)(.*)$', self.monitor('info jit'), re.M)
        if not found:
            return None
        self.flags = found.group(1) + found.group(2).rstrip()
        return int(found.group(1))

    @contextlib.contextmanager
    def measuring(self):
        """The measuring switch on, and afterwards the switches as they were, however this ends."""
        before = self.switches()
        if before is None or before & MEASURING:
            yield
            return
        try:
            self.monitor(f'rv {before | MEASURING}')
            yield
        finally:
            self.monitor(f'rv {before}')

    def stats(self):
        text = self.monitor('info jit')
        cpus, sites = {}, {}
        for line in text.splitlines():
            words = line.split()
            if line.startswith('RVSTATS'):
                cpus[int(words[1])] = {k: int(v) for k, v in (w.split('=') for w in words[2:])}
            elif line.startswith('BQLSITE'):
                sites[words[1]] = tuple(int(w.split('=')[1]) for w in words[2:4])
        if not cpus:
            raise SystemExit('This QEMU has no counters: build ours with qemu/build.sh')
        blocks = {k: int(v) for k, v in re.findall(r'^(TB count|TB flush count)\s+(\d+)', text, re.M)}
        return cpus, sites, blocks

    def guest(self):
        _, out = self.m.execute("cat /proc/uptime; grep -E '^(cpu |ctxt|intr)' /proc/stat | cut -d' ' -f1-12", timeout=90)
        lines = out.splitlines()
        data = {'uptime': float(lines[0].split()[0])}
        for line in lines[1:]:
            w = line.split()
            data['cpu' if w[0] == 'cpu' else w[0]] = [int(v) for v in w[1:8]] if w[0] == 'cpu' else int(w[1])
        return data


def main():
    machine = emulator.Emulator(image.load_profile(sys.argv[1]))
    seconds = int(sys.argv[2])
    label = sys.argv[3] if len(sys.argv) > 3 else ''
    meter = Meter(machine)
    with meter.measuring():
        g0, h0, (s0, b0, k0), t0 = meter.guest(), meter.host(), meter.stats(), time.monotonic()
        time.sleep(seconds)
        g1, h1, (s1, b1, k1), t1 = meter.guest(), meter.host(), meter.stats(), time.monotonic()
    wall, robot = t1 - t0, g1['uptime'] - g0['uptime']

    def delta(cpu, key):
        return s1[cpu][key] - s0[cpu][key]

    print(f'{label}  {wall:.0f} s of ours, {robot:.0f} s of the robot\'s')
    print(f"{'':8}{'host%':>6}{'run%':>6}{'bql%':>6}{'wfi%':>6} | {'jc_hit':>9}{'ht_hit':>8}{'transl':>8}{'tlbflsh':>8}"
          f"{'ctxid':>7}{'page':>7}{'tlbfill':>9}{'mmio':>7}{'irq':>6}")
    rows = {}
    for cpu in (0, 1, 2, 3, 16):
        if cpu not in s1:
            continue
        row = dict(host=100 * (h1[cpu] - h0[cpu]) / wall, run=delta(cpu, 'run_ns') / wall / 1e7,
                   bql=delta(cpu, 'bql_wait_ns') / wall / 1e7, wfi=delta(cpu, 'wfi_ns') / wall / 1e7,
                   hold=delta(cpu, 'bql_hold_ns') / wall / 1e7 if 'bql_hold_ns' in s1[cpu] else 0)
        row.update({k: delta(cpu, k) / wall for k in COUNTERS if k in s1[cpu]})
        row['jc_hit'] += row.get('fast_hit', 0)   # the short lookup finds its blocks in the jump cache too
        rows[cpu] = row
        print(f"{'vcpu%d' % cpu if cpu < 16 else 'main':8}{row['host']:6.0f}{row['run']:6.0f}{row['bql']:6.0f}{row['wfi']:6.0f} | "
              f"{row['jc_hit']:9.0f}{row['ht_hit']:8.0f}{row['translate']:8.0f}{row['tlb_flush_work']:8.0f}"
              f"{row['tlb_flush_ctxid']:7.0f}{row['tlb_flush_page']:7.0f}{row['tlb_fill']:9.0f}{row['mmio']:7.0f}{row['irq']:6.0f}")
    vc = [rows[c] for c in range(4)]
    lookups = sum(r['jc_hit'] + r['ht_hit'] + r['translate'] for r in vc)
    print(f"vcpu sum: jump cache hit rate {100 * sum(r['jc_hit'] for r in vc) / max(lookups, 1):.1f}% of {lookups:,.0f} lookups/s "
          f"({100 * sum(r.get('fast_hit', 0) for r in vc) / max(lookups, 1):.0f}% by the short lookup); "
          f"big lock taken {sum(r['bql_taken'] for r in rows.values()):,.0f}/s (main {rows[16]['bql_taken']:,.0f}), "
          f"held {sum(r['hold'] for r in rows.values()):.0f}% of the time; "
          f"bridge {100 * (h1['bridge'] - h0['bridge']) / wall:.0f}% of a core")
    if 'bql_w0' in rows[16]:
        waits = [sum(r[f'bql_w{i}'] for r in rows.values()) for i in range(4)]
        print(f"waits for the big lock per s: {waits[0]:,.0f} under 2 us, {waits[1]:,.0f} under 20 us, "
              f"{waits[2]:,.0f} under 200 us, {waits[3]:,.0f} longer; switches: {getattr(meter, 'flags', 'none')}")
    if 'fp_fast' in rows[0]:
        print(f"floating point answered the short way: {sum(r['fp_fast'] for r in vc):,.0f} scalar operations/s, "
              f"{sum(r['vec_fast'] for r in vc):,.0f} vectors/s")
    cpu = [b - a for a, b in zip(g0['cpu'], g1['cpu'])]
    busy = 4 * (1 - cpu[3] / max(sum(cpu), 1))
    print(f"guest: {busy:.2f} of 4 processors busy ({100 - 100 * busy / 4:.0f}% idle; user {100 * cpu[0] / sum(cpu):.0f}% "
          f"system {100 * cpu[2] / sum(cpu):.0f}% irq {100 * (cpu[5] + cpu[6]) / sum(cpu):.0f}%), "
          f"{(g1['ctxt'] - g0['ctxt']) / robot:,.0f} switches/s, {(g1['intr'] - g0['intr']) / robot:,.0f} interrupts/s; "
          f"robot clock {robot / wall:.3f} of ours")
    print(f"translated blocks: {k1['TB count']:,} now, buffer flushed {k1['TB flush count']} times")
    sites = sorted(((b1[k][0] - b0.get(k, (0, 0))[0], b1[k][1] - b0.get(k, (0, 0))[1], k) for k in b1), reverse=True)
    print('big lock, by place in QEMU (acquisitions/s, ms waited per s):')
    for taken, wait, site in sites[:9]:
        print(f"   {taken / wall:9,.0f}/s {wait / wall / 1e6:8.1f} ms/s  {site.split('qemu-8.2.2/')[-1]}")
    record = dict(label=label, wall=wall, robot=robot, busy=busy, rows=rows, time=time.strftime('%F %T'))
    with open(machine.run / 'rvmeasure.jsonl', 'a') as handle:
        handle.write(json.dumps(record) + '\n')


if __name__ == '__main__':
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(130)
