# Setup guide

How to build the lab from scratch, and how to fix common problems. For the daily start and the demo, see the main [README](../README.md).

## 1. Check the requirements

Use VMware Workstation on the Windows host. The recorded lab used VMware Workstation 17.5.1, Ubuntu WSL, and these four VM files. If the VMs were moved, use their current file locations.

| VM | Windows VM file | SSH alias and management IP |
|---|---|---|
| pfSense | `E:\pfsense\SAN-firewall.vmx` | `pfsense`, 192.168.89.140 |
| SAN storage | `E:\ubuntu\clone\Clone of Ubuntu 64-bit.vmx` | `san-storage`, 192.168.89.139 |
| SAN client | `E:\ubuntu\Ubuntu 64-bit.vmx` | `san-client`, 192.168.89.138 |
| Kali | `D:\kali purp\kali\kali.vmx` | `kali`, 192.168.89.133 |

Check VMware's **Virtual Network Editor** before starting. Match each VM's adapters to the networks below and to the addresses in the main [README](../README.md).

| VMware network | Subnet | Purpose |
|---|---|---|
| VMnet2 | 10.10.10.0/24 | Isolated SAN Path A |
| VMnet3 | 10.10.20.0/24 | Isolated SAN Path B |
| VMnet4 | 10.10.30.0/24 | Isolated Kali test network |
| VMnet8 | 192.168.89.0/24 | NAT management network |

VMnet2, VMnet3 and VMnet4 are isolated host-only networks (no NAT, no internet). All SAN addresses are static. SAN storage and client share Path A and Path B. The Windows host uses VMnet8 for SSH and the dashboard.

Set up the four SSH aliases in your SSH configuration with the existing project key. Use the pfSense `admin` account and the approved Linux accounts. Verify host fingerprints against the VM console or the lab owner's records if SSH reports a key mismatch. The remote experiment scripts need prearranged sudo access because they run without an interactive prompt. If temporary access was cleaned up, ask the lab owner to restore approved access for the scheduled test. Keep passwords and keys out of project files and commands.

## 2. Rebuild from scratch

Use this section for fresh lab VMs during an approved setup window. Keep VMware consoles available and take configuration backups first. Have the lab owner stage the project `scripts/`, `configs/` and `dashboard/` under `/opt/itns403` on both Ubuntu VMs and arrange approved SSH and sudo access. Keep the NAT management interfaces and other lab services intact.

1. **Build the four VMware networks and attach the adapters.** On **SAN storage**, apply the initial SAN network with host number 10. On **SAN client**, use host number 20 instead. Run the matching block from the VM console.

   **SAN storage**

   ```bash
   cd /opt/itns403
   sudo bash scripts/network/apply_san_netplan.sh 10
   ip -br -4 address
   ```

   **SAN client**

   ```bash
   cd /opt/itns403
   sudo bash scripts/network/apply_san_netplan.sh 20
   ip -br -4 address
   ```

   On each **Ubuntu VM**, after confirming management SSH and the assigned SAN addresses work, stop the automatic rollback timer. If access broke, leave the timer armed. Then run the routing script with the same host number.

   **SAN storage**

   ```bash
   sudo systemctl stop itns403-net-rollback.timer
   sudo bash /opt/itns403/scripts/network/san_policy_routing.sh 10
   ```

   **SAN client**

   ```bash
   sudo systemctl stop itns403-net-rollback.timer
   sudo bash /opt/itns403/scripts/network/san_policy_routing.sh 20
   ```

   The routing script writes base settings. Use the matching saved Netplan file as the reference for the final TSO/GSO settings before starting iSCSI traffic. Configure Kali's test adapter and routes to match its saved profile. [Storage Netplan](../configs/storage/netplan-60-itns403-san.yaml) · [Client Netplan](../configs/client/netplan-60-itns403-san.yaml) · [Kali profile](../configs/kali/nm-itns403-testnet.txt)

