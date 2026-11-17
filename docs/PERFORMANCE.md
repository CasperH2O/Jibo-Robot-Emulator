# Performance: where the time goes, and what could bring real time

The virtual robot runs in slow motion: its clock runs 2 times slower than ours in the Phoenix
profile (`vhw.timescale`, see [ARCHITECTURE.md](ARCHITECTURE.md)). The goal is time scale 1.
This file holds what has been measured, what has been tried, and what has not. Add to it; do
not rely on anyone's memory of it.

All numbers are from one machine: a laptop with an Intel i7-1370P (6 fast and 8 slow cores,
20 threads) under Windows with WSL2, on mains power in "Best performance". QEMU 8.2.2 as
packaged by Ubuntu, software emulation (TCG) with one host thread per emulated processor,
machine `vexpress-a15` (four processors at most), guest kernel 3.10.104.

## How to measure

- **Processor time per process or thread in the robot:** read `/proc/<pid>/stat` (fields 14
  and 15, in 1/100 s) or `/proc/<pid>/task/<tid>/stat` twice, some robot-seconds apart, through
  `scripts/emu <profile> exec`. `smoke/p1-services.py --running` prints the idle share.
- **Where a thread spends its time:** sample field 30 of its `stat` file (the program
  counter) a few hundred times and map the addresses with `/proc/<pid>/maps` and the symbols
  of the library, read from the emulator's disk (`robotemu/overrides.py: read`). The robot's
  libraries have symbols. A sample taken while the thread sleeps shows the system call it
  sleeps in.
- **The host has no `perf`, `gdb` or `strace`** installed, so what QEMU itself spends its time
  on (which helper functions) has not been measured. That is the biggest gap in this file.
- A boot costs 5 to 9 minutes of ours at time scale 2. Plan measurements so that one boot
  answers several questions.

## Measurements

"Core" means one emulated processor, on the robot's clock. Multiply by the time scale for
host cores: at time scale 2, 50% of a core is one whole host core.

### Time scale against load

| Time scale | Processors | Speech enhancement | All services up (ours) | Idle at rest, developer mode |
|---|---|---|---|---|
| 4 | 2 (by mistake) | on | 444 s | 45% of two |
| 2 | 4 | off | 277 to 308 s | 76 to 77% of four |
| 1 | 4 | off | about 670 s | 24% of four, measured a minute after start-up ended |

Start-up is bound by processor time, not by waiting: on the robot's clock it takes 111 s at
time scale 4, about 150 s at 2 and about 630 s at 1.

### At rest, developer mode (no skill), share of one core

| Process | Time scale 2 | Time scale 1 |
|---|---|---|
| `jibo-expression.js` (node) | 20% | 44% |
| `jibo-body-service` | 15% | 41% |
| `jibo-ssm.js` (node) | 15% | 39% |
| `jibo-jetstream-service` (wake word) | 12% | 38% |
| `jibo-audio-service` (speech enhancement off) | 11% | 46% |
| `jibo-lps-service` (perception, no camera) | 8% | 28% |
| guest agent (includes the measuring command) | 5% | 19% |
| everything | 0.9 cores | 2.7 to 3 cores |

Halving the time scale should double each share. It tripled or quadrupled. Either the robot
was still catching up when the time scale 1 figures were taken, or something costs more the
less time it gets (busy waiting, falling behind and retrying). **Not understood; worth a
careful second measurement, well after start-up.**

### In use, mode `normal`, time scale 2

| Situation | Idle | Busiest processes (share of one core) |
|---|---|---|
| Main skill at its start-up picture, no browser (the robot draws) | 23% | not broken down |
| The eye, no browser (the robot draws) | 21 to 27% | not broken down; 0.37 frames a second |
| First-contact, speaking and moving, a browser drawing | 7.5% | speech synthesis 89%, skill runtime renderer 66%, audio 37%, expression 35%, jetstream 30%, body 28%, ssm 25%, perception 20%, skill runtime main 18% |

