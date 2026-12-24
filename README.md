# Secure and Resilient SAN with Automatic Failover and Monitoring

ITNS403 – Storage Area Networks, individual project
**Student:** Nasreldin Khaled (202201444)

A small Storage Area Network built in VMware. A storage server shares a 20 GB disk over iSCSI, and one client uses it like a
local disk. The client reaches the disk over **two separate networks**: if one fails, the traffic moves to the other by itself.
The disk is protected by five security layers, watched by an intrusion detection system, and shown on a live dashboard.

![Network topology](docs/topology.png)

## Submission

| Item | Where |
|---|---|
| Report | [docs/ITNS403_SAN_Report.pdf](docs/ITNS403_SAN_Report.pdf) |
| Demo video | [Google Drive folder](https://drive.google.com/drive/folders/18c1CCTaVnVgvaIZ5Vo5_0mKG_3fPSdkm) |
| Shared 20 GB disk | *Link will be added* (Google Drive, too large for git) |
| Proposal | [docs/Nasreldin_202201444_ITNS403_Proposal.pdf](docs/Nasreldin_202201444_ITNS403_Proposal.pdf) |

## Main results

- Cutting either path during heavy writes: a 14.1 s pause, then work continued on the other path with **0 errors** and unchanged data.
- Every attack from the test machine was blocked, and Suricata raised alerts for the attempts that reached the storage network.
- Everything came back by itself after restarting the firewall, the storage server and the client.

## The machines

| Machine | System | Management address | Storage addresses | Job |
|---|---|---|---|---|
| Firewall | pfSense | 192.168.89.140 | 10.10.10.1, 10.10.20.1 | Keeps the test network away from the SAN |
| Storage server | Ubuntu 24.04 | 192.168.89.139 | 10.10.10.10, 10.10.20.10 | Shares the disk, runs Suricata |
| Client | Ubuntu 24.04 | 192.168.89.138 | 10.10.10.20, 10.10.20.20 | Uses the disk, runs the dashboard |
| Attacker | Kali Linux | 192.168.89.133 | none (10.10.30.100 on the test network) | Security tests |

## What is in this repo

| Folder | Contents |
|---|---|
| `configs/` | The final settings of every machine: network, iSCSI target, multipath, firewalls, Suricata rules, logging. Passwords are removed. |
| `scripts/` | Setup scripts (network, pfSense, iSCSI, multipath), the monitoring collector, health checks and the test scripts |
| `dashboard/` | The Streamlit dashboard |
| `docs/` | Report, proposal, setup guide and test commands |
| `evidence/` | Empty; the test scripts save their output here |

## Run it

1. Start the VMs in this order, about a minute apart: pfSense, storage server, client (and Kali for the attack tests).
2. Open the dashboard: `http://192.168.89.138:8501`. Path A and Path B should both say **Up**.
3. Run the tests in [docs/COMMANDS.md](docs/COMMANDS.md). It also has the failover demo.

To build the lab from scratch, follow [docs/SETUP.md](docs/SETUP.md).

## The shared disk

This is the 20 GB disk that the storage server shares: an ext4 file system with the test files. It is too large for git, so it is
on Google Drive (link above). To use it in VMware: storage VM → Settings → Add → Hard Disk → **Use an existing virtual disk**.

## Passwords

There are no passwords or private keys in this repo. The setup script creates new random iSCSI passwords on the storage server.
