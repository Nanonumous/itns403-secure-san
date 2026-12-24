#!/usr/bin/python3
"""Identify the project LUN, configure DM-Multipath and prepare the SAN mount."""
import argparse
import fcntl
from pathlib import Path
import re
import shutil
import subprocess
import sys
import time

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "monitor"))
sys.path.insert(0, str(SCRIPTS / "iscsi"))
from common import atomic_write, root_only, run
from san_state import MAPPER, PORTALS, SYS, path_status, read_map, read_sessions

TEMPLATE = SCRIPTS.parent / "configs/multipath/multipath.conf.template"
DROP_IN = Path("/etc/multipath/conf.d/90-itns403.conf")
FSTAB = Path("/etc/fstab")
MOUNT = Path("/mnt/san")
OPTIONS = "_netdev,nofail,x-systemd.requires=open-iscsi.service,x-systemd.requires=multipathd.service"


def scsi_id(device, required=True):
    program = shutil.which("scsi_id") or "/lib/udev/scsi_id"
    result = subprocess.run(
        [program, "--allowlisted", f"--device=/dev/{device}"], capture_output=True, text=True
    )
    wwid = result.stdout.strip()
    if result.returncode or not re.fullmatch(r"[a-zA-Z0-9_-]+", wwid):
        if required:
            raise SystemExit(f"Cannot determine SCSI WWID for {device}.")
        return ""
    return wwid


def identify_lun():
    sessions = read_sessions(5)
    if sessions is None or sessions.keys() != set(PORTALS):
        raise SystemExit("Expected exactly the two project iSCSI sessions.")
    members = []
    for portal, session in sorted(sessions.items()):
        devices = session["devices"]
        if session["state"] != "LOGGED_IN" or len(devices) != 1:
            raise SystemExit(f"Expected a logged-in LUN 0 through {portal}.")
        device, hctl = next(iter(devices.items()))
        if device == "sda" or hctl.rsplit(":", 1)[1] != "0":
            raise SystemExit(f"Unexpected disk or LUN number through {portal}.")
        members.append(device)
    if len(set(members)) != 2:
        raise SystemExit("Expected two distinct SCSI path devices.")
    root_source = run("findmnt", "-nro", "SOURCE", "/").strip().split("[", 1)[0]
    if not root_source.startswith("/dev/") or not Path(root_source).is_block_device():
        raise SystemExit("Cannot verify the root disk.")
    root_devices = set(run("lsblk", "-snro", "KNAME", root_source).splitlines())
    if "sda" not in root_devices or root_devices.intersection(members):
        raise SystemExit("Unexpected OS disk or the project LUN backs the root filesystem.")
    wwids = {scsi_id(device) for device in members}
    root_wwid = scsi_id("sda", required=False)
    if len(wwids) != 1 or root_wwid in wwids:
        raise SystemExit("Path WWIDs differ or match the OS disk.")
    return members, wwids.pop(), root_wwid


def configure_map(members, wwid, root_wwid):
    for device in members:
        mounted = run("lsblk", "-dnro", "MOUNTPOINTS", f"/dev/{device}").strip()
        if mounted or list((SYS / "block" / device).glob(f"{device}[0-9]*")):
            raise SystemExit(f"Raw path {device} has partitions or is mounted.")
        for holder in (SYS / "block" / device / "holders").iterdir():
            try:
                name = (holder / "dm/name").read_text().strip()
            except OSError:
                name = ""
            if name != MAPPER.name:
                raise SystemExit(f"Raw path {device} has a different block-device holder.")

    cfg = TEMPLATE.read_text().replace("@LUN_WWID@", wwid).replace(
        "@ROOT_WWID_RULE@", f'    wwid "^{root_wwid}$"' if root_wwid else ""
    )
    DROP_IN.parent.mkdir(parents=True, exist_ok=True)
    if DROP_IN.is_symlink() or (DROP_IN.exists() and DROP_IN.read_text() != cfg):
        raise SystemExit(f"Existing {DROP_IN} differs. Review it before changing the map.")
    created = not DROP_IN.exists()
    if created:
        atomic_write(DROP_IN, cfg.encode(), 0o644)
    try:
        result = subprocess.run(["multipath", "-t"], capture_output=True, text=True, check=True)
        if not re.search(r'^\s*alias\s+"?san_lun0"?\s*$', result.stdout, re.MULTILINE):
            raise SystemExit("The effective multipath config does not include the project drop-in.")
        if "invalid keyword" in result.stderr.lower():
            raise SystemExit("multipath reported an invalid configuration keyword.")
    except (SystemExit, OSError, subprocess.SubprocessError):
        if created:
            DROP_IN.unlink(missing_ok=True)
        raise
    run("multipath", "-a", wwid)
    run("systemctl", "enable", "--now", "multipathd.service")
    if run("multipathd", "reconfigure").strip() != "ok":
        raise SystemExit("multipathd could not reconfigure.")
    for _ in range(15):
        mapping = read_map(2)
        if mapping and mapping["wwid"] == wwid and set(mapping["paths"]) == set(members):
            dm = SYS / "block" / mapping["dm"]
            uuid = (dm / "dm/uuid").read_text().strip()
            if not MAPPER.is_block_device() or MAPPER.resolve().name != mapping["dm"]:
                time.sleep(1)
                continue
            healthy = all(row["health"] == "up" for row in path_status(read_sessions(2), mapping))
            if uuid == f"mpath-{wwid}" and healthy and sum(
                path["group"] == "active" for path in mapping["paths"].values()
            ) == 1:
                return
        time.sleep(1)
    raise SystemExit("The expected two healthy paths did not appear under san_lun0.")


