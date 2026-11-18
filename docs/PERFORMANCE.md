# Performance: where the time goes, and how the robot got to real time

The Phoenix profile runs the virtual robot in **real time** (`"timescale": 1`, see
[ARCHITECTURE.md](ARCHITECTURE.md)); until 2026-11-17 it ran in slow motion at time scale 2, and at
1 it was unusable. What made the difference is not the host and not the guest but one thing in
QEMU: its global lock. This file holds what was measured, what was changed, what turned out not
to matter, and how to measure again. Add to it; do not rely on anyone's memory of it.

All numbers are from one machine: a laptop with an Intel i7-1370P (20 threads) under Windows 11
with WSL2, on mains power in "Best performance". QEMU 8.2.2, software emulation (TCG) with one
host thread per emulated processor, machine `vexpress-a15` (four processors), guest kernel
3.10.104. "Idle" is the share of the robot's four processors that the robot itself counts idle,
in developer mode with no skill running, over two intervals of 60 s, ten minutes after start-up.

## Result

| At time scale 1 | Distribution's QEMU (before) | Our QEMU (now) |
|---|---|---|
| Idle at rest | 20 to 24% | 47 to 49% |
| Registry / system manager up (cold boot) | 103 / 132 s at time scale 2 | 23 / 46 s |
| All services up | 450 to 730 s | 330 to 360 s |
| QEMU's global lock taken | 250,000 times a second | 71,000 times a second |
| A virtual processor's time waiting for that lock | 25 to 36% | 9 to 17% (the rest is real work) |

### Against the criteria for real time

| Criterion | Time scale 1 | Time scale 2 |
|---|---|---|
| `smoke/p0-boot.py` | passes (registry 23 s, system manager 46 s, clean shutdown 42 s) | not run now |
| `smoke/p1-services.py` | passes (45 to 51% idle); right after a cold boot its swing check once failed on timing and now retries | not run now |
| `smoke/p3-body.py` | **fails**: the wake word is not recognised in the robot's own voice, which comes out chopped | passes |
| No audio overruns at rest | met: none in the four quiet minutes after start-up | none in 100 s under load |
| A third idle at rest | met: 47 to 49% | 73% |
| Speaking, moving and listening at once (`smoke/realtime.py`, developer mode) | **not met**: 20 to 32% idle; the wake word is heard (5 of 5) and the axes follow their animation to 90% of its travel, but the motor boards report a command time-out in 3 of 9 and 6 of 12 samples taken while moving, speech is stretched to 2.1 to 2.4 times its length with 3 to 8 pauses of 160 ms or more, and the audio service logs real overruns (4 to 12 xrun lines in 9 to 11 rounds) | met: 71 to 72% idle, speech 1.7 s with no pause, no xrun, no motor time-out, wake word heard 5 times in 5, every axis swings as animated |
| The same in mode `normal` with a browser | **not run**: the Phoenix server was not running, and the first-contact sequence writes the robot's progress into it | not run |
| Speech enhancement back on (bonus) | not tried. An estimate from the earlier measurement (64% of a processor at time scale 4): 2.6 processors of the old speed, about 1.6 now, and one thread cannot use more than one | not tried |

So at time scale 1 the robot is usable at rest and for everything except speaking, and
**speaking is what stands in the way**. Time scale 2 now has a large margin (71% idle under the
same load, against 7% in mode `normal` before this work) and everything works.

### Why speech does not keep up at time scale 1

The speech service's synthesis runs on one emulated processor, so how fast it goes is how fast the
host runs one thread of QEMU. `smoke/realtime.py` shows the symptom; these show the cause. The
robot says "Hello, I am a virtual robot." (it spans 1.66 s when the host has time to spare, as at
time scale 2):

| Situation at time scale 1 | The sentence spans | Pauses of 160 ms or more |
|---|---|---|
| Robot's other busy services frozen, host otherwise idle | 2.2 to 2.9 s | 1 |
| Robot as it is at rest | 3.5 to 4.0 s | 3 to 6 |
| Robot speaking, moving and listening | 3.5 to 3.9 s | 5 to 7 |
| Robot's other services frozen, **six** busy loops on the host | 4.9 to 5.9 s | 15 to 18 |
| ... **twelve** busy loops on the host | 10.8 to 13.5 s | 18 |

Freezing the robot's services one group at a time (the node processes, the body service, the
wake-word and perception services) each gave back only a part, so it is the total load, not one
process. Run-queue waiting of QEMU's threads on the host is zero in every case, so the threads are
not preempted; they run slower: a single host thread of this laptop does 105 units of work a
second alone and 65 to 69 with four busy (see How to measure), and the robot at rest keeps about
four QEMU threads busy. Anything else the host does while the robot runs, a browser, a build,
makes speech worse. The pauses are the speech service's own: it reports "xruns detected -
recovering" during these sessions, and the audio service's playback underruns at the start and
end of a session are normal, the ones in the middle are not.

