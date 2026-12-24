#!/usr/bin/python3
"""Read-only validation for one SAN host. Run on storage and client separately."""
import argparse
import os
import json
from pathlib import Path
import re
import sys

SCRIPTS = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(SCRIPTS / "monitor"))
sys.path.insert(0, str(SCRIPTS / "iscsi"))
from common import CLIENT, TARGET
from san_state import MAPPER, PORTALS, command, path_status, read_map, read_sessions

SECURITY_LOG = Path("/var/log/itns403/security.log")


def output(*args):
    result = command(args, 5)
    return result.stdout if result is not None and result.returncode == 0 else ""


def storage():
    from rtslib_fb import FabricModule, Target, RTSLibError

    try:
        if not (Path("/sys/kernel/config/target/iscsi") / TARGET).is_dir():
            raise OSError("Project target unavailable in configfs.")
        target = Target(FabricModule("iscsi"), TARGET, mode="lookup")
        groups = list(target.tpgs)
        yield "One enabled target portal group", len(groups) == 1 and groups[0].enable
        if len(groups) == 1:
            group = groups[0]
            portals = {f"{item.ip_address}:{item.port}" for item in group.network_portals}
            listeners = {line.split()[3] for line in output("ss", "-H", "-ltn").splitlines()}
            yield "Only approved TCP 3260 portals", (
                portals == set(PORTALS) == {item for item in listeners if item.endswith(":3260")}
            )
            luns = list(group.luns)
            yield "LUN 0 uses the /dev/sdb block backstore", (
                len(luns) == 1 and luns[0].lun == 0 and
                luns[0].storage_object.plugin == "block" and
                Path(luns[0].storage_object.udev_path).resolve() == Path("/dev/sdb")
            )
            acls = list(group.node_acls)
            yield "Client-only ACL and one-way CHAP", (
                int(group.get_attribute("authentication")) == 1 and
                int(group.get_attribute("generate_node_acls")) == 0 and
                len(acls) == 1 and acls[0].node_wwn == CLIENT and
                bool(acls[0].chap_userid and acls[0].chap_password) and
                not acls[0].chap_mutual_userid and not acls[0].chap_mutual_password
            )
            mappings = list(acls[0].mapped_luns) if len(acls) == 1 else []
            yield "ACL exposes writable LUN 0", (
                len(mappings) == 1 and mappings[0].mapped_lun == 0 and
                mappings[0].tpg_lun.lun == 0 and not mappings[0].write_protect
            )
        save = Path("/etc/rtslib-fb-target/saveconfig.json")
        yield "Root-only LIO restore file", (
            not save.is_symlink() and save.is_file() and
            save.stat().st_uid == 0 and (save.stat().st_mode & 0o777) == 0o600
        )
    except (RTSLibError, OSError, ValueError):
        yield "Read project LIO target configuration", False

    nft = output("nft", "-j", "list", "ruleset")
    objects = json.loads(nft)["nftables"] if nft else []
    chains = [item["chain"] for item in objects if "chain" in item]
    rules = [item["rule"] for item in objects if "rule" in item]
    inputs = {(row["family"], row["table"], row["name"]) for row in chains if row.get("hook") == "input"}
    input_rules = [rule for rule in rules if (rule["family"], rule["table"], rule["chain"]) in inputs]
    drop_logged = any(
        any("drop" in expr or "reject" in expr for expr in rule["expr"]) and
        any(expr.get("log", {}).get("prefix", "").startswith("ITNS403-DROP") for expr in rule["expr"])
        for rule in rules
    )
    ufw = output("ufw", "status", "verbose")
    iscsi_allows = {
        " ".join(line.split("#", 1)[0].split())
        for line in ufw.splitlines()
        if "ALLOW IN" in line and re.search(r"\b3260(?:/tcp)?\b", line)
    }
    ufw_restricted = (
        "Status: active" in ufw.splitlines() and
        "Default: deny (incoming)" in ufw and
        "Logging: on" in ufw and
        iscsi_allows == {
            "10.10.10.10 3260/tcp on ens37 ALLOW IN 10.10.10.20",
            "10.10.20.10 3260/tcp on ens38 ALLOW IN 10.10.20.20",
        } and
        not any(line.split()[:1] in (["Anywhere"], ["Anywhere(v6)"]) and
                "ALLOW IN" in line for line in ufw.splitlines())
    )
    if input_rules and drop_logged:
        yield "nftables input firewall and project drop logging visible", True
    else:
        yield "UFW default-deny ingress, logging and two client-specific iSCSI allows", ufw_restricted
    yield "Suricata service active", output("systemctl", "is-active", "suricata.service").strip() == "active"
    yield "Suricata log file present", any(
        (Path("/var/log/suricata") / file).is_file() for file in ("fast.log", "eve.json")
    )


def client():
    initiator = Path("/etc/iscsi/initiatorname.iscsi")
    lines = initiator.read_text().splitlines() if initiator.exists() else []
    yield "Project initiator IQN", f"InitiatorName={CLIENT}" in lines
    sessions, mapping = read_sessions(5), read_map(5)
    observed = list(path_status(sessions, mapping))
    yield "Exactly the two project iSCSI sessions", (
        sessions is not None and set(sessions) == set(PORTALS)
    )
    yield "Two healthy paths in the same multipath map", (
        bool(mapping) and len(mapping["paths"]) == 2 and
        all(row["health"] == "up" for row in observed) and
        sum(row["group_state"] == "active" for row in observed) == 1
    )
    mounted = output("findmnt", "-nro", "SOURCE,FSTYPE", "--mountpoint", "/mnt/san").split()
    yield "Mounted ext4 from san_lun0", (
        len(mounted) == 2 and mounted[1] == "ext4" and
        MAPPER.is_block_device() and Path(mounted[0]).resolve() == MAPPER.resolve()
    )
    raw = {device for session in (sessions or {}).values() for device in session["devices"]}
    mounts = output("findmnt", "-rn", "-o", "SOURCE")
    raw_mounted = any(
        re.fullmatch(rf"{re.escape(device)}\d*", Path(source.split("[", 1)[0]).resolve().name)
        for source in mounts.splitlines() for device in raw
    )
    yield "No raw project iSCSI path or partition mounted", bool(raw and mounts and not raw_mounted)
    yield "Client security log readable", SECURITY_LOG.is_file() and os.access(SECURITY_LOG, os.R_OK)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("host", choices=("storage", "client"))
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.dry_run:
        print(f"Plan: run read-only project validation for the {args.host} host.")
        return
    failed = False
    try:
        for label, passed in (storage() if args.host == "storage" else client()):
            print(f"{'PASS' if passed else 'FAIL'}  {label}")
            failed |= not passed
    except Exception as error:
        print(f"FAIL  Validation could not complete ({type(error).__name__}).")
        failed = True
    raise SystemExit(int(failed))


if __name__ == "__main__":
    main()
