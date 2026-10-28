"""
lesion.py - automatic measurement of detached-leaf assay photos (one photo = one or more Petri dishes / trays).

Photo layout expected: taken from straight above, lid off; each dish holds moist filter paper (white, or blue
germination blotter for more contrast) with leaves or leaflets, each inoculated with a mycelial plug; a printed
dish label (ArUco marker, labelcodes.py) lies beside each dish. The dish edge is the scale.

Per photo:
  dishes      found as circles; scale = dish edge diameter in px / dish diameter (cm, a setting)
  labels      printed markers (dish number, certain) or a crop of a handwritten label for a person to check
  leaves      everything inside the dish that differs from the filter paper; touching leaves are split
              (using the number of leaves the sample map expects); numbered by position in the dish
Per leaf:
  leaf area; lesion area = water-soaked (darker, still green-hued) + necrotic (tan / brown) + white mycelium
  joined to them + the plug when the lesion surrounds it; percent diseased; lesion length and width (Feret);
  lesion radius from the plug (inoculation point); glare is ignored (counted as leaf, not as lesion)

Masks are saved at working size so a person can redraw a leaf or lesion outline and the traits are
recomputed from the redrawn mask (traits()).
"""
import json, math, time
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageOps
from scipy import ndimage as ndi

try:
    import pillow_heif
    pillow_heif.register_heif_opener()
except Exception:
    pass

P = dict(
    work_long_side=3000,     # px; photos are resized so the long side is this
    dish_mm=90.0,            # diameter of the dish edge the app finds (outer rim of the base); calibrate once
    marker_mm=25.4,          # printed dish-label marker side at 100 % print scale (labelcodes.py)
    scale='dish',            # 'dish': dish edge; 'marker': printed label marker; 'auto': dish, else marker
    plug_mm=5.0,             # mycelial plug diameter
    min_leaf_cm2=1.0,        # smaller pieces inside the dish are debris
    min_lesion_cm2=0.03,     # lesion specks smaller than this are ignored unless they touch the plug
    sensitivity=1.0,         # >1 finds fainter lesions (more false positives), <1 only clear lesions
    plug_under_lesion=True,  # count the plug as lesion once the lesion surrounds it
    from_plug=True,          # lesion = discoloured tissue joined to the plug; other patches reported separately
    leaves_per_dish=1,       # leaves in each dish (0 = any number); the sample map overrides it per dish
    leaf_order='rows',       # leaf positions: 'rows' (left->right, top->bottom), 'columns' (top->bottom, left->right), 'clockwise'
    paper_edge=0.93,         # leaves are looked for inside this fraction of the dish radius (inside the glass wall)
)

IMG_EXT = {'.jpg', '.jpeg', '.png', '.heic', '.tif', '.tiff'}
DEFAULT_GREEN = (32.0, -22.0, 27.0)   # L*a*b* of healthy soybean / sunflower leaf tissue in the lab's photos
CLASS = dict(background=0, healthy=1, soaked=2, necrotic=3, white=4, glare=5, plug=6, chlorotic=7)
LESION = (CLASS['soaked'], CLASS['necrotic'], CLASS['white'], CLASS['plug'])


# ---------------------------------------------------------------- image helpers
def load_image(path, long_side):
    im = ImageOps.exif_transpose(Image.open(path)).convert('RGB')
    s = long_side / max(im.size)
    if s < 1:
        im = im.resize((round(im.size[0] * s), round(im.size[1] * s)), Image.LANCZOS)
    return cv2.cvtColor(np.array(im), cv2.COLOR_RGB2BGR)


def photo_time(path):
    """Date/time the photo was taken (EXIF), as 'YYYY-MM-DD HH:MM:SS', or ''."""
    try:
        ex = Image.open(path).getexif()
        v = ex.get_ifd(0x8769).get(36867) or ex.get(306)              # DateTimeOriginal, else DateTime
        if v:
            d, t = str(v).strip().split(' ')[:2]
            return d.replace(':', '-') + ' ' + t
    except Exception:
        pass
    return ''


def lab_float(bgr):
    """CIE L*a*b* as floats (L 0-100, a/b about -128..127)."""
    lab = cv2.cvtColor(bgr, cv2.COLOR_BGR2LAB).astype(np.float32)
    lab[..., 0] *= 100.0 / 255.0
    lab[..., 1:] -= 128.0
    return lab


def disk(r):
    r = max(1, int(round(r)))
    return cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (2 * r + 1, 2 * r + 1))


def fill_holes(m):
    return ndi.binary_fill_holes(m > 0).astype(np.uint8)


def keep_big(m, min_px):
    n, lab, st, _ = cv2.connectedComponentsWithStats(m.astype(np.uint8), 8)
    keep = np.zeros(n, bool)
    keep[1:] = st[1:, cv2.CC_STAT_AREA] >= min_px
    return keep[lab].astype(np.uint8)


# ---------------------------------------------------------------- dishes
def find_dishes(bgr):
    """Petri dishes as circles (cx, cy, r) in working pixels, outer edge refined; largest first."""
    H, W = bgr.shape[:2]
    s = 800 / max(H, W)
    g = cv2.cvtColor(cv2.resize(bgr, None, fx=s, fy=s, interpolation=cv2.INTER_AREA), cv2.COLOR_BGR2GRAY)
    g = cv2.GaussianBlur(g, (5, 5), 1.5)
    short = min(g.shape)
    cand = []
    for p2 in (60, 45, 32):
        c = cv2.HoughCircles(g, cv2.HOUGH_GRADIENT, dp=1.5, minDist=short * 0.3, param1=90, param2=p2,
                             minRadius=int(short * 0.12), maxRadius=int(short * 0.62))
        if c is not None:
            cand = [tuple(map(float, x)) for x in c[0]]
            break
    gray = cv2.GaussianBlur(cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY), (0, 0), 2).astype(np.float32)
    out = []
    for cx, cy, r in cand:
        cx, cy, r = cx / s, cy / s, r / s
        if any(math.hypot(cx - o[0], cy - o[1]) < 0.6 * (r + o[2]) for o in out):
            continue
        ref = refine_circle(gray, cx, cy, r)
        if ref:
            out.append(ref)
    out.sort(key=lambda c: -c[2])
    # dishes in one photo are the same size: smaller circles are lids, reflections or a dish cut off at the edge
    if out:
        out = [c for c in out if c[2] >= 0.85 * out[0][2]]
        keep = []
        for c in out:
            if all(math.hypot(c[0] - k[0], c[1] - k[1]) > 1.6 * max(c[2], k[2]) for k in keep):
                keep.append(c)
        out = keep
    return out[:12]


