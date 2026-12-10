# Performance: where the time goes, and how the robot got to real time

The virtual robot reaches **real time** (`"timescale": 1`, see
[ARCHITECTURE.md](ARCHITECTURE.md)) on a fast host that has nothing else to do, and does not hold
it; the Phoenix profile therefore has `"timescale": 2`, at which every check passes with room
(see Real time is reached and not held, below). Until 2026-11-17 the robot ran in slow motion
at time scale 2, and at 1 it was unusable. What made the difference is not the host and not the guest but QEMU, in two
rounds: its global lock (2026-11-17, `qemu/patches/0001`), which brought the robot to real time
at rest, and then the lock again, how QEMU finds its translated code, and its page size
(2026-11-26, `qemu/patches/0002`), which brought the robot's speech to real time on a quiet
host. A third change (2026-12-02, `qemu/patches/0003`) is for one thread only, the microphone
array's processing. This file holds what was measured, what was changed, what turned out not
to matter, and how to measure again. Add to it; do not rely on anyone's memory of it.

All numbers are from one machine: a laptop with an Intel Core i7-1370P (six performance and
eight efficiency cores, 20 threads, a 28 W processor) and 64 GB of DDR5 memory (two 32 GB
SO-DIMMs running at 5200 MT/s), under Windows 11 with WSL2 (which is given half of the
memory), on mains power in "Best performance". Another machine will give other numbers: what
counts is how fast it runs two to three threads at once, and how much else it has to do. QEMU 8.2.2, software emulation (TCG) with one
host thread per emulated processor, machine `vexpress-a15` (four processors), guest kernel
3.10.104. "Idle" is the share of the robot's four processors that the robot itself counts idle,
in developer mode with no skill running, over two intervals of 60 s, ten minutes after start-up.
The numbers of the second round are from one day (2026-11-26) on which the host itself was
slower in the afternoon than in the evening, on mains power both times: where it matters both
are given.

## Result

| At time scale 1 | Distribution's QEMU (before) | Our QEMU, first round | Our QEMU, second round (now) |
|---|---|---|---|
| Idle at rest | 20 to 24% | 47 to 49% | 66 to 75% |
| Registry / system manager up (cold boot) | 103 / 132 s at time scale 2 | 23 / 46 s | 21 / 39 s |
| All services up | 450 to 730 s | 330 to 360 s | 168 to 240 s |
| QEMU's global lock taken | 250,000 times a second | 71,000 times a second | 84,000 times a second |
| A virtual processor's time waiting for that lock | 25 to 36% | 9 to 17% (the rest is real work) | 1.4 to 1.9% |
| The sentence "Hello, I am a virtual robot." (1.7 s with time to spare), robot at rest | not measured | 3.5 to 4.0 s, 3 to 6 pauses | 1.8 to 2.1 s (evening), 2.2 to 2.6 s (afternoon), 1 pause: the comma |

### Against the criteria for real time

The results of `smoke/realtime.py` quoted in this file were measured with an earlier form of
the check, in which the robot's sentence came before the swing instead of with it and motor
time-outs were counted differently (see How to measure). For speech they hold; for the body
they say more than was measured, because the earlier form looked at the motor boards once per
animation, before they had anything to be late with. The runs with the check as it now is are
under Real time is reached and not held, below.

