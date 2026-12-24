#!/usr/bin/python3
"""Sample SAN disk statistics and iSCSI/multipath health once per second."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
from datetime import datetime, timezone
import fcntl
import json
from pathlib import Path
import subprocess
import time

from san_state import HEALTHY, MAPPER, PORTALS, SYS, parse_map, read_session_state

METRICS = ("timestamp", "device", "status", "iops", "read_mb_s", "write_mb_s", "avg_latency_ms")
PATH_METRICS = ("portal", *METRICS)
PATH_FIELDS = (
    "timestamp", "portal", "session_state", "device", "dm_state", "checker_state",
    "device_state", "group_state", "health",
)


def utc_now():
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def block_counters(device):
    sys_device = SYS / "block" / device
    try:
        identity = (sys_device / "diskseq").read_text().strip()
        fields = tuple(map(int, (sys_device / "stat").read_text().split()))
        if len(fields) < 8 or identity != (sys_device / "diskseq").read_text().strip():
            return None
        return time.monotonic(), device, identity, fields
    except (OSError, ValueError):
        return None


def map_counters():
    dm = MAPPER.resolve().name
    if not dm.startswith("dm-"):
        return None
    sys_device = SYS / "block" / dm / "dm"
    try:
        if ((sys_device / "name").read_text().strip() != MAPPER.name or
                not (sys_device / "uuid").read_text().startswith("mpath-")):
            return None
    except OSError:
        return None
    return block_counters(dm)


def disk_row(previous, current, missing="no_map"):
    if current is None:
        return {"status": missing}
    clock, device, identity, fields = current
    initial = {"device": device, "status": "baseline"}
    if previous is None or previous[1:3] != (device, identity):
        return initial
    seconds = clock - previous[0]
    reads, read_sectors, read_ms, writes, write_sectors, write_ms = (
        fields[i] - previous[3][i] for i in (0, 2, 3, 4, 6, 7)
    )
    if seconds <= 0 or min(reads, read_sectors, writes, write_sectors) < 0:
        return initial
    completed = reads + writes
    # A reset or wrap in latency counters does not invalidate completion or sector deltas.
    latency = round((read_ms + write_ms) / completed, 3) if completed and min(read_ms, write_ms) >= 0 else ""
    return {
        "device": device,
        "status": "sampled",
        "iops": round(completed / seconds, 3),
        "read_mb_s": round(read_sectors * 512 / seconds / 1_000_000, 6),
        "write_mb_s": round(write_sectors * 512 / seconds / 1_000_000, 6),
        "avg_latency_ms": latency,
    }


def write_rows(file, fields, rows):
    with file.open("a", newline="", encoding="utf-8") as stream:
        writer = csv.DictWriter(stream, fieldnames=fields)
        if stream.tell() == 0:
            writer.writeheader()
        writer.writerows(rows)


class Transitions:
    def __init__(self):
        self.paths = {}
        self.active = None
        self.available = None

    def observe(self, rows):
        for row in rows:
            portal, health = row["portal"], row["health"]
            if health == "unknown":
                continue
            previous = self.paths.get(portal)
            self.paths[portal] = health
            if previous is not None and previous != health:
                yield {"event": f"path_{health}", "portal": portal}

        healthy = [row for row in rows if row["health"] == "up"]
        active = [row["portal"] for row in healthy if row["group_state"] == "active"]
        if len(active) == 1:
            portal = active[0]
            if self.active is not None and self.active != portal:
                yield {"event": "failover", "from_portal": self.active, "to_portal": portal}
            self.active = portal

        if active:
            available = True
        elif healthy or any(row["health"] == "unknown" for row in rows):
            return
        else:
            available = False
        if self.available is not None and self.available != available:
            yield {"event": "availability_restored" if available else "availability_lost"}
        self.available = available


def lun_device(session):
    devices = [device for device, hctl in session.get("devices", {}).items() if hctl.endswith(":0")]
    return devices[0] if len(devices) == 1 else ""


def daemon_query(*args):
    try:
        result = subprocess.run(["multipathd", *args], capture_output=True, text=True, timeout=0.75)
    except subprocess.TimeoutExpired:
        return "", "timeout"
    except OSError:
        return "", "query_error"
    if result.returncode or result.stderr:
        return "", "query_error"
    return result.stdout, ""


def sample_paths():
    raw, path_error = daemon_query("show", "paths", "raw", "format", "%d %t %T %o")
    topology, group_error = daemon_query("show", "map", MAPPER.name, "topology")
    groups = (parse_map(topology) or {}).get("paths", {})
    states = {}
    for line in raw.splitlines():
        parts = line.split()
        if len(parts) == 4:
            device, dm_state, checker, device_state = parts
            states[device] = dm_state, checker, device_state
    sessions = read_session_state()
    rows = []
    for portal in PORTALS:
        session = (sessions or {}).get(portal, {})
        session_state = session.get("state", "unknown" if sessions is None else "absent")
        device = lun_device(session)
        dm_state, checker, daemon_device_state = states.get(device, ("", path_error or "unobserved", ""))
        device_state = daemon_device_state
        if device:
            try:
                device_state = (SYS / "block" / device / "device/state").read_text().strip()
            except OSError:
                pass
        group = groups.get(device, {})
        if group.get("hctl") != session.get("devices", {}).get(device):
            group = {}
        if session_state == "unknown" or (session_state == "LOGGED_IN" and not device):
            health = "unknown"
        elif session_state != "LOGGED_IN" or (device_state and device_state != "running"):
            health = "down"
        elif path_error or not dm_state:
            health = "unknown"
        else:
            health = "up" if (dm_state, checker, device_state) == HEALTHY else "down"
        rows.append({
            "portal": portal, "session_state": session_state, "device": device,
            "dm_state": dm_state, "checker_state": checker, "device_state": device_state,
            "group_state": group.get("group", group_error or ""), "health": health,
        })
    return utc_now(), rows


def write_paths(directory, changes, sample):
    timestamp, rows = sample
    write_rows(directory / "path_state.csv", PATH_FIELDS,
               [{"timestamp": timestamp, **row} for row in rows])
    events = list(changes.observe(rows))
    if events:
        with (directory / "events.jsonl").open("a", encoding="utf-8") as stream:
            for event in events:
                stream.write(json.dumps({"timestamp": timestamp, **event}) + "\n")


def collect(directory, once):
    previous = None
    previous_paths = {}
    changes = Transitions()
    deadline = time.monotonic()
    with ThreadPoolExecutor(max_workers=1) as executor:
        pending = None
        while True:
            timestamp = utc_now()
            current = map_counters()
            write_rows(directory / "io_stats.csv", METRICS,
                       [{"timestamp": timestamp, **disk_row(previous, current)}])
            previous = current
            # Read kernel session sysfs here so path counters never depend on multipathd.
            sessions = read_session_state() or {}
            path_rows = []
            for portal in PORTALS:
                device = lun_device(sessions.get(portal, {}))
                counters = block_counters(device) if device else None
                path_rows.append({"timestamp": timestamp, "portal": portal, "device": device,
                                  **disk_row(previous_paths.get(portal), counters, missing="no_path")})
                previous_paths[portal] = counters
            write_rows(directory / "path_io_stats.csv", PATH_METRICS, path_rows)
            if once:
                write_paths(directory, changes, sample_paths())
                return
            if pending is not None and pending.done():
                write_paths(directory, changes, pending.result())
                pending = None
            if pending is None:
                pending = executor.submit(sample_paths)
            deadline = max(deadline + 1, time.monotonic())
            time.sleep(max(0, deadline - time.monotonic()))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-dir", type=Path, default=Path("/var/lib/itns403/metrics"))
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--once", action="store_true", help="Capture one sample and exit.")
    mode.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()
    if args.dry_run:
        print(f"Plan: sample {MAPPER} and both iSCSI paths into {args.output_dir} every second.")
        return
    args.output_dir.mkdir(parents=True, exist_ok=True)
    with (args.output_dir / ".collector.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        collect(args.output_dir, args.once)


if __name__ == "__main__":
    main()
