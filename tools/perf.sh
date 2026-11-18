#!/bin/sh
# perf, the Linux profiler, from the package scripts/setup unpacked (no root needed).
# It can sample our own processes in user space when /proc/sys/kernel/perf_event_paranoid is 2
# or lower, which it is on WSL2 and on most distributions.
D="$(cd "$(dirname "$0")/.." && pwd)/data/system/perf"
LD_LIBRARY_PATH="$D/usr/lib/x86_64-linux-gnu" exec "$D/usr/lib/linux-tools-6.8.0-71/perf" "$@"
