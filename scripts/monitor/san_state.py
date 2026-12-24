"""Read the two project iSCSI sessions and their device-mapper path states."""
import re
import subprocess
from pathlib import Path

TARGET = "iqn.2026-12.local.itns403:storage.lun0"
PORTALS = ("10.10.10.10:3260", "10.10.20.10:3260")
MAPPER = Path("/dev/mapper/san_lun0")
SYS = Path("/sys/class")
SESSION = re.compile(r"^tcp:\s+\[(\d+)\]\s+(\S+),\d+\s+(\S+)")
MAP = re.compile(r"^san_lun0\s+\((\S+)\)\s+(dm-\d+)\b", re.MULTILINE)
PATH = re.compile(r"\b(\d+:\d+:\d+:\d+)\s+(sd\w+)\s+\d+:\d+\s+(\S+)\s+(\S+)\s+(\S+)")
GROUP = re.compile(r"\bstatus=(\w+)")
HEALTHY = ("active", "ready", "running")


def command(args, timeout):
    try:
        return subprocess.run(args, capture_output=True, text=True, timeout=timeout, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return None


def session_devices(session):
    return {
        device.name: hctl.name
        for hctl in (session / "device").glob("target*/*:*:*:*")
        for device in (hctl / "block").glob("sd*")
        if (device / "dev").exists()
    }


def read_session_state():
    """Read established kernel sessions without waiting for iscsiadm."""
    sessions = {}
    try:
        for conn in (SYS / "iscsi_connection").iterdir():
            match = re.fullmatch(r"connection(\d+):0", conn.name)
            if match is None:
                continue
            sid = match[1]
            session = SYS / "iscsi_session" / f"session{sid}"
            if (session / "targetname").read_text().strip() != TARGET:
                continue
            address = (conn / "persistent_address").read_text().strip()
            port = (conn / "persistent_port").read_text().strip()
            portal = f"{address}:{port}"
            if portal in sessions:
                return None
            sessions[portal] = {
                "sid": sid,
                "state": (session / "state").read_text().strip(),
                "devices": session_devices(session),
            }
    except OSError:
        return None
    return sessions


def read_sessions(timeout=0.85):
    result = command(["iscsiadm", "-m", "session"], timeout)
    if result is None or result.returncode not in (0, 21):
        return None
    sessions = {}
    for line in result.stdout.splitlines():
        match = SESSION.match(line)
        if match is None or match[3] != TARGET:
            continue
        sid, portal, _ = match.groups()
        session = SYS / "iscsi_session" / f"session{sid}"
        try:
            state = (session / "state").read_text().strip()
        except OSError:
            state = "unknown"
        paths = session_devices(session)
        if portal in sessions:
            return None  # Duplicate sessions make path attribution ambiguous.
        sessions[portal] = {"sid": sid, "state": state, "devices": paths}
    return sessions


def read_map(timeout=0.85):
    # Read the daemon's cached topology without asking multipath to probe devices.
    result = command(["multipathd", "show", "maps", "topology"], timeout)
    if result is None or result.returncode:
        return None
    mapping = parse_map(result.stdout)
    if mapping is None and not MAPPER.exists() and not result.stderr.strip():
        return {}
    return mapping


def parse_map(topology):
    header = MAP.search(topology)
    if header is None:
        return None
    wwid, dm = header.groups()
    paths = {}
    group = "unknown"
    # A daemon fallback may return other maps. Stop at the next map header.
    for line in topology[header.end():].splitlines()[1:]:
        if re.match(r"^\S.*\bdm-\d+\b", line):
            break
        status = GROUP.search(line)
        if status:
            group = status[1]
        match = PATH.search(line)
        if match:
            hctl, device, *states = match.groups()
            paths[device] = {"hctl": hctl, "states": tuple(states), "group": group}
    return {"wwid": wwid, "dm": dm, "paths": paths}


def path_status(sessions, mapping):
    for portal in PORTALS:
        session = sessions.get(portal, {}) if sessions is not None else {}
        devices = session.get("devices", {})
        observed = [
            (device, path) for device, path in (mapping or {}).get("paths", {}).items()
            if devices.get(device) == path["hctl"]
        ]
        device, path = observed[0] if len(observed) == 1 else ("", {})
        session_state = session.get("state", "unknown" if sessions is None else "absent")
        states = path.get("states", ("", "", ""))
        if sessions is None or mapping is None or session_state == "unknown" or len(observed) > 1:
            health = "unknown"
        elif session_state == "LOGGED_IN" and states == HEALTHY:
            health = "up"
        else:
            health = "down"
        yield {
            "portal": portal,
            "session_state": session_state,
            "device": device,
            "dm_state": states[0],
            "checker_state": states[1],
            "device_state": states[2],
            "group_state": path.get("group", ""),
            "health": health,
        }
