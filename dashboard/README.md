# ITNS403 SAN setup and monitoring

How to deploy the storage target, the client, the collector and the dashboard. Commands assume an Ubuntu client and storage host, a project checkout at `/opt/itns403`, and the reserved network and firewall configuration in place. Each setup script accepts `--dry-run` for a local, read-only plan.

## 1. Storage target

Install `targetcli-fb` and use the distribution's LIO restore unit. On Ubuntu Noble, list `target.service` and `rtslib-fb-targetctl.service` with `systemctl list-unit-files`. Use the enabled unit if present and enable just one if needed. Verify that it runs `targetctl restore` after both SAN addresses are configured at boot. For an interface binding race, use a drop-in on the selected unit with `Wants=network-online.target` and `After=network-online.target` and confirm the host's wait-online service covers both SAN interfaces.

On storage, use the safety checks before provisioning. The target setup will stop on an unexpected model, disk size, mount, partition, holder, signature or listener.

```bash
cd /opt/itns403
lsblk -f /dev/sdb
sudo wipefs --no-act /dev/sdb
scripts/iscsi/setup_target.py --dry-run
sudo scripts/iscsi/setup_target.py --apply
```

The target exports LUN 0 on the two SAN IPs only. It generates the one-way CHAP password locally using OpenSSL and stores it at `/root/itns403/chap.env` (0600, directory 0700). The LIO restore file and open-iscsi node records also hold the credentials required by their respective daemons for automatic startup. These files stay root-owned and mode 0600. Collect evidence with `check_san.py` or other redacted summaries. The target apply command requires a blank backing disk on every invocation. From filesystem initialization onward, use the read-only validator to check the deployed target.

## 2. Client login and mount

Install `open-iscsi`, `multipath-tools`, `fio` and `python3-venv` on the client. Run the transfer on the **client VM** from a shell with access to a key-authenticated storage SSH identity. Verify the storage host key and use the established management alias `san-storage` or its verified address. Use a storage account authorized to read the CHAP file with passwordless sudo for this command. The pipe sends SSH output directly to the client installer.

```bash
cd /opt/itns403
sudo -v
set -o pipefail
ssh -T -o BatchMode=yes -o StrictHostKeyChecking=yes san-storage \
    'sudo -n cat /root/itns403/chap.env' |
    sudo -n scripts/iscsi/setup_client.py --import-chap
```

Complete the transfer successfully before applying the initiator. On first provisioning, if the default IQN is active in iscsid, confirm there are no existing nodes or sessions and coordinate stopping the unused iscsid service and socket before running the installer. The script starts iscsid with the new identity. Once application finishes, both nodes are configured for automatic login, 10 s replacement timeout and 5 s NOP-Out interval and timeout.

```bash
sudo scripts/iscsi/setup_client.py --apply
sudo scripts/multipath/setup_multipath.py --apply --create-filesystem
sudo scripts/validate/check_san.py client
```

The multipath script compares the WWIDs from LUN 0 on both sessions, registers the shared WWID and checks for two healthy paths in `san_lun0`. The config uses manual failback so that a recovered path can return as standby. A numeric `no_path_retry 12` and a one-second base polling interval bound queueing after complete path loss. Confirm the actual failure and recovery times in T6. The script initializes ext4 on the validated map only when explicitly requested and blank. It mounts at `/mnt/san` with `_netdev,nofail`. Rerun with `--apply` to check and mount an existing project ext4 volume. Run `sudo scripts/validate/check_san.py storage` on storage for the LIO, local firewall and Suricata checks. The validator checks local configuration and service/log presence. The separate firewall and IDS exercises validate forwarding, policy enforcement and detection.

### SendTargets discovery CHAP

On the provisioned storage host, run `sudo scripts/iscsi/setup_discovery.py prepare-storage` to add a separate discovery credential to the root-only CHAP file. Repeat the SSH pipe above to import the updated file, then run `sudo scripts/iscsi/setup_discovery.py configure-client` on the client. This prepares a root-only discovery record for each portal and removes empty mutual-CHAP fields from the existing node records.

