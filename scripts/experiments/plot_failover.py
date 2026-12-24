#!/usr/bin/env python3
"""ITNS403: plot per-second dm-0 / per-path IOPS for failover experiments (from per_second.csv + summary.json)."""
import csv, json, sys, datetime as dt
from pathlib import Path
import matplotlib; matplotlib.use('Agg')
import matplotlib.pyplot as plt

def load(d):
    rows = list(csv.DictReader(open(d / 'per_second.csv')))
    s = json.load(open(d / 'summary.json'))
    t0 = dt.datetime.strptime(s['marks_utc']['fio_start'], '%H:%M:%S.%f')
    rel = lambda hms: (dt.datetime.strptime(hms, '%H:%M:%S.%f') - t0).total_seconds()
    x = [rel(r['utc']) for r in rows]
    return x, rows, s, rel

dirs = [Path(p) for p in sys.argv[1:-1]]; out = Path(sys.argv[-1])
fig, axes = plt.subplots(len(dirs), 1, figsize=(9, 3.1 * len(dirs)), sharex=True)
axes = axes if len(dirs) > 1 else [axes]
for ax, d in zip(axes, dirs):
    x, rows, s, rel = load(d)
    ax.plot(x, [float(r['sdb_iops']) for r in rows], color='#2a7ab0', lw=1.2, label='Path A (sdb, 10.10.10.0/24)')
    ax.plot(x, [float(r['sdc_iops']) for r in rows], color='#d9822b', lw=1.2, label='Path B (sdc, 10.10.20.0/24)')
    ax.plot(x, [float(r['dm0_iops']) for r in rows], color='#333333', lw=0.8, ls=':', label='multipath device (dm-0)')
    m = s['marks_utc']
    if 'path' in s['experiment']:
        ax.axvspan(rel(m['fail_cmd']), rel(m['restore_cmd']), color='#e05050', alpha=0.08, label='link down')
        f, t = s['io_interruption_utc']
        ax.axvspan(rel(f), rel(t), color='#e05050', alpha=0.25, label=f"I/O pause {s['io_interruption_s']} s")
    title = s['experiment'].replace('T6_', '').replace('_', ' ')
    ax.set_title(f"{title}  —  fio errors: {s['fio_error']}, integrity: {s['integrity_reference'].replace('INTEGRITY_REFERENCE_', '')}", fontsize=9, loc='left')
    ax.set_ylabel('IOPS (4k randwrite)'); ax.set_xlim(0, 125); ax.set_ylim(bottom=0); ax.grid(alpha=0.25)
    ax.legend(fontsize=7, loc='upper right', ncol=2)
axes[-1].set_xlabel('seconds since workload start')
fig.tight_layout(); fig.savefig(out, dpi=140); print(out)
