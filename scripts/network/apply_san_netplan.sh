#!/bin/bash
# ITNS403: configure SAN Path A/B on an Ubuntu VM (rollback-safe). Usage: sudo apply_san_netplan.sh <hostoctet>
# Interfaces are resolved by MAC prefix check against VMware mapping done beforehand (ens37=VMnet2, ens38=VMnet3).
set -euo pipefail
O=$1                                  # 10 = storage, 20 = client
BK=/root/itns403/netplan-pre-san-$(date +%Y%m%d-%H%M%S); mkdir -p "$BK"; cp -a /etc/netplan/. "$BK/"
# auto-rollback in 180 s unless cancelled
systemd-run --quiet --unit=itns403-net-rollback --on-active=180 /bin/sh -c "rm -f /etc/netplan/60-itns403-san.yaml; cp -a $BK/. /etc/netplan/; netplan apply"
# remove obsolete 192.168.1.x stanza for ens37 from cloud-init file (ens33 untouched)
python3 - <<'PY'
import yaml,io
p='/etc/netplan/50-cloud-init.yaml'; d=yaml.safe_load(open(p))
d['network']['ethernets'].pop('ens37',None); d['network']['ethernets'].pop('ens38',None)
open(p,'w').write(yaml.safe_dump(d,default_flow_style=False))
PY
cat > /etc/netplan/60-itns403-san.yaml <<Y
# ITNS403 SAN networks (Path A = VMnet2, Path B = VMnet3). No gateway: SAN is isolated L2.
network:
  version: 2
  ethernets:
    ens37:
      dhcp4: false
      dhcp6: false
      link-local: []
      addresses: [10.10.10.$O/24]
      routes:
        - to: 10.10.30.0/24
          via: 10.10.10.1
    ens38:
      dhcp4: false
      dhcp6: false
      link-local: []
      addresses: [10.10.20.$O/24]
Y
chmod 600 /etc/netplan/*.yaml
netplan generate && netplan apply
echo "APPLIED; backup=$BK; rollback timer armed (cancel with: systemctl stop itns403-net-rollback.timer)"
