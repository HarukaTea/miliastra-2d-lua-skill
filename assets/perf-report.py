#!/usr/bin/env python3
"""校验与对比带来源标记的 Lua 性能采样 JSON（均值 / P95 / 峰值与复访资源增量）。"""
import argparse
import json
import math
from pathlib import Path

MILESTONES = ('first_visible', 'home_interactive', 'resources_ready', 'level_playable')
COUNTERS = ('controls', 'listeners', 'audio_instances')


def number(n):
    return type(n) in (int, float) and math.isfinite(n) and n >= 0


def summarize(d):
    if not isinstance(d, dict):
        raise ValueError('samples must be an object')
    for key in ('artifact_sha256', 'evidence', 'device', 'canvas', 'settings', 'scenario', 'clock', 'frame_metric'):
        if not isinstance(d.get(key), str) or not d[key].strip():
            raise ValueError('missing provenance: ' + key)
    if len(d['artifact_sha256']) != 64 or any(c not in '0123456789abcdefABCDEF' for c in d['artifact_sha256']):
        raise ValueError('invalid artifact hash')
    if d['evidence'] not in ('offline_mock', 'native_trial', 'published'):
        raise ValueError('invalid evidence scope')
    if d['frame_metric'] not in ('host_dt_ms', 'lua_cpu_ms', 'presented_frame_ms'):
        raise ValueError('label the measured frame metric')
    for key in ('milestones_ms', 'frames_ms', 'resources'):
        if key not in d:
            raise ValueError('missing field: ' + key)
    milestones = {} if d['milestones_ms'] == [] else d['milestones_ms']
    if not isinstance(milestones, dict):
        raise ValueError('milestones must be an object')
    if any(k not in MILESTONES or not number(v) for k, v in milestones.items()):
        raise ValueError('invalid milestone sample')
    frames = d['frames_ms']
    if not isinstance(frames, list) or not frames or len(frames) > 100000 or any(not number(v) for v in frames):
        raise ValueError('invalid bounded frame samples')
    snapshots = d['resources']
    if not isinstance(snapshots, list) or len(snapshots) > 1024:
        raise ValueError('invalid resource snapshots')
    missing_counters = []
    for index, row in enumerate(snapshots):
        if not isinstance(row, dict) or not isinstance(row.get('stage'), str) or not row['stage'] or any(k not in COUNTERS + ('stage',) for k in row):
            raise ValueError('invalid snapshot label/counter')
        missing = [k for k in COUNTERS if k not in row]
        if missing:
            missing_counters.append({'snapshot': index, 'stage': row['stage'], 'counters': missing})
        if any(type(row[k]) is not int or row[k] < 0 for k in COUNTERS if k in row):
            raise ValueError('invalid resource count')
    ordered = sorted(frames)
    stats = {'samples': len(frames), 'mean_ms': sum(frames) / len(frames),
             'p95_ms': ordered[max(0, math.ceil(.95 * len(frames)) - 1)], 'max_ms': max(frames)}
    repeated = {}
    for row in snapshots:
        repeated.setdefault(row['stage'], []).append(row)
    growth = []
    unpaired_stages = [label for label, rows in repeated.items() if len(rows) < 2]
    missing_revisit = []
    for label, rows in repeated.items():
        if len(rows) > 1:
            available = [k for k in COUNTERS if all(k in row for row in rows)]
            if len(available) != len(COUNTERS):
                missing_revisit.append({'stage': label, 'counters': [k for k in COUNTERS if k not in available]})
            growth.append({'stage': label, 'visits': len(rows),
                           'last_minus_first': {k: rows[-1][k] - rows[0][k] for k in available}})
    dropped = d.get('dropped_snapshots', 0)
    if type(dropped) is not int or dropped < 0:
        raise ValueError('invalid dropped snapshot count')
    return {'evidence': d['evidence'], 'frame_metric': d['frame_metric'], 'milestones_ms': milestones,
            'frame_window': d.get('frame_window', 'caller_supplied_sample_window'), 'dropped_snapshots': dropped,
            'missing_milestones': [k for k in MILESTONES if k not in milestones],
            'frame_stats': stats, 'revisit_resource_deltas': growth,
            'resource_samples_present': bool(snapshots),
            'uncompared_resource_stages': unpaired_stages,
            'missing_resource_counters': missing_counters,
            'missing_revisit_counters': missing_revisit,
            'resource_comparison_available': any(x['last_minus_first'] for x in growth),
            'resource_coverage_complete': bool(growth) and not unpaired_stages and not missing_counters and dropped == 0,
            'scope': 'Supplied samples only; resource delta is a lead, not proof of a leak. host_dt and Lua CPU are not presented FPS.'}


def compare(before, after):
    a, b = summarize(before), summarize(after)
    keys = ('evidence', 'device', 'canvas', 'settings', 'scenario', 'clock', 'frame_metric')
    mismatch = [k for k in keys if before[k] != after[k]]
    frames, resources = {}, {}
    if not mismatch:
        frames = {k: b['frame_stats'][k] - a['frame_stats'][k] for k in ('mean_ms', 'p95_ms', 'max_ms')}
        previous = {row['stage']: row['last_minus_first'] for row in a['revisit_resource_deltas']}
        for row in b['revisit_resource_deltas']:
            stage, current = row['stage'], row['last_minus_first']
            if stage in previous:
                diff = {k: current[k] - previous[stage][k] for k in COUNTERS if k in current and k in previous[stage]}
                if diff:
                    resources[stage] = diff
    return {'frame_stats_delta_ms': frames, 'revisit_resource_delta_diff': resources, 'comparable': not mismatch, 'mismatched_provenance': mismatch, 'before': a, 'after': b,
            'milestone_delta_ms': {k: b['milestones_ms'][k] - a['milestones_ms'][k]
                                   for k in MILESTONES if not mismatch and k in a['milestones_ms'] and k in b['milestones_ms']}}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('samples', type=Path, help='本次导出的性能采样 JSON 文件')
    p.add_argument('--baseline', type=Path, help='可选：改动前的基线采样 JSON（同设备同场景才可对比）')
    a = p.parse_args()
    try:
        data = json.loads(a.samples.read_text(encoding='utf-8-sig'))
        result = compare(json.loads(a.baseline.read_text(encoding='utf-8-sig')), data) if a.baseline else summarize(data)
        print(json.dumps(result, ensure_ascii=False, indent=2))
        return 1 if result.get('comparable') is False else 0
    except (OSError, ValueError, KeyError, TypeError) as e:
        print(json.dumps({'error': str(e)}, ensure_ascii=False))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