With a browser drawing, the skill's WebGL costs the robot only the reporting: 5 to 20 frames
a second of ours reach the browser.

### The speech-enhancement thread

One thread of `jibo-audio-service` (real-time priority), inside the vendor library
`libmmfx.so`: 64% of a core at time scale 4. That measurement was taken while the microphones
ran a quarter too fast (since fixed) and on two processors; it has not been repeated since.
Samples of its program counter: a floating-point FFT (`radf4_ps`, `passf5_ps`,
`pffft_real_finalize`), single-precision complex vector arithmetic
(`VComplexMulConjugate_flt32_ARM`, `VComplexPower_flt32_ARM`), some fixed-point
(`VCRMulAdd_i16_i32_ARM_ASM`), and `pow` and `log10` from the C library. Switched off
(`useMMFx`), the thread uses 2%.

- A realistic noise floor on the microphones instead of digital silence: 60% instead of 64%.
  So very small numbers ("denormals") are not what makes it slow.
- The whole audio service is one thread deep here: more processors do not help it.

## What has been done

| Change | Effect |
|---|---|
| Time scale (kernel patch) | Makes the robot correct at any speed; the thing to get rid of |
| Four processors instead of two (the device tree described two) | Twice the room |
| Loopback sound cards without their own controls (the microphones ran 25% fast) | Capture overruns from six a second to none |
| Speech enhancement off in the profile | Its thread from 64% to 2% of a core; made time scale 2 possible |
| The skill's WebGL drawn in the browser | 0.4 frames a second to 5 to 20; the robot no longer rasterises |
| Virtio disk instead of an emulated SD card | Boot to the system manager 132 s to 72 s |

## What has not been tried

Roughly from most to least promising for time scale 1. None of these is measured.

1. **Find out what QEMU spends its time on.** Install or build a profiler for the host, or use
   QEMU's own plugin interface, and see which translation helpers dominate for the speech
   service, the audio service and node. Everything below is guesswork until then.
2. **Floating point.** The hot code in speech enhancement is single-precision vector
   arithmetic (ARM NEON), and speech synthesis is the busiest process while the robot talks.
   QEMU computes guest floating point in software or one value at a time. A QEMU built for
   this host, or patched so that the NEON floating-point helpers use the host's vector
   instructions, could change both. This is also the way back to speech enhancement on.
3. **JavaScript.** Two node processes and the skill runtime are among the busiest. Their
   engine writes machine code as it runs, and each write makes QEMU throw away translations.
   Whether that is what costs them is unknown.
4. **A newer QEMU, built with optimisation for this processor.** The one in use is a
   distribution build of 8.2.2. Also untried: the size of its translation cache, pinning its
   processor threads, large pages for the guest's memory.
5. **Who is busy for nothing.** The body service, the expression service and the perception
   service use 8% to 20% of a core each with the robot standing still. Check what they wait on
   and how often they wake: the emulated boards' report periods (the bridge answers at the
   periods the body service asks for), the 1000-a-second timer tick, serial ports byte by byte.
6. **A fractional time scale.** The kernel parameter is a whole number. 1.5 may be reachable
   before 1.
7. **More processors.** QEMU's `virt` machine allows eight or more; `vexpress-a15` stops at
   four. It needs the serial ports and the display moved to devices that machine has. A robot
   has four, so this buys room at the cost of likeness: a last resort.
8. **Hardware that runs the robot's code directly.** On an ARM host whose processor can run
   32-bit guests under KVM (a Cortex-A72 can; many newer cores cannot), the robot would run
   at full speed with no emulation. A different deliverable, but the one sure way.

## What real time has to mean

Time scale 1 in the profile, and then: `smoke/p0-boot.py`, `p1-services.py`, `p3-body.py`
pass; no audio overruns at rest; with a browser drawing, the main skill gets through
first-contact (it speaks, moves and listens at once) without the robot's watchdog, motion or
sound suffering; and there is idle time left at rest, say a third. Speech enhancement back on
would be better still.
