#!/usr/bin/env python3
"""Where QEMU's host time goes.

    tools/hostprof.py <profile> SECONDS [NAME] [--top N] [--thread THREAD]

Records the running emulator's QEMU process with perf (user-space samples, 999 a second), then
prints, per QEMU thread (each virtual processor has one), how its samples divide into kinds
of work, and the top functions overall. The kinds: translated robot code; looking up
translated blocks; address translation (refilling QEMU's TLB, walking the robot's page
tables); interrupts, timers and devices; floating-point helpers; the rest. The samples are
kept in data/robots/<profile>/run/perf-NAME.data; with SECONDS 0 that file is read again (the
virtual processors' threads then have their names only while the same robot still runs).
With --thread (a name as printed, such as vcpu2) the top functions are that thread's alone:
a thread of the robot that is busy all the time stays on one virtual processor.

Needs perf (scripts/setup, tools/perf.sh) and our QEMU build, which has symbols.
"""
import collections
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from robotemu import image, emulator  # noqa: E402

PERF = str(Path(__file__).resolve().parent / 'perf.sh')

KINDS = [  # first match wins; the patterns are the names of QEMU's own functions
    ('block lookup', r'helper_lookup_tb_ptr|^tb_lookup|qht_lookup|tb_htable_lookup|tb_lookup_cmp|cpu_get_tb_cpu_state|'
                     r'^cpu_exec|cpu_tb_exec|cpu_loop_exit|rebuild_hflags|cpu_handle_|^tb_hash|^qht_|siglongjmp|'
                     r'__sigsetjmp|__longjmp|^tb_add_jump|get_ptr_rcu_reader'),
    ('address translation', r'tlb_set_page|tlb_fill|get_phys_addr|arm_cpu_tlb_fill|mmu_lookup|^do_ld|^do_st|helper_ld|'
                            r'helper_st|probe_access|victim_tlb|arm_ldl_ptw|arm_ldq_ptw|address_space_translate|tlb_flush|'
                            r'^S1_ptw|^tlb_|ap_to_rw|regime_|lpae|v6_|simple_ap|iotlb|memory_region_section|qemu_ram|'
                            r'ptw|^get_S|granule|^cpu_ld|^cpu_st|section_|phys_page|flatview|arm_mmu_idx|combine_cacheattr|'
                            r'arm_security|arm_el_is|arm_hcr|store_helper|load_helper|^io_|memory_region|address_space'),
    ('translating', r'tcg_gen_code|tcg_optimize|liveness_pass|tb_gen_code|translator_|^disas_|^tcg_out|tcg_reg_alloc|'
                    r'^tcg_|^gen_|^arm_tr_|^thumb_tr_|^trans_|^op_|decode_|translate|^tb_alloc|tb_link_page'),
    ('block invalidation', r'tb_invalidate|do_tb_phys_invalidate|tb_phys_invalidate|page_collection|tb_flush|notdirty|'
                           r'tlb_reset_dirty|tb_tc_cmp|g_tree|cpu_physical_memory.*dirty'),
    ('floating point', r'float|helper_vfp|helper_neon|helper_gvec|parts64|parts128|round_|pick_nan|soft_f|sqrt|muladd'),
    ('interrupts, timers, devices', r'gic_|arm_cpu_set_irq|^timer|qemu_mutex|pthread_|qemu_cond|^gt_|arm_gt|sp804|ptimer|'
                                    r'pl011|virtio|qemu_irq|cpu_interrupt|bql|qemu_clock|clock_gettime|qemu_cpu_kick|'
                                    r'helper_wfi|futex|^g_main|^aio_|^qemu_poll|^main_loop|ppoll|slirp|lan9118|qemu_bh|'
                                    r'helper_exception|helper_cpsr|helper_set_cp|helper_get_cp|cpsr_write|switch_mode|'
                                    r'^object_|^qdev|^g_hash|^cfree$|^malloc$|^free$|^g_|_int_malloc|_int_free|^rcu_'),
]
KINDS = [(name, re.compile(pattern)) for name, pattern in KINDS]


