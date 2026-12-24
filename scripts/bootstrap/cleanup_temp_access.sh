#!/bin/bash
# ITNS403 T7.4: remove TEMPORARY access mechanisms at project end (run from Windows Git Bash / WSL).
# Keeps: project SSH key (asks separately), all SAN configuration.
set -u
ssh kali 'pkill -f "[h]ttp.server 8000" ; sudo ufw delete allow from 192.168.89.140 to 192.168.89.133 port 8000 proto tcp; rm -rf /tmp/itns403srv'
ssh pfsense 'rm -f /tmp/pfb.php /tmp/pf_configure.php /tmp/pf_authwindow.php'
for h in san-storage san-client kali; do
  ssh "$h" 'sudo rm -f /etc/sudoers.d/99-itns403-temp && echo "$(hostname): temporary NOPASSWD sudo removed"; sudo -n true 2>/dev/null && echo "WARNING: sudo still passwordless" || echo "verified: sudo now requires password"'
done
