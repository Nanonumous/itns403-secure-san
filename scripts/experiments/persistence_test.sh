#!/bin/bash
# ITNS403 T6.6: reboot storage server, then client; verify everything returns without manual action.
# Run from Git Bash/WSL on the Windows host. Output: evidence/logs/51_T6.6_persistence_storage_client.txt
set -u
L=$(cd "$(dirname "$0")/../.." && pwd)/evidence/logs/51_T6.6_persistence_storage_client.txt
log(){ echo "$(date -u +%FT%TZ) $*" | tee -a "$L"; }
wait_ssh(){ sleep 15; for i in $(seq 1 60); do timeout 5 ssh -o ConnectTimeout=3 "$1" true 2>/dev/null && return 0; sleep 5; done; return 1; }
check_storage(){ ssh san-storage 'echo "uptime: $(uptime -p)"; sudo targetcli ls /iscsi 2>/dev/null | grep -E "iqn|Portals|10.10|ACLs|acls" | sed -E "s/\.{3,}/ /"; sudo ss -ltn | grep -c ":3260 " | sed "s/^/listening portals: /"; echo "ufw: $(sudo ufw status | head -1)"; sudo ufw status | grep -c 3260 | sed "s/^/ufw 3260 rules: /"; echo "suricata: $(systemctl is-active suricata)"; echo "TSO ens37: $(ethtool -k ens37 | awk "/^tcp-segmentation-offload/{print \$2}") ens38: $(ethtool -k ens38 | awk "/^tcp-segmentation-offload/{print \$2}")"; ip -br a | grep ens3; ip rule | grep -c "lookup 10[12]" | sed "s/^/policy rules: /"' 2>&1 | tee -a "$L"; }
check_client(){ ssh san-client 'echo "uptime: $(uptime -p)"; sudo iscsiadm -m session 2>&1; sudo multipath -ll san_lun0 | grep -E "san_lun0|policy|sd[bc]"; findmnt -no SOURCE,TARGET,FSTYPE /mnt/san; for s in itns403-collector itns403-dashboard rsyslog ufw; do echo "$s: $(systemctl is-active $s)"; done; echo "TSO ens37: $(ethtool -k ens37 | awk "/^tcp-segmentation-offload/{print \$2}")"; sudo bash -c "echo 3 > /proc/sys/vm/drop_caches; sha256sum /mnt/san/exp/reference.bin | cut -d\" \" -f1 | cmp -s - /var/lib/itns403/reference.sha256 && echo INTEGRITY_REFERENCE_OK || echo INTEGRITY_REFERENCE_MISMATCH"' 2>&1 | tee -a "$L"; }

log "=== T6.6 persistence test start"
log "--- PRE: client"; check_client
log "--- rebooting STORAGE server"; ssh san-storage 'sudo systemctl reboot' 2>/dev/null
wait_ssh san-storage && log "storage SSH back"; sleep 20
log "--- POST-STORAGE-REBOOT: storage"; check_storage
for i in $(seq 1 24); do [ "$(ssh san-client 'sudo multipath -ll san_lun0' | grep -c 'active ready running')" = 2 ] && break; sleep 5; done
log "--- POST-STORAGE-REBOOT: client (both paths back after ~$((i*5)) s of polling)"; check_client
log "--- rebooting CLIENT"; ssh san-client 'sudo systemctl reboot' 2>/dev/null
wait_ssh san-client && log "client SSH back"; sleep 25
log "--- POST-CLIENT-REBOOT: client"; check_client
curl -s -o /dev/null -w "dashboard HTTP %{http_code}\n" --max-time 10 http://192.168.89.138:8501/ | tee -a "$L"
log "=== T6.6 done"
