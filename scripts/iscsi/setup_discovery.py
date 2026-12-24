#!/usr/bin/python3
"""Add one-way SendTargets CHAP to the running ITNS403 iSCSI deployment."""
import argparse
import json
import secrets
import subprocess

from common import (
    ADDRESSES, DISCOVERY_USERNAME, PORT, TARGET, atomic_write, locked_setup,
    parse_chap, read_chap_data, read_discovery_chap, require_private, root_only,
    store_chap,
)
from setup_client import ENDPOINTS, ISCSI, NODES, node_db_lock, sessions, set_node
from setup_target import SAVE_CONFIG


def prepare_storage():
    data = read_chap_data()
    _, discovery = parse_chap(data)
    if discovery is None:
        discovery = secrets.token_hex(16)
        store_chap(data + (f"DISCOVERY_CHAP_USER={DISCOVERY_USERNAME}\n"
                           f"DISCOVERY_CHAP_SECRET={discovery}\n").encode("ascii"))
    print("Storage discovery credential is staged in the root-only CHAP file.")


def enable_storage():
    from rtslib_fb import FabricModule

    username, password = read_discovery_chap()
    require_private(SAVE_CONFIG, 0o600)
    saved = json.loads(SAVE_CONFIG.read_bytes())
    fabric = FabricModule("iscsi")
    if ({target.wwn for target in fabric.targets} != {TARGET} or
            {entry["wwn"] for entry in saved["targets"] if entry["fabric"] == "iscsi"} != {TARGET}):
        raise SystemExit("Discovery policy affects the iSCSI fabric. Expected the project target only.")
    modules = saved.get("fabric_modules", [])
    if any(
        item["name"] == "iscsi" and (
            item.get("discovery_userid") not in (None, "", username) or
            item.get("discovery_password") not in (None, "", password) or
            item.get("discovery_mutual_userid") or item.get("discovery_mutual_password")
        )
        for item in modules
    ):
        raise SystemExit("The saved iSCSI discovery policy already has different credentials.")
    old_user, old_password, old_enforced = (
        fabric.discovery_userid, fabric.discovery_password, fabric.discovery_enable_auth
    )
    if (old_user not in ("", username) or old_password not in ("", password) or
            fabric.discovery_mutual_userid or fabric.discovery_mutual_password or
            (old_enforced and (old_user, old_password) != (username, password))):
        raise SystemExit("The live iSCSI discovery policy already has different credentials.")

    try:
        if not old_enforced:
            fabric.discovery_userid = username
            fabric.discovery_password = password
            fabric.discovery_enable_auth = True
        entry = fabric.dump()
        if not entry.get("discovery_enable_auth") or entry.get("discovery_password") != password:
            raise RuntimeError("Discovery policy readback failed.")
        saved["fabric_modules"] = [item for item in modules if item["name"] != "iscsi"] + [entry]
        atomic_write(SAVE_CONFIG, (json.dumps(saved, indent=2) + "\n").encode())
    except Exception:
        if not old_enforced:
            fabric.discovery_enable_auth = False
            fabric.discovery_userid = old_user
            fabric.discovery_password = old_password
        raise
    print("One-way iSCSI discovery CHAP is enforced and saved for boot.")


def discovery_command(address):
    return ("iscsiadm", "-m", "discoverydb", "-t", "sendtargets", "-p", f"{address}:{PORT}")


def node_records():
    return [NODES / TARGET / f"{address},{PORT},1" / "default" for address in ADDRESSES]


def iscsiadm(*args):
    return subprocess.run(args, check=True, capture_output=True, text=True, timeout=25)


def configure_client():
    username, password = read_discovery_chap()
    keys = "discovery.sendtargets.auth."
    settings = {keys + "authmethod": "CHAP", keys + "username": username,
                keys + "password": password}

    for address in ADDRESSES:
        record = ISCSI / "send_targets" / f"{address},{PORT}" / "st_config"
        if not record.exists():
            iscsiadm(*discovery_command(address), "-o", "new")
        with node_db_lock():
            require_private(record.parent.parent, 0o700)
            require_private(record.parent, 0o700)
            set_node(record, settings)
        print(f"Configured root-only discovery record for {address}:{PORT}.")

    optional = {"node.session.auth.username_in", "node.session.auth.password_in"}
    with node_db_lock():
        for node in node_records():
            require_private(node, 0o600)
            blank = {
                key.strip(): None
                for line in node.read_text().splitlines()
                for key, separator, value in (line.partition("="),)
                if separator and key.strip() in optional and not value.strip()
            }
            if blank:
                set_node(node, blank)
    print("Removed empty mutual-CHAP fields from the two project node records.")


def verify_client():
    records = node_records()
    before = [record.read_bytes() for record in records]
    active = {tuple(row) for row in sessions() if len(row) >= 4 and row[3] == TARGET}
    if len(active) != len(ENDPOINTS) or {row[2] for row in active} != ENDPOINTS:
        raise SystemExit("Expected both project sessions before rediscovery.")

    for address in ADDRESSES:
        result = iscsiadm(*discovery_command(address), "-I", "default", "-o", "nonpersistent", "--discover")
        expected = {f"{endpoint} {TARGET}" for endpoint in ENDPOINTS}
        if set(result.stdout.splitlines()) != expected or result.stderr:
            raise SystemExit(f"Unexpected discovery result through {address}:{PORT}.")
        print(f"Authenticated SendTargets through {address}:{PORT} returned:")
        print("\n".join(sorted(expected)))

    if iscsiadm("iscsiadm", "-m", "node").stderr:
        raise SystemExit("The node database still generates warnings.")
    if before != [record.read_bytes() for record in records]:
        raise SystemExit("Rediscovery changed the project node records.")
    if active != {tuple(row) for row in sessions() if len(row) >= 4 and row[3] == TARGET}:
        raise SystemExit("Project session IDs changed during rediscovery.")
    print("Node listing is warning-free. Rediscovery preserved node records and both session IDs.")


def main():
    actions = {
        "prepare-storage": prepare_storage,
        "configure-client": configure_client,
        "enable-storage": enable_storage,
        "verify-client": verify_client,
    }
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=actions)
    args = parser.parse_args()
    root_only()
    with locked_setup():
        try:
            actions[args.action]()
        except subprocess.CalledProcessError as error:
            raise SystemExit(f"{args.action} failed: iscsiadm exit {error.returncode}.") from None
        except Exception as error:
            raise SystemExit(f"{args.action} failed ({type(error).__name__}).") from None


if __name__ == "__main__":
    main()
