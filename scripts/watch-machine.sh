#!/bin/bash
# For the measuring branch only, not for merging (#161): what the machine is doing, every two seconds.
echo "core_pattern: $(cat /proc/sys/kernel/core_pattern)"; ulimit -c; free -m; swapon --show; df -h /tmp /
while true; do
  echo "=== $(date +%s.%N) load $(cut -d' ' -f1-4 /proc/loadavg)"
  grep -E '^(MemAvailable|Dirty|Writeback|SwapFree|AnonPages|Shmem):' /proc/meminfo | tr -s ' ' | tr '\n' ' '; echo
  for kind in cpu io memory; do echo "$kind $(head -1 /proc/pressure/$kind)"; done
  ps -eo pid,ppid,stat,wchan:24,pcpu,rss,etimes,args --sort=-pcpu | head -22 | cut -c1-170
  for pid in $(pgrep -f '^mutmut: |mutmut run' | head -8); do
    echo "stack $pid $(tr '\0' ' ' < /proc/$pid/cmdline | cut -c1-90): $(head -5 /proc/$pid/stack | sed 's/.*\] //; s/+0x.*//' | tr '\n' ' ')"
  done
  sleep 2
done
