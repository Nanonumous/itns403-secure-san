#!/bin/bash
# ITNS403 live security re-test (final state). Opens the pfSense + storage UFW test window for Kali ONLY, runs the attacks,
# closes the window again. Captures the iSCSI traffic on the storage server for Wireshark analysis.
set -u
P=$(cd "$(dirname "$0")/../.." && pwd); TS=$(date -u +%Y%m%dT%H%M%SZ); PCAP=23_final_security_tests_$TS.pcap
c(){ printf '\n\033[1;33m# %s\033[0m\n' "$*"; }
scp -q "$P/scripts/pfsense/pf_authwindow.php" pfsense:/tmp/pf_authwindow.php   # pfSense clears /tmp on reboot
c "0. Start packet capture on storage ens37 (iSCSI port 3260 from Kali only)"
ssh san-storage "sudo systemd-run --unit=itns403-cap --collect timeout 90 tcpdump -i ens37 -s 0 -U -w /tmp/$PCAP 'tcp port 3260 and host 10.10.30.100'" >/dev/null 2>&1 && echo "capture running: $PCAP"
c "1. Port scan from Kali (testing network) - firewall closed (normal state)"
ssh kali 'for h in 10.10.10.10 10.10.20.10 10.10.10.20 10.10.20.20; do r=$(sudo nmap -Pn -sS -n --top-ports 100 --max-retries 1 -T4 $h -oG - | grep "Ports:\|Ignored"); o=$(echo "$r" | grep -o "/open/" | wc -l); f=$(echo "$r" | grep -oE "[0-9]+ filtered|/filtered/" | head -1); echo "$h  top-100 TCP ports -> open: $o   ($(echo "$r" | grep -oE "Ignored State: [a-z]+ \([0-9]+\)"))"; done'
c "2. Open the controlled test window: pfSense rule + storage UFW rule for Kali -> 10.10.10.10:3260 only"
ssh pfsense 'php /tmp/pf_authwindow.php open >/dev/null; /etc/rc.filter_configure_sync >/dev/null 2>&1; echo "pfSense AUTH-TEST rule active: $(pfctl -sr | grep -c AUTH-TEST)"'
ssh san-storage 'sudo ufw insert 1 allow in on ens37 from 10.10.30.100 to 10.10.10.10 port 3260 proto tcp comment itns403-authtest-window >/dev/null; echo "storage UFW test rule: $(sudo ufw status | grep -c 10.10.30.100)"'
c "3. Attack A: discover targets without credentials"
ssh kali 'sudo iscsiadm -m discoverydb -t st -p 10.10.10.10:3260 -o delete 2>/dev/null; sudo timeout 20 iscsiadm -m discovery -t st -p 10.10.10.10:3260 2>&1 | tail -2'
c "4. Attack B: log in with Kali's own initiator name (not in the ACL), target name guessed"
ssh kali 'sudo iscsiadm -m node -T iqn.2026-12.local.itns403:storage.lun0 -p 10.10.10.10:3260 -o new >/dev/null 2>&1; sudo timeout 20 iscsiadm -m node -T iqn.2026-12.local.itns403:storage.lun0 -p 10.10.10.10:3260 --login 2>&1 | tail -2'
c "5. Attack C: pretend to be the real client (spoofed initiator name) with a wrong CHAP password"
ssh kali 'T=iqn.2026-12.local.itns403:storage.lun0; P=10.10.10.10:3260; sudo cp /etc/iscsi/initiatorname.iscsi /tmp/in.bak; echo "InitiatorName=iqn.2026-12.local.itns403:client01" | sudo tee /etc/iscsi/initiatorname.iscsi >/dev/null; sudo systemctl restart iscsid; for kv in "node.session.auth.authmethod CHAP" "node.session.auth.username guess-user" "node.session.auth.password wrong-password-1"; do set -- $kv; sudo iscsiadm -m node -T $T -p $P -o update -n $1 -v $2; done; sudo timeout 20 iscsiadm -m node -T $T -p $P --login 2>&1 | tail -2; sudo iscsiadm -m node -T $T -p $P -o delete; sudo cp /tmp/in.bak /etc/iscsi/initiatorname.iscsi; sudo systemctl restart iscsid; echo "Kali initiator name restored: $(sudo grep -c itns403:client01 /etc/iscsi/initiatorname.iscsi) spoofed lines"'
c "6. Close the test window again"
ssh san-storage 'sudo ufw delete allow in on ens37 from 10.10.30.100 to 10.10.10.10 port 3260 proto tcp >/dev/null; echo "storage UFW test rule: $(sudo ufw status | grep -c 10.10.30.100)"'
ssh pfsense 'php /tmp/pf_authwindow.php close >/dev/null; /etc/rc.filter_configure_sync >/dev/null 2>&1; echo "pfSense AUTH-TEST rule active: $(pfctl -sr | grep -c AUTH-TEST)"'
c "7. What the storage server saw (kernel) and what Suricata reported"
ssh san-storage 'sudo journalctl -k --since "-2 min" --no-pager | grep -E "not authorized|CHAP|negotiation|enforcing" | sed -E "s/^.*kernel: //" | sort | uniq -c | cut -c1-140'
ssh san-storage 'sudo grep -h "10.10.30.100" /var/log/suricata/fast.log | tail -40 | grep -oE "ITNS403 [^[]+" | sort | uniq -c'
c "8. Authorized client is unaffected"
ssh san-client 'echo "client sessions: $(sudo iscsiadm -m session | wc -l), healthy paths: $(sudo multipath -ll san_lun0 | grep -c "active ready running")"'
sleep 2; ssh san-storage "sudo systemctl stop itns403-cap 2>/dev/null; sudo chmod 644 /tmp/$PCAP; ls -la /tmp/$PCAP | awk '{print \"pcap bytes:\", \$5}'"
scp -q san-storage:/tmp/$PCAP $P/evidence/pcaps/ && ssh san-storage "sudo rm -f /tmp/$PCAP" && echo "saved evidence/pcaps/$PCAP"