def kind_of(dso, symbol):
    if dso.startswith('[JIT]') or dso.startswith('perf-') or dso.startswith('//anon') or dso == '[unknown]':
        return 'translated code'
    for name, pattern in KINDS:
        if pattern.search(symbol):
            return name
    return 'other: ' + dso.split('.so')[0]


def main():
    argv, top, only = sys.argv[1:], 25, None
    if '--top' in argv:
        top = int(argv[argv.index('--top') + 1])
        del argv[argv.index('--top'):argv.index('--top') + 2]
    if '--thread' in argv:
        only = argv[argv.index('--thread') + 1]
        del argv[argv.index('--thread'):argv.index('--thread') + 2]
    args = argv
    machine = emulator.Emulator(image.load_profile(args[0]))
    seconds = int(args[1])
    data = str(machine.run / f"perf-{args[2] if len(args) > 2 else 'rest'}.data")
    pid, threads = machine.pid(), {}
    if seconds and not pid:
        raise SystemExit(f'{machine.name} is not running (scripts/emu {machine.name} start)')
    if pid:
        threads = {int(task.name): (task / 'comm').read_text().strip() for task in Path(f'/proc/{pid}/task').iterdir()}
        for cpu in machine.qmp('query-cpus-fast'):
            threads[cpu['thread-id']] = f"vcpu{cpu['cpu-index']}"
        threads[pid] = 'main loop'
    if seconds:
        subprocess.run([PERF, 'record', '-e', 'cpu-clock', '-F', '999', '-p', str(pid), '-o', data, '--', 'sleep',
                        str(seconds)], check=True, capture_output=True)
    out = subprocess.run([PERF, 'script', '-i', data, '-F', 'tid,ip,sym,dso'], capture_output=True, text=True).stdout
    by_thread = collections.defaultdict(collections.Counter)
    symbols = collections.Counter()
    total = 0
    for line in out.splitlines():
        match = re.match(r'\s*(\d+)\s+([0-9a-f]+)\s+(.*?)\s+\((.*)\)\s*$', line)
        if not match:
            continue
        tid, symbol, dso = int(match[1]), match[3], match[4].rsplit('/', 1)[-1]
        symbol = re.sub(r'\+0x[0-9a-f]+$', '', symbol)
        symbol = re.sub(r'\.(lto_priv|constprop|isra|part|cold)\.\d+', '', symbol)
        kind = kind_of(dso, symbol)
        by_thread[threads.get(tid, str(tid))][kind] += 1
        by_thread['ALL'][kind] += 1
        if only in (None, threads.get(tid, str(tid))):
            symbols[(kind, symbol if kind != 'translated code' else '(translated robot code)')] += 1
        total += 1
    span = seconds or 1
    print(f'{total} samples; a thread that is busy all the time has {999 * span}')
    kinds = [k for k, _ in by_thread['ALL'].most_common()]
    for thread in sorted(by_thread, key=lambda t: (t != 'ALL', t)):
        counts = by_thread[thread]
        n = sum(counts.values())
        if n < total * 0.005:
            continue
        busy = (f'{100 * n / (999 * span):5.1f}% busy' if thread != 'ALL' else f'{n / (999 * span):5.2f} host cores') \
            if seconds else ''
        print(f'\n{thread}: {busy}')
        for kind in kinds:
            if counts[kind] / n >= 0.005:
                print(f'   {100 * counts[kind] / n:5.1f}%  {kind}')
    whose = 'all' if only is None else f"{only}'s"
    print(f'\ntop functions, share of {whose} samples')
    shown = sum(symbols.values()) or 1
    for (kind, symbol), count in symbols.most_common(top):
        print(f'   {100 * count / shown:5.1f}%  {symbol}   [{kind}]')


if __name__ == '__main__':
    main()
