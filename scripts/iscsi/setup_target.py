#!/usr/bin/python3
"""Configure the dedicated LIO iSCSI target using the targetcli rtslib backend."""
import argparse
import json
import os
from pathlib import Path

from common import (
    ADDRESSES, CHAP, CLIENT, PORT, TARGET, USERNAME, atomic_write,
    locked_setup, read_chap, require_private, root_only, run, store_chap,
)

DISK = Path("/dev/sdb")
BACKSTORE = "itns403_lun0"
SAVE_CONFIG = Path("/etc/rtslib-fb-target/saveconfig.json")


def check_disk():
    fields = "NAME,PATH,TYPE,SIZE,MODEL,FSTYPE,MOUNTPOINTS"
    devices = json.loads(run("lsblk", "-Jbp", "-o", fields, str(DISK)))["blockdevices"]
    if len(devices) != 1:
        raise SystemExit("Expected exactly one /dev/sdb disk.")
    disk = devices[0]
    model = (disk.get("model") or "").strip()
    if (disk["path"] != str(DISK) or disk["type"] != "disk" or
            not 19 * 2**30 <= disk["size"] <= 21 * 2**30 or
            "vmware" not in model.lower() or disk.get("children") or
            disk.get("fstype") or any(disk.get("mountpoints") or [])):
        raise SystemExit("Expected an unpartitioned, unmounted ~20 GiB VMware /dev/sdb.")
    root_source = run("findmnt", "-nro", "SOURCE", "/").strip().split("[", 1)[0]
    if not root_source.startswith("/dev/") or not Path(root_source).is_block_device():
        raise SystemExit("Cannot verify the root disk from findmnt.")
    if str(DISK) in run("lsblk", "-snpro", "PATH", root_source).splitlines():
        raise SystemExit("/dev/sdb backs the root filesystem.")
    sys_disk = Path("/sys/class/block/sdb")
    if any((sys_disk / "holders").iterdir()) or not DISK.is_block_device():
        raise SystemExit("/dev/sdb is held by another block device or is unavailable.")
    if run("wipefs", "--no-act", "--noheadings", "--output", "TYPE", str(DISK)).strip():
        raise SystemExit("/dev/sdb contains a signature. Stop for review.")
    return model


def check_portal_addresses():
    interfaces = json.loads(run("ip", "-j", "-4", "address", "show", "up"))
    assigned = {
        address["local"] for interface in interfaces for address in interface["addr_info"]
    }
    if not set(ADDRESSES) <= assigned:
        raise SystemExit("Both SAN IPs must already be assigned to up interfaces.")


def configure():
    from rtslib_fb import BlockStorageObject, FabricModule, LUN, MappedLUN
    from rtslib_fb import NetworkPortal, NodeACL, RTSRoot, Target, TPG

    model = check_disk()
    check_portal_addresses()
    expected = {(address, PORT) for address in ADDRESSES}
    listeners = {
        line.split()[3] for line in run("ss", "-H", "-ltn").splitlines()
        if line.split()[3].endswith(f":{PORT}")
    }
    if listeners - {f"{address}:{port}" for address, port in expected}:
        raise SystemExit("TCP 3260 already listens outside the approved SAN portals.")
    root = RTSRoot()
    saved = {}
    if os.path.lexists(SAVE_CONFIG):
        require_private(SAVE_CONFIG, 0o600)
        saved = json.loads(SAVE_CONFIG.read_text())
    stores = list(root.storage_objects)
    for store in stores:
        if store.name != BACKSTORE and os.path.realpath(store.udev_path) == str(DISK):
            raise SystemExit("/dev/sdb is already used by another backstore.")
    store = next((item for item in stores if item.name == BACKSTORE), None)
    if store and (store.plugin != "block" or os.path.realpath(store.udev_path) != str(DISK)):
        raise SystemExit("Existing backstore name points to a different device.")
    target = Target(FabricModule("iscsi"), TARGET)
    groups = {group.tag: group for group in target.tpgs}
    if groups.keys() - {1}:
        raise SystemExit("Unexpected portal group on the project target.")
    group = groups.get(1) or TPG(target, 1)
    portals = {(str(item.ip_address), item.port) for item in group.network_portals}
    luns = {lun.lun: lun for lun in group.luns}
    acls = {acl.node_wwn: acl for acl in group.node_acls}
    if portals - expected or luns.keys() - {0} or acls.keys() - {CLIENT}:
        raise SystemExit("Unexpected portals, LUNs or ACLs on the project target.")
    lun, acl = luns.get(0), acls.get(CLIENT)
    if lun and (store is None or lun.storage_object.path != store.path):
        raise SystemExit("Existing LUN points to a different backstore.")
    mappings = {item.mapped_lun: item for item in acl.mapped_luns} if acl else {}
    mapping = mappings.get(0)
    if mappings.keys() - {0} or (mapping and (mapping.tpg_lun.lun != 0 or mapping.write_protect)):
        raise SystemExit("Unexpected mapped LUN configuration.")
    if not os.path.lexists(CHAP):
        if group.enable or (acl and acl.chap_password):
            raise SystemExit("Existing target credentials require the original CHAP file.")
        secret = run("openssl", "rand", "-hex", "16").strip()
        store_chap(f"CHAP_USER={USERNAME}\nCHAP_SECRET={secret}\n".encode("ascii"))
    username, password = read_chap()
    attributes = {"authentication": 1, "generate_node_acls": 0, "demo_mode_write_protect": 1}
    if group.enable:
        complete = (
            portals == expected and store and lun and mapping and
            acl.chap_userid == username and acl.chap_password == password and
            not acl.chap_mutual_userid and not acl.chap_mutual_password and
            all(int(group.get_attribute(key)) == value for key, value in attributes.items())
        )
        if not complete:
            raise SystemExit("Enabled target differs from the plan. Review during a maintenance window.")
    else:
        for key, value in attributes.items():
            group.set_attribute(key, value)
        if store is None:
            store = BlockStorageObject(BACKSTORE, dev=str(DISK))
        if lun is None:
            lun = LUN(group, 0, store)
        if acl is None:
            acl = NodeACL(group, CLIENT)
        if acl.chap_mutual_userid or acl.chap_mutual_password:
            raise SystemExit("Existing mutual CHAP requires review.")
        acl.chap_userid = username
        acl.chap_password = password
        if mapping is None:
            MappedLUN(acl, 0, lun)
        for address, port in sorted(expected - portals):
            NetworkPortal(group, address, port)
        group.enable = True
    # Keep unrelated saved targets and backstores intact.
    saved["targets"] = [
        item for item in saved.get("targets", [])
        if (item["fabric"], item["wwn"]) != ("iscsi", TARGET)
    ] + [target.dump()]
    saved["storage_objects"] = [
        item for item in saved.get("storage_objects", [])
        if (item["plugin"], item["name"]) != ("block", BACKSTORE)
    ] + [store.dump()]
    data = (json.dumps(saved, indent=2) + "\n").encode()
    atomic_write(SAVE_CONFIG, data)
    print(f"Target configured and saved. Backstore model {model}.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    args = parser.parse_args()
    if args.dry_run:
        print(f"Plan: check {DISK}, create {TARGET} LUN 0, allow only {CLIENT}, "
              f"require one-way CHAP and listen on {', '.join(ADDRESSES)}:{PORT}.")
        return
    root_only()
    with locked_setup():
        try:
            configure()
        except Exception as error:
            # rtslib/configfs errors can include the value being written.
            raise SystemExit(f"Target setup failed ({type(error).__name__}).") from None


if __name__ == "__main__":
    main()