def refine_circle(gray, cx, cy, r, n=180):
    """Outermost strong edge along rays between 0.85 r and 1.15 r; least-squares circle through those points.
    None if fewer than half of the rays find an edge (not a dish)."""
    H, W = gray.shape
    rs = np.arange(0.85 * r, 1.15 * r, 1.0)
    pts = []
    for t in np.linspace(0, 2 * np.pi, n, endpoint=False):
        xs, ys = cx + rs * np.cos(t), cy + rs * np.sin(t)
        ok = (xs >= 1) & (xs < W - 2) & (ys >= 1) & (ys < H - 2)
        if ok.sum() < len(rs) * 0.6:
            continue
        prof = ndi.map_coordinates(gray, [ys[ok], xs[ok]], order=1)
        gr = np.abs(np.gradient(ndi.gaussian_filter1d(prof, 1.5)))
        if gr.max() < 6:
            continue
        strong = np.nonzero(gr > 0.5 * gr.max())[0]
        k = strong[-1]                                      # outermost strong edge
        while k + 1 < len(gr) and gr[k + 1] > gr[k]:
            k += 1
        rr = rs[ok][k]
        pts.append((cx + rr * np.cos(t), cy + rr * np.sin(t)))
    if len(pts) < n * 0.5:
        return None
    pts = np.array(pts)
    for _ in range(3):                                      # fit, drop outliers, fit again
        A = np.c_[2 * pts[:, 0], 2 * pts[:, 1], np.ones(len(pts))]
        b = (pts ** 2).sum(1)
        (a0, b0, c0), *_ = np.linalg.lstsq(A, b, rcond=None)
        rad = math.sqrt(max(c0 + a0 ** 2 + b0 ** 2, 1))
        res = np.abs(np.hypot(pts[:, 0] - a0, pts[:, 1] - b0) - rad)
        mad = np.median(res) * 1.4826 + 0.5
        keep = res < 3 * mad
        if keep.all() or keep.sum() < 20:
            break
        pts = pts[keep]
    if len(pts) < n * 0.4:
        return None
    return (float(a0), float(b0), float(rad))


# ---------------------------------------------------------------- printed labels
def find_markers(bgr):
    """Printed dish labels: [{id, center, side_px, up}] (up = unit vector from the marker's bottom edge to its top)."""
    import labelcodes
    g = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    corners, ids, _ = labelcodes.detector().detectMarkers(g)
    out = []
    if ids is None:
        return out
    for c, i in zip(corners, ids.ravel()):
        c = c.reshape(4, 2)                                 # TL, TR, BR, BL in marker coordinates
        side = float(np.mean([np.linalg.norm(c[k] - c[(k + 1) % 4]) for k in range(4)]))
        up = ((c[0] + c[1]) - (c[3] + c[2])) / 2
        up = up / (np.linalg.norm(up) + 1e-9)
        out.append(dict(id=int(i), center=[float(c[:, 0].mean()), float(c[:, 1].mean())], side_px=side,
                        up=[float(up[0]), float(up[1])], corners=c.tolist()))
    return out