| Criterion | Time scale 1 | Time scale 2 |
|---|---|---|
| `smoke/p0-boot.py` | passes (registry 21 s, system manager 39 s, every service 175 s, clean shutdown 49 to 60 s) | not run now |
| `smoke/p1-services.py` | passes (every service after 168 s, 72% idle) | not run now |
| `smoke/p3-body.py` | passes: the robot recognises its wake word in its own voice (it failed after the first round, when the voice came out chopped) | passes |
| `smoke/fp-equal.py` | passes: the short way through floating-point arithmetic gives the same results and status flags as QEMU's own | not run |
| No audio overruns at rest | met after the first round: none in the four quiet minutes after start-up. Second round: not measured apart; no xrun line at all in three of five runs of `smoke/realtime.py` | none in 100 s under load |
| A third idle at rest | met: 66 to 75% | 73% |
| Speaking, moving and listening at once (`smoke/realtime.py`, developer mode) | **met on a quiet host by the earlier form of the check, with little to spare** (the check as it now is: under Real time is reached and not held): four of five runs in the evening passed every check: 64 to 67% idle, the sentence's median 1.88 to 1.96 s (2.0 s is allowed) with one pause, no xrun inside speech, no motor time-out, wake word heard 5 times in 5, every axis swings as animated. In the fifth run one round of ten went wrong (sentence 4.78 s with 12 pauses, xruns, motor time-outs in 3 of 10 samples). In the afternoon, the host slower, only the sentence's length failed: median 2.54 s. After the first round: not met, 20 to 32% idle, speech 2.1 to 2.4 times its length with 3 to 8 pauses, motor time-outs, audio overruns | met after the first round: 71 to 72% idle, speech 1.7 s with no pause, no xrun, no motor time-out, wake word heard 5 times in 5, every axis swings as animated |
| The same in mode `normal` with a browser | **not met** (2026-11-26, registered with a Phoenix server on this machine, a stand-in for the page attached from the boot on and drawing 49 frames a second). At rest with the main skill on the screen: 40% idle. `smoke/realtime.py`, two runs, the first of which starts first-contact: 22 and 26% idle; the sentence's median 2.56 and 2.38 s with one pause (the first two sentences of the first run 9.4 and 7.2 s); motor time-outs in 3 of 10 samples and in none; 9 and 13 xrun lines, in the second run among them a kind the check does not allow; wake word heard 5 times in 5 both times; every axis swings. Run again on 2026-12-01 with the same outcome: 20 and 26% idle, the sentence's median 2.76 and 2.44 s, motor time-outs in 3 of 10 samples and in none, wake word 5 times in 5; what stretches the speech is under Mode `normal` below | not run |
| Speech enhancement back on (bonus) | **not met, and much closer** (2026-12-02, with the third patch). Its thread does not fit in a processor, as the 85% measured on 2026-11-26 seemed to say: it was working without a break and still falling behind, and needed 1.3 to 1.45 processors. With the third patch it needs about one. At rest the audio service then logs an overrun or underrun about once a second instead of 17 times, and `smoke/realtime.py` gives 38% idle, 313 xrun lines (3,464 before), the sentence's median 2.28 s, and the wake word heard 5 times in 5 (0 in 5 before). See The third round below | **nearly met** with the third patch: its thread takes 48 to 49% of a processor (72% without), and `smoke/realtime.py` passed every check in two runs of three on the Phoenix robot and in two of three on the upgraded copy: 64 to 68% idle, the sentence 1.68 to 1.72 s with no pause, wake word heard every time. The two runs that failed had 2 and 5 xrun lines, an overrun among them. Without the patch the one run made had 9 xrun lines, and 60% idle |

So, by the earlier form of the check, time scale 1 looked usable for everything, speaking
included, as long as the host had nothing else to do: speech had about a tenth to spare, and
the host's own speed varies by more than that. The check as it now is shows that real time is
reached and not held, even on a host left alone (next section). Time scale 2 has a large margin (71% idle under the same load after
the first round, against 7% in mode `normal` before this work) and everything works.

### Real time is reached and not held

`smoke/realtime.py` as it now is (the sentence spoken during the swing, the motor boards
looked at during every animation), on the Phoenix robot in developer mode. Thirteen boots in
one night (2026-12-09), the laptop left alone with its screen off, each boot checked with
`smoke/p1-services.py` first and stopped cleanly:

| | Time scale 1 | Time scale 2 |
|---|---|---|
| Runs that passed every check | 50 of 125 | 4 of 4 |
| The sentence (1.7 s with time to spare, 2.0 s allowed), median per run | 1.80 to 2.06 s in nine boots; 1.94 to 2.36 s in three | 1.66 s |
| The wake word | heard every time it was sent, in every run | heard every time |
| Runs with a motor command time-out (the animation then moves the axes part of the way) | 57, in bursts, in boots that speak fast too | none |
| Idle while speaking, moving and listening | 59 to 68% | 82% |
| Idle at rest | 68 to 72% | 88% |
| Every service up | 200 to 230 s after the start | 213 s |

What the runs say:

- **No build of QEMU is to blame.** Four were compared, named with `ROBOTEMU_QEMU`: the three
  patches of before `qemu/patches/0004`, and the four patches compiled for this host's
  processor, for x86-64-v2 (what `qemu/build.sh` makes) and for x86-64-v3. Each had fast boots
  and slow ones; x86-64-v2 costs nothing that can be measured.
- **A boot is fast or slow as a whole.** Three boots of twelve spoke a tenth to a quarter
  slower from their first run to their last, one of them for 80 minutes, with three different
  builds. In that one the host's clocks and load were those of the fast boots, it started in
  the usual time and idled as the others did; what made it slow is not known.
