#!/bin/bash
# ITNS403 independent 1 s sampler (client). Never blocks on SAN I/O: reads /sys counters + dmsetup status only.
# Output CSV: epoch,dev,reads,rsect,writes,wsect,inflight,io_ticks_ms ; plus paths CSV: epoch,dmsetup-status,sess1,sess2,sdb_state,sdc_state
OUT=$1; DUR=$2; end=$(( $(date +%s) + DUR ))
echo "epoch,dev,reads,rsect,writes,wsect,inflight,io_ticks_ms" > $OUT/disk.csv
echo "epoch,dm_status,session_states,sdb_state,sdc_state" > $OUT/paths.csv
while [ $(date +%s) -lt $end ]; do
  t=$(date +%s.%3N)
  for d in dm-0 sdb sdc; do [ -r /sys/block/$d/stat ] && awk -v t=$t -v d=$d '{print t","d","$1","$3","$5","$7","$9","$10}' /sys/block/$d/stat; done >> $OUT/disk.csv
  s=$(cat /sys/class/iscsi_session/session*/state 2>/dev/null | tr '\n' ' ')
  echo "$t,\"$(timeout 2 dmsetup status san_lun0 2>&1)\",\"$s\",$(cat /sys/block/sdb/device/state 2>/dev/null),$(cat /sys/block/sdc/device/state 2>/dev/null)" >> $OUT/paths.csv
  sleep $(awk -v t=$t 'BEGIN{n=t+1; "date +%s.%3N" | getline c; d=n-c; if(d<0)d=0; print d}')
done
