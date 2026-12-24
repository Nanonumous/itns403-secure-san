"""Live ITNS403 SAN dashboard. All data sources are read-only."""
import io
import json
import os
from pathlib import Path
import re

import pandas as pd
import streamlit as st

METRICS = Path(os.getenv("ITNS403_METRICS_DIR", "/var/lib/itns403/metrics"))
SECURITY = Path(os.getenv("ITNS403_SECURITY_LOG", "/var/log/itns403/security.log"))
EXPERIMENTS = Path(os.getenv("ITNS403_EXPERIMENTS_DIR", "/var/lib/itns403/experiments"))
PORTALS = {"10.10.10.10:3260": "Path A", "10.10.20.10:3260": "Path B"}
MAX_TAIL_BYTES = 512 * 1024
SECURITY_PATTERNS = (
    ("pfSense", re.compile(r"\bfilterlog(?:\[\d+\])?:", re.I)),
    ("nftables", re.compile(r"\bITNS403-DROP\b")),
    ("UFW", re.compile(r"\bUFW BLOCK\b")),
    ("Suricata", re.compile(r'\[\*\*\]\s+\[\d+:\d+:\d+\]|"event_type"\s*:\s*"alert"|\bsuricata.*\balert\b', re.I)),
    ("Target authentication", re.compile(
        r"\bCHAP\b.*(?:fail|mismatch|incorrect|not set|invalid|reject)|"
        r"(?:iSCSI|LIO).*?(?:auth(?:entication)? fail|login negotiation failed)|"
        r"initiator.*(?:not authorized|not allowed|ACL.*(?:fail|denied))",
        re.I,
    )),
)
CHAP_VALUE = re.compile(
    r'(?i)((?:chap[_ .-]?(?:password|secret)(?:_in|_mutual)?|'
    r'node\.session\.auth\.password(?:_in)?|CHAP_[IR])"?\s*[:=]\s*)'
    r'(?:"[^"]*"|\S+)'
)


def tail(stream, count):
    start = stream.tell()
    stream.seek(0, os.SEEK_END)
    end = stream.tell()
    offset = max(start, end - MAX_TAIL_BYTES)
    stream.seek(offset)
    if offset > start:
        stream.readline()
    raw = stream.read(max(0, end - stream.tell()))
    if not raw.endswith(b"\n"):
        raw = raw.rpartition(b"\n")[0]
    return raw.decode("utf-8", errors="replace").splitlines()[-count:]


def text_tail(path, count=3000):
    try:
        with path.open("rb") as stream:
            return tail(stream, count)
    except OSError:
        return []


def csv_tail(name):
    try:
        with (METRICS / name).open("rb") as stream:
            header = stream.readline().decode("utf-8")
            lines = tail(stream, 3600)
        csv_data = io.StringIO(header + "\n".join(lines))
        data = pd.read_csv(csv_data, on_bad_lines="skip")
        if "timestamp" in data:
            data["timestamp"] = pd.to_datetime(data["timestamp"], errors="coerce", utc=True, format="ISO8601")
            data = data.dropna(subset=["timestamp"])
        return data
    except (OSError, ValueError, pd.errors.ParserError):
        return pd.DataFrame()


def json_events():
    events = []
    for line in text_tail(METRICS / "events.jsonl", 200):
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(event, dict):
            events.append(event)
    return events[::-1]


def show_path_traffic():
    st.subheader("Traffic by SAN path")
    samples = csv_tail("path_io_stats.csv")
    required = {"timestamp", "portal", "status", "iops", "read_mb_s", "write_mb_s"}
    if samples.empty or not required <= set(samples.columns):
        st.info("Waiting for per-path counter samples.")
        return
    samples = samples[samples["portal"].isin(PORTALS)].copy()
    if not samples["status"].eq("sampled").any():
        st.info("Waiting for per-path counter samples.")
        return
    samples["path"] = samples["portal"].map(PORTALS)
    samples["mb_s"] = samples["read_mb_s"] + samples["write_mb_s"]
    for column, (label, values) in zip(st.columns(2), (("IOPS", "iops"), ("Throughput (MB/s)", "mb_s"))):
        column.caption(label)
        chart = samples.pivot_table(index="timestamp", columns="path", values=values, aggfunc="last")
        column.line_chart(chart)


def classified_security():
    try:
        with SECURITY.open("rb") as stream:
            lines = tail(stream, 1000)
    except OSError:
        return None
    rows = []
    for line in reversed(lines):
        for source, pattern in SECURITY_PATTERNS:
            if pattern.search(line):
                rows.append({"Source": source, "Log line": CHAP_VALUE.sub(r"\1********", line)})
                break
        if len(rows) >= 100:
            break
    return rows