def fstab_entries():
    return [
        line.split("#", 1)[0].split()
        for line in FSTAB.read_text().splitlines()
        if line.split("#", 1)[0].strip()
    ]


def prepare_filesystem(create):
    if MOUNT.is_symlink() or (MOUNT.exists() and not MOUNT.is_dir()):
        raise SystemExit("/mnt/san must be a real directory.")
    existing = subprocess.run(
        ["findmnt", "-nro", "SOURCE", "--mountpoint", str(MOUNT)],
        capture_output=True, text=True,
    )
    if existing.returncode not in (0, 1):
        raise SystemExit("Could not check the current SAN mount.")
    if existing.returncode == 0:
        source = Path(existing.stdout.strip())
        if source.resolve() != MAPPER.resolve():
            raise SystemExit("/mnt/san is mounted from a different device.")
    elif MOUNT.exists() and any(MOUNT.iterdir()):
        raise SystemExit("/mnt/san contains local files.")

    signature = run("wipefs", "--no-act", "--noheadings", "--output", "TYPE", str(MAPPER))
    signatures = signature.split()
    if signatures not in ([], ["ext4"]):
        raise SystemExit("Unexpected signatures on san_lun0.")
    if not signatures:
        if not create:
            raise SystemExit("Blank SAN map. Use --apply --create-filesystem to initialize ext4.")
        if existing.returncode == 0:
            raise SystemExit("Refusing to format a mounted device.")
    mounted = run("lsblk", "-dnro", "MOUNTPOINTS", str(MAPPER)).splitlines()
    if {item.strip() for item in mounted if item.strip()} - {str(MOUNT)}:
        raise SystemExit("The SAN map is mounted at another location.")

    related = [
        entry for entry in fstab_entries()
        if len(entry) >= 2 and (entry[1] == str(MOUNT) or entry[0] == str(MAPPER))
    ]
    expected = [str(MAPPER), str(MOUNT), "ext4", OPTIONS, "0", "2"]
    if related and related != [expected]:
        raise SystemExit("Existing SAN fstab entries need review.")
    if not signatures:
        run("mkfs.ext4", "-L", "itns403-san", str(MAPPER))
    MOUNT.mkdir(parents=True, exist_ok=True)
    if not related:
        atomic_write(FSTAB, (FSTAB.read_text().rstrip() + "\n" + " ".join(expected) + "\n").encode(), 0o644)
        run("systemctl", "daemon-reload")
    if existing.returncode != 0:
        run("mount", str(MOUNT))
    print(run("findmnt", "-nro", "SOURCE,FSTYPE,OPTIONS", "--mountpoint", str(MOUNT)).strip())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    parser.add_argument("--create-filesystem", action="store_true")
    args = parser.parse_args()
    if args.dry_run:
        print(f"Plan: verify two copies of LUN 0, install {DROP_IN}, configure {MAPPER}, "
              f"{'initialize blank ext4 and ' if args.create_filesystem else ''}mount at {MOUNT}.")
        return
    root_only()
    with open("/run/lock/itns403-multipath.lock", "a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        configure_map(*identify_lun())
        prepare_filesystem(args.create_filesystem)


if __name__ == "__main__":
    main()
