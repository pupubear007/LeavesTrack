"""
timecourse.py - per-leaf disease progress over the time points, and summaries per genotype.

Input: one row per leaf and time point (engine.leaf_rows), with sample_id, host, genotype, isolate, treatment,
hours (nominal, from the folder name), hpi (hours after inoculation from photo time - inoculation time, if both
are known), leaf_area_cm2, lesion_area_cm2, pct_diseased, pct_chlorotic, lesion_radius_mm / lesion_radius_eq_mm.
Time is in days after inoculation (dpi): from the photo times when every time point of the leaf has one, else
from the folder names.

Per leaf:
  lesion area, % diseased and radius at each time point (wide);
  growth between consecutive time points: lesion area (cm2/day) and radius (mm/day);
  overall rates: least-squares slope of lesion area and of radius against time;
  AUDPC (trapezoids) of % diseased (%-days), of lesion area as % of the first time point's leaf area, and of
  lesion area (cm2-days), over the time points the leaf has;
  checks: missing time points, leaf area changing > 25 % between time points (leaf swapped or moved?).
Per genotype (x isolate x treatment): n leaves, mean, SD and SE of AUDPC, final % diseased and the rates.
"""
import math
from collections import defaultdict


def num(x):
    try:
        v = float(x)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def audpc(ts, ys):
    """Area under the disease progress curve by trapezoids; None with fewer than two points."""
    pts = sorted((t, y) for t, y in zip(ts, ys) if t is not None and y is not None)
    if len(pts) < 2:
        return None
    return sum((pts[i + 1][0] - pts[i][0]) * (pts[i][1] + pts[i + 1][1]) / 2 for i in range(len(pts) - 1))


def slope(ts, ys):
    pts = [(t, y) for t, y in zip(ts, ys) if t is not None and y is not None]
    if len(pts) < 2:
        return None
    mt = sum(t for t, _ in pts) / len(pts); my = sum(y for _, y in pts) / len(pts)
    sxx = sum((t - mt) ** 2 for t, _ in pts)
    return sum((t - mt) * (y - my) for t, y in pts) / sxx if sxx else None


def radius(r):
    v = num(r.get('lesion_radius_mm'))
    return v if v is not None else num(r.get('lesion_radius_eq_mm'))