To speak smoothly at time scale 1 the robot needs about 2.2 times the speed per thread that this
host gives it under load. QEMU's remaining cost (block lookup 35 to 37%, address translation 14%,
see below) will not give that; a faster host, or less of the robot's own load, might.

## How to measure

- **Inside the robot, per process or thread:** `tools/guest-top.py <profile> [seconds] [--threads]`
  reads `/proc/<pid>/task/<tid>/stat` twice, on the robot's clock, and prints each process's share
  of one processor and the idle share of all four. `smoke/p1-services.py --running` also prints
  the idle share.
- **Where QEMU's host time goes:** `tools/hostprof.py <profile> SECONDS` records QEMU with `perf`
  (`scripts/setup` unpacks it; `tools/perf.sh`; needs `perf_event_paranoid` 2 or lower, which
  WSL2 has) and divides each thread's samples into kinds of work. `tools/rvmeasure.py <profile>
  SECONDS` prints, per virtual processor, how its time divides into running guest code, waiting
  for the global lock and sleeping in wait-for-interrupt, the rates of QEMU's counters, the robot's
  own busy share, and which places in QEMU's source took the lock. Both need our QEMU build
  (`qemu/build.sh`); the counters are in `qemu/patches/0001-robot-emu-speed.patch`.
- **The host's own speed varies by 10% or more from one boot to the next** (boots took 330 to 460 s
  for the same code, longer when something else used the machine). Compare a change with a run
  of the same code, and never trust one interval. A single thread did 105 units of work a second
  on an idle machine, 65 to 69 with four busy and 41 with eight busy; Windows reports the fast
  cores at about 3.5 GHz with one busy and 2.85 GHz with four. All 20 logical processors were
  equally fast (67 to 80), so pinning QEMU's threads gains nothing.
- A boot costs 5 to 9 minutes. Saving the running emulator with QEMU's `migrate` and starting it again
  did not work (the restored processors loop on the abort vector); do not plan on it.

## What was found

### The robot's time is the lock's time

QEMU keeps one global lock for everything that is not translated code: devices, interrupt
controller, and in 8.2 a good deal that it need not. With four virtual processors running guest
code on four host threads, each guest system call, timestamp and interrupt took it. Counters
added to QEMU (qemu/patches) show, at rest at time scale 1, with the distribution's locking:

- 250,000 acquisitions a second, 60,000 by each virtual processor; 8,000 more by QEMU's main thread.
- Each virtual processor spent **a quarter to a third of its time blocked on the lock**. The
  guest's clock does not stop while a processor waits, so the robot counted all of that time as
  busy: it showed 3.1 to 3.5 of its 4 processors busy while QEMU's four threads used 2.6 host
  cores of CPU time between them and the processors slept (waited for an interrupt) 20% of the
  time. The processor time was there; it was spent queueing.
- Who took the lock, by place in QEMU's source (per second):

| Place | Acquisitions | Waited |
|---|---|---|
| Entering the interrupt handler (`cpu_handle_interrupt`), mostly to clear the "end of TB chain" flag that every exception sets | 56,000 | 325 ms |
| Reading the timer counter, `mrrc CNTVCT` (every timestamp the guest takes: `clock_gettime` is a system call on this kernel) | 33,000 | 362 ms |
| Leaving an exception (`cpsr_write_eret`), twice, to run the performance monitor's hooks | 66,000 | 240 ms |
| Entering an exception (system call, abort) (`cpu_handle_exception`) | 21,000 | 155 ms |
| Device registers (the interrupt controller and the board serial ports) | 33,000 | 220 ms |
| Writing the timer registers, re-entering the loop after wait-for-interrupt, QEMU's main thread | 31,000 | 160 ms |

  The hooks of the performance monitor exist on every Cortex-A15 and bring counters up to date at
  each change of exception level; with no counter enabled (PMCR.E clear, which is how a guest
  that does not use the monitor leaves it, ours included) they do nothing a guest can see.
- Removing the first four (everything but device registers and the timer and loop entries) took
  the lock from 250,000 to 71,000 acquisitions a second and the robot from 21% to 47 to 49% idle
  at rest, on the same binary (`RV_BQL_ALL=1` puts the old locking back; that run is the 21%).

### Why the load tripled between time scale 2 and 1 instead of doubling

At time scale 2 the robot's 2.7 to 3 cores of load at scale 1 were 0.9 cores; halving the time
should have doubled it. Waiting for a lock is queueing, and queueing grows faster than the
arrival rate: the same events (system calls, timestamps, interrupts) per robot second arrive in half
the wall time, each processor takes the lock twice as often, and a processor that waits is
still counted busy. The host was not helping (a single thread loses a third of its speed when
four are busy). This explains the tripling and is consistent with all the numbers above; the lock
waits at time scale 2 were not measured.

### What was tried and did not matter

Each of these was a hypothesis with a measurement behind it, kept here so nobody repeats it.

| Change | Effect on idle at rest, same locking | Verdict |
|---|---|---|
| Jump cache 64K entries instead of 4K, entries checked against the TLB when used instead of emptied with it | hit rate 81% to 91%, table lookups halved; time in "block lookup" stayed at 35 to 37% of QEMU's | Dropped. The cost is cache misses on the blocks themselves, not hash chains |
| TLB contents kept per address-space number (what a Cortex-A15's TLB does) instead of flushed at each of 3,800 process switches a second | TLB fills fell by 20%; idle 48% against 49% | Dropped. Cost: it was wrong once (the robot's kernel mode is "EL3" in the secure state, table 7) and needs the guest's TLB invalidations carried to parked copies |
| Guest RAM as ordinary anonymous memory, which can use huge pages (a file on `/dev/shm`, which the bridge reads the screen from, cannot) | idle 49% against 47 to 49% | Dropped |
| QEMU built from source with zig instead of the distribution's gcc build | none: the first run of our build with upstream locking had 22% idle, the distribution's 24% | Kept only because the patch needs a source build |
| Pinning QEMU's threads to host processors | all 20 logical processors equally fast | Not done |
| Fewer, larger reads of the speaker recording by the guest agent (`vhw/init.c`) | see below | Kept: free |

### Where QEMU's time goes now (at rest, time scale 1)

About 1.8 host cores, user-space samples by `perf`:

| Kind of work | Share |
|---|---|
| Looking up translated blocks (jump cache, hash table, block flags) | 35 to 37% |
| Running translated robot code | 30% |
| Refilling QEMU's TLB (walking the robot's page tables) | 14% |
| Interrupts, timers, devices | 6% |
| Floating-point helpers | 5% |
| The rest (lock handling, heap) | 8% |

The robot's own load at rest is led by the audio service (47% of one processor, half of it
system time), the body service (42%), the expression and system-manager node processes (40%),
the wake-word service (40%) and perception (28%); the guest agent's speaker forwarding took 22%
before its reads were enlarged.

## What has been done

| Change | Effect |
|---|---|
| Time scale (kernel patch) | Makes the robot correct at any speed; now 1 in the Phoenix profile |
| Four processors instead of two (the device tree described two) | Twice the room |
| Loopback sound cards without their own controls (the microphones ran 25% fast) | Capture overruns from six a second to none |
| Speech enhancement off in the profile | Its thread from 64% to 2% of a core |
| The skill's WebGL drawn in the browser | 0.4 frames a second to 5 to 20; the robot no longer rasterises |
| Virtio disk instead of an emulated SD card | Boot to the system manager 132 s to 72 s |
| **Our QEMU: the global lock left out where it only made processors wait** (`qemu/patches`) | 21% to 47 to 49% idle at rest at time scale 1 |
| Counters in QEMU (`info jit`) | Made the above visible |

## What has not been tried

Roughly from most to least promising for speech at time scale 1.

1. **A faster path for what speech synthesis runs.** About 10 to 15% of QEMU's time on the
   processor that runs it is floating-point helpers (`float32_mul`, `float64_add`, `gvec_fmla`),
   one lane at a time; host vector instructions could do four. It would not be 2.2 times.
2. **Fewer host threads, or less of them busy.** The robot at rest keeps four QEMU threads busy
   plus the main loop (30% of a core); each thread the host can leave idle gives the others
   speed. Fewer interrupts is one way (4,700 a second at rest, 3,500 of them the 1000 Hz tick of
   the busy processors, each a lock acquisition for the interrupt controller and the timer
   registers); a tick of 250 Hz would cut that, but the loopback sound cards' period timing
   depends on the tick (`kernel/patches/hz-1000.patch`) and the robot's kernel runs at 1000: a
   likeness cost.
3. **The board serial ports.** The motor boards' reports reach the robot byte by byte through
   a PL011 serial port, two device accesses and a lock acquisition each: 22,000 a second on one
   virtual processor. A different serial device with a buffer would cut that.
4. **Block lookup.** 35 to 37% of QEMU's time is following indirect jumps and calls across
   pages; direct chaining across pages is unsafe in QEMU's system mode. A per-call-site cache is
   the shape of a fix. (A bigger jump cache did not help; see above.)
5. **A fractional time scale** (1.5): the kernel patch takes a whole number. Speech needs about
   2.2 at time scale 1 against what the host gives it under load, so 1.5 would still stutter.
6. **Hardware that runs the robot's code directly.** On an ARM host whose processor can run
   32-bit guests under KVM the robot needs no emulation at all.
7. **Speech enhancement.** See the table above: not feasible at this speed.

## What real time has to mean

Time scale 1 in the profile, and then: `smoke/p0-boot.py`, `p1-services.py`, `p3-body.py` pass;
no audio overruns at rest; with a browser drawing, the main skill gets through first-contact (it
speaks, moves and listens at once) without the watchdog, motion or sound suffering; and there is
idle time left at rest, a third. `smoke/realtime.py` checks the speaking, moving and listening
without the browser and the cloud (and with them, in mode `normal`). At time scale 1: `p0` and
`p1` pass, `p3` does not, there are no overruns at rest, half the processor time is free at rest,
and speaking, moving and listening at once is not met because of speech. See the table above.
