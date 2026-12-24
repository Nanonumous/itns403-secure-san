#!/usr/bin/python3
"""Discover the approved LIO target and configure its two persistent CHAP nodes."""
import argparse
from contextlib import contextmanager
import os
import re
import subprocess
import sys
import time
from pathlib import Path

from common import (
    ADDRESSES, CHAP, CLIENT, PORT, TARGET, atomic_write, locked_setup,
    read_chap, require_private, root_only, run, store_chap,
)

ISCSI = Path("/etc/iscsi")
INITIATOR = ISCSI / "initiatorname.iscsi"
NODES = ISCSI / "nodes"
DB_LOCK = Path("/run/lock/iscsi")
ENDPOINTS = {f"{address}:{PORT},1" for address in ADDRESSES}


def sessions():
    result = subprocess.run(
        ["iscsiadm", "-m", "session"], capture_output=True, text=True, check=False
    )
    if result.returncode not in (0, 21):
        raise SystemExit("Unable to read open-iscsi sessions.")
    return [line.split() for line in result.stdout.splitlines() if line.strip()]


def set_initiator(active):
    current = INITIATOR.read_text()
    names = re.findall(r"^InitiatorName=(\S+)", current, flags=re.MULTILINE)
    if names == [CLIENT]:
        return
    if active or (NODES.exists() and any(NODES.iterdir())):
        raise SystemExit("Existing iSCSI use. Review before changing the initiator IQN.")
    daemon = subprocess.run(["systemctl", "is-active", "--quiet", "iscsid.service"])
    if daemon.returncode not in (0, 3):
        raise SystemExit("Unable to determine iscsid service state.")
    if daemon.returncode == 0:
        raise SystemExit("Stop the unused iscsid.service before provisioning a new IQN.")
    updated = re.sub(r"^InitiatorName=.*\n?", "", current, flags=re.MULTILINE)
    atomic_write(INITIATOR, f"{updated.rstrip()}\nInitiatorName={CLIENT}\n".encode(), 0o644)


@contextmanager
def node_db_lock():
    # Noble open-iscsi takes this same hard-link lock before touching its node records.
    DB_LOCK.mkdir(mode=0o700, exist_ok=True)
    lock = DB_LOCK / "lock"
    writer = DB_LOCK / "lock.write"
    lock.touch(mode=0o600, exist_ok=True)
    deadline = time.monotonic() + 5
    while True:
        try:
            os.link(lock, writer)
            break
        except FileExistsError:
            if time.monotonic() >= deadline:
                raise SystemExit("open-iscsi node database is busy.")
            time.sleep(0.05)
    try:
        yield
    finally:
        writer.unlink()


def set_node(record, settings):
    require_private(record, 0o600)
    if not record.is_file():
        raise SystemExit("Expected a regular open-iscsi node record.")
    old = record.read_text()
    kept = [
        line for line in old.splitlines()
        if line.partition("=")[0].strip() not in settings
    ]
    # Keep open-iscsi's BEGIN/END RECORD markers in place.
    end = kept.pop() if kept and kept[-1] == "# END RECORD" else None
    kept.extend(f"{key} = {value}" for key, value in settings.items() if value is not None)
    if end:
        kept.append(end)
    new = "\n".join(kept) + "\n"
    if old != new:
        atomic_write(record, new.encode())


def configure():
    username, password = read_chap()
    active = sessions()
    logged_in = {row[2] for row in active if len(row) >= 4 and row[3] == TARGET}
    if logged_in - ENDPOINTS:
        raise SystemExit("Unexpected live session for the project target.")
    set_initiator(active)

    target_dir = NODES / TARGET
    names = {f"{address},{PORT},1" for address in ADDRESSES}
    if target_dir.exists():
        for item in target_dir.iterdir():
            if item.name not in names or not item.is_dir() or item.is_symlink():
                raise SystemExit("Unexpected node record for the project target.")
            if {child.name for child in item.iterdir()} - {"default"}:
                raise SystemExit("Unexpected iSCSI interface for the project target.")

    settings = {
        "node.session.auth.authmethod": "CHAP",
        "node.session.auth.username": username,
        "node.session.auth.password": password,
        "node.session.auth.username_in": None,
        "node.session.auth.password_in": None,
        "node.session.timeo.replacement_timeout": "10",
        "node.conn[0].timeo.noop_out_interval": "5",
        "node.conn[0].timeo.noop_out_timeout": "5",
        "node.startup": "automatic",
    }
    run("systemctl", "start", "iscsid.service")
    for address in ADDRESSES:
        portal = f"{address}:{PORT},1"
        node = ("iscsiadm", "-m", "node", "-T", TARGET, "-p", portal, "-I", "default")
        record = target_dir / f"{address},{PORT},1" / "default"
        if not record.exists():
            discovered = run(
                "iscsiadm", "-m", "discoverydb", "-t", "sendtargets",
                "-p", f"{address}:{PORT}", "-I", "default", "-o", "nonpersistent", "--discover",
            )
            portals = {
                line.split()[0] for line in discovered.splitlines()
                if line.split()[1:] == [TARGET]
            }
            if portals != ENDPOINTS:
                raise SystemExit(f"Unexpected SendTargets result through {address}.")
            run(*node, "--op", "new")
        with node_db_lock():
            set_node(record, settings)
        if portal not in logged_in:
            result = subprocess.run([*node, "--login"], capture_output=True, check=False)
            if result.returncode not in (0, 15):
                raise SystemExit(f"Login failed through {address} (exit {result.returncode}).")
    run("systemctl", "enable", "open-iscsi.service")
    if {row[2] for row in sessions() if len(row) >= 4 and row[3] == TARGET} != ENDPOINTS:
        raise SystemExit("Expected both authorized sessions after login.")
    print("Both iSCSI sessions are logged in. Automatic login is enabled.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--dry-run", action="store_true")
    mode.add_argument("--apply", action="store_true")
    mode.add_argument("--import-chap", action="store_true", help="Read CHAP from a pipe.")
    args = parser.parse_args()
    if args.dry_run:
        print(f"Plan: configure {CLIENT}, discover and connect to {TARGET} "
              f"through {', '.join(ADDRESSES)}:{PORT} with CHAP from {CHAP}.")
        return
    root_only()
    with locked_setup():
        if args.import_chap:
            if sys.stdin.isatty():
                raise SystemExit("CHAP import requires a pipe.")
            store_chap(sys.stdin.buffer.read(256))
            print("CHAP file installed.")
        else:
            try:
                configure()
            except (OSError, ValueError, subprocess.SubprocessError) as error:
                raise SystemExit(f"Client setup failed ({type(error).__name__}).") from None


if __name__ == "__main__":
    main()
