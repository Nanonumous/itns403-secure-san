# ITNS403 SAN – Test commands

Dashboard: http://192.168.89.138:8501
pfSense: https://192.168.89.140 (user: admin)

## On the storage server

Show the shared disk, the allowed client and the two paths:

    sudo targetcli ls

Show the storage firewall rules:

    sudo ufw status numbered

Check that Suricata (the intrusion detection) is running:

    systemctl is-active suricata

Show the latest Suricata alerts:

    sudo tail /var/log/suricata/fast.log

Show only the alerts caused by the attacker (Kali):

    sudo grep -h "10.10.30.100" /var/log/suricata/fast.log*

Break Path A:

    sudo ip link set ens37 down

Fix Path A:

    sudo ip link set ens37 up

Break and fix Path B:

    sudo ip link set ens38 down
    sudo ip link set ens38 up

## On the client

Show the two connections to the storage (one per path):

    sudo iscsiadm -m session

Show the one disk with two paths (one active, one standby):

    sudo multipath -ll

Show the shared disk mounted as a folder:

    df -h /mnt/san

Write a small file to the shared disk:

    echo hello | sudo tee /mnt/san/demo.txt

Read the file back:

    cat /mnt/san/demo.txt

Write data for 2 minutes (watch it on the dashboard; "err= 0" at the end means no errors):

    sudo fio --name=demo --filename=/mnt/san/demo.fio --size=256M --rw=randwrite --bs=4k --direct=1 --ioengine=libaio --iodepth=8 --runtime=120 --time_based

Read data for 2 minutes:

    sudo fio --name=demo --filename=/mnt/san/demo.fio --size=256M --rw=randread --bs=4k --direct=1 --ioengine=libaio --iodepth=8 --runtime=120 --time_based

Write one big 500 MB file:

    sudo dd if=/dev/zero of=/mnt/san/big.bin bs=1M count=500 oflag=direct status=progress

Read the big file back:

    sudo dd if=/mnt/san/big.bin of=/dev/null bs=1M iflag=direct status=progress

Delete the test files:

    sudo rm /mnt/san/demo.fio /mnt/san/big.bin /mnt/san/demo.txt

## On Kali (the attacker)

Ping the storage (allowed on purpose, to show the route exists):

    ping -c 3 10.10.10.10

Scan the storage for open ports (all show "filtered" = blocked):

    sudo nmap -Pn -sS --top-ports 100 10.10.10.10

Try to reach the storage port directly (times out = blocked):

    nc -vz -w 5 10.10.10.10 3260

Then show the blocked attempts in pfSense: Status > System Logs > Firewall.

## Failover demo

1. Open the dashboard.
2. On the client, start the fio write command.
3. On the storage server, run: sudo ip link set ens37 down
4. On the dashboard, Path A goes Down and the traffic moves to Path B after about 14 seconds.
5. On the storage server, run: sudo ip link set ens37 up
6. Path A comes back as standby. fio ends with "err= 0", so no data was lost.

Tip: if "sudo multipath -ll" shows Path B is the active one, use ens38 instead of ens37.