- **The motor time-outs come and go within a boot**, with every build: one run in its first
  forty minutes and eight in the next forty, in a boot whose speech was fast throughout.
- **Time scale 2 passes with room**, which is why it is the Phoenix profile's setting.

**What the host is doing matters more than anything in QEMU.** The afternoon after
(2026-12-10), with the laptop in use (a browser, terminals), four boots of four were slow:
the sentence 2.2 to 2.5 s, every service up after 230 to 260 s. Measured on one of them
against a fast boot of that morning:

- The same work, done slower: over 28 s with six sentences QEMU's counters are the same
  (block lookups 0.96 of the fast boot's, refills of its TLB 1.01, floating-point operations
  0.93), and its processors' threads ran 1.10 times as long for it. The profile
  (`tools/hostprof.py`) has the same shape to within a point: translated code 38%, block
  lookup 27%, address translation 10%, floating point 10%.
- This processor (a laptop's, with a 28 W power limit) gives each thread less when more of
  it is busy: with no robot running, a
  fixed loop takes 124 ms alone, 137 ms with four at once and 219 ms with six. QEMU keeps two
  to two and a half cores busy and stands at that edge, so whatever else the laptop does comes
  out of the robot's speed. That afternoon the busy performance cores ran at 166 to 179% of
  their nominal clock, against 209% in the night, and the sentence was longer by that ratio.
- Without effect on the slow boot: allowing QEMU's threads on some processors only (under
  WSL2 the processor numbers say nothing about performance or efficiency cores; the sentence
  took 2.22 s on processors 0-11 and 2.20 s on 12-19), starting the speech service again,
  and having all code translated anew.

Found on the way, and not tied to a slow boot: under WSL2, address translation costs up to
four times as much in some regions of memory as in others. A read that misses the TLB (one
word per 4 KB page over 64 MB) takes 21 to 27 ns in some regions and 50 to 108 ns in others,
and a region keeps its cost; reads within a few pages take 4 ns everywhere. Windows maps the
WSL machine in 4 KB pages, so huge pages change nothing there. Timed from inside QEMU, the
robot's RAM took 14 to 21 ns per read in every region and the buffer of translated code 21 to
71 ns. QEMU is a program that pays for this; whether the memory a boot is given can make that
boot slow has not been shown.

### Speech at time scale 1

The speech service's synthesis runs on one emulated processor, so how fast it goes is how fast the
host runs one thread of QEMU. `smoke/realtime.py` shows the symptom; these show the cause. The
robot says "Hello, I am a virtual robot." (it spans 1.66 s when the host has time to spare, as at
time scale 2). After the second round:

| Situation at time scale 1 | The sentence spans | Pauses of 160 ms or more |
|---|---|---|
| Robot as it is at rest, evening (48 sentences) | 1.78 to 2.14 s, median 1.84 to 1.88 s | 1, the comma (3 times none) |
| Robot speaking, moving and listening, evening (49 sentences, the one bad round left out) | 1.78 to 2.28 s, median 1.88 to 1.96 s | 1 |
| Robot as it is at rest, afternoon (the host slower: every service up after 220 to 240 s, not 170) | 2.2 to 2.6 s | 1 |
| Robot's other busy services frozen, afternoon | 2.0 s | 1 |
| ... and two busy loops on the host, afternoon | 2.5 s | not noted |

One evening's spread, 2026-11-26, sixteen runs of `smoke/realtime.py` on five boots: medians
from 1.84 to 2.24 s, with 58 to 67% idle. The three fastest (1.84, 1.84 and 1.98 s) were each
the first thing asked of a robot after its boot; runs later in a boot, or after other checks,
gave 2.02 to 2.24 s. It is not the bridge: two versions of it, alternated on one boot, gave
2.06, 2.04, 2.06 s and 2.02, 2.04, 2.06 s. Whether it is the laptop or something earlier work
leaves behind in the robot was not looked into.

What the speech thread does with its time, on the second round's QEMU: its code is built without
optimisation, every accessor a call and a return, so it has QEMU look up 18 to 20 million blocks
a second; and about 28% of the thread is the C library's mathematics (exp, log, pow, sin, cos).
What separates the afternoon from the evening is the host. With the robot's other services
frozen the sentence was 2.0 s, and 2.5 s again with two busy loops added on the host: the
laptop slows each thread when more of them are busy (fast cores held near 3.1 GHz; part of the
emulator on the 1.9 GHz efficiency cores).

After the first round (2026-11-17), for comparison:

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