On storage, run `sudo scripts/iscsi/setup_discovery.py enable-storage` to enforce discovery CHAP and persist it in LIO's root-only restore file. Discovery authentication applies to the iSCSI fabric, so this command checks that the project target is its sole iSCSI target. On the client, run `sudo scripts/iscsi/setup_discovery.py verify-client` to rediscover through both portals and verify that the node records and live session IDs are preserved. The rollout requires no service restarts.

## 3. Collector and dashboard

Run on the client. The collector needs elevated access to the session and multipath commands. The dashboard runs as a dedicated unprivileged account. Give it group read access to the forwarded security log through the owner's log and rotation configuration.

```bash
sudo useradd --system --user-group --no-create-home --shell /usr/sbin/nologin itns403-dashboard
sudo install -d -m 0755 /var/lib/itns403
sudo install -d -m 2750 -o root -g itns403-dashboard \
    /var/lib/itns403/metrics /var/lib/itns403/experiments
cd /opt/itns403/dashboard
python3 -m venv .venv
.venv/bin/pip install -r requirements.txt
cd /opt/itns403
sudo install -m 0644 scripts/monitor/itns403-collector.service \
    dashboard/itns403-dashboard.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now itns403-collector.service itns403-dashboard.service
```

Open `http://192.168.89.138:8501` from the management network. Keep the address in the unit aligned with the verified management IP. For a foreground run, stop the dashboard unit and use this command from the dashboard directory.

```bash
sudo -u itns403-dashboard .venv/bin/python -m streamlit run app.py \
    --server.address=192.168.89.138 --server.port=8501 --server.headless=true \
    --browser.gatherUsageStats=false
```

| Default input | Data |
|---|---|
| `/var/lib/itns403/metrics/io_stats.csv` | Device-mapper read/write completions, decimal MB/s and average completion latency from read/write time counters. An interval with zero completions has empty latency. |
| `/var/lib/itns403/metrics/path_io_stats.csv` | Per-portal IOPS, read/write MB/s and latency from the SCSI disk counters. Portal labels follow the iSCSI session when device names change. |
| `/var/lib/itns403/metrics/path_state.csv` | Session and multipath states for both portals, sampled once per second. |
| `/var/lib/itns403/metrics/events.jsonl` | Observed path loss/recovery, active-path changes and availability transitions in UTC. Times have roughly one-second sampling resolution. |
| `/var/log/itns403/security.log` | Forwarded pfSense filterlog, ITNS403-DROP, Suricata fast/eve alert lines and LIO authentication failures. |
| `/var/lib/itns403/experiments/*.json` | fio summaries and raw experiment results. |

For a manual collection check, use `sudo scripts/monitor/collect.py --once --output-dir /tmp/itns403-metrics-check`. The dashboard refreshes every two seconds and reads bounded tails of its inputs. Archive completed measurement runs as separate evidence files. The collector reopens outputs each sample, so log rotation can recreate them with the same group and mode. For alternate inputs, set `ITNS403_METRICS_DIR`, `ITNS403_SECURITY_LOG` or `ITNS403_EXPERIMENTS_DIR` in the dashboard environment.

## 4. Bounded fio baseline

On the mounted client, give the experiment operator write access on `/mnt/san` and to the checkout's evidence directory. Run the baseline wrapper with `scripts/fio/run_baseline.sh --run`. The wrapper checks the mount and map identity, pre-fills a private 128 MiB test file, and runs four 30-second workloads sequentially. Each job has a watchdog and writes its own JSON to `evidence/metrics/`. A nonzero wrapper exit means at least one job or output check failed. Copy selected completed JSON to the dashboard directory with `sudo install -o root -g itns403-dashboard -m 0640 evidence/metrics/06_fio_*.json /var/lib/itns403/experiments/` when the dashboard should display those runs.