def find_paper_labels(lab, ppc, markers=(), paper_L=None, dishes=()):
    """Paper labels anywhere in the photo, also on a lid over the dish: white (brighter than the filter paper, almost
    no colour), card-shaped (a filled rotated rectangle of 1.5-40 cm2), with writing or a printed marker on it, and
    next to a dish when there is one. Returns [{box, center, poly}] in working px."""
    H, W = lab.shape[:2]
    L, C = lab[..., 0], np.hypot(lab[..., 1], lab[..., 2])
    thr = max(78.0, paper_L + 15) if paper_L is not None else max(78.0, float(np.percentile(L, 75)) + 8)
    m = ((L > thr) & (C < 10)).astype(np.uint8)
    for mk in markers:
        cv2.fillPoly(m, [np.array(mk['corners'], np.int32)], 1)
    m = cv2.morphologyEx(m, cv2.MORPH_CLOSE, disk(0.04 * ppc))         # bridge the handwriting
    m = fill_holes(cv2.morphologyEx(m, cv2.MORPH_OPEN, disk(0.1 * ppc)))
    n, lb, st, cen = cv2.connectedComponentsWithStats(m, 8)
    out = []
    for k in range(1, n):
        a = st[k, cv2.CC_STAT_AREA] / ppc ** 2
        if not 1.5 < a < 40:
            continue
        if dishes and min(math.hypot(cen[k][0] - d[0], cen[k][1] - d[1]) / d[2] for d in dishes) > 1.4:
            continue
        comp = lb == k
        cs, _ = cv2.findContours(comp.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        c = max(cs, key=cv2.contourArea)
        (rx, ry), (rw, rh), ang = cv2.minAreaRect(c)
        if rw * rh <= 0 or cv2.contourArea(c) / (rw * rh) < 0.7 or min(rw, rh) < 0.2 * max(rw, rh):
            continue
        ink = (L[comp] < np.median(L[comp]) - 30).mean()
        if ink < 0.01 and not markers:
            continue
        box = cv2.boxPoints(((rx, ry), (rw, rh), ang)).astype(np.int32)
        x, y, w, h = cv2.boundingRect(box)
        out.append(dict(box=[int(max(0, x)), int(max(0, y)), int(w), int(h)], center=[float(rx), float(ry)], poly=box.tolist(),
                        area_cm2=round(a, 2)))
    return out


# ---------------------------------------------------------------- leaves
def paper_colour(lab, cx, cy, r):
    """Median colour of the filter paper: the ring just inside the dish edge, leaves excluded by a robust cut."""
    H, W = lab.shape[:2]
    yy, xx = np.ogrid[:H, :W]
    d = np.hypot(xx - cx, yy - cy)
    ring = (d > 0.80 * r) & (d < P['paper_edge'] * r)
    px = lab[ring]
    if len(px) < 100:
        px = lab[d < r].reshape(-1, 3)
    med = np.median(px, 0)
    for _ in range(2):
        dist = np.linalg.norm(px - med, axis=1)
        px = px[dist < max(8.0, np.percentile(dist, 60) * 2)]
        med = np.median(px, 0)
    return med


def leaf_mask(lab, region, paper):
    """Pixels that differ from the filter paper, inside region; holes (glare, plug, pale lesion) filled."""
    de = np.linalg.norm(lab - paper[None, None, :], axis=2)
    vals = de[region > 0]
    if vals.size == 0:
        return np.zeros(region.shape, np.uint8), 12.0
    t, _ = cv2.threshold(np.clip(vals, 0, 255).astype(np.uint8).reshape(-1, 1), 0, 255,
                         cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    T = float(np.clip(t * 0.8, 9, 28))
    m = ((de > T) & (region > 0)).astype(np.uint8)
    # hysteresis: weaker pixels joined to strong ones (pale lesion edges, faint leaf margins)
    weak = ((de > T * 0.6) & (region > 0)).astype(np.uint8)
    n, lab_w = cv2.connectedComponents(weak, 8)
    ids = np.unique(lab_w[m > 0])
    m = np.isin(lab_w, ids[ids > 0]).astype(np.uint8)
    # a leaf is coloured: grey pixels (glass-wall reflections, labels, mycelium on the paper) only count where they
    # lie inside the coloured outline (plug, glare, mycelium on the leaf) - fill the holes of the coloured part
    C = np.hypot(lab[..., 1], lab[..., 2])
    col = ((m > 0) & (C > 9)).astype(np.uint8)
    u = max(region.shape) / 30.0                         # ~1 cm in px for a dish-filling photo (only for kernel sizes)
    col = cv2.morphologyEx(col, cv2.MORPH_CLOSE, disk(u * 0.03))
    # thin coloured rings (the glass wall) are not leaf: open them away, keep the leaf margins next to the body
    body = cv2.dilate(cv2.morphologyEx(col, cv2.MORPH_OPEN, disk(u * 0.1)), disk(u * 0.12))
    col &= body
    m = (fill_holes(col) & (region > 0)).astype(np.uint8)
    return m, T


def split_leaves(mask, ppc, expected=None):
    """Label image of leaves. Touching leaves are split by watershed when they are clearly two (low solidity)
    or when fewer leaves were found than the sample map expects."""
    min_px = P['min_leaf_cm2'] * ppc * ppc
    m = cv2.morphologyEx(mask, cv2.MORPH_OPEN, disk(0.04 * ppc))
    m = fill_holes(keep_big(m, min_px))
    n, lab = cv2.connectedComponents(m, 8)
    leaves = [(lab == k).astype(np.uint8) for k in range(1, n)]

    def solidity(x):
        cs, _ = cv2.findContours(x, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        c = max(cs, key=cv2.contourArea)
        return cv2.contourArea(c) / max(1.0, cv2.contourArea(cv2.convexHull(c)))

    for _ in range(12):
        need = expected is not None and len(leaves) < expected
        cand = sorted(range(len(leaves)), key=lambda i: -int(leaves[i].sum()))
        did = False
        for i in cand:
            if not need and solidity(leaves[i]) > 0.86:
                continue
            parts = _watershed_two(leaves[i], ppc)
            if parts:
                leaves[i:i + 1] = parts
                did = True
                break
        if not did:
            break
    out = np.zeros(mask.shape, np.uint16)
    for k, x in enumerate(sorted(leaves, key=lambda x: -int(x.sum())), 1):
        out[x > 0] = k
    return out


def trim_slivers(leaf, ppc, width_cm=0.16):
    """Take off thin strips joined to a leaf (reflections along the dish wall, condensation lines), keeping the
    leaf's own edge, tip and petiole."""
    r = max(1, int(round(width_cm / 2 * ppc)))
    op = cv2.morphologyEx(leaf, cv2.MORPH_OPEN, disk(r))
    if not op.any():
        return leaf
    n, lab, st, _ = cv2.connectedComponentsWithStats(op, 8)
    big = st[1:, cv2.CC_STAT_AREA].max()
    keep = np.zeros(n, bool); keep[1:] = st[1:, cv2.CC_STAT_AREA] >= 0.03 * big
    core = keep[lab].astype(np.uint8)
    out = leaf & cv2.dilate(core, disk(r + 2))
    # pieces of the leaf narrower than the strip but joined over a long stretch (petiole, tip) come back
    n2, lab2, st2, _ = cv2.connectedComponentsWithStats((leaf & (1 - out)).astype(np.uint8), 8)
    for i in range(1, n2):
        if st2[i, cv2.CC_STAT_AREA] < 0.002 * leaf.sum():          # small bits along the edge: keep (serrations)
            out[lab2 == i] = 1
    return out


def keep_leaves(ll, lab, expected=None):
    """Drop pieces that are not leaf (glass-rim reflections, mycelium on the paper, a label edge: little colour),
    then keep the `expected` largest leaves. Returns (relabelled image, number of pieces dropped)."""
    C = np.hypot(lab[..., 1], lab[..., 2])
    keep = []
    for k in range(1, int(ll.max()) + 1):
        m = ll == k
        n = int(m.sum())
        if n and (C[m] > 10).mean() > 0.4:
            keep.append((n, k))
    keep.sort(reverse=True)
    dropped = int(ll.max()) - len(keep)
    if expected == 1 and keep:                            # one leaf per dish: every leaf-like piece is that leaf
        big = [k for n, k in keep if n >= 0.03 * keep[0][0]]           # (a leaf broken up by mycelium or a fold),
        dropped += len(keep) - len(big)                                # but not slivers along the dish wall
        out = np.isin(ll, big).astype(ll.dtype)
        return out, dropped
    if expected:
        dropped += max(0, len(keep) - expected)
        keep = keep[:expected]
    out = np.zeros_like(ll)
    for i, (_, k) in enumerate(keep, 1):
        out[ll == k] = i
    return out, dropped


def _watershed_two(x, ppc):
    """Split one blob in two at its narrowest neck (two distance-transform peaks). None if no good split."""
    dist = cv2.distanceTransform(x, cv2.DIST_L2, 5)
    sm = cv2.GaussianBlur(dist, (0, 0), 0.08 * ppc)
    peaks = (sm == ndi.maximum_filter(sm, size=int(0.6 * ppc) | 1)) & (sm > 0.25 * sm.max())
    n, plab = cv2.connectedComponents(peaks.astype(np.uint8), 8)
    if n < 3:
        return None
    hts = ndi.maximum(sm, plab, range(1, n))
    order = np.argsort(hts)[::-1][:2] + 1
    markers = np.zeros(x.shape, np.int32)
    markers[plab == order[0]] = 1
    markers[plab == order[1]] = 2
    markers[x == 0] = 3
    ws = cv2.watershed(cv2.cvtColor((sm / (sm.max() + 1e-9) * 255).astype(np.uint8), cv2.COLOR_GRAY2BGR), markers.copy())
    a, b = ((ws == 1) & (x > 0)).astype(np.uint8), ((ws == 2) & (x > 0)).astype(np.uint8)
    if min(a.sum(), b.sum()) < 0.15 * x.sum():
        return None
    # the cut line belongs to neither part: give it to the nearer one
    line = (ws == -1) & (x > 0)
    if line.any():
        da = cv2.distanceTransform(1 - a, cv2.DIST_L2, 3); db = cv2.distanceTransform(1 - b, cv2.DIST_L2, 3)
        a[line & (da <= db)] = 1; b[line & (db < da)] = 1
    return [a, b]


def number_leaves(cents, origin, up, order=None):
    """Positions 1..n of leaf centroids, read in the frame of the label ('up' = label's top direction)."""
    order = order or P['leaf_order']
    if not cents:
        return []
    ux, uy = up                                          # screen coordinates, y down; label's right = (-uy, ux)
    pts = []
    for (x, y) in cents:
        dx, dy = x - origin[0], y - origin[1]
        right = dx * (-uy) + dy * ux                     # projection on the label's right
        down = -(dx * ux + dy * uy)                      # projection on the label's down
        pts.append((right, down))
    pts = np.array(pts)
    if order == 'clockwise':
        ang = np.mod(np.arctan2(pts[:, 0], -pts[:, 1]), 2 * np.pi)   # 0 at 12 o'clock, increasing clockwise
        rank = np.argsort(ang)
    else:
        a, b = (1, 0) if order == 'rows' else (0, 1)      # group along a, then sort by b
        spread = np.ptp(pts[:, a]) if len(pts) > 1 else 0
        tol = max(spread / max(1, len(pts)) * 0.9, 1.0)
        idx = np.argsort(pts[:, a])
        groups, cur = [], [idx[0]]
        for i in idx[1:]:
            if pts[i, a] - pts[cur[-1], a] > tol:
                groups.append(cur); cur = [i]
            else:
                cur.append(i)
        groups.append(cur)
        rank = [i for g in groups for i in sorted(g, key=lambda i: pts[i, b])]
    pos = [0] * len(cents)
    for k, i in enumerate(rank, 1):
        pos[int(i)] = k
    return pos


# ---------------------------------------------------------------- lesions
def classify(lab, leaf, ppc, healthy=None):
    """Class of every leaf pixel (CLASS): healthy, chlorotic, water-soaked, necrotic, white (mycelium / plug), glare.
    healthy: reference colour (L, a, b) of healthy tissue; found from the leaf's own green pixels if None.

    The rules use hue and colour strength (chroma) relative to the leaf's healthy green, not brightness, so the
    darker side of an unevenly lit leaf stays healthy (measured on the lab's 2025 soybean and sunflower photos):
      necrotic   hue turned towards yellow-brown by more than ~22 deg (tan, brown, olive-brown), or dark and grey
      chlorotic  hue turned a little towards yellow (> ~6 deg) and colour *stronger* than healthy (yellow halo)
      soaked     still green-hued but much duller (chroma < ~60 % of healthy): grey-green water-soaked tissue
      white      grey-white and much lighter than the leaf: mycelium, plug; glare = small very bright specks
    sensitivity > 1 widens the lesion classes, < 1 narrows them."""
    s = P['sensitivity']
    L, a, b = lab[..., 0], lab[..., 1], lab[..., 2]
    C = np.hypot(a, b)
    hue = np.degrees(np.arctan2(b, a))                    # green about 115-140, yellow-brown 85-105
    lf = leaf > 0
    if healthy is None:
        healthy = healthy_colour(lab, leaf) or DEFAULT_GREEN
    Lh, ah, bh = healthy
    hh = math.degrees(math.atan2(bh, ah)); Ch = max(8.0, math.hypot(ah, bh))
    dh = hh - hue
    cls = np.zeros(leaf.shape, np.uint8)
    cls[lf] = CLASS['healthy']
    white = lf & (((C < 14) & (L > Lh + 20)) | ((L > 70) & (C < 22)))
    glare = lf & (L > 85) & (C < 10)
    vivid = C > Ch * (1.08 + 0.1 / s)
    necrotic = lf & ~white & (((dh > 22 / s) & ~(C > 1.25 * Ch)) | ((C < 9) & (L < Lh - 5)))
    chlorotic = lf & ~white & ~necrotic & (dh > 6 / s) & vivid & (L < Lh + 12)       # glare / lid sheen is lighter
    rh = Ch / max(5.0, Lh)                                # colour per unit brightness of healthy tissue
    soaked = lf & ~white & ~necrotic & ~chlorotic & (dh <= 22 / s) & (C < Ch * min(0.85, 0.6 * s)) & \
        (C < rh * np.maximum(L, 1) * min(0.9, 0.7 * s))
    cls[soaked] = CLASS['soaked']
    cls[chlorotic] = CLASS['chlorotic']
    cls[necrotic] = CLASS['necrotic']
    cls[white] = CLASS['white']
    # glare = small bright specks; larger bright areas stay 'white' (mycelium, plug)
    n, gl, st, _ = cv2.connectedComponentsWithStats(glare.astype(np.uint8), 8)
    small = np.zeros(n, bool); small[1:] = st[1:, cv2.CC_STAT_AREA] < (0.12 * ppc) ** 2 * 3
    cls[small[gl]] = CLASS['glare']
    # smooth: a 0.3 mm majority filter so single pixels do not flip class
    k = max(3, int(0.03 * ppc) | 1)
    stack = np.stack([cv2.blur((cls == c).astype(np.float32), (k, k)) for c in range(len(CLASS))])
    sm = stack.argmax(0).astype(np.uint8)
    cls[lf] = sm[lf]
    cls[~lf] = 0
    return cls, healthy


def healthy_colour(lab, leaf, with_fraction=False):
    """Typical healthy tissue: median colour of the clearly green pixels of the leaf (dull water-soaked and yellow
    or brown tissue do not count). with_fraction: also return the share of the leaf that looks clearly green."""
    L, a, b = lab[..., 0], lab[..., 1], lab[..., 2]
    hue = np.degrees(np.arctan2(b, a)); C = np.hypot(a, b)
    g = (leaf > 0) & (hue > 112) & (hue < 165) & (C > 20)
    if g.sum() >= 200:                                   # drop the dullest third (shade, water-soaked edges)
        g &= C >= np.percentile(C[g], 33)
    frac = float(g.sum()) / max(1, int((leaf > 0).sum())) * 1.5
    if g.sum() < 200:
        return (None, frac) if with_fraction else None
    ref = tuple(float(np.median(x[g])) for x in (L, a, b))
    return (ref, frac) if with_fraction else ref


def find_plug(cls, leaf, ppc, lab=None, healthy=None):
    """Mycelial plug (clear or white agar disc) inside the leaf: the round blob of plug size that is paler and
    greyer than the leaf (or white). Returns (x, y, r) or None."""
    area0 = math.pi * (P['plug_mm'] / 20 * ppc) ** 2
    pale = ((cls == CLASS['white']) | (cls == CLASS['glare'])).astype(np.uint8)
    if lab is not None and healthy is not None:
        L, C = lab[..., 0], np.hypot(lab[..., 1], lab[..., 2])
        Ch = max(8.0, math.hypot(healthy[1], healthy[2]))
        pale |= ((leaf > 0) & (C < 0.55 * Ch) & (L > healthy[0] + 4)).astype(np.uint8)
    pale = cv2.morphologyEx(pale, cv2.MORPH_CLOSE, disk(0.04 * ppc))
    pale = fill_holes(cv2.morphologyEx(pale, cv2.MORPH_OPEN, disk(0.06 * ppc))) & (leaf > 0)
    n, lb, st, cen = cv2.connectedComponentsWithStats(pale.astype(np.uint8), 8)
    ys, xs = np.nonzero(leaf)
    lc, lr = (xs.mean(), ys.mean()), math.sqrt(len(xs) / math.pi) + 1
    best, bs = None, 0.0
    for k in range(1, n):
        a = st[k, cv2.CC_STAT_AREA]
        if not 0.3 * area0 < a < 2.5 * area0:
            continue
        x, y, ww, hh = st[k, :4]
        round_ = a / (math.pi / 4 * max(ww, hh) ** 2)
        off = math.hypot(cen[k][0] - lc[0], cen[k][1] - lc[1]) / lr      # plugs go near the middle of the leaf
        sc = round_ * min(a / area0, area0 / a) * math.exp(-off ** 2)
        if round_ > 0.55 and sc > bs:
            best, bs = (float(cen[k][0]), float(cen[k][1]), math.sqrt(a / math.pi)), sc
    return best


def lesion_mask(cls, leaf, plug, ppc):
    """Lesion pixels of one leaf from its class map, cleaned; the plug is joined when the lesion surrounds it."""
    les = np.isin(cls, (CLASS['soaked'], CLASS['necrotic'])).astype(np.uint8)
    les = cv2.morphologyEx(les, cv2.MORPH_OPEN, disk(0.03 * ppc))
    les = cv2.morphologyEx(les, cv2.MORPH_CLOSE, disk(0.06 * ppc)) & leaf
    white = np.isin(cls, (CLASS['white'], CLASS['glare'])).astype(np.uint8)
    # white (mycelium) or glare joined to the lesion, and holes inside the lesion, are lesion
    n, wl = cv2.connectedComponents(white, 8)
    touch = np.unique(wl[(cv2.dilate(les, disk(0.05 * ppc)) > 0) & (white > 0)])
    les |= np.isin(wl, touch[touch > 0]).astype(np.uint8)
    les = fill_holes(les) & leaf
    plug_m = np.zeros_like(leaf)
    if plug:
        cv2.circle(plug_m, (int(plug[0]), int(plug[1])), int(plug[2] * 1.05), 1, -1)
        plug_m &= leaf
        ring = cv2.dilate(plug_m, disk(0.08 * ppc)) - plug_m
        around = (les[ring > 0].mean() if ring.any() else 0)
        if P['plug_under_lesion'] and around > 0.5:
            les |= plug_m
        else:
            les[plug_m > 0] = 0
    # drop specks not joined to the main lesion
    n, ll, st, _ = cv2.connectedComponentsWithStats(les, 8)
    keep = np.zeros(n, bool)
    min_px = P['min_lesion_cm2'] * ppc * ppc
    near = cv2.dilate(plug_m, disk(0.15 * ppc)) > 0 if plug is not None else None
    for k in range(1, n):
        comp = ll == k
        touches = near is not None and bool((comp & near).any())
        if P['from_plug'] and plug is not None:
            keep[k] = touches                     # the lesion grows from the inoculation point
        else:
            keep[k] = st[k, cv2.CC_STAT_AREA] >= min_px or touches
    les_out = keep[ll].astype(np.uint8)
    other = ((ll > 0) & ~keep[ll] & (st[ll, cv2.CC_STAT_AREA] >= min_px)).astype(np.uint8)
    return les_out, plug_m, other


def feret(mask):
    """(length, width, angle) of a mask in px: longest caliper distance and the extent perpendicular to it."""
    cs, _ = cv2.findContours(mask.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not cs:
        return 0.0, 0.0, 0.0
    h = cv2.convexHull(np.vstack(cs)).reshape(-1, 2).astype(float)
    if len(h) < 2:
        return 0.0, 0.0, 0.0
    d = np.linalg.norm(h[:, None] - h[None], axis=2)
    i, j = np.unravel_index(d.argmax(), d.shape)
    v = (h[j] - h[i]) / (d[i, j] + 1e-9)
    perp = h @ np.array([-v[1], v[0]])
    return float(d[i, j]), float(np.ptp(perp)), float(math.degrees(math.atan2(v[1], v[0])))


def traits(leaf, les, cls, ppc, plug=None):
    """All traits of one leaf from its masks (also used after a person redraws an outline)."""
    leaf = leaf > 0; les = (les > 0) & leaf
    A = ppc * ppc
    la, lsa = leaf.sum() / A, les.sum() / A
    L, Wd, _ = feret(les.astype(np.uint8)) if les.any() else (0.0, 0.0, 0.0)
    LL, LW, _ = feret(leaf.astype(np.uint8))
    out = dict(leaf_area_cm2=la, lesion_area_cm2=lsa, pct_diseased=100 * lsa / la if la else None,
               lesion_length_cm=L / ppc, lesion_width_cm=Wd / ppc, leaf_length_cm=LL / ppc, leaf_width_cm=LW / ppc,
               necrotic_area_cm2=float(((cls == CLASS['necrotic']) & les).sum()) / A,
               soaked_area_cm2=float(((cls == CLASS['soaked']) & les).sum()) / A,
               chlorotic_area_cm2=float(((cls == CLASS['chlorotic']) & leaf & ~les).sum()) / A,
               pct_chlorotic=100 * float(((cls == CLASS['chlorotic']) & leaf & ~les).sum()) / A / la if la else None,
               lesion_radius_eq_mm=10 * math.sqrt(lsa / math.pi) if lsa else 0.0,
               lesion_radius_mm=None, lesion_radius_max_mm=None)
    if plug and les.any():
        cs, _ = cv2.findContours(les.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
        c = max(cs, key=cv2.contourArea).reshape(-1, 2).astype(float)
        dd = np.hypot(c[:, 0] - plug[0], c[:, 1] - plug[1])
        out['lesion_radius_mm'] = 10 * float(dd.mean()) / ppc
        out['lesion_radius_max_mm'] = 10 * float(dd.max()) / ppc
    return {k: (round(v, 4) if isinstance(v, float) else v) for k, v in out.items()}


# ---------------------------------------------------------------- one photo
def process(path, outdir, expected=None, fallback_ppc=None):
    """Measure one photo. expected: {dish number: number of leaves} from the sample map (helps split touching leaves).
    Writes masks/<stem>_leaves.png (uint16 leaf numbers), masks/<stem>_class.png, qc/<stem>_qc.jpg and
    labels/<stem>_<k>.jpg; returns the record (json-able)."""
    path, outdir = Path(path), Path(outdir)
    for d in ('masks', 'qc', 'labels'):
        (outdir / d).mkdir(parents=True, exist_ok=True)
    bgr = load_image(path, P['work_long_side'])
    H, W = bgr.shape[:2]
    lab = lab_float(bgr)
    flags = []
    dishes = find_dishes(bgr)
    markers = find_markers(bgr)
    # scale
    ppc, scale_from = None, ''
    if dishes and P['scale'] in ('dish', 'auto'):
        ppc, scale_from = 2 * dishes[0][2] / (P['dish_mm'] / 10), f"dish edge ({P['dish_mm']:g} mm)"
        if len(dishes) > 1:
            rs = [2 * d[2] for d in dishes]
            if max(rs) / min(rs) > 1.04:
                flags.append('dishes of different size in one photo')
            ppc = float(np.median(rs)) / (P['dish_mm'] / 10)
    mk_ppc = float(np.median([m['side_px'] for m in markers])) / (P['marker_mm'] / 10) if markers else None
    if ppc is None and mk_ppc and P['scale'] in ('marker', 'auto', 'dish'):
        ppc, scale_from = mk_ppc, 'printed label marker'
        if P['scale'] == 'dish':
            flags.append('no dish found: label marker used as scale')
    if P['scale'] == 'marker' and mk_ppc:
        ppc, scale_from = mk_ppc, 'printed label marker'
    if ppc and mk_ppc and scale_from.startswith('dish') and abs(mk_ppc / ppc - 1) > 0.05:
        flags.append(f'dish and label scales differ by {100 * (mk_ppc / ppc - 1):+.0f}% (check the dish diameter setting)')
    if ppc is None:
        if not fallback_ppc:
            raise RuntimeError('NO_SCALE: no dish edge or printed label found')
        ppc, scale_from = fallback_ppc, 'median of the other photos in the folder'
        flags.append('no scale in photo')
    # containers: dishes, or the whole photo (tray)
    containers = []
    if dishes:
        for k, (cx, cy, r) in enumerate(dishes):
            containers.append(dict(k=k, kind='dish', xy=[cx, cy], r_px=r))
    else:
        containers.append(dict(k=0, kind='photo', xy=[W / 2, H / 2], r_px=None))
        flags.append('no dish found: whole photo searched')
    # labels -> containers (nearest)
    for mk in markers:
        c = min(containers, key=lambda c: math.hypot(c['xy'][0] - mk['center'][0], c['xy'][1] - mk['center'][1]))
        c.setdefault('markers', []).append(mk['id'])
        if 'up' not in c:
            c['up'] = mk['up']
    paper_L = None
    if dishes:
        paper_L = float(paper_colour(lab, *dishes[0])[0])
    crops = find_paper_labels(lab, ppc, markers, paper_L, dishes)
    label_mask = np.zeros((H, W), np.uint8)
    for lc in crops:
        cv2.fillPoly(label_mask, [np.array(lc['poly'], np.int32)], 1)
    label_mask = cv2.dilate(label_mask, disk(0.12 * ppc))
    for c in containers:
        ids = sorted(set(c.get('markers', [])))
        c['dish'] = str(ids[0]) if len(ids) == 1 else ''
        if len(ids) > 1:
            flags.append(f"several labels next to one dish: {', '.join(map(str, ids))}")
        c['label_crop'] = ''
        if not c['dish'] and crops:
            lc = min(crops, key=lambda l: math.hypot(c['xy'][0] - l['center'][0], c['xy'][1] - l['center'][1]))
            x, y, w, h = lc['box']; pad = int(0.08 * max(w, h))
            im = bgr[max(0, y - pad):y + h + pad, max(0, x - pad):x + w + pad]
            f = outdir / 'labels' / f"{path.stem}_{c['k']}.jpg"
            cv2.imwrite(str(f), im, [cv2.IMWRITE_JPEG_QUALITY, 90])
            c['label_crop'] = f.name
        elif ids:                                           # crop around the printed label, for the label page
            mk = next(m for m in markers if m['id'] == ids[0])
            cx_, cy_ = mk['center']; s_ = int(mk['side_px'] * 1.2)
            im = bgr[max(0, int(cy_) - s_):int(cy_) + s_, max(0, int(cx_) - s_):int(cx_) + s_]
            f = outdir / 'labels' / f"{path.stem}_{c['k']}.jpg"
            cv2.imwrite(str(f), im, [cv2.IMWRITE_JPEG_QUALITY, 90])
            c['label_crop'] = f.name
    # pass 1: leaves per container
    leaf_lab = np.zeros((H, W), np.uint16)
    cls_all = np.zeros((H, W), np.uint8)
    found = []                                          # (container, label image, leaf no. k, position, centroid)
    for c in containers:
        region = np.zeros((H, W), np.uint8)
        if c['kind'] == 'dish':
            cv2.circle(region, (int(c['xy'][0]), int(c['xy'][1])), int(c['r_px'] * P['paper_edge']), 1, -1)  # inside the glass wall
            paper = paper_colour(lab, c['xy'][0], c['xy'][1], c['r_px'])
        else:
            region[:] = 1
            for mk in markers:
                cv2.fillPoly(region, [np.array(mk['corners'], np.int32)], 0)
            paper = np.median(lab.reshape(-1, 3), 0)
        c['paper_lab'] = [round(float(x), 1) for x in paper]
        region[label_mask > 0] = 0
        m, T = leaf_mask(lab, region, paper)
        if c['kind'] == 'dish' and T < 11:             # condensation / haze: little contrast between paper and leaves
            flags.append('low contrast in dish (condensation or haze?)')
        exp = (expected or {}).get(c['dish']) if c['dish'] else None
        ll = split_leaves(m, ppc, exp)
        ll, dropped = keep_leaves(ll, lab, exp or (P['leaves_per_dish'] or None))
        if dropped:
            c['ignored_pieces'] = dropped
        nl = int(ll.max())
        if exp and nl != exp:
            flags.append(f"dish {c['dish'] or c['k'] + 1}: {nl} leaves found, sample map has {exp}")
        cents = []
        for k in range(1, nl + 1):
            ys, xs = np.nonzero(ll == k)
            cents.append((float(xs.mean()), float(ys.mean())))
        pos = number_leaves(cents, c['xy'], c.get('up', (0.0, -1.0)))
        c['n_leaves'] = nl
        for k in range(1, nl + 1):
            found.append((c, ll, k, pos[k - 1], cents[k - 1]))
    # healthy green of this photo: from leaves that are still mostly green
    refs = []
    for c, ll, k, _, _ in found:
        leaf = (ll == k).astype(np.uint8)
        x, y, w, h = cv2.boundingRect(leaf)
        ref, frac = healthy_colour(lab[y:y + h, x:x + w], leaf[y:y + h, x:x + w], with_fraction=True)
        refs.append((ref, frac))
    good = [r for r, f in refs if r is not None and f > 0.25]
    photo_ref = tuple(np.median(good, 0)) if good else None
    # pass 2: lesions per leaf
    leaves = []
    for n, ((c, ll, k, position, cent), (ref, frac)) in enumerate(zip(found, refs), 1):
        leaf = (ll == k).astype(np.uint8)
        leaf = trim_slivers(leaf, ppc)
        x, y, w, h = cv2.boundingRect(leaf)
        sl = (slice(y, y + h), slice(x, x + w))
        href, ref_from = ref, 'leaf'
        if ref is None or frac < 0.25 or (photo_ref is not None and np.linalg.norm(np.subtract(ref, photo_ref)) > 15):
            # too little green left on this leaf to trust its own colour: the other leaves', else a typical green
            href, ref_from = (photo_ref, 'other leaves') if photo_ref is not None else (DEFAULT_GREEN, 'typical leaf green')
        cls, _ = classify(lab[sl], leaf[sl], ppc, healthy=href)
        plug = find_plug(cls, leaf[sl], ppc, lab[sl], href)
        les, plug_m, other = lesion_mask(cls, leaf[sl], plug, ppc)
        cls_out = cls.copy()
        cls_out[(les > 0) & np.isin(cls, (CLASS['healthy'], CLASS['chlorotic']))] = CLASS['soaked']   # holes inside the lesion
        cls_out[(les == 0) & np.isin(cls, LESION)] = CLASS['healthy']
        cls_out[plug_m > 0] = CLASS['plug']
        plug_full = (plug[0] + x, plug[1] + y, plug[2]) if plug else None
        outl = auto_outlines(leaf[sl], les, cls_out, ppc, (x, y))
        lf2, les, cls_out = parts_masks(outl, (h, w), (x, y), cls_out)
        if lf2.any():                                   # the measured leaf is the smoothed outline
            leaf = np.zeros_like(leaf); leaf[sl] = lf2
        t = traits(leaf[sl], les, cls_out, ppc, plug)
        t['other_discoloured_cm2'] = round(float(other.sum()) / ppc ** 2, 4)
        leaf_lab[sl][leaf[sl] > 0] = n
        cls_all[sl][leaf[sl] > 0] = cls_out[leaf[sl] > 0]
        lf_flags = []
        if not plug:
            lf_flags.append('no plug found')
        if t['other_discoloured_cm2'] > max(0.5, t['lesion_area_cm2'] or 0):
            lf_flags.append('discoloured tissue away from the plug: check the plug position / lesion')
        if (cls == CLASS['glare']).sum() > 0.03 * leaf.sum():
            lf_flags.append('glare')
        if (cv2.dilate(leaf, disk(2)) & (ll > 0) & (ll != k)).any():
            lf_flags.append('touches another leaf')
        leaves.append(dict(n=n, container=c['k'], dish=c['dish'], position=position,
                           centroid=[round(v, 1) for v in cent], bbox=[int(x), int(y), int(w), int(h)],
                           plug=[round(v, 1) for v in plug_full] if plug_full else None,
                           healthy_lab=[round(float(v), 1) for v in href], healthy_from=ref_from, traits=t, flags=lf_flags,
                           outlines=outl))
    cv2.imwrite(str(outdir / 'masks' / f'{path.stem}_leaves.png'), leaf_lab)
    cv2.imwrite(str(outdir / 'masks' / f'{path.stem}_class.png'), cls_all)
    draw_qc(bgr, leaf_lab, cls_all, leaves, containers, outdir / 'qc' / f'{path.stem}_qc.jpg')
    return dict(image=path.name, photo_path=str(path), photo_time=photo_time(path), work_size=[W, H],
                px_per_cm=round(float(ppc), 4), scale_from=scale_from, flags='; '.join(dict.fromkeys(flags)),
                containers=containers, markers=[{k: v for k, v in m.items() if k != 'corners'} for m in markers],
                leaves=leaves, settings={k: P[k] for k in ('dish_mm', 'plug_mm', 'sensitivity', 'leaf_order', 'scale', 'leaves_per_dish')})


# ---------------------------------------------------------------- editable outlines of the parts of a leaf
# Every leaf is described by four outlines a person can see and edit: the leaf edge, the lesion edge (necrotic +
# water-soaked + mycelium, from the plug), the necrotic (brown) part inside the lesion, and the chlorotic (yellow)
# halo or patches. Water-soaked = lesion - necrotic; chlorotic counts only outside the lesion. The traits are always
# computed from these outlines, so editing an edge changes the numbers in the same way as the automatic measurement.
PARTS = ('leaf', 'lesion', 'necrotic', 'chlorotic')


def mask_polys(m, ppc, smooth_cm=0.04, min_cm2=0.01, spacing_cm=0.1, offset=(0, 0)):
    """Mask -> smooth outlines [[[x, y], ...], ...] (outer edges only), about one point per spacing_cm of edge."""
    m = (np.asarray(m) > 0).astype(np.uint8)
    if not m.any():
        return []
    pad = int(max(3, 3 * smooth_cm * ppc))
    mm = cv2.copyMakeBorder(m, pad, pad, pad, pad, cv2.BORDER_CONSTANT, value=0).astype(np.float32)
    sg = max(0.6, smooth_cm * ppc)
    mm = cv2.GaussianBlur(mm, (0, 0), sg) > 0.5
    cs, _ = cv2.findContours(mm.astype(np.uint8), cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_NONE)
    out = []
    eps, step = max(0.7, 0.012 * ppc), max(3.0, spacing_cm * ppc)
    for c in cs:
        if cv2.contourArea(c) < min_cm2 * ppc * ppc:
            continue
        a = cv2.approxPolyDP(c, eps, True).reshape(-1, 2).astype(float)
        if len(a) < 3:
            continue
        pts = []
        for i in range(len(a)):
            p0, p1 = a[i], a[(i + 1) % len(a)]
            k = max(1, int(math.ceil(np.linalg.norm(p1 - p0) / step)))
            for t in range(k):
                pts.append(p0 + (p1 - p0) * t / k)
        pts = np.array(pts) - pad + np.array(offset, float)
        out.append([[round(float(x), 1), round(float(y), 1)] for x, y in pts])
    out.sort(key=lambda q: -abs(cv2.contourArea(np.array(q, np.float32))))
    return out


def polys_mask(polys, shape, offset=(0, 0)):
    """Union of filled outlines (full-image coordinates) in a box of `shape` at `offset`."""
    m = np.zeros(shape[:2], np.uint8)
    for q in polys or []:
        if len(q) >= 3:
            a = np.round((np.array(q, float) - np.array(offset, float)) * 8).astype(np.int32)
            cv2.fillPoly(m, [a], 1, cv2.LINE_8, 3)              # 1/8 px precision
    return m


def auto_outlines(leaf, les, cls, ppc, offset=(0, 0)):
    """Outlines of the parts from the automatic masks of one leaf (in a box at `offset`)."""
    leaf = leaf > 0
    les = (les > 0) & leaf
    nec = ((cls == CLASS['necrotic']) & les).astype(np.uint8)
    nec = cv2.morphologyEx(nec, cv2.MORPH_OPEN, disk(max(1, 0.04 * ppc)))
    chl = ((cls == CLASS['chlorotic']) & leaf & ~les).astype(np.uint8)
    chl = cv2.morphologyEx(chl, cv2.MORPH_CLOSE, disk(max(1, 0.05 * ppc)))
    chl = cv2.morphologyEx(chl, cv2.MORPH_OPEN, disk(max(1, 0.04 * ppc)))
    # a halo touching the lesion: draw it around the lesion (the lesion is taken out again when measuring)
    halo = chl | (les.astype(np.uint8) & cv2.dilate(chl, disk(max(1, 0.1 * ppc))))
    halo = fill_holes(halo) if chl.any() else halo
    return dict(leaf=mask_polys(leaf, ppc, 0.03, 0.05, 0.12, offset),
                lesion=mask_polys(les, ppc, 0.04, 0.005, 0.08, offset),
                necrotic=mask_polys(nec, ppc, 0.04, 0.02, 0.08, offset),
                chlorotic=mask_polys(halo, ppc, 0.05, 0.05, 0.1, offset) if chl.sum() > 0.05 * ppc * ppc else [])


def parts_masks(outl, shape, offset=(0, 0), cls_auto=None):
    """Outlines -> (leaf, lesion, class map) in a box of `shape` at `offset`. Mycelium, plug and glare pixels of
    the automatic class map are kept where they fall inside the new parts."""
    leaf = polys_mask(outl.get('leaf'), shape, offset)
    les = polys_mask(outl.get('lesion'), shape, offset) & leaf
    nec = polys_mask(outl.get('necrotic'), shape, offset) & les
    chl = polys_mask(outl.get('chlorotic'), shape, offset) & leaf & (1 - les)
    cls = np.where(leaf > 0, CLASS['healthy'], CLASS['background']).astype(np.uint8)
    cls[les > 0] = CLASS['soaked']
    cls[nec > 0] = CLASS['necrotic']
    if cls_auto is not None and cls_auto.shape == cls.shape:
        for k in ('white', 'plug'):
            cls[(les > 0) & (cls_auto == CLASS[k])] = CLASS[k]
        cls[(leaf > 0) & (les == 0) & (cls_auto == CLASS['glare'])] = CLASS['glare']
    cls[chl > 0] = CLASS['chlorotic']
    return leaf, les, cls


def outline_box(outl, pad=4, shape=None):
    pts = [p for k in PARTS for q in (outl.get(k) or []) for p in q]
    if not pts:
        return None
    a = np.array(pts)
    x0, y0 = np.floor(a.min(0)).astype(int) - pad
    x1, y1 = np.ceil(a.max(0)).astype(int) + pad
    x0, y0 = max(0, x0), max(0, y0)
    if shape is not None:
        x1, y1 = min(shape[1], x1), min(shape[0], y1)
    return int(x0), int(y0), int(x1 - x0), int(y1 - y0)


# ---------------------------------------------------------------- drawing
COLOURS = {CLASS['soaked']: (255, 140, 40), CLASS['necrotic']: (40, 60, 230), CLASS['white']: (230, 80, 230),
           CLASS['plug']: (255, 255, 0), CLASS['glare']: (0, 255, 255), CLASS['chlorotic']: (0, 230, 255)}   # BGR


def draw_qc(bgr, leaf_lab, cls, leaves, containers, out_jpg, width=1600, extra=None):
    """Annotated photo: leaf outlines (green), lesion outline (red) with water-soaked (blue) / necrotic (red) tint,
    plug (cyan), leaf position numbers, dish edge (white) and dish number."""
    s = width / bgr.shape[1]
    im = cv2.resize(bgr, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    ll = cv2.resize(leaf_lab, (im.shape[1], im.shape[0]), interpolation=cv2.INTER_NEAREST)
    cc = cv2.resize(cls, (im.shape[1], im.shape[0]), interpolation=cv2.INTER_NEAREST)
    tint = im.copy()
    for c, col in COLOURS.items():
        if c != CLASS['glare']:
            tint[cc == c] = col
    im = cv2.addWeighted(im, 0.62, tint, 0.38, 0)
    les = np.isin(cc, LESION).astype(np.uint8)
    cs, _ = cv2.findContours(les, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    cv2.drawContours(im, cs, -1, (30, 30, 255), 2)
    for lf in leaves:
        m = (ll == lf['n']).astype(np.uint8)
        cs, _ = cv2.findContours(m, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        cv2.drawContours(im, cs, -1, (60, 230, 60), 2)
        x, y = int(lf['centroid'][0] * s), int(lf['centroid'][1] * s)
        txt = str(lf.get('position', '?'))
        cv2.putText(im, txt, (x - 10, y + 10), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (0, 0, 0), 6)
        cv2.putText(im, txt, (x - 10, y + 10), cv2.FONT_HERSHEY_SIMPLEX, 1.1, (255, 255, 255), 2)
        if lf.get('plug'):
            cv2.circle(im, (int(lf['plug'][0] * s), int(lf['plug'][1] * s)), max(3, int(lf['plug'][2] * s)), (255, 255, 0), 2)
    for c in containers:
        if c['kind'] == 'dish':
            cv2.circle(im, (int(c['xy'][0] * s), int(c['xy'][1] * s)), int(c['r_px'] * s), (255, 255, 255), 2)
            d = str(c.get('dish') or '')
            name = (f"dish {d}" if d.isdigit() else d) if d else f"dish ? ({c['k'] + 1})"
            org = (int((c['xy'][0] - c['r_px'] * 0.3) * s), max(30, int((c['xy'][1] - c['r_px'] * 1.03) * s)))
            cv2.putText(im, name, org, cv2.FONT_HERSHEY_SIMPLEX, 1.1, (0, 0, 0), 6)
            cv2.putText(im, name, org, cv2.FONT_HERSHEY_SIMPLEX, 1.1, (255, 255, 255), 2)
    if out_jpg:
        cv2.imwrite(str(out_jpg), im, [cv2.IMWRITE_JPEG_QUALITY, 88])
    return im