After the first round the robot needed about 2.2 times the speed per thread that this host gave
it under load. The second round found most of that in QEMU after all: the lock, the block lookup
and the page size (see The second round, below).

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
  own busy share, how long takers of the lock waited (four classes), which places in QEMU's
  source took the lock, and how many floating-point operations and vectors took the short way
  (`fp_fast`, `vec_fast`). Both need our QEMU build (`qemu/build.sh`); the counters are in
  `qemu/patches`. QEMU keeps the times, the places and those two counts only while its
  measuring switch (64) is on, which costs a clock read at every taking of the lock and so is
  off by default: `tools/rvmeasure.py` turns it on for its interval and puts the switches back
  as they were, also when it is interrupted. By hand: the monitor command `rv 127`, or
  `RV_FLAGS=127` in QEMU's environment at the start.
- **One thread of the robot:** a thread that is busy all the time stays on one virtual
  processor, so `tools/hostprof.py <profile> SECONDS NAME --thread vcpuN` lists the functions
  of QEMU that it spends its time in (`tools/guest-top.py --threads` says which processor).
  Whether such a thread keeps up is not in its share of a processor: one that falls behind and
  throws work away can show 85%. Count how often it sleeps (`voluntary_ctxt_switches` in
  `/proc/<pid>/task/<tid>/status`): the microphone array's thread sleeps a hundred times a
  second when it keeps up, once per 10 ms of sound, and twenty times when it does not.
- **One change against another, on one boot:** the changes of the second round each have a
  switch, and so has the third's. `RV_FLAGS` in QEMU's environment sets them at the start (a sum
  of 1 lock, 2 block lookup, 4 floating point, 8 CPSR, 16 jump caches, 32 vector arithmetic; 63,
  all six on, when it is not set; 64 is the measuring switch above), and `RV_PAGE_1K=1` keeps
  1 KB pages. The monitor command
  `rv FLAGS` changes all but 16 while the robot runs, which is the only comparison that the
  host's own variation does not spoil:
  alternate the two settings several times and have the robot say its sentence under each.
- **Speaking, moving and listening at once:** `smoke/realtime.py <profile>` has the robot,
  every twelve seconds, say its sentence and play a three-second swing of all three axes at
  the same time (the sentence is started so that the request for it returns at once), and
  every other round hear "Hey Jibo" once the sentence is over. It reads the expression
  service's events throughout, so that they do not pile up in the robot. What its lines mean:
  - motor time-outs: `N of M samples had one, K board reports in all`. The boards are looked
    at about five times a second while they follow an animation, from 0.3 s after the
    expression service accepted it to 0.3 s before its end, and a board counts only once it
    has had its first command of that animation. M samples, N of them with at least one
    board reporting an expired command, K such reports. The check needs M above 0 and N 0.
    A time-out shorter than the time between two samples can go unseen. (The earlier form of
    the check counted board reports against samples: "3 of 10 samples" there can be one
    sample in which all three boards reported one.)
  - the wake word: sent every other round, and heard every time it was sent;
  - the swing: how far each axis went in each animation, which must lie between 1.6 and 2.4
    times the animated angle, in every animation;
  - speech: the median span of the sentences and the median number of pauses, with the
    longest sentence and the most pauses beside them.

  Its numbers go to `data/robots/<profile>/run/realtime.json`, under `numbers`: `timescale`;
  `mode`, the mode the robot runs in as its own `jibo-getmode` names it; `idle_percent` and
  `robot_seconds`; `rounds`, `wall_s` and `speaker_recorded_s`; `motor_timeouts` (board
  reports), `motor_timeout_samples` and `motor_samples`; `joint_range_rad` and `swings_rad`
  (per animation, per axis); `xrun_lines`; `wake_word_detections` and `wake_words_sent`;
  `speech_spans_s` and `speech_gaps`; and in mode `normal`, registered with a cloud,
  `browser` (`frames`, `frames_per_s`, `would_fail`, `error`) for the stand-in for the page.
  The first run has the robot say "Hey Jibo" and keeps the recording in
  `data/sounds/hey-jibo.raw`. `--first-contact` touches the screen to start the main skill's
  first contact, which writes the robot's progress to its cloud.
- **The host's own speed varies by 10% or more from one boot to the next** (boots took 330 to 460 s
  for the same code, longer when something else used the machine). Compare a change with a run
  of the same code, and never trust one interval. A single thread did 105 units of work a second
  on an idle machine, 65 to 69 with four busy and 41 with eight busy; Windows reports the fast
  cores at about 3.5 GHz with one busy and 2.85 GHz with four. All 20 logical processors were
  equally fast (67 to 80), so pinning QEMU's threads gains nothing.
