"""check_synthetic.py - measure the synthetic photos (make_synthetic.py) and compare with the known answers.
Usage: python tools/check_synthetic.py <synthetic folder> [--order columns]"""
import argparse, csv, sys, time
from pathlib import Path
import numpy as np
HERE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(HERE / 'leavestrack' / 'core'))
import lesion as L

ap = argparse.ArgumentParser(); ap.add_argument('folder'); ap.add_argument('--order', default='columns')
a = ap.parse_args()
L.P.update(leaf_order=a.order, dish_mm=150.0)
root = Path(a.folder)
truth = {(r['dish'], r['leaf_position'], r['hours']): r for r in csv.DictReader(open(root / 'truth.csv'))}
out = root / '_check'; rows = []
for f in sorted((root / 'photos').rglob('*.jpg')):
    h = f.parent.name.rstrip('h'); t0 = time.time()
    rec = L.process(f, out, expected={str(d): 3 for d in range(1, 50)})
    for lf in rec['leaves']:
        t = truth.get((lf['dish'], str(lf['position']), h))
        if not t:
            print('no truth for', f.name, lf['dish'], lf['position']); continue
        rows.append(dict(photo=f.name, h=int(h), dish=lf['dish'], pos=lf['position'],
                         leaf_true=float(t['leaf_area_cm2']), leaf=lf['traits']['leaf_area_cm2'],
                         les_true=float(t['lesion_area_cm2']), les=lf['traits']['lesion_area_cm2'],
                         r_true=float(t['lesion_radius_mm']), r=lf['traits']['lesion_radius_mm'], flags=';'.join(lf['flags'])))
    print(f'{f.name}: ppc {rec["px_per_cm"]:.2f} ({rec["scale_from"]}), {len(rec["leaves"])} leaves, {time.time()-t0:.1f}s, flags: {rec["flags"]}')
for r in rows:
    print('{photo:16s} d{dish} p{pos}  leaf {leaf:6.2f}/{leaf_true:6.2f}  lesion {les:6.2f}/{les_true:6.2f}  r {r}/{r_true} {flags}'.format(**r))
le = np.array([r['leaf'] / r['leaf_true'] - 1 for r in rows]) * 100
ls = np.array([r['les'] - r['les_true'] for r in rows])
print(f'leaf area error %: mean {le.mean():+.2f}, max |{np.abs(le).max():.2f}|')
print(f'lesion area error cm2: mean {ls.mean():+.3f}, max |{np.abs(ls).max():.3f}|; n={len(rows)} of {len(truth)}')
