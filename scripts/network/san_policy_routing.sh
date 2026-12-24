#!/bin/bash
# ITNS403: source-based routing so replies to the testing net leave via the same SAN path they arrived on
# (pfSense uses interface-bound states). Usage: sudo san_policy_routing.sh <hostoctet>
set -euo pipefail
O=$1; F=/etc/netplan/60-itns403-san.yaml
cp -a $F /root/itns403/60-itns403-san.yaml.bak-$(date +%Y%m%d-%H%M%S)
cat > $F <<Y
# ITNS403 SAN networks (Path A = VMnet2/ens37, Path B = VMnet3/ens38). No default gateway: SAN is isolated L2.
# Testing net 10.10.30.0/24 is reached through pfSense on the same path the source address belongs to.
network:
  version: 2
  ethernets:
    ens37:
      dhcp4: false
      dhcp6: false
      link-local: []
      addresses: [10.10.10.$O/24]
      routes:
        - {to: 10.10.30.0/24, via: 10.10.10.1}
        - {to: 10.10.30.0/24, via: 10.10.10.1, table: 101}
      routing-policy:
        - {from: 10.10.10.$O/32, table: 101, priority: 101}
    ens38:
      dhcp4: false
      dhcp6: false
      link-local: []
      addresses: [10.10.20.$O/24]
      routes:
        - {to: 10.10.30.0/24, via: 10.10.20.1, table: 102}
      routing-policy:
        - {from: 10.10.20.$O/32, table: 102, priority: 102}
Y
chmod 600 $F; netplan generate && netplan apply; ip rule | grep -E "10[12]"; ip route show table 102