2. **Configure pfSense.** With management SSH set up, copy the project PHP file from **WSL**. On **pfSense**, check the interface assignments against the environment notes before running the script from a shell.

   **WSL on Windows**

   ```bash
   cd /mnt/d/itns_403/project
   scp -O scripts/pfsense/pf_configure.php pfsense:/tmp/pf_configure.php
   ```

   **pfSense**

   ```sh
   php /tmp/pf_configure.php
   /etc/rc.filter_configure_sync
   ```

   Use the saved UFW status files to restore the project rules alongside the existing rules. Storage iSCSI is limited to the two client SAN addresses. The client receives the dashboard connection from Windows and syslog from storage and pfSense on the management network. [Storage UFW rules](../configs/storage/ufw-status.txt) · [Client UFW rules](../configs/client/ufw-status.txt)

3. **Create the iSCSI target and connect the client.** On **SAN storage**, install `targetcli-fb` and check the blank 20 GiB VMware disk before applying the target. The expected target listens on the two SAN IPs and uses the project client ACL and CHAP.

   ```bash
   sudo apt-get install targetcli-fb
   lsblk -o NAME,SIZE,MODEL,TYPE,FSTYPE,MOUNTPOINTS /dev/sdb
   sudo wipefs --no-act /dev/sdb
   sudo python3 /opt/itns403/scripts/iscsi/setup_target.py --dry-run
   sudo python3 /opt/itns403/scripts/iscsi/setup_target.py --apply
   sudo systemctl enable rtslib-fb-targetctl.service
   ```

   On **SAN client**, install the tools. Run the next block from an approved client shell with storage SSH access and root permission to read the storage CHAP file. The pipe sends credentials directly to the root-only client installer. Keep the pipe intact, including its last command. The client setup may ask the owner to stop an unused iSCSI daemon on a fresh machine before changing the initiator name.

   ```bash
   sudo apt-get install open-iscsi multipath-tools fio python3-venv
   sudo -v
   set -o pipefail
   ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes san-storage \
       'sudo -n cat /root/itns403/chap.env' |
       sudo python3 /opt/itns403/scripts/iscsi/setup_client.py --import-chap
   sudo python3 /opt/itns403/scripts/iscsi/setup_client.py --apply
   ```

   On **SAN storage**, prepare the separate discovery credential.

   ```bash
   sudo python3 /opt/itns403/scripts/iscsi/setup_discovery.py prepare-storage
   ```

   On **SAN client**, repeat the credential transfer above, then prepare the discovery records. After that succeeds, enable discovery enforcement on **SAN storage**. Return to **SAN client** and verify both paths can still discover the target.

   **SAN client, after repeating the transfer**

   ```bash
   sudo python3 /opt/itns403/scripts/iscsi/setup_discovery.py configure-client
   ```

   **SAN storage**

   ```bash
   sudo python3 /opt/itns403/scripts/iscsi/setup_discovery.py enable-storage
   ```

   **SAN client**

   ```bash
   sudo python3 /opt/itns403/scripts/iscsi/setup_discovery.py verify-client
   ```

4. **Build the multipath mount.** On **SAN client**, create ext4 only on a new blank project map. For an existing ext4 SAN volume, use the second block to check and mount it.

   ```bash
   sudo python3 /opt/itns403/scripts/multipath/setup_multipath.py --apply --create-filesystem
   ```

   ```bash
   sudo python3 /opt/itns403/scripts/multipath/setup_multipath.py --apply
   ```

