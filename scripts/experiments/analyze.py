#!/usr/bin/env python3
"""ITNS403: analyse one failover experiment directory (evidence/metrics/T6_*).
Inputs : disk.csv / paths.csv (sampler.sh), fio.json, timeline.txt, client_kernel.log, integrity.txt
Outputs: summary.json, per_second.csv, summary.txt (printed)."""
import csv, json, re, sys, datetime as dt
from pathlib import Path

D = Path(sys.argv[1])
utc = lambda e: dt.datetime.fromtimestamp(e, dt.timezone.utc)
fmt = lambda e: utc(e).strftime('%H:%M:%S.%f')[:-3]

# ---- per-second rates from /sys/block counters
rows = {}
for r in csv.DictReader(open(D / 'disk.csv')):
    rows.setdefault(r['dev'], []).append(r)
series = {}
for dev, rs in rows.items():
    out = []
    for a, b in zip(rs, rs[1:]):
        dt_s = float(b['epoch']) - float(a['epoch'])
        if dt_s <= 0:
            continue
        g = lambda k: int(b[k]) - int(a[k])
        out.append({'t': float(b['epoch']), 'iops': (g('reads') + g('writes')) / dt_s,
                    'w_iops': g('writes') / dt_s, 'mb_s': (g('rsect') + g('wsect')) * 512 / 1e6 / dt_s,
                    'inflight': int(b['inflight'])})
    series[dev] = out

# ---- timeline marks
marks = {}
for line in open(D / 'timeline.txt'):
    ts, msg = line.split(' ', 1)
    e = dt.datetime.strptime(ts, '%Y-%m-%dT%H:%M:%S.%fZ').replace(tzinfo=dt.timezone.utc).timestamp()
    for key, pat in (('fio_start', 'fio started'), ('fail_cmd', 'FAIL: '), ('fail_done', 'FAIL done'),
                     ('restore_cmd', 'RESTORE: '), ('restore_done', 'RESTORE done'), ('fio_end', 'fio finished')):
        if msg.startswith(pat) and key not in marks:
            marks[key] = e

dm = series['dm-0']
run = [s for s in dm if marks['fio_start'] + 2 <= s['t'] <= marks['fio_start'] + 2 + json.load(open(D / 'fio.json'))['jobs'][0]['job_runtime'] / 1000 - 3]

# ---- longest zero-I/O stretch after the failure command (application-visible interruption)
best, cur = (0, None, None), None
for s in run:
    if s['t'] < marks['fail_cmd'] - 1:
        continue
    if s['iops'] < 1:
        cur = cur or s['t'] - 1
        if s['t'] - cur > best[0]:
            best = (s['t'] - cur, cur, s['t'])
    else:
        cur = None
stall_s, stall_from, stall_to = best

def avg(lst, key):
    return round(sum(x[key] for x in lst) / len(lst), 1) if lst else None

pre = [s for s in run if s['t'] < marks['fail_cmd']]
during = [s for s in run if marks['fail_done'] + 15 <= s['t'] < marks['restore_cmd']]  # steady state on surviving path
post = [s for s in run if s['t'] >= marks['restore_done'] + 10]

# ---- which path carried the I/O in each phase
def share(phase):
    lo, hi = phase
    res = {}
    for dev in ('sdb', 'sdc'):
        res[dev] = avg([s for s in series.get(dev, []) if lo <= s['t'] < hi], 'iops')
    return res

# ---- kernel events
kev = []
for line in open(D / 'client_kernel.log', errors='replace'):
    if re.search(r'ping timeout|conn error|Failing path|Reinstating path|I/O error|session recovery timed out', line):
        kev.append(line.strip()[:170])

fio = json.load(open(D / 'fio.json'))['jobs'][0]
w = fio['write']
summary = {
    'experiment': D.name,
    'fio_error': fio['error'],
    'fio_runtime_s': round(fio['job_runtime'] / 1000, 1),
    'fio_write_iops_avg': round(w['iops'], 1),
    'fio_write_bw_MBps': round(w['bw'] / 1024, 2),
    'fio_write_clat_mean_ms': round(w['clat_ns']['mean'] / 1e6, 2),
    'fio_write_clat_p99_ms': round(w['clat_ns']['percentile'].get('99.000000', 0) / 1e6, 1),
    'fio_write_clat_max_ms': round(w['clat_ns']['max'] / 1e6, 1),
    'fio_verify_read_ios': fio['read']['total_ios'],
    'integrity_reference': (D / 'integrity.txt').read_text().strip() if (D / 'integrity.txt').exists() else None,
    'marks_utc': {k: fmt(v) for k, v in marks.items()},
    'io_interruption_s': round(stall_s, 1),
    'io_interruption_utc': [fmt(stall_from), fmt(stall_to)] if stall_from else None,
    'dm_iops_before': avg(pre, 'iops'), 'dm_iops_single_path': avg(during, 'iops'), 'dm_iops_after_restore': avg(post, 'iops'),
    'dm_MBps_before': avg(pre, 'mb_s'), 'dm_MBps_single_path': avg(during, 'mb_s'), 'dm_MBps_after_restore': avg(post, 'mb_s'),
    'path_iops_before': share((marks['fio_start'], marks['fail_cmd'])),
    'path_iops_single_path': share((marks['fail_done'] + 15, marks['restore_cmd'])),
    'path_iops_after_restore': share((marks['restore_done'] + 10, marks['fio_end'])),
    'kernel_events': kev,
}
json.dump(summary, open(D / 'summary.json', 'w'), indent=2)
with open(D / 'per_second.csv', 'w', newline='') as f:
    wr = csv.writer(f); wr.writerow(['utc', 'dm0_iops', 'dm0_MBps', 'sdb_iops', 'sdc_iops'])
    idx = {dev: {round(s['t']): s for s in series.get(dev, [])} for dev in ('sdb', 'sdc')}
    for s in dm:
        k = round(s['t'])
        wr.writerow([fmt(s['t']), round(s['iops'], 1), round(s['mb_s'], 2),
                     round(idx['sdb'].get(k, {}).get('iops', 0), 1), round(idx['sdc'].get(k, {}).get('iops', 0), 1)])
print(json.dumps(summary, indent=1))