- A boot costs 3 to 5 minutes (5 to 9 before the second round). Saving the running emulator with QEMU's `migrate` and starting it again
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

### The second round (2026-11-26)

With the lock out of the way in most places, where was the rest? Each of these is in
`qemu/patches/0002-robot-emu-speed-2.patch` with a switch (see How to measure), and was measured
against its absence on one boot. None changes what the robot can observe;
[DEVIATIONS.md](DEVIATIONS.md) says why.

| Change | What it measured (afternoon numbers) |
|---|---|
| **4 KB guest pages on the vexpress board.** Its processors have no smaller page, but QEMU settled the page size at its 1 KB minimum before the processors existed: four TLB entries to a guest page, and no direct jump between blocks that are not in the same 1 KB | With the rest: every service up after 220 s instead of 540 s that day; idle at rest +6 points; speech little |
| **The global lock is tried for 50 µs before sleeping for it** (switch 1). The lock is held for a microsecond or so at a time, far less than it takes to wake a sleeping thread | The biggest single step. Lock waits from 12 to 24% of each processor's time to about 2%; the sentence 4.3 s to 3.3 s, pauses 10 to 2 |
| **Short block lookup** (switch 2): the jump cache entry carries the block's flags and code address, so the common lookup reads one entry and nothing else | The speech thread's 18 to 20 million lookups a second each got shorter; 91 to 95% of all lookups go this way |
| **Short floating-point add, subtract, multiply, divide** (switch 4), in cases where QEMU's softfloat itself uses the host's arithmetic (not all of them), without the calls around it; and the helpers that touch no guest register are declared so | Small. `smoke/fp-equal.py`: results and FPSCR flags identical both ways, in eight FPSCR states, the short way possible in three of them ([DEVIATIONS.md](DEVIATIONS.md), Emulator, says what the check covers) |
| **A CPSR write recomputes QEMU's flags only when the mode, endianness, IL or PAN changed** (switch 8). The kernel masks and unmasks interrupts with such writes | 720,000 needless recomputations a second gone; the sentence 2.55 s to 2.25 s |
| **The jump caches keep their contents** (switch 16): entries are marked with the address space they are for (CONTEXTIDR), or as the same in all of them (the page table's nG bit clear, for a block within one page), so a process switch no longer empties the cache; a block that ends no longer empties every processor's cache; a page flushed from the TLB takes only its own entries; 16,384 entries with a hash over the whole page number | Lookups that go the long way (the hash table) from 3.0 million a second to 1.1 million |

Together, on one boot in the afternoon: the sentence from 4.3 s with 10 pauses to 2.2 to 2.6 s
with 1; idle at rest from 42% to 66 to 71%; QEMU's host cores at rest from 2.5 to 2.7 down to 1.7
to 1.8. In the evening the same build gave 1.8 to 2.1 s and 71 to 75% idle.

Shutting down in the middle of start-up was looked at too, because `smoke/p0-boot.py` began to
fail on it: a robot told to shut down while its system manager is launching the perception
service does not finish (the stop scripts end the name server before the system manager, and
the perception service waits on a socket). It does the same with every change of this round
switched off; the faster start-up had only moved that moment under the check's fixed delay.
The check now waits for the end of start-up before it asks.

### The third round: the microphone array's processing (2026-12-02)

The question left on 2026-11-26: with speech enhancement on, its thread takes 85% of one
processor, so why does the audio service overrun all the time?

**It does not fit, and never did.** The 85% is a thread that works without a break and
still falls behind. What showed it, on one boot with enhancement on at time scale 1:

- The thread (real-time priority, never taken off its processor) went to sleep 19 times a
  second. One that keeps up sleeps 100 times a second, once for each 10 ms of sound.
- The two threads that read the microphones and write the speaker were waiting each time
  they were looked at; the processing thread was running each time.
- The microphone card's buffer holds 40 ms (640 frames, periods of 160), and it overran every
  120 ms or so (8 times a second; the speaker's underran 6 times). Each overrun throws 40 ms
  of sound away and starts the stream again, and while it starts the thread has nothing to
  do: that pause is the 15% it seemed to have to spare.
- At time scale 2 the same thread took 65 to 73% of a processor, slept 99 times a second, and
  the overruns all but stopped (two or three a minute). So a second of sound costs it 1.3 to
  1.45 seconds of an emulated processor.

**Where its time goes** (`tools/hostprof.py --thread`): unlike speech, which is block lookups
and the C library, this thread is arithmetic. 58% of its virtual processor's time was in
QEMU's floating-point helpers, 27% in translated code, 8% in block lookups. The arithmetic
is NEON: single-precision vectors of four, added, subtracted, multiplied and
multiply-accumulated, which QEMU carries out one lane at a time with a call into softfloat
for each; and 16-bit fixed-point multiply-accumulates. A tenth of the thread's time went to
softfloat's long way, which QEMU takes for every product with a zero operand and every sum
that comes to zero. The short way for VFP of the second round (switch 4) does nothing for
it: alternated on one boot, 7.4 to 8.0 capture overruns a second either way.

**The change** (`qemu/patches/0003-robot-emu-speed-3.patch`, switch 32): the five vector
helpers compute a whole vector with the host's arithmetic when every lane is a case whose
outcome is known to be the host's: the cases in which softfloat itself takes the host's
result; a result that is exactly zero; and, with flush-to-zero in force and its flag already
raised, a result below the smallest normal, which becomes a zero. Anything else sends the
whole vector through softfloat as before. `smoke/fp-equal.py` runs the operations in the
robot both ways and compares results and status flags: identical over 200,000 and over a
million vectors of two and four lanes in eight states of the FPSCR, special values, zeros,
sums that cancel and results around the smallest normal among them. A run of plain vector
arithmetic takes 0.43 s the long way and 0.12 s the short way.

| Enhancement on, the switch off and on in turn on one boot | Off | On |
|---|---|---|
| Time scale 2: the thread's share of a processor | 72 to 73% | 48 to 49% |
| Time scale 1: capture overruns a second, at rest | 10.3 to 10.5 | 0.4 to 0.8 |
| Time scale 1: playback underruns a second, at rest | 6.4 to 6.6 | 0.4 to 0.6 |
| Time scale 1: how often the thread sleeps | 21 times a second | 40 to 47 |

So the thread is half again as fast and now needs just about one processor at real time,
where it is still the first thing to fall behind when the host slows. `smoke/realtime.py`
with enhancement on, the switch on:

| | Time scale 1 | Time scale 2 |
|---|---|---|
| Before the patch | NO-GO: 44% idle, 3,464 xrun lines, the sentence 2.14 s, wake word 0 of 5 (2026-11-26) | NO-GO on 9 xrun lines only: 60% idle, the sentence 1.72 s, wake word 5 of 5 (one run) |
| With it | NO-GO: 38% idle, 313 xrun lines, the sentence 2.28 s, wake word 5 of 5 | GO in two runs of three (no xrun line, and 6 of the kind that is allowed), 66 to 68% idle, the sentence 1.72 s, wake word 5 of 5; NO-GO once on 2 xrun lines. The upgraded copy the same: GO twice, NO-GO once on 5 xrun lines |

Speech enhancement is therefore nearly clean at time scale 2, an overrun or two in some
minutes, and not usable yet at 1. The profiles keep it off. What the thread does with its time now: 35% translated code, 17% the five vector
helpers themselves, 13% the fixed-point helpers (`helper_neon_addl_saturate_s32`,
`helper_neon_mull_s16`), 11% block lookups, 5% softfloat for the vectors that still go the
long way.

Tried on the way, without effect: a faint noise on the two channels that carry the speaker's
signal back, which are exactly silent in the virtual robot (the zeros that softfloat stumbles
over are not from there: 7.0 to 7.5 capture overruns a second with the noise, 7.2 to 8.0
without).

### Mode `normal`: what stretches speech (2026-12-01)

In mode `normal`, registered with a Phoenix server, the main skill on the screen and a
stand-in for the page drawing its 50 frames a second, the robot rests at 37% idle and says
its sentence in 2.2 to 2.4 s, against 1.98 s in the developer mode on the same evening. All
of this on one boot:

- **The speech thread is not kept waiting.** While it speaks it has a processor 78 to 85% of
  the time (86% in the developer mode) and is almost never taken off it. It runs slower:
  with three and a half of the four virtual processors busy instead of a little over two,
  each of QEMU's threads gets less out of the host.
- **No single part of the load is the cause.** Four sentences each, the median: with the
  skill's page frozen (63% of a processor) 2.06 s; with the expression process frozen (35 to
  40%) 2.15 s; with both 1.94 s; with neither, before and after each, 2.24 to 2.34 s.
  Making the page cheaper by a third would give a few hundredths of a second.
- **Where the host runs QEMU's threads makes no difference.** The four virtual processors
  pinned to four separate cores of the host, and free again, in turn, twice: 2.36 and 2.36 s
  pinned, 2.36 and 2.34 s free.
- **What QEMU does there** is what it does at rest, more of it: 36% translated code, 29%
  block lookups (32 million a second, 93% from the jump cache), 16% address translation, 8%
  interrupts, timers and devices; the global lock is waited for 2 to 4% of a processor's
  time.

So speech in mode `normal` needs the speech thread itself to get faster by a sixth for the
check and by a third for real time, and nothing found tonight gives that. Time scale 2
stays the setting for a robot in mode `normal` that must talk smoothly.

The copy of a robot upgraded to BE/5x1 is further off (2026-12-02). BE at rest keeps 2.6 of the four virtual processors busy at time scale 1
and leaves 32% idle; its page alone takes 80% of one. With speech, motion and a listening
turn on top the robot is 11 to 19% idle: the sentence takes 2.8 to 3.0 s, motor commands
time out in one run of two, and the 5x1 cloud's text for a question comes after 4 to 26
seconds. At time scale 2 the same robot rests at 70% idle, says the sentence in 1.66 s,
passes `smoke/realtime.py` with BE running, and has its question answered five times in
five.

### What was tried and did not matter

Each of these was a hypothesis with a measurement behind it, kept here so nobody repeats it.

| Change | Effect on idle at rest, same locking | Verdict |
|---|---|---|
| Jump cache 64K entries instead of 4K, entries checked against the TLB when used instead of emptied with it | hit rate 81% to 91%, table lookups halved; time in "block lookup" stayed at 35 to 37% of QEMU's | Dropped. The cost is cache misses on the blocks themselves, not hash chains. (The second round's short lookup avoids reading the block, and then keeping the cache's contents did pay; 65,536 entries were again slower than 16,384) |
| TLB contents kept per address-space number (what a Cortex-A15's TLB does) instead of flushed at each of 3,800 process switches a second | TLB fills fell by 20%; idle 48% against 49% | Dropped. Cost: it was wrong once (the robot's kernel mode is "EL3" in the secure state, table 7) and needs the guest's TLB invalidations carried to parked copies |
| Guest RAM as ordinary anonymous memory, which can use huge pages (a file on `/dev/shm`, which the bridge reads the screen from, cannot) | idle 49% against 47 to 49% | Dropped |
| QEMU built from source with zig instead of the distribution's gcc build | none: the first run of our build with upstream locking had 22% idle, the distribution's 24% | Kept only because the patch needs a source build |
| Pinning QEMU's threads to host processors | all 20 logical processors equally fast. Done after all on 2026-12-01, in mode `normal`: the four virtual processors on four separate cores, alternated with unpinned on one boot | The sentence 2.36 s either way |
| Fewer, larger reads of the speaker recording by the guest agent (`vhw/init.c`) | see below | Kept: free |
| Spinning instead of sleeping for QEMU's exclusive sections too (second round) | 0.5% | Dropped |
| Windows told to prefer the fast cores (`powercfg`, processor settings `SCHEDPOLICY` and `SHORTSCHEDPOLICY` 2 instead of 5, on mains; second round) | the sentence at rest, 24 times each on one boot: median 1.88 s before, 1.84 s after; idle 71 to 75% and 67 to 75% | No clear effect: the difference is inside the spread of either |

### Where QEMU's time went after the first round (at rest, time scale 1)

About 1.8 host cores, user-space samples by `perf` (not taken again at rest after the second
round, when QEMU used 1.6 to 1.8 host cores for a robot that is 70% idle instead of 48%):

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
| Time scale (kernel patch) | Makes the robot correct at any speed; 2 in the Phoenix profile, 1 on a fast host with nothing else to do |
| Four processors instead of two (the device tree described two) | Twice the room |
| Loopback sound cards without their own controls (the microphones ran 25% fast) | Capture overruns from six a second to none |
| Speech enhancement off in the profile | Its thread from 64% to 2% of a core |
| The skill's WebGL drawn in the browser | 0.4 frames a second to 5 to 20; the robot no longer rasterises |
| Virtio disk instead of an emulated SD card | Boot to the system manager 132 s to 72 s |
| **Our QEMU: the global lock left out where it only made processors wait** (`qemu/patches/0001`) | 21% to 47 to 49% idle at rest at time scale 1 |
| **Our QEMU, second round** (`qemu/patches/0002`): 4 KB pages, the lock tried before sleeping, short block lookup, jump caches that keep their contents, fewer flag recomputations, short floating-point arithmetic | 47 to 49% to 66 to 75% idle at rest; the sentence from 3.5 to 4.0 s to 1.8 to 2.1 s on a quiet host; every service up in 3 to 4 minutes |
| **Our QEMU, third round** (`qemu/patches/0003`): NEON single-precision vector arithmetic by the host, a vector at a time | The microphone array's thread from 1.3 to 1.45 processors at real time to about one; with speech enhancement on at time scale 2 the check passes two runs in three |
| **Our QEMU, fourth patch** (`qemu/patches/0004`): guards for what the first three count on, the measuring behind a switch (64) that is off by default, counters of the short floating-point ways; and the build compiled for a fixed processor, x86-64-v2, where the builds measured in this file were compiled for the host's own | No change in speed is intended; still to be confirmed with `smoke/realtime.py` against the build before it (if it is slower, `QEMU_MCPU=x86_64_v3 qemu/build.sh` and measure again) |
| Counters in QEMU (`info jit`) | Made the above visible |

## What has not been tried

For more room in speech at time scale 1 (it has about a tenth now, on a quiet host), roughly
from most to least promising.

1. **The robot's C mathematics computed by the host.** About 28% of the speech thread is exp,
   log, pow, sin and cos from the robot's C library, emulated instruction by instruction. QEMU
   could recognise those functions and compute them natively, with correctly rounded results.
   It is the one thing found that would give speech real room, and it is of a different kind
   from everything above: it replaces robot code instead of emulating it, and its results
   differ in the last bit wherever the robot's own library does not round correctly. A
   decision, not an optimisation. Decided against for now (2026-11-26): robot code is not
   replaced.
2. **Block lookup and floating-point arithmetic inline in the translated code**, instead of a
   call to a helper each: perhaps 5 to 7% each for the speech thread (an estimate).
3. **The TLB kept per address space.** QEMU refills its TLB 600,000 to 750,000 times a second,
   much of it after process switches. The first round tried one form of it and dropped it (see
   What was tried); with lookups cheaper it is a larger share of what is left.
4. **The board serial ports.** The motor boards' reports reach the robot byte by byte through
   a PL011 serial port, two device accesses and a lock acquisition each: 22,000 a second on one
   virtual processor. A different serial device with a buffer would cut that.
5. **Fewer host threads, or less of them busy.** Each thread the host can leave idle gives the
   others speed. Fewer interrupts is one way (4,700 a second at rest after the first round,
   3,500 of them the 1000 Hz tick of the busy processors); a tick of 250 Hz would cut that, but
   the loopback sound cards' period timing depends on the tick (`kernel/patches/hz-1000.patch`)
   and the robot's kernel runs at 1000: a likeness cost.
6. **A fractional time scale** (1.25): the kernel patch takes a whole number. It would give
   speech its room on any day, at the price of not being real time.
7. **Hardware that runs the robot's code directly.** On an ARM host whose processor can run
   32-bit guests under KVM the robot needs no emulation at all.
8. **Speech enhancement at time scale 1.** After the third round its thread needs about one
   processor at real time, with nothing to spare (see The third round). What is left in it:
   the vector helpers themselves, a call for every vector (17%); the 16-bit fixed-point
   multiply-accumulates, two helper calls each (13%); block lookups (11%). The first two
   would have to become instructions in the translated code instead of calls.

## What real time has to mean

Time scale 1 in the profile, and then: `smoke/p0-boot.py`, `p1-services.py`, `p3-body.py` pass;
no audio overruns at rest; with a browser drawing, the main skill gets through first-contact (it
speaks, moves and listens at once) without the watchdog, motion or sound suffering; and there is
idle time left at rest, a third. `smoke/realtime.py` checks the speaking, moving and listening
without the browser and the cloud (and with them, in mode `normal`). At time scale 1, after the first
round: `p0` and `p1` passed, `p3` did not, there were no overruns at rest, half the processor
time was free at rest, and speaking, moving and listening at once was not met because of speech.
After the second: `p0`, `p1` and `p3` pass, 66 to 75% of the processor time is free at rest, and
speaking, moving and listening at once is met on a quiet host with little to spare. Mode
`normal` with a browser and a cloud was run on 2026-11-26 and is not met: with the main skill running the robot
has 40% idle at rest, and its speech takes 1.4 to 1.5 times its length. See the table above.
