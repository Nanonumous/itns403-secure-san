#!/bin/bash
# ITNS403 T6.3–T6.5: single-path failure + recovery during live I/O, with data-integrity checks.
# Run from Git Bash / WSL on the Windows host (needs vmrun.exe + ssh aliases).
# Usage: failover_test.sh A|B [fail_at_s=20] [down_s=40] [runtime_s=100]
# Path A = storage VM ethernet1 (VMnet2, 10.10.10.10), Path B = ethernet2 (VMnet3, 10.10.20.10).
# The path is cut by taking the storage server's SAN link down (ip link set <if> down, issued over the mgmt NIC):
# the client must detect the loss itself (noop timeout), as with a link/switch failure. (vmrun disconnectNamedDevice was
# rejected: VMware briefly stuns the whole storage VM during NIC hot-unplug, stopping BOTH paths.)
# Before failing, I/O is moved onto the path under test (multipathd switchgroup) so a real failover is exercised.
set -euo pipefail
P=${1:?A|B|C};  # C = control run, no failure injected
 FAIL_AT=${2:-25}; DOWN=${3:-45}; RUNTIME=${4:-120}
case $P in C) NIC=none; IF=none; PORTAL=10.10.10.10;; A) NIC=ethernet1; IF=ens37; PORTAL=10.10.10.10;; B) NIC=ethernet2; IF=ens38; PORTAL=10.10.20.10;; *) exit 2;; esac
VMRUN=${VMRUN:-/e/kali/vmrun.exe}; [ -x "$VMRUN" ] || VMRUN=/mnt/e/kali/vmrun.exe
VMX='E:\ubuntu\clone\Clone of Ubuntu 64-bit.vmx'
ID=T6_$([ $P = C ] && echo control || echo path$P)_$(date -u +%Y%m%dT%H%M%SZ)
ROOT=$(cd "$(dirname "$0")/../.." && pwd); OUT=$ROOT/evidence/metrics/$ID; mkdir -p "$OUT"
R=/var/lib/itns403/experiments/$ID
log(){ echo "$(date -u +%FT%T.%3NZ) $*" | tee -a "$OUT/timeline.txt"; }
snap(){ (timeout 30 ssh san-client "sudo timeout 20 multipath -ll san_lun0; sudo dmsetup status san_lun0; cat /sys/class/iscsi_session/session*/state" > "$OUT/multipath_$1.txt" 2>&1 || true) & }

scp -q "$(dirname "$0")/sampler.sh" san-client:/tmp/sampler.sh
log "experiment $ID: path $P ($NIC, portal $PORTAL) fail_at=${FAIL_AT}s down=${DOWN}s runtime=${RUNTIME}s"
"$VMRUN" -T ws connectNamedDevice "$VMX" ethernet1 >/dev/null; "$VMRUN" -T ws connectNamedDevice "$VMX" ethernet2 >/dev/null
ssh san-client "sudo bash -s" <<EOF
set -e
mkdir -p $R /mnt/san/exp
# static reference file for end-to-end checksum verification
# fully written (non-sparse) I/O file so random writes do not trigger ext4 unwritten-extent conversion
if [ "\$(stat -c %s /mnt/san/exp/fio_live.dat 2>/dev/null)" != 1073741824 ]; then rm -f /mnt/san/exp/fio_live.dat; dd if=/dev/zero of=/mnt/san/exp/fio_live.dat bs=1M count=1024 oflag=direct status=none; fi
if [ ! -f /mnt/san/exp/reference.bin ]; then head -c 256M /dev/urandom > /mnt/san/exp/reference.bin; sync; sha256sum /mnt/san/exp/reference.bin | cut -d' ' -f1 > /var/lib/itns403/reference.sha256; fi
echo 3 > /proc/sys/vm/drop_caches
cd $R
nohup fio --name=live_io --filename=/mnt/san/exp/fio_live.dat --size=1G --fallocate=none --time_based --rw=randwrite --bs=4k --ioengine=libaio \
  --iodepth=16 --direct=1 --runtime=$RUNTIME --verify=crc32c --verify_backlog=256 --verify_fatal=1 \
  --write_iops_log=live --write_lat_log=live --log_avg_msec=1000 --output-format=json --output=$R/fio.json \
  > $R/fio.stdout 2>&1 &
echo \$! > $R/fio.pid
nohup bash /tmp/sampler.sh $R $((RUNTIME+15)) >/dev/null 2>&1 &
EOF
# make the path under test the active one
DEV=$(ssh san-client "sudo iscsiadm -m session -P3" | awk -v p=$PORTAL '/Current Portal/{c=($3 ~ p)} c && /Attached scsi disk/{print $4; exit}')
GRP=$(ssh san-client "sudo multipath -ll san_lun0" | awk -v d=$DEV '/policy=/{g++} $0 ~ " "d" "{print g}')
ssh san-client "sudo multipathd switchgroup map san_lun0 group $GRP" >/dev/null; sleep 3
log "path $P = $DEV (multipath group $GRP) set active"
snap before; log "fio started"
sleep "$FAIL_AT"
log "FAIL: storage ip link set $IF down (path $P)"; [ $P = C ] || ssh san-storage "sudo ip link set $IF down"; log "FAIL done"
sleep 15; snap during_15s; log "snapshot during failure"
sleep $((DOWN-15))
log "RESTORE: storage ip link set $IF up (path $P)"; [ $P = C ] || ssh san-storage "sudo ip link set $IF up"; log "RESTORE done"
for i in $(seq 1 60); do
  [ "$(ssh san-client "sudo multipath -ll san_lun0" | grep -c 'active ready running')" = 2 ] && break; sleep 1; done
snap after_restore; log "path $P back in map (polled ${i}s after restore)"
ssh san-client "sudo bash -c 'while kill -0 \$(cat $R/fio.pid) 2>/dev/null; do sleep 1; done'"; sleep 16; log "fio finished"
ssh san-client "sudo bash -c 'cd $R; echo 3 > /proc/sys/vm/drop_caches; sha256sum /mnt/san/exp/reference.bin | cut -d\" \" -f1 > ref_after.sha256; if cmp -s /var/lib/itns403/reference.sha256 ref_after.sha256; then echo INTEGRITY_REFERENCE_OK; else echo INTEGRITY_REFERENCE_MISMATCH; fi > integrity.txt'"
ssh san-client "sudo tar -C $R -cf - ." > "$OUT/client_results.tar"
tar -C "$OUT" -xf "$OUT/client_results.tar" && rm "$OUT/client_results.tar"
ssh san-client "sudo awk -v s=\$(date -u -d '-$((RUNTIME+FAIL_AT+120)) sec' +%FT%T) '\$0 ~ /timestamp/ { match(\$0,/\"timestamp\": \"[^\"]+\"/); t=substr(\$0,RSTART+14,19); if (t>=s) print }' /var/lib/itns403/metrics/events.jsonl" > "$OUT/events.jsonl" || true
ssh san-client "sudo journalctl -k --since '-$((RUNTIME+120)) sec' --no-pager | grep -v 'UFW' | grep -E -i 'iscsi|connection[0-9]|multipath|sd[bc]|I/O error|reinstat|fail'" > "$OUT/client_kernel.log" || true
log "done → $OUT"
