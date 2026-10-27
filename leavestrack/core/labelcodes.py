"""
labelcodes.py - printable dish labels with a machine-readable marker, and finding those markers in photos.

Each label is 2 x 2 in: the sample ID large for people (what the lab writes on dishes, e.g. MNSS6-8), the dish
number, host, isolate, rep and inoculation date small, a small QR code for phones (plain text) and a 1.0-in ArUco marker
(OpenCV dictionary 5X5_1000) whose ID is the dish number - the marker is what the app reads. ArUco markers have
only 7 x 7 large cells, so they are read reliably even when small, rotated or slightly blurred. Dish numbers
0-999 can be encoded. The marker's orientation also tells the app which way is "up" for numbering leaves.

The label stays with its dish for the whole experiment. Best: stick it on the photo card in the label box beside
the dish (or on the lid, and set the lid label-up beside the dish), not on a lid over the leaf. The time comes from
the photo time and the inoculation time (the folder name is only a hint).

Print the PDF at 100 % (no "fit to page") on plain paper or 2 x 2 in label sheets. Keep the marker flat,
uncovered and with its white margin.
"""
from pathlib import Path

import cv2
import numpy as np

DICT = cv2.aruco.DICT_5X5_1000
MAX_ID = 999


def _dict():
    return cv2.aruco.getPredefinedDictionary(DICT)


def marker_image(dish, cells_px=20):
    return cv2.aruco.generateImageMarker(_dict(), int(dish), 7 * cells_px)


# --------------------------------------------------------------------------- printing
def make_pdf(rows, out_pdf, title=''):
    """rows: uniform sample map rows (one per leaf). One 2 x 2 in label per dish, 12 per letter page."""
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    from matplotlib.backends.backend_pdf import PdfPages
    from collections import defaultdict
    dishes = defaultdict(list)
    for r in rows:
        dishes[str(r.get('dish', '')).strip()].append(r)
    keys = sorted((k for k in dishes if k.isdigit()), key=int)
    skipped = sorted(k for k in dishes if not k.isdigit() or int(k) > MAX_ID)
    keys = [k for k in keys if int(k) <= MAX_ID]
    W, H, cell, mk, qs = 8.5, 11.0, 2.0, 1.0, 0.55                 # inches: label, app marker, phone QR
    x0s, y0s = [1.0, 3.25, 5.5], [8.0, 5.75, 3.5, 1.25]          # 3 x 4 labels per page
    out_pdf = Path(out_pdf); out_pdf.parent.mkdir(parents=True, exist_ok=True)
    per = len(x0s) * len(y0s)
    with PdfPages(out_pdf) as pdf:
        for start in range(0, max(1, len(keys)), per):
            fig = plt.figure(figsize=(W, H))
            ax = fig.add_axes([0, 0, 1, 1]); ax.set_xlim(0, W); ax.set_ylim(0, H); ax.axis('off')
            ax.text(0.5, H - 0.35, f'{title}   page {start // per + 1}   print at 100 % (actual size), cut along the '
                    f'grey lines', fontsize=8, color='#777777')
            ax.text(0.5, H - 0.55, 'Square = read by the LeavesTrack app. Small QR = for phones. Tape the label on the '
                    'dish lid; when photographing set the lid label-up beside its dish, marker flat and uncovered.',
                    fontsize=7.5, color='#777777')
            for k, d in enumerate(keys[start:start + per]):
                x0, y0 = x0s[k % 3], y0s[k // 3]
                ax.add_patch(plt.Rectangle((x0, y0), cell, cell, fill=False, ec='#bbbbbb', lw=0.6, ls='--'))
                leaves = sorted(dishes[d], key=lambda r: int(r['leaf_position']) if str(r['leaf_position']).isdigit() else 99)
                r0 = leaves[0]
                big = r0['sample_id'] if len(leaves) == 1 else f'dish {d}'
                fs = 22 if len(big) <= 5 else 16 if len(big) <= 7 else 12 if len(big) <= 10 else 10
                ax.text(x0 + 0.08, y0 + cell - 0.05, big, fontsize=fs, weight='bold', va='top', family='DejaVu Sans')
                sub = f"dish {d}" + (f"  ·  {r0.get('host', '')} {r0.get('genotype', '')}".rstrip() if r0.get('host') or r0.get('genotype') else '')
                ax.text(x0 + 0.09, y0 + cell - 0.47, sub[:30], fontsize=6.5, va='top', family='DejaVu Sans', color='#444444')
                q = np.pad(cv2.QRCodeEncoder.create().encode(
                    f'{title} dish {d}: ' + '; '.join(f"{r['sample_id']} {r.get('host', '')} {r.get('genotype', '')} {r.get('isolate', '')}"
                                                      for r in leaves)[:300]), 4, constant_values=255)
                ax.imshow(q, cmap='gray', vmin=0, vmax=255, interpolation='nearest',
                          extent=(x0 + cell - 0.05 - qs, x0 + cell - 0.05, y0 + cell - 0.05 - qs, y0 + cell - 0.05))
                m = marker_image(int(d))
                ax.imshow(m, cmap='gray', vmin=0, vmax=255, interpolation='nearest',
                          extent=(x0 + 0.1, x0 + 0.1 + mk, y0 + 0.1, y0 + 0.1 + mk))
                if len(leaves) == 1:
                    lines = [f"isolate {r0.get('isolate') or '-'}", r0.get('treatment', ''), f"rep {r0.get('replicate', '')}",
                             (r0.get('inoculation_time') or '')[:10]]
                else:
                    lines = [f"{r['leaf_position']}  {r['sample_id'][:12]}" for r in leaves[:6]]
                ax.text(x0 + 1.17, y0 + 1.05, '\n'.join(l for l in lines if l), fontsize=5.8, va='top', family='DejaVu Sans', color='#333333')
            pdf.savefig(fig); plt.close(fig)
    return dict(path=str(out_pdf), labels=len(keys), pages=(len(keys) + per - 1) // per, no_marker=skipped)


# --------------------------------------------------------------------------- reading
_detector = None


def detector():
    global _detector
    if _detector is None:
        p = cv2.aruco.DetectorParameters()
        p.cornerRefinementMethod = cv2.aruco.CORNER_REFINE_SUBPIX
        _detector = cv2.aruco.ArucoDetector(_dict(), p)
    return _detector


def find_markers(bgr):
    """IDs of all dish markers in a photo (working-size image is enough)."""
    g = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY) if bgr.ndim == 3 else bgr
    _, ids, _ = detector().detectMarkers(g)
    return sorted({int(i) for i in ids.ravel()}) if ids is not None else []


