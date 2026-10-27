"""_synthetic.py - fake detached-leaf assay photos with known answers, for testing LeavesTrack.

Each photo: a Petri dish on a grey bench, moist filter paper inside (white or blue blotter), 3 soybean leaflets,
a mycelial plug on each leaflet, a lesion that grows from 24 to 72 h (tan necrotic centre, dark water-soaked
edge), glare spots on the wet leaf, and a printed dish label (ArUco marker) beside the dish.

Usage: python -m leavestrack._synthetic <out folder> [--dishes 4] [--paper white|blue] [--seed 1]
Writes <out>/photos/24h/*.jpg, 48h/, 72h/, <out>/samplemap/samplemap.xlsx and <out>/truth.csv (cm, cm2).
"""
import argparse, csv, math, sys
from pathlib import Path

import cv2
import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent / 'core'))

DISH_MM = 150.0
W, H = 3000, 2250
R_PX = 1000                                   # dish radius in px  -> 133.3 px/cm
PPC = 2 * R_PX / (DISH_MM / 10)


def leaf_poly(cx, cy, L, Wd, ang, rng):
    """Soybean leaflet outline: ovate, pointed tip, slightly wavy."""
    pts = []
    for t in np.linspace(0, 2 * math.pi, 220, endpoint=False):
        x = L / 2 * math.cos(t)
        taper = 1 - 0.28 * math.cos(t)                         # narrower towards the tip (x > 0)
        y = Wd / 2 * math.sin(t) * taper * (1 + 0.015 * math.sin(9 * t + rng.uniform(0, 6)))
        if math.cos(t) > 0.93:                                  # pointed tip
            y *= (1 - math.cos(t)) / (1 - 0.93)
        pts.append((x, y))
    a = math.radians(ang)
    return np.array([[cx + x * math.cos(a) - y * math.sin(a), cy + x * math.sin(a) + y * math.cos(a)] for x, y in pts],
                     np.int32)


