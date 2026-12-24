"""Shared configuration for the ITNS403 target and initiator."""
import os
import re
import stat
import subprocess
import tempfile
from pathlib import Path

TARGET = "iqn.2026-12.local.itns403:storage.lun0"
CLIENT = "iqn.2026-12.local.itns403:client01"
ADDRESSES = ("10.10.10.10", "10.10.20.10")
PORT = 3260
CHAP = Path("/root/itns403/chap.env")
USERNAME = "itns403-client01"
DISCOVERY_USERNAME = "itns403-discovery"


def root_only():
    if os.geteuid():
        raise SystemExit("Run apply mode as root.")
    os.umask(0o077)


def atomic_write(path, data, mode=0o600):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as output:
        temporary = Path(output.name)
        try:
            os.fchmod(output.fileno(), mode)
            output.write(data)
            output.flush()
            os.fsync(output.fileno())
            os.replace(temporary, path)
        finally:
            temporary.unlink(missing_ok=True)


def parse_chap(data):
    match = re.fullmatch(
        rb"CHAP_USER=itns403-client01\nCHAP_SECRET=([0-9a-f]{32})\n"
        rb"(?:DISCOVERY_CHAP_USER=itns403-discovery\nDISCOVERY_CHAP_SECRET=([0-9a-f]{32})\n)?",
        data,
    )
    if match is None or match[1] == match[2]:
        raise SystemExit("Invalid CHAP file format.")
    return match[1].decode("ascii"), match[2].decode("ascii") if match[2] else None


def require_private(path, mode):
    info = path.lstat()
    if info.st_uid or stat.S_IMODE(info.st_mode) != mode or path.is_symlink():
        raise SystemExit(f"Expected a root-owned {mode:o} path at {path}.")


def read_chap_data():
    require_private(CHAP.parent, 0o700)
    require_private(CHAP, 0o600)
    if not CHAP.is_file():
        raise SystemExit("CHAP file must be a regular file.")
    return CHAP.read_bytes()


def read_chap():
    password, _ = parse_chap(read_chap_data())
    return USERNAME, password


def read_discovery_chap():
    _, password = parse_chap(read_chap_data())
    if password is None:
        raise SystemExit("Discovery CHAP credentials have not been prepared.")
    return DISCOVERY_USERNAME, password


def store_chap(data):
    session_password, discovery_password = parse_chap(data)
    CHAP.parent.mkdir(mode=0o700, exist_ok=True)
    require_private(CHAP.parent, 0o700)
    if os.path.lexists(CHAP):
        old_session, old_discovery = parse_chap(read_chap_data())
        if old_session != session_password or (
                old_discovery and discovery_password and old_discovery != discovery_password):
            raise SystemExit("Existing CHAP differs. Rotation requires a separate procedure.")
        if old_discovery is None and discovery_password is not None:
            atomic_write(CHAP, data)
    else:
        atomic_write(CHAP, data)


def locked_setup():
    import fcntl

    lock = open("/run/lock/itns403-iscsi.lock", "a", encoding="ascii")
    fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    return lock


def run(*command):
    return subprocess.run(command, check=True, text=True, stdout=subprocess.PIPE).stdout