def experiment_results():
    try:
        files = sorted(EXPERIMENTS.glob("*.json"), key=lambda item: item.stat().st_mtime, reverse=True)[:20]
    except OSError:
        return [], {}
    stats = []
    details = {}
    for path in files:
        if path.is_symlink() or not path.is_file():
            continue
        try:
            with path.open(encoding="utf-8") as stream:
                payload = json.loads(stream.read(2 * 1024 * 1024 + 1))
        except (OSError, ValueError):
            continue
        if not isinstance(payload, (dict, list)):
            continue
        details[path.name] = payload
        jobs = payload.get("jobs", []) if isinstance(payload, dict) else []
        if not isinstance(jobs, list):
            continue
        for job in jobs:
            if not isinstance(job, dict):
                continue
            for direction in ("read", "write"):
                result = job.get(direction)
                if not isinstance(result, dict) or not (result.get("total_ios") or job.get("error")):
                    continue
                latency = result.get("lat_ns")
                latency_ns = latency.get("mean") if isinstance(latency, dict) else None
                bandwidth = result.get("bw_bytes")
                stats.append({
                    "Result": path.name,
                    "Job": job.get("jobname"),
                    "Direction": direction,
                    "IOPS": result.get("iops"),
                    "MB/s": bandwidth / 1_000_000 if isinstance(bandwidth, (int, float)) else None,
                    "Mean latency (ms)": latency_ns / 1_000_000 if isinstance(latency_ns, (int, float)) else None,
                    "fio error code": job.get("error"),
                })
    return stats, details


st.set_page_config(page_title="ITNS403 SAN", layout="wide")
st.title("ITNS403 SAN monitoring")


@st.fragment(run_every="2s")
def live():
    paths = csv_tail("path_state.csv")
    io_stats = csv_tail("io_stats.csv")
    now = pd.Timestamp.now(tz="UTC")
    latest = pd.DataFrame()
    if {"timestamp", "portal", "health", "group_state"} <= set(paths.columns) and not paths.empty:
        observed = paths["timestamp"].iloc[-1]
        if pd.Timedelta(0) <= now - observed <= pd.Timedelta(seconds=5):
            latest = paths.loc[paths["timestamp"] == observed].set_index("portal")
        st.caption(f"Last path sample {observed:%Y-%m-%d %H:%M:%S} UTC")

    columns = st.columns(3)
    availability = "Unknown"
    if not latest.empty:
        if ((latest["health"] == "up") & (latest["group_state"] == "active")).any():
            availability = "Available"
        elif len(latest) == len(PORTALS) and latest["health"].eq("down").all():
            availability = "Unavailable"
    columns[0].metric("SAN path availability", availability)
    for column, (portal, label) in zip(columns[1:], PORTALS.items()):
        health = str(latest.at[portal, "health"]).capitalize() if portal in latest.index else "Unknown"
        column.metric(label, health)
    if not latest.empty:
        st.dataframe(latest.drop(columns="timestamp").fillna(""))

    st.subheader("Storage performance")
    if {"timestamp", "status", "iops", "read_mb_s", "write_mb_s", "avg_latency_ms"} <= set(io_stats.columns):
        samples = io_stats.set_index("timestamp").tail(1800)
    else:
        samples = pd.DataFrame()
    if samples.empty or not samples["status"].eq("sampled").any():
        st.info("Waiting for device-mapper counter samples.")
    else:
        current = samples.iloc[-1]
        fresh = (pd.Timedelta(0) <= now - samples.index[-1] <= pd.Timedelta(seconds=5)
                 and current["status"] == "sampled")
        metrics = (
            ("IOPS", {"iops": "IOPS"}),
            ("Throughput (MB/s)", {"read_mb_s": "Read", "write_mb_s": "Write"}),
            ("Average latency (ms)", {"avg_latency_ms": "Latency"}),
        )
        for column, (label, chart) in zip(st.columns(3), metrics):
            values = [f"{current[key]:.3f}" if fresh and pd.notna(current[key]) else "—" for key in chart]
            column.metric(label, " / ".join(values))
            column.line_chart(samples[list(chart)].rename(columns=chart))

    show_path_traffic()

    st.subheader("Failover and recovery")
    events = json_events()
    if events:
        st.dataframe(pd.DataFrame(events).fillna(""), hide_index=True)
    else:
        st.info("No path transitions recorded.")

    st.subheader("Security events")
    security = classified_security()
    if security is None:
        st.warning("The forwarded security log is unavailable.")
    elif security:
        st.dataframe(security, hide_index=True)
    else:
        st.info("No matching entries in the recent security log.")

    st.subheader("Experiment results")
    stats, details = experiment_results()
    if stats:
        st.dataframe(pd.DataFrame(stats), hide_index=True)
    if details:
        selected = st.selectbox("Result file", list(details))
        st.json(details[selected], expanded=False)
    else:
        st.info("No experiment JSON files available.")


live()