5. **Install monitoring and central logging.** On **SAN client**, create the dashboard's service account and data folders, set up its Python virtual environment and install both service units. The account creation command is for a fresh client. [Full dashboard installation notes](../dashboard/README.md)

   ```bash
   cd /opt/itns403
   sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin itns403-dashboard
   sudo install -d -m 0755 /var/lib/itns403
   sudo install -d -m 2750 -o root -g itns403-dashboard \
       /var/lib/itns403/metrics /var/lib/itns403/experiments
   sudo python3 -m venv dashboard/.venv
   sudo dashboard/.venv/bin/python -m pip install -r dashboard/requirements.txt
   sudo install -m 0644 scripts/monitor/itns403-collector.service \
       dashboard/itns403-dashboard.service /etc/systemd/system/
   sudo systemctl daemon-reload
   sudo systemctl enable --now itns403-collector.service itns403-dashboard.service
   ```

   On **SAN storage**, install Suricata with the project's rules and apply the saved YAML changes for capture on ens37 and ens38. Install the storage rsyslog forwarding snippet on **SAN storage** and the receiving snippet and log rotation policy on **SAN client**. The client dashboard group needs read access to `/var/log/itns403/security.log`, including after rotation. The saved pfSense configuration sends its logs to client UDP 514. Run steps 4 and 5 once all services are installed. [Suricata rules](../configs/storage/suricata/itns403.rules) · [Suricata settings](../configs/storage/suricata/suricata.yaml.itns403.diff) · [Storage forwarding](../configs/storage/60-itns403-forward.conf) · [Client receiver](../configs/client/60-itns403-collector.conf) · [Log rotation](../configs/client/logrotate-itns403)

## 3. Troubleshoot a problem

1. **A path stays failed.** On **SAN storage** and **SAN client**, check whether ens37 and ens38 are up and have the correct SAN addresses. Check the matching VMware adapter is connected. Restore a link left down by a test only after the operator confirms which one to restore.

   ```bash
   ip -br link show ens37
   ip -br link show ens38
   ip -br -4 address
   ```

   After the link is restored, run the following on **SAN client**. The rescan asks open-iscsi to check its existing sessions again. If a session is still missing, use the client validator and consult the lab owner before changing the live sessions.

   ```bash
   sudo iscsiadm -m session -R
   sudo iscsiadm -m session
   sudo multipath -ll
   findmnt /mnt/san
   ```

2. **Paths drop during heavy writes.** On **both Ubuntu VMs**, check the two SAN interfaces. The VMware e1000 transmit hang was fixed by turning off TCP segmentation offload (TSO) and generic segmentation offload (GSO) on these interfaces. Both settings should say `off`. Use the matching saved Netplan configuration if the setting has been lost.

   ```bash
   ethtool -k ens37 | grep -E '^(tcp-segmentation-offload|generic-segmentation-offload):'
   ethtool -k ens38 | grep -E '^(tcp-segmentation-offload|generic-segmentation-offload):'
   ```

3. **The dashboard does not load.** On **SAN client**, check the service, its log and its listener. If the service is healthy, check that the browser is on the Windows management host and the client UFW policy allows that host on port 8501. A healthy page with empty charts also needs the collector and fresh data.

   ```bash
   systemctl is-active itns403-collector.service itns403-dashboard.service
   sudo journalctl -u itns403-dashboard.service -n 30 --no-pager
   sudo ss -ltn 'sport = :8501'
   ```

4. **A security test window was left open.** On **pfSense**, from its shell, close and reload the test rule. If the helper is missing from `/tmp`, have the lab owner stage `scripts/pfsense/pf_authwindow.php` there again.

   ```sh
   php /tmp/pf_authwindow.php close
   /etc/rc.filter_configure_sync
   pfctl -sr | grep AUTH-TEST
   ```

   On **SAN storage**, check for the temporary UFW entry. If the rule marked `itns403-authtest-window` is present, delete only that entry, then check the list again.

   ```bash
   sudo ufw status numbered
   sudo ufw delete allow in on ens37 from 10.10.30.100 to 10.10.10.10 port 3260 proto tcp
   sudo ufw status numbered
   ```

## 4. Keep the lab safe

- Never format or overwrite the 60 GB OS disk, `/dev/sda`. The storage VM's project LUN uses the 20 GiB VMware disk `/dev/sdb`. Before fresh setup, stop if the disk has partitions, signatures, a mount or unexpected identity.
- On the client, format and mount only through the validated multipath map. Run fio only on private files under the SAN mount. Keep test output and system files on their intended disks.
- Keep the project CHAP source secrets only in root-owned `/root/itns403/chap.env` on the two VMs, mode 600. The daemons keep the copies they need for startup in root-only LIO and open-iscsi files. Never put passwords, CHAP values or private keys in the repo, terminal history, logs, report or screenshots. Redact credentials before saving evidence.