def per_leaf(rows, timepoints):
    """rows: leaf x time point -> (wide rows per leaf, list of checks)."""
    by = defaultdict(list)
    for r in rows:
        by[r['sample_id'] or f"dish {r.get('dish')} leaf {r.get('leaf_position')}"].append(r)
    labels = [lab for lab, _ in timepoints]
    out, checks = [], []
    for sid, rs in sorted(by.items(), key=lambda kv: (kv[1][0].get('dish_sort', 0), str(kv[1][0].get('leaf_position')))):
        rs.sort(key=lambda r: num(r.get('hpi')) if num(r.get('hpi')) is not None else (num(r.get('hours')) or 0))
        f = rs[0]
        w = dict(sample_id=sid, dish=f.get('dish', ''), leaf_position=f.get('leaf_position', ''),
                 host=f.get('host', ''), genotype=f.get('genotype', ''), isolate=f.get('isolate', ''), treatment=f.get('treatment', ''),
                 replicate=f.get('replicate', ''))
        have = {r['timepoint']: r for r in rs}
        for lab in labels:
            r = have.get(lab, {})
            w[f'leaf_area_cm2_{lab}'] = num(r.get('leaf_area_cm2'))
            w[f'lesion_area_cm2_{lab}'] = num(r.get('lesion_area_cm2'))
            w[f'pct_diseased_{lab}'] = num(r.get('pct_diseased'))
            w[f'pct_chlorotic_{lab}'] = num(r.get('pct_chlorotic'))
            w[f'lesion_radius_mm_{lab}'] = radius(r) if r else None
            w[f'dpi_{lab}'] = (num(r.get('hpi')) / 24 if num(r.get('hpi')) is not None else
                               (num(r.get('hours')) / 24 if num(r.get('hours')) is not None else None)) if r else None
        # time basis: hours after inoculation from photo times when every point has it, else the nominal hours
        actual = all(num(r.get('hpi')) is not None for r in rs)
        ts = [(num(r['hpi']) if actual else num(r.get('hours'))) for r in rs]
        ts = [t / 24 if t is not None else None for t in ts]                     # days after inoculation
        w['time_basis'] = 'photo time - inoculation time' if actual else 'folder names'
        area = [num(r.get('lesion_area_cm2')) for r in rs]
        pct = [num(r.get('pct_diseased')) for r in rs]
        rad = [radius(r) for r in rs]
        # % of the leaf area at the first time point: the outline is surest before the lesion and mycelium spread
        la0 = next((num(r.get('leaf_area_cm2')) for r in rs if num(r.get('leaf_area_cm2'))), None)
        pct0 = [100 * a / la0 if a is not None and la0 else None for a in area]
        for i in range(len(rs) - 1):
            dt_ = (ts[i + 1] - ts[i]) if ts[i] is not None and ts[i + 1] is not None else None
            key = f"{rs[i]['timepoint']}_to_{rs[i + 1]['timepoint']}"
            w[f'lesion_growth_cm2_per_day_{key}'] = ((area[i + 1] - area[i]) / dt_) if dt_ and None not in (area[i], area[i + 1]) else None
            w[f'radial_growth_mm_per_day_{key}'] = ((rad[i + 1] - rad[i]) / dt_) if dt_ and None not in (rad[i], rad[i + 1]) else None
        w['lesion_growth_cm2_per_day'] = slope(ts, area)
        w['radial_growth_mm_per_day'] = slope(ts, rad)
        w['audpc_pct_days'] = audpc(ts, pct)
        w['audpc_pct_first_leaf_area_days'] = audpc(ts, pct0)
        w['audpc_area_cm2_days'] = audpc(ts, area)
        w['final_pct_diseased'] = pct[-1]
        w['n_timepoints'] = len(rs)
        miss = [lab for lab in labels if lab not in have]
        if miss:
            checks.append(dict(sample_id=sid, check='missing time point(s): ' + ', '.join(miss)))
        la = [num(r.get('leaf_area_cm2')) for r in rs]
        for i in range(len(rs) - 1):
            if la[i] and la[i + 1] and abs(la[i + 1] / la[i] - 1) > 0.25:
                checks.append(dict(sample_id=sid, check=f"leaf area {la[i]:.1f} -> {la[i + 1]:.1f} cm2 between "
                                                        f"{rs[i]['timepoint']} and {rs[i + 1]['timepoint']}: same leaf? "
                                                        f"(leaves moved or positions swapped?)"))
        w['checks'] = '; '.join(c['check'] for c in checks if c['sample_id'] == sid)
        out.append(w)
    return out, checks


def per_group(leaves, keys=('host', 'genotype', 'isolate', 'treatment')):
    """Mean, SD, SE and n per host x genotype x isolate x treatment of the per-leaf values."""
    traits = ['audpc_pct_days', 'audpc_area_cm2_days', 'final_pct_diseased', 'lesion_growth_cm2_per_day',
              'radial_growth_mm_per_day']
    g = defaultdict(list)
    for w in leaves:
        g[tuple(w.get(k, '') for k in keys)].append(w)
    out = []
    for k, ws in sorted(g.items()):
        r = dict(zip(keys, k))
        r['n_leaves'] = len(ws)
        for t in traits:
            vals = [w[t] for w in ws if w.get(t) is not None]
            n = len(vals)
            m = sum(vals) / n if n else None
            sd = math.sqrt(sum((v - m) ** 2 for v in vals) / (n - 1)) if n > 1 else None
            r[f'{t}_mean'] = m
            r[f'{t}_sd'] = sd
            r[f'{t}_se'] = sd / math.sqrt(n) if sd is not None else None
            r[f'{t}_n'] = n
        out.append(r)
    return out