def make_photo(dish_no, hours, paper, rng, leaves, out_jpg, condensation=False, move=0.0):
    img = np.zeros((H, W, 3), np.uint8)
    img[:] = (105, 108, 110)
    img = cv2.add(img, rng.normal(0, 4, img.shape).astype(np.int16).clip(0, 255).astype(np.uint8))
    cx, cy = 1250, H // 2
    cv2.circle(img, (cx, cy), R_PX, (150, 152, 152), -1)                  # dish base (rim)
    paper_col = (232, 236, 238) if paper == 'white' else (150, 95, 45)
    cv2.circle(img, (cx, cy), R_PX - 30, paper_col, -1)                    # filter paper
    cv2.circle(img, (cx, cy), R_PX, (210, 212, 212), 4)                    # outer edge highlight
    truth = []
    for k, lf in enumerate(leaves):
        lx, ly = lf['x'] + move * rng.normal(0, 1), lf['y'] + move * rng.normal(0, 1)
        poly = leaf_poly(cx + lx, cy + ly, lf['L'], lf['W'], lf['ang'] + move * rng.normal(0, 1), rng)
        m = np.zeros((H, W), np.uint8); cv2.fillPoly(m, [poly], 1)
        green = np.array([45, 128, 62], np.float32) + np.array(lf.get('tint', (0, 0, 0)), np.float32)
        tex = rng.normal(0, 5, (H, W, 1)).astype(np.float32)
        leafimg = np.clip(green + tex, 0, 255).astype(np.uint8)
        # veins: midrib + side veins (slightly lighter)
        vm = np.zeros((H, W), np.uint8)
        a = math.radians(lf['ang']); ux, uy = math.cos(a), math.sin(a)
        p0 = (int(cx + lx - ux * lf['L'] / 2), int(cy + ly - uy * lf['L'] / 2))
        p1 = (int(cx + lx + ux * lf['L'] / 2), int(cy + ly + uy * lf['L'] / 2))
        cv2.line(vm, p0, p1, 1, 5)
        for s in np.linspace(-0.35, 0.35, 6):
            bx, by = cx + lx + ux * s * lf['L'], cy + ly + uy * s * lf['L']
            for side in (-1, 1):
                ex = bx + (ux * 0.25 - side * uy * 0.6) * lf['W'] * 0.5
                ey = by + (uy * 0.25 + side * ux * 0.6) * lf['W'] * 0.5
                cv2.line(vm, (int(bx), int(by)), (int(ex), int(ey)), 1, 2)
        leafimg[vm > 0] = np.clip(leafimg[vm > 0].astype(int) + (18, 25, 18), 0, 255)
        # lesion around the plug: tan necrotic centre, dark water-soaked edge
        px_, py_ = cx + lx + ux * lf['plug'] * lf['L'] / 2, cy + ly + uy * lf['plug'] * lf['L'] / 2
        R = lf['rate'] * max(0.0, hours - 16) * PPC / 10            # mm/h after a 16 h lag
        les = np.zeros((H, W), np.uint8); nec = np.zeros((H, W), np.uint8)
        if R > 0:
            ph = rng.uniform(0, 6)
            lp = np.array([[px_ + R * (1 + 0.12 * math.sin(3 * t + ph)) * math.cos(t),
                            py_ + R * (1 + 0.12 * math.sin(3 * t + ph)) * math.sin(t)] for t in np.linspace(0, 6.283, 120)], np.int32)
            cv2.fillPoly(les, [lp], 1)
            cv2.fillPoly(nec, [((lp - [px_, py_]) * 0.72 + [px_, py_]).astype(np.int32)], 1)
            les &= m; nec &= m
            soak = (les > 0) & (nec == 0)
            leafimg[soak] = np.clip(np.array([52, 78, 60]) + rng.normal(0, 4, (soak.sum(), 3)), 0, 255)
            leafimg[nec > 0] = np.clip(np.array([110, 160, 185]) + rng.normal(0, 6, (int(nec.sum()), 3)), 0, 255)
            # soft (faint) edge: blend 6 px band
            band = cv2.dilate(les, np.ones((13, 13), np.uint8)) - les
            band = (band > 0) & (m > 0)
            leafimg[band] = (0.55 * leafimg[band] + 0.45 * np.array([50, 100, 60])).astype(np.uint8)
        img[m > 0] = leafimg[m > 0]
        plug = np.zeros((H, W), np.uint8)
        cv2.circle(plug, (int(px_), int(py_)), int(0.25 * PPC), 1, -1)          # 5 mm plug
        img[plug > 0] = np.clip(np.array([175, 205, 215]) + rng.normal(0, 5, (int(plug.sum()), 3)), 0, 255)
        # glare on the wet leaf
        for _ in range(3):
            gx, gy = int(cx + lx + rng.normal(0, lf['L'] / 6)), int(cy + ly + rng.normal(0, lf['W'] / 6))
            if m[gy, gx]:
                cv2.ellipse(img, (gx, gy), (int(rng.uniform(8, 25)), int(rng.uniform(4, 10))), rng.uniform(0, 180), 0, 360,
                            (250, 252, 252), -1)
        dis = (les > 0) & (plug == 0)                                       # visible lesion
        if R > 1.15 * 0.25 * PPC:                                            # lesion surrounds the plug: plug counts
            dis |= (plug > 0) & (m > 0)
        truth.append(dict(dish=dish_no, leaf_position=k + 1, hours=hours, leaf_area_cm2=round(m.sum() / PPC ** 2, 3),
                          lesion_area_cm2=round(float(dis.sum()) / PPC ** 2, 3),
                          plug_area_cm2=round(float(((plug > 0) & (m > 0)).sum()) / PPC ** 2, 3),
                          lesion_radius_mm=round(R / PPC * 10, 2)))
    # printed dish label beside the dish
    import labelcodes
    mk = labelcodes.marker_image(dish_no, 30)
    side = int(round(2.54 * PPC))                                            # 1.0 in marker, printed at 100 %
    S = side + 160
    lab = np.full((S, S), 250, np.uint8); lab[110:110 + side, 80:80 + side] = cv2.resize(mk, (side, side), interpolation=cv2.INTER_NEAREST)
    lab = cv2.cvtColor(lab, cv2.COLOR_GRAY2BGR)
    cv2.putText(lab, f'dish {dish_no}', (80, 70), cv2.FONT_HERSHEY_SIMPLEX, 1.4, (30, 30, 30), 3)
    M = cv2.getRotationMatrix2D((S / 2, S / 2), rng.uniform(-8, 8), 1.0)
    lab = cv2.warpAffine(lab, M, (S, S), borderValue=(105, 108, 110))
    img[800:800 + S, 2380:2380 + S] = lab
    if condensation:
        haze = cv2.GaussianBlur(rng.uniform(0, 1, (H // 20, W // 20)).astype(np.float32), (0, 0), 2)
        haze = cv2.resize(haze, (W, H))[..., None]
        inside = np.zeros((H, W, 1), np.float32); cv2.circle(inside, (cx, cy), R_PX, 1.0, -1)
        img = (img * (1 - 0.35 * haze * inside) + 235 * 0.35 * haze * inside).astype(np.uint8)
    img = cv2.GaussianBlur(img, (3, 3), 0)
    cv2.imwrite(str(out_jpg), img, [cv2.IMWRITE_JPEG_QUALITY, 92])
    return truth


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument('out')
    ap.add_argument('--dishes', type=int, default=4)
    ap.add_argument('--paper', default='white')
    ap.add_argument('--seed', type=int, default=1)
    ap.add_argument('--hours', default='24,48,72')
    a = ap.parse_args(argv)
    out = Path(a.out); rng = np.random.default_rng(a.seed)
    rows, truth = [], []
    genos = ['Williams 82', 'Dwight', 'NKS19-90', 'MN1410']
    for d in range(1, a.dishes + 1):
        leaves = []
        for k, (x, y) in enumerate([(-420, -380), (-420, 380), (380, 0)]):
            leaves.append(dict(x=x, y=y, L=rng.uniform(560, 680), W=rng.uniform(330, 400), ang=rng.uniform(-20, 20) + (90 if k == 2 else 0),
                               plug=rng.uniform(-0.2, 0.2), rate=rng.uniform(0.25, 0.45)))
            rows.append(dict(sample_id=f'D{d:02d}-L{k + 1}', dish=d, leaf_position=k + 1, genotype=genos[(d - 1) % len(genos)],
                             isolate='1980', treatment='', replicate=(d - 1) // len(genos) + 1,
                             inoculation_time='2026-10-20 09:00', notes=''))
        for h in [int(x) for x in a.hours.split(',')]:
            f = out / 'photos' / f'{h}h' / f'IMG_{d:02d}_{h}h.jpg'
            f.parent.mkdir(parents=True, exist_ok=True)
            truth += make_photo(d, h, a.paper, rng, leaves, f, condensation=(d == 2 and h == 48), move=4 if h > 24 else 0)
    (out / 'samplemap').mkdir(parents=True, exist_ok=True)
    import openpyxl
    wb = openpyxl.Workbook(); ws = wb.active; ws.title = 'Sheet1'
    ws.append(['DLA exp 1 - soybean detached leaf, S. sclerotiorum 1980'])         # messy lab sheet: title row first
    ws.append([])
    ws.append(['Dish #', 'Leaf', 'Cultivar', 'Isolate', 'Rep', 'Inoculated', 'Comments'])
    for r in rows:
        ws.append([r['dish'], r['leaf_position'], r['genotype'], r['isolate'], r['replicate'], r['inoculation_time'], ''])
    wb.save(out / 'samplemap' / 'DLA_exp1_layout.xlsx')
    with open(out / 'truth.csv', 'w', newline='') as fh:
        w = csv.DictWriter(fh, list(truth[0])); w.writeheader(); w.writerows(truth)
    print(f'{len(truth)} leaf x time rows -> {out}')


if __name__ == '__main__':
    main()
