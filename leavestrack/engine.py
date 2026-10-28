"""
engine.py - everything the app does, without any web code.

An *experiment* (workspace) is one folder; the app never changes what is in it and writes only into analysis/:

  <experiment>/photos/24h/ ... 48h/ ... 72h/       photos, one sub-folder per time point (any names with hours,
                                                    e.g. 24h, 48 hpi, T72, 3 dpi)
  <experiment>/samplemap/<lab sheet>.xlsx          the original sample sheet, as it is
  -> analysis/samplemap/samplemap.csv + .png        uniform sample map + picture of the dishes
  -> analysis/samplemap/samplemap_template.xlsx     blank standard sample map
  -> analysis/samplemap/dish_labels.pdf             printed dish labels
  -> analysis/results/<time point>/                 one *project* per time point (below)
  -> analysis/summary/leavestrack_summary.xlsx      all time points: leaves, growth, AUDPC, genotype means

A *project* (one time point) folder:
  project.json          settings: name, photo folder, hours, sample map, measuring settings
  cache/<photo>.json    automatic measurements of one photo (dishes, leaves, traits)
  masks/<photo>_leaves.png, _class.png   automatic leaf numbers and pixel classes (working size)
  qc/  labels/          annotated photos, dish-label crops
  corrections.json      everything changed by hand (never overwritten by re-measuring)
  corrections_masks/    leaf / lesion outlines redrawn by hand (one PNG per save, so undo works)
  history/<photo>.json  the state before each save (Undo last save)
  leaves.csv            export, corrections applied
  log/                  run logs
"""
import csv, json, logging, math, os, re, shutil, sys, threading, time, traceback
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

CORE = Path(__file__).resolve().parent / 'core'
sys.path.insert(0, str(CORE))
import lesion as LS                    # noqa: E402
import timecourse as TC                # noqa: E402

from . import samplemaps as SM         # noqa: E402

APP_HOME = Path.home() / '.leavestrack'
APP_HOME.mkdir(parents=True, exist_ok=True)
RECENT = APP_HOME / 'recent_projects.json'
RECENT_WS = APP_HOME / 'recent_experiments.json'
WS_FILE = 'experiment.json'
OUT = 'analysis'

SETTINGS = dict(dish_mm=90.0, plug_mm=5.0, sensitivity=1.0, leaf_order='rows', scale='dish', plug_under_lesion=True,
                leaves_per_dish=1, from_plug=True, inoculated='')
MEASURE_KEYS = ('dish_mm', 'plug_mm', 'sensitivity', 'leaf_order', 'scale', 'plug_under_lesion', 'leaves_per_dish', 'from_plug')
ORDERS = {'rows': 'Rows: left to right, then top to bottom (like reading)',
          'columns': 'Columns: top to bottom, then left to right',
          'clockwise': 'Clockwise from 12 o\'clock'}
TRAITS = ['leaf_area_cm2', 'lesion_area_cm2', 'pct_diseased', 'chlorotic_area_cm2', 'pct_chlorotic',
          'lesion_length_cm', 'lesion_width_cm', 'lesion_radius_mm', 'lesion_radius_max_mm', 'lesion_radius_eq_mm',
          'necrotic_area_cm2', 'soaked_area_cm2', 'other_discoloured_cm2', 'leaf_length_cm', 'leaf_width_cm']


# --------------------------------------------------------------------------- small helpers
def read_json(p, default=None):
    try:
        return json.loads(Path(p).read_text())
    except Exception:
        return default


def write_json(p, obj):
    p = Path(p)
    tmp = p.with_suffix(p.suffix + '.tmp')
    tmp.write_text(json.dumps(obj, indent=1, default=_jsonable))
    os.replace(tmp, p)


def _jsonable(o):
    if isinstance(o, np.integer):
        return int(o)
    if isinstance(o, np.floating):
        return float(o)
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, np.bool_):
        return bool(o)
    return str(o)


def _mtime(p):
    try:
        return os.stat(p).st_mtime
    except OSError:
        return 0


def write_csv(path, rows):
    keys = []
    for r in rows:
        for k in r:
            if k not in keys:
                keys.append(k)
    with open(path, 'w', newline='') as fh:
        w = csv.DictWriter(fh, keys); w.writeheader()
        for r in rows:
            w.writerow({k: ('' if v is None else round(v, 4) if isinstance(v, float) else v) for k, v in r.items()})


def recent_projects():
    out = []
    for p in read_json(RECENT, []) or []:
        if (Path(p) / 'project.json').exists():
            out.append(dict(path=p, name=(read_json(Path(p) / 'project.json', {}) or {}).get('name', Path(p).name)))
    return out


def remember(path):
    lst = [p for p in (read_json(RECENT, []) or []) if p != str(path)]
    write_json(RECENT, [str(path)] + lst[:19])


# The desktop app (desktop.py) puts its own native dialogs here; otherwise osascript is used.
DIALOGS = {}


def pick_folder(prompt='Choose a folder'):
    if 'folder' in DIALOGS:
        return DIALOGS['folder'](prompt) or ''
    if sys.platform != 'darwin':
        return ''
    import subprocess
    try:
        r = subprocess.run(['osascript', '-e', f'POSIX path of (choose folder with prompt "{prompt}")'],
                           capture_output=True, text=True, timeout=600)
        return r.stdout.strip().rstrip('/')
    except Exception:
        return ''


def pick_file(prompt='Choose a file'):
    if 'file' in DIALOGS:
        return DIALOGS['file'](prompt) or ''
    if sys.platform != 'darwin':
        return ''
    import subprocess
    try:
        r = subprocess.run(['osascript', '-e', f'POSIX path of (choose file with prompt "{prompt}")'],
                           capture_output=True, text=True, timeout=600)
        return r.stdout.strip()
    except Exception:
        return ''


def hours_of(name):
    """Hours after inoculation from a folder name: '24h', '48 hpi', 'T72', '3dpi', '72hrs' -> 24.0 ... or None."""
    s = name.lower().replace('_', ' ')
    if re.search(r'\d+\s*(n|and|&|\+|-|to)\s*\d+\s*(dpi|d|h|hpi)\b', s):    # '4n5dpi': two days in one folder
        return None
    m = re.search(r'(\d+(?:\.\d+)?)\s*(?:h|hr|hrs|hour|hours|hpi|hai)\b', s)
    if m:
        return float(m.group(1))
    m = re.search(r'(\d+(?:\.\d+)?)\s*(?:d|dpi|dai|day|days)\b', s)
    if m:
        return float(m.group(1)) * 24
    m = re.fullmatch(r't\s*(\d+(?:\.\d+)?)', s.strip())
    if m:
        return float(m.group(1))
    return None


def tp_label(hours):
    """24 -> '1dpi', 36 -> '36h' (whole days are shown as days)."""
    return f'{hours / 24:g}dpi' if hours % 24 == 0 else f'{hours:g}h'


def date_of(name):
    """'20250612_Ha_v2' -> '2025-06-12' (the experiment's start date from its folder name) or ''."""
    m = re.search(r'(20\d{2})(\d{2})(\d{2})', name)
    return f'{m.group(1)}-{m.group(2)}-{m.group(3)}' if m else ''


@lru_cache(maxsize=64)
def _png(path, mtime):
    im = cv2.imread(str(path), cv2.IMREAD_UNCHANGED)
    return im


def load_mask(path):
    p = Path(path)
    return _png(str(p), _mtime(p)) if p.exists() else None


def _hpi(photo_time, inoc):
    """Hours from inoculation to the photo, or None. A date without a time counts from midnight (that shifts every
    time point by the same amount, so growth rates and AUDPC are unchanged)."""
    import datetime as dt
    try:
        a = dt.datetime.strptime(photo_time[:16], '%Y-%m-%d %H:%M')
        inoc = inoc.strip()
        b = dt.datetime.strptime(inoc[:16], '%Y-%m-%d %H:%M') if len(inoc) >= 16 else dt.datetime.strptime(inoc[:10], '%Y-%m-%d')
        return round((a - b).total_seconds() / 3600, 2)
    except Exception:
        return None


# --------------------------------------------------------------------------- project = one time point
_REGISTRY, _REG_LOCK = {}, threading.Lock()


class Project:
    @classmethod
    def get(cls, path):
        """One shared Project per folder, so the photo list and counts are remembered between page refreshes."""
        path = Path(path).expanduser()
        key = str(path.resolve())
        with _REG_LOCK:
            p = _REGISTRY.get(key)
            if p is None:
                p = _REGISTRY[key] = cls(path)
            elif _mtime(path / 'project.json') != p._cfg_mtime:
                p.cfg = read_json(path / 'project.json', {})
                p._cfg_mtime = _mtime(path / 'project.json')
                p._photos = None
            return p

    def __init__(self, path):
        self.path = Path(path).expanduser()
        self.cfg = read_json(self.path / 'project.json', {}) or {}
        self._cfg_mtime = _mtime(self.path / 'project.json')
        for d in ('cache', 'masks', 'qc', 'labels', 'log', 'history', 'corrections_masks'):
            (self.path / d).mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._photos = None

    @classmethod
    def create(cls, path, name, photo_folders, hours=None, samplemap='', workspace='', settings=None):
        path = Path(path).expanduser()
        path.mkdir(parents=True, exist_ok=True)
        cfg = dict(name=name or path.name, photo_folders=[str(Path(f).expanduser()) for f in photo_folders if f],
                   hours=hours, timepoint=tp_label(hours) if hours is not None else '', samplemap=samplemap,
                   workspace=workspace, settings=dict(SETTINGS, **(settings or {})),
                   created=time.strftime('%Y-%m-%d %H:%M'))
        write_json(path / 'project.json', cfg)
        remember(path)
        return cls.get(path)

    def save_cfg(self, **kw):
        self.cfg.update(kw)
        write_json(self.path / 'project.json', self.cfg)
        self._cfg_mtime = _mtime(self.path / 'project.json')
        self._photos = None

    @property
    def settings(self):
        return dict(SETTINGS, **(self.cfg.get('settings') or {}))

    @property
    def label(self):
        return self.cfg.get('timepoint') or self.cfg.get('name') or self.path.name

    # ---- photos
    def photos(self):
        c = self._photos
        if c and time.time() - c[0] < 120:
            return c[1]
        out = []
        for folder in self.cfg.get('photo_folders', []):
            p = Path(folder)
            if p.is_dir():
                out += sorted((f for f in p.rglob('*') if f.suffix.lower() in LS.IMG_EXT and f.is_file()
                               and not any(part.startswith('.') for part in f.relative_to(p).parts)),
                              key=lambda f: (str(f.parent), f.name))
        self._photos = (time.time(), out)
        return out

    def photo_by_stem(self, stem):
        return next((f for f in self.photos() if f.stem == stem), None)

    def cache_file(self, stem):
        return self.path / 'cache' / f'{stem}.json'

    def record(self, stem):
        return read_json(self.cache_file(stem))

    # ---- sample map
    def samplemap(self):
        f = self.cfg.get('samplemap')
        if f and Path(f).exists():
            key = (f, _mtime(f))
            if getattr(self, '_sm', (None,))[0] != key:
                self._sm = (key, SM.read_uniform(f))
            return self._sm[1]
        return []

    def resolve_dish(self, value):
        """What a person typed for a dish -> dish number: a dish number, or a sample ID (MNSS6-8, nc 3 ...)."""
        v = str(value or '').strip()
        if not v or v.isdigit():
            return v
        import labelread
        key = labelread.norm_id(v)
        for r in self.samplemap():
            if labelread.norm_id(r['sample_id']) == key:
                return r['dish']
        return v

    def sample(self, dish, position):
        rows = self.samplemap()
        for r in rows:
            if r['dish'] == str(dish) and r['leaf_position'] == str(position):
                return r
        d = str(dish or '').strip()
        if d and not d.isdigit() and re.search(r'[-_. ]\d+$', d):
            return SM.from_id(d)                    # no sample map (or not in it): what the label says
        return {}

    def hosts(self):
        """Host abbreviations to look for on labels: from the sample map, else from the folder names (Ha_n_Gm)."""
        hs = [r['host'] for r in self.samplemap() if r.get('host')]
        names = ' '.join([str(self.cfg.get('workspace', '')), self.path.name] + [str(f) for f in self.cfg.get('photo_folders', [])])
        hs += re.findall(r'(?<![A-Za-z])([A-Z][a-z])(?![A-Za-z])', names)
        return tuple(dict.fromkeys(hs + ['Gm', 'Ha']))

    # ---- corrections (kept separately so re-measuring never loses them)
    def corrections(self):
        return read_json(self.path / 'corrections.json', {}) or {}

    def _hist_file(self, stem):
        return self.path / 'history' / f'{stem}.json'

    def _push_history(self, stem, before):
        f = self._hist_file(stem)
        h = read_json(f, []) or []
        h.append(before)
        write_json(f, h[-50:])

    def history_len(self, stem):
        return len(read_json(self._hist_file(stem), []) or [])

    def undo_save(self, stem):
        """Put this photo back to how it was before its last save. False if there is nothing to undo."""
        with self._lock:
            h = read_json(self._hist_file(stem), []) or []
            if not h:
                return False
            before = h.pop()
            c = self.corrections()
            if before:
                c[stem] = before
            else:
                c.pop(stem, None)
            write_json(self.path / 'corrections.json', c)
            write_json(self._hist_file(stem), h)
        return True

    def reset_auto(self, stem):
        """Back to the automatic measurement: drop redrawn outlines, changed values and hand measurements (undoable).
        Dish numbers, leaf positions, excluded leaves, notes and 'reviewed' stay."""
        with self._lock:
            c = self.corrections()
            old = c.get(stem, {})
            new = {k: v for k, v in old.items() if k in ('dishes', 'note', 'reviewed', 'excluded', 'run', 'role')}
            lv = {}
            for n, e in (old.get('leaves') or {}).items():
                if int(n) >= 1000:                          # leaves added by hand go
                    continue
                keep = {k: v for k, v in e.items() if k in ('position', 'excluded')}
                if keep:
                    lv[n] = keep
            if lv:
                new['leaves'] = lv
            if new == {k: v for k, v in old.items() if k != 'edited'}:
                return False
            self._push_history(stem, json.loads(json.dumps(old, default=_jsonable)))
            if new:
                c[stem] = new
            else:
                c.pop(stem, None)
            write_json(self.path / 'corrections.json', c)
        return True

    def set_correction(self, stem, leaves=None, dishes=None, **kw):
        """kw: photo-level fields (note, reviewed, excluded, measures; None removes).
        leaves: {n: {position, excluded, values, leaf_mask, lesion_mask, container, ...}} merged per leaf.
        dishes: {container k: dish number or None}."""
        with self._lock:
            c = self.corrections()
            self._push_history(stem, json.loads(json.dumps(c.get(stem, {}), default=_jsonable)))
            e = c.setdefault(stem, {})
            for k, v in kw.items():
                if v is None:
                    e.pop(k, None)
                else:
                    e[k] = v
            for k, d in (dishes or {}).items():
                ds = e.setdefault('dishes', {})
                d = self.resolve_dish(d) if d not in (None, '') else d
                if d in (None, ''):
                    ds.pop(str(k), None)
                else:
                    ds[str(k)] = str(d)
            for n, fields in (leaves or {}).items():
                le = e.setdefault('leaves', {}).setdefault(str(n), {})
                for k, v in fields.items():
                    if v is None or v == {}:
                        le.pop(k, None)
                    else:
                        le[k] = v
                if not le:
                    e['leaves'].pop(str(n))
            for k in ('dishes', 'leaves'):
                if k in e and not e[k]:
                    e.pop(k)
            e['edited'] = time.strftime('%Y-%m-%d %H:%M:%S')
            write_json(self.path / 'corrections.json', c)

    def assign(self, items, value):
        """A person checked that these photos (stem#k, in order, one card) are one sample: set its dish on every photo
        and make them one run, closed on both sides (the next photo starts its own run)."""
        dish = self.resolve_dish(value) if value not in (None, '') else None
        stems = [it.rsplit('#', 1)[0] for it in items]
        order = [f.stem for f in self.photos()]
        for i, it in enumerate(items):
            stem, k = it.rsplit('#', 1)
            kw = {}
            if k == '0':
                kw['run'] = 'new' if i == 0 else 'join'
            self.set_correction(stem, dishes={k: dish}, **kw)
        last = stems[-1]
        if last in order and order.index(last) + 1 < len(order):
            nxt = order[order.index(last) + 1]
            info = self.runs()[0]
            if nxt not in stems and nxt in info and not info[nxt]['has_label'] and \
                    (self.corrections().get(nxt, {}).get('run') != 'new'):
                self.set_correction(nxt, run='new')
        return dish

    def save_mask(self, stem, n, kind, mask):
        """Store a redrawn leaf / lesion outline (uint8 0/1 at working size) as a new file; returns its name."""
        name = f"{stem}__{n}__{kind}__{time.strftime('%Y%m%d%H%M%S')}{int(time.time() * 1000) % 1000:03d}.png"
        cv2.imwrite(str(self.path / 'corrections_masks' / name), (mask > 0).astype(np.uint8) * 255)
        return name

    def discard_corrections(self, keep_ids=True):
        """Throw away hand corrections before re-measuring; a copy is kept in corrections_backup/ (undo).
        keep_ids: keep checked dish numbers and leaf positions, drop everything else."""
        with self._lock:
            c = self.corrections()
            if not c:
                return 0
            bk = self.path / 'corrections_backup'
            bk.mkdir(exist_ok=True)
            write_json(bk / f"corrections_{time.strftime('%Y%m%d_%H%M%S')}.json", c)
            new = {}
            if keep_ids:
                for stem, e in c.items():
                    k = {kk: e[kk] for kk in ('dishes', 'run', 'role') if e.get(kk)}
                    lv = {n: {'position': x['position']} for n, x in (e.get('leaves') or {}).items()
                          if 'position' in x and int(n) < 1000}
                    if lv:
                        k['leaves'] = lv
                    if k:
                        new[stem] = k
            write_json(self.path / 'corrections.json', new)
            return sum(1 for s in c if c[s] != new.get(s))

    def undo_discard(self):
        bk = sorted((self.path / 'corrections_backup').glob('corrections_*.json'))
        if not bk:
            return False
        with self._lock:
            write_json(self.path / 'corrections.json', read_json(bk[-1], {}))
            bk[-1].rename(bk[-1].with_name('restored_' + bk[-1].name))
        return True

    # ---- dish numbers (printed labels certain; handwritten read by a reader and checked by a person)
    def dish_auto(self):
        return read_json(self.path / 'dish_auto.json', {}) or {}

    def detect_dishes(self, reader=None, progress=None):
        import labelread
        rows = [dict(plot=r['dish'], plot_id=r['sample_id'], range='', column='') for r in self.samplemap()
                if r['dish'].isdigit() and r['leaf_position'] in ('1', '')]
        crops, markers = [], {}
        info, runs = self.runs()
        for r in runs:
            stems = r if info[r[0]].get('multi') else [info[r[0]]['label_stem']]
            for st in stems:
                rec = self.record(st)
                for c in (rec.get('containers', []) if info[st].get('multi') else rec.get('containers', [])[:1]):
                    item = f"{st}#{c['k']}"
                    lc = self.path / 'labels' / c['label_crop'] if c.get('label_crop') else None
                    crops.append((item, lc if lc and lc.exists() else None))
                    if c.get('markers'):
                        markers[item] = c['markers']
        reader = reader or self.cfg.get('dish_reader') or labelread.default_reader()
        if reader not in labelread.available_readers():
            reader = labelread.default_reader()
        if not reader and not markers:
            raise RuntimeError('no label reader on this computer (Apple text recognition needs macOS); type the sample IDs')
        out = labelread.read_all(crops, rows, reader=reader, progress=progress, markers=markers, hosts=self.hosts())
        write_json(self.path / 'dish_auto.json', out)
        return out

    # ---- one photo with corrections applied
    def masks(self, stem):
        return (load_mask(self.path / 'masks' / f'{stem}_leaves.png'), load_mask(self.path / 'masks' / f'{stem}_class.png'))

    def outlines(self, stem, rec, cor_leaf, n, leaves_m=None, cls_m=None):
        """Outlines of the parts of leaf n (leaf, lesion, necrotic, chlorotic; full working-image coordinates) with
        the edited ones applied -> (outlines, automatic outlines)."""
        lf = next((l for l in rec.get('leaves', []) if int(l['n']) == int(n)), None)
        auto = (lf or {}).get('outlines')
        if auto is None:                                  # measured before outlines existed, or drawn by hand
            e0 = {k: v for k, v in (cor_leaf or {}).items() if k != 'outlines'}
            got = self._mask_leaf(stem, rec, e0, int(n), leaves_m, cls_m)
            auto = LS.auto_outlines(got[0], got[1], got[2], rec['px_per_cm'], got[3]) if got else {k: [] for k in LS.PARTS}
        out = dict(auto)
        for k, v in ((cor_leaf or {}).get('outlines') or {}).items():
            if k in LS.PARTS:
                out[k] = v
        return out, auto

    def leaf_masks(self, stem, rec, cor_leaf, n, leaves_m=None, cls_m=None):
        """(leaf mask, lesion mask, class map) of leaf n with edited outlines applied, cropped to a box.
        Returns (leaf, lesion, cls, (x, y)) or None."""
        if (cor_leaf or {}).get('outlines'):
            if leaves_m is None:
                leaves_m, cls_m = self.masks(stem)
            outl, _ = self.outlines(stem, rec, cor_leaf, n, leaves_m, cls_m)
            W, H = rec['work_size']
            box = LS.outline_box(outl, 4, (H, W))
            if not box or not outl.get('leaf'):
                return None
            x, y, w, h = box
            ca = cls_m[y:y + h, x:x + w] if cls_m is not None else None
            lf, les, cls = LS.parts_masks(outl, (h, w), (x, y), ca)
            if not lf.any():
                return None
            return lf, les, cls, (x, y)
        return self._mask_leaf(stem, rec, cor_leaf, n, leaves_m, cls_m)

    def _mask_leaf(self, stem, rec, cor_leaf, n, leaves_m=None, cls_m=None):
        if leaves_m is None:
            leaves_m, cls_m = self.masks(stem)
        lf_file = cor_leaf.get('leaf_mask'); le_file = cor_leaf.get('lesion_mask')
        H, W = rec['work_size'][1], rec['work_size'][0]
        if lf_file:
            leaf = load_mask(self.path / 'corrections_masks' / lf_file)
            leaf = None if leaf is None else (leaf > 0).astype(np.uint8)
        elif leaves_m is not None and n < 1000:
            leaf = (leaves_m == n).astype(np.uint8)
        else:
            leaf = None
        if leaf is None or not leaf.any():
            return None
        lesion_full = None
        if le_file:
            m = load_mask(self.path / 'corrections_masks' / le_file)
            lesion_full = None if m is None else (m > 0).astype(np.uint8)
        x, y, w, h = cv2.boundingRect(leaf)
        sl = (slice(y, y + h), slice(x, x + w))
        cls = cls_m[sl].copy() if cls_m is not None else np.zeros((h, w), np.uint8)
        lf = leaf[sl]
        if lesion_full is not None:
            les = lesion_full[sl] & lf
        else:
            les = (np.isin(cls, LS.LESION) & (lf > 0)).astype(np.uint8)
        return lf, les, cls, (x, y)

    # ---- runs: the photos of one dish taken one after another (lid on with its label, then lid off)
    def runs(self):
        """Photos in order, grouped into runs = one dish each. A photo with a label starts a run; photos without a
        label join the run before them (one per run: two label-less photos in a row are two dishes). A person can
        override where a run starts (corrections 'run': 'new' | 'join') and a photo's role ('label' | 'dish').
        Returns {stem: dict(run, role, has_label, dish, source, guess, conf, label_stem)} and the list of runs."""
        key = (len(self.photos()), _mtime(self.path / 'cache'), _mtime(self.path / 'corrections.json'),
               _mtime(self.path / 'dish_auto.json'))
        if getattr(self, '_runs', (None,))[0] == key:
            return self._runs[1], self._runs[2]
        cors, auto = self.corrections(), self.dish_auto()
        info, runs = {}, []
        for f in self.photos():
            rec = self.record(f.stem)
            if not rec or rec.get('status') != 'ok':
                continue
            cs = rec.get('containers') or [{}]
            if len(cs) > 1:                                 # several dishes in one photo: each dish is its own sample
                info[f.stem] = dict(run=len(runs), role='dish', has_label=True, multi=True)
                runs.append([f.stem]); continue
            has_label = bool(cs[0].get('label_crop') or cs[0].get('markers'))
            c = cors.get(f.stem, {})
            new = has_label or not runs or any(not info[s]['has_label'] for s in runs[-1]) or \
                any(info[s].get('multi') for s in runs[-1])
            if c.get('run') == 'new':
                new = True
            elif c.get('run') == 'join' and runs:
                new = False
            if new:
                runs.append([])
            runs[-1].append(f.stem)
            info[f.stem] = dict(run=len(runs) - 1, has_label=has_label)
        for ri, r in enumerate(runs):
            plain = [s for s in r if not info[s]['has_label']]
            for s in r:
                c = cors.get(s, {})
                role = info[s].get('role') or ('label' if info[s]['has_label'] and plain else 'dish')
                info[s]['role'] = c.get('role') or role
            # the dish of the run: a checked number on any of its photos, else a printed marker, else the reader's guess
            dish = src = guess = conf = ''
            label_stem = next((s for s in r if info[s]['has_label']), r[0])
            for s in r:
                ch = (cors.get(s, {}).get('dishes') or {}).get('0')
                if ch:
                    dish, src = ch, 'checked'; break
            if not dish:
                for s in r:
                    rec = self.record(s)
                    if rec and (rec.get('containers') or [{}])[0].get('dish'):
                        dish, src = rec['containers'][0]['dish'], 'marker'; break
            au = auto.get(f'{label_stem}#0', {})
            guess, conf = au.get('plot', ''), au.get('conf', '')
            if not dish and au.get('plot') and au.get('auto'):
                dish, src = au['plot'], 'auto'
            for s in r:
                info[s].update(dish=dish, source=src, guess=guess, conf=conf, label_stem=label_stem, n_in_run=len(r))
        self._runs = (key, info, runs)
        return info, runs

    def view(self, stem, _cors=None, _auto=None, detail=False):
        """Photo-level dict + list of leaves with corrections applied (dish numbers, positions, outlines, values)."""
        rec = self.record(stem)
        if rec is None:
            return None
        cor = (self.corrections() if _cors is None else _cors).get(stem, {})
        auto = self.dish_auto() if _auto is None else _auto
        v = dict(stem=stem, image=rec['image'], status=rec.get('status', 'ok'), error=rec.get('error', ''),
                 flags=rec.get('flags', ''), px_per_cm=rec.get('px_per_cm'), scale_from=rec.get('scale_from', ''),
                 photo_time=rec.get('photo_time', ''), excluded=bool(cor.get('excluded')), note=cor.get('note', ''),
                 reviewed=bool(cor.get('reviewed')), dishes=[], leaves=[])
        if v['status'] != 'ok':
            return v
        dish_of = {}
        rinfo = self.runs()[0].get(stem, {})
        v.update(role=rinfo.get('role', 'dish'), run=rinfo.get('run'), label_stem=rinfo.get('label_stem', ''),
                 n_in_run=rinfo.get('n_in_run', 1), has_label=rinfo.get('has_label', False))
        for c in rec.get('containers', []):
            au = auto.get(f"{stem}#{c['k']}", {})
            checked = (cor.get('dishes') or {}).get(str(c['k']))
            if checked:
                dish, src = checked, 'checked'
            elif c.get('dish'):
                dish, src = c['dish'], 'marker'
            elif c['k'] == 0 and rinfo.get('dish'):                    # from the run (the label photo before it)
                dish, src = rinfo['dish'], rinfo['source']
                au = dict(plot=rinfo.get('guess', ''), conf=rinfo.get('conf', ''))
            elif au.get('plot') and au.get('auto'):
                dish, src = au['plot'], 'auto'
            else:
                dish, src = '', ''
                if c['k'] == 0 and rinfo.get('guess'):
                    au = dict(plot=rinfo['guess'], conf=rinfo.get('conf', ''))
            dish_of[c['k']] = dish
            v['dishes'].append(dict(k=c['k'], kind=c['kind'], dish=dish, source=src, guess=au.get('plot', ''),
                                    sample_id=self.sample(dish, '1').get('sample_id', '') if dish else '',
                                    guess_sample=self.sample(au.get('plot', ''), '1').get('sample_id', '') if au.get('plot') else '',
                                    conf=au.get('conf', ''), n_leaves=c.get('n_leaves', 0), xy=c['xy'], r_px=c.get('r_px'),
                                    label_crop=c.get('label_crop', ''), markers=c.get('markers', [])))
        cl = cor.get('leaves') or {}
        need_masks = detail or any(('leaf_mask' in e or 'lesion_mask' in e or 'outlines' in e) for e in cl.values())
        leaves_m = cls_m = None
        if need_masks:
            leaves_m, cls_m = self.masks(stem)
        rows = [dict(lf) for lf in rec.get('leaves', [])]
        for n, e in cl.items():                              # leaves drawn by hand
            if int(n) >= 1000 and (e.get('leaf_mask') or (e.get('outlines') or {}).get('leaf')):
                rows.append(dict(n=int(n), container=e.get('container', 0), position=e.get('position', ''), traits={},
                                 plug=None, flags=['drawn by hand'], centroid=e.get('centroid', [0, 0])))
        for lf in rows:
            n = int(lf['n']); e = cl.get(str(n), {})
            t = dict(lf.get('traits') or {})
            redrawn = [k for k in ('leaf_mask', 'lesion_mask') if e.get(k)] + sorted((e.get('outlines') or {}).keys())
            if redrawn:
                got = self.leaf_masks(stem, rec, e, n, leaves_m, cls_m)
                if got:
                    l_m, les_m, c_m, (x0, y0) = got
                    plug = lf.get('plug')
                    plug_local = (plug[0] - x0, plug[1] - y0, plug[2]) if plug else None
                    t = LS.traits(l_m, les_m, c_m, rec['px_per_cm'], plug_local)
            over = e.get('values') or {}
            for k, val in over.items():
                t[k] = val
            if 'pct_diseased' not in over and ('leaf_area_cm2' in over or 'lesion_area_cm2' in over):
                la, ls_ = t.get('leaf_area_cm2'), t.get('lesion_area_cm2')
                t['pct_diseased'] = 100 * float(ls_) / float(la) if la else None
            k = e.get('container', lf.get('container', 0))
            dish = dish_of.get(k, '')
            pos = str(e.get('position', lf.get('position', '')))
            s = self.sample(dish, pos) if dish else {}
            row = dict(n=n, container=k, dish=dish, position=pos, position_checked='position' in e,
                       sample_id=s.get('sample_id', ''), host=s.get('host', ''), genotype=s.get('genotype', ''),
                       isolate=s.get('isolate', ''), treatment=s.get('treatment', ''), replicate=s.get('replicate', ''),
                       inoculation_time=s.get('inoculation_time', '') or self.settings.get('inoculated', ''),
                       excluded=bool(e.get('excluded')), redrawn=redrawn, overridden=sorted(over),
                       flags='; '.join(lf.get('flags') or []), plug=lf.get('plug'), centroid=lf.get('centroid'))
            if dish and not s:
                row['flags'] = '; '.join(x for x in (row['flags'], 'not in the sample map') if x)
            row.update({kk: t.get(kk) for kk in TRAITS})
            row['hpi'] = _hpi(v['photo_time'], row['inoculation_time']) if row['inoculation_time'] else None
            row['dpi'] = round(row['hpi'] / 24, 3) if row['hpi'] is not None else None
            v['leaves'].append(row)
        v['leaves'].sort(key=lambda r: (str(r['dish']), int(r['position']) if str(r['position']).isdigit() else 99))
        return v

    def table(self):
        """One row per photo (for the photo list)."""
        out, cors, auto = [], self.corrections(), self.dish_auto()
        for f in self.photos():
            v = self.view(f.stem, cors, auto)
            if not v:
                out.append(dict(stem=f.stem, image=f.name, status='not measured'))
                continue
            lv = [l for l in v['leaves'] if not l['excluded']]
            pcts = [l['pct_diseased'] for l in lv if l.get('pct_diseased') is not None]
            v2 = {k: v[k] for k in ('stem', 'image', 'status', 'error', 'flags', 'excluded', 'reviewed', 'note', 'px_per_cm', 'role', 'run')}
            v2.update(dishes=', '.join(d['dish'] or '?' for d in v['dishes']),
                      samples=', '.join(sorted({l['sample_id'] for l in lv if l['sample_id']})),
                      dish_ok=all(d['dish'] for d in v['dishes']),
                      dish_checked=all(d['source'] in ('checked', 'marker') for d in v['dishes']),
                      n_leaves=len(lv), mean_pct=sum(pcts) / len(pcts) if pcts else None,
                      leaf_flags=sum(1 for l in lv if l['flags']),
                      edited=sum(1 for l in v['leaves'] if l['redrawn'] or l['overridden']),
                      unmatched=sum(1 for l in lv if not l['sample_id']))
            out.append(v2)
        return out

    def leaf_rows(self):
        """One row per leaf (export), corrections applied; excluded photos and leaves left out."""
        rows, cors, auto = [], self.corrections(), self.dish_auto()
        for f in self.photos():
            v = self.view(f.stem, cors, auto)
            if not v or v['status'] != 'ok' or v['excluded'] or v.get('role') == 'label':
                continue
            for l in v['leaves']:
                if l['excluded']:
                    continue
                r = dict(timepoint=self.label, hours=self.cfg.get('hours'), hpi=l['hpi'], dpi=l['dpi'], image=v['image'],
                         photo_time=v['photo_time'], sample_id=l['sample_id'], dish=l['dish'],
                         leaf_position=l['position'], host=l['host'], genotype=l['genotype'], isolate=l['isolate'],
                         treatment=l['treatment'], replicate=l['replicate'])
                r.update({k: l.get(k) for k in TRAITS})
                r.update(px_per_cm=v['px_per_cm'], scale_from=v['scale_from'], outline_redrawn=';'.join(l['redrawn']),
                         values_overridden=';'.join(l['overridden']), flags=l['flags'], photo_flags=v['flags'],
                         reviewed='yes' if v['reviewed'] else '', note=v['note'],
                         dish_sort=int(l['dish']) if str(l['dish']).isdigit() else 10 ** 6)
                rows.append(r)
        return rows


# --------------------------------------------------------------------------- measuring
class Runner:
    """Measures the photos of one project in a background thread. One runner per project."""
    _runners = {}

    @classmethod
    def get(cls, project):
        key = str(project.path)
        if key not in cls._runners:
            cls._runners[key] = cls(project)
        return cls._runners[key]

    def __init__(self, project):
        self.p = project
        self.stop_flag = False
        self.state = dict(running=False, queued=False, done=0, total=0, current='', started='', message='', errors=0)

    def start(self, redo=False, only=None):
        if self.state.get('running') or self.state.get('queued'):
            return False
        self.stop_flag = False
        self.state.update(queued=True, message='waiting for the other time point(s) to finish' if _QUEUE.busy() else 'starting')
        _QUEUE.put(self, redo, only)
        return True

    def stop(self):
        self.stop_flag = True
        if self.state.get('queued'):
            self.state.update(queued=False, message='stopped')

    def _logger(self):
        lg = logging.getLogger(f'leavestrack.{self.p.path}')
        if not lg.handlers:
            fh = logging.FileHandler(self.p.path / 'log' / f"run_{time.strftime('%Y%m%d_%H%M%S')}.log")
            fh.setFormatter(logging.Formatter('%(asctime)s %(levelname)s %(message)s'))
            lg.addHandler(fh); lg.setLevel(logging.INFO)
        return lg

    def _run(self, redo, only):
        p = self.p
        lg = self._logger()
        st = p.settings
        settings = {k: st[k] for k in MEASURE_KEYS}
        expected = SM.leaves_per_dish(p.samplemap()) if p.samplemap() else None
        p._photos = None
        photos = p.photos()
        if only:
            photos = [f for f in photos if f.stem in set(only)]
        todo = [f for f in photos if redo or only or not p.cache_file(f.stem).exists()]
        nw = n_workers(len(todo))
        self.state.update(running=True, queued=False, done=0, total=len(todo), current='', errors=0,
                          started=time.strftime('%H:%M:%S'),
                          message=f'{len(todo)} photo(s) to measure on {nw} processor core(s)')
        lg.info('run: %d photos, settings %s, %d worker(s)', len(todo), settings, nw)
        measured = {}
        for f in p.photos():
            r = p.record(f.stem)
            if r and r.get('px_per_cm') and 'median' not in str(r.get('scale_from', '')):
                measured[f] = r['px_per_cm']
        t0 = time.time()
        no_scale = []

        def finish(f, rec):
            if rec.get('status') == 'no_scale':
                no_scale.append(f)
                return
            if rec.get('status') == 'ok':
                if 'median' not in str(rec.get('scale_from', '')) and rec.get('px_per_cm'):
                    measured[f] = rec['px_per_cm']
                lg.info('%s ok: %d dish(es), %d leaves, %s', f.name, len(rec.get('containers', [])),
                        len(rec.get('leaves', [])), rec.get('flags', ''))
            else:
                self.state['errors'] += 1
                lg.warning('%s FAILED %s', f.name, rec.get('error'))
            write_json(p.cache_file(f.stem), rec)
            self.state['done'] += 1
            done = self.state['done']; el = time.time() - t0
            left = (len(todo) - done) * el / max(1, done)
            self.state.update(current=f.name, message=f'{done}/{len(todo)} measured on {nw} core(s), about {left / 60:.0f} min left')

        task = lambda f, fb=None: dict(photo=str(f), outdir=str(p.path), P=settings, fallback_ppc=fb, expected=expected)
        stopped = False
        if nw > 1:
            import multiprocessing as mp
            from concurrent.futures import ProcessPoolExecutor, as_completed
            with ProcessPoolExecutor(max_workers=nw, mp_context=mp.get_context('spawn')) as ex:
                futs = {ex.submit(measure_one, task(f)): f for f in todo}
                for fu in as_completed(futs):
                    f = futs[fu]
                    if fu.cancelled():
                        continue
                    try:
                        rec = fu.result()
                    except Exception as e:
                        lg.warning('%s: worker failed (%s), measuring in the main process', f.name, e)
                        rec = measure_one(task(f))
                    finish(f, rec)
                    if self.stop_flag and not stopped:
                        stopped = True
                        for other in futs:
                            other.cancel()
        else:
            for f in todo:
                if self.stop_flag:
                    stopped = True
                    break
                self.state['current'] = f.name
                finish(f, measure_one(task(f)))
        for f in no_scale:              # no dish edge and no printed label: median scale of the folder
            same = [v for g, v in measured.items() if g.parent == f.parent]
            if len(same) >= 3 and not self.stop_flag:
                rec = measure_one(task(f, float(np.median(same))))
            else:
                rec = dict(image=f.name, photo_path=str(f), status='failed', error='NO_SCALE: no dish edge or printed label found')
            if rec.get('status') == 'no_scale':
                rec['status'] = 'failed'
            finish(f, rec)
        if stopped:
            self.state['message'] = f"stopped after {self.state['done']} photo(s)"
        else:
            self.state['message'] = f"finished: {self.state['done']} photo(s), {self.state['errors']} failed"
            if p.samplemap():
                try:
                    au = p.detect_dishes()
                    ok = sum(1 for a in au.values() if a.get('auto'))
                    self.state['message'] += f"; dish numbers known for {ok} of {len(au)} dishes"
                    if ok < len(au):
                        self.state['message'] += ', the rest need checking on Dish labels'
                except Exception as e:
                    lg.warning('dish numbers not read: %s', e)
                    self.state['message'] += f' (dish numbers not read: {e})'
        lg.info(self.state['message'])
        self.state.update(running=False, current='')


def n_workers(n_photos):
    """Processor cores to use: leave one free, about 1.5 GB of memory per worker, at most 8."""
    if n_photos < 4:
        return 1
    cpu = os.cpu_count() or 2
    try:
        ram_gb = os.sysconf('SC_PAGE_SIZE') * os.sysconf('SC_PHYS_PAGES') / 1e9
    except (ValueError, OSError, AttributeError):
        ram_gb = 8
    return int(max(1, min(cpu - 1, ram_gb // 1.5, 8, n_photos)))


def measure_one(task):
    """Measure one photo (runs in a worker process). Returns the cache record."""
    LS.P.update(task['P'])
    f = Path(task['photo'])
    rec = dict(image=f.name, photo_path=str(f), measured=time.strftime('%Y-%m-%d %H:%M:%S'))
    try:
        rec.update(LS.process(f, task['outdir'], expected=task.get('expected'), fallback_ppc=task.get('fallback_ppc')))
        rec['status'] = 'ok'
    except RuntimeError as e:
        if str(e).startswith('NO_SCALE') and not task.get('fallback_ppc'):
            rec.update(status='no_scale', error=str(e))
        else:
            rec.update(status='failed', error=str(e))
    except Exception as e:
        rec.update(status='failed', error=f'{type(e).__name__}: {e}', trace=traceback.format_exc(limit=3))
    return rec


class _Queue:
    def __init__(self):
        import queue
        self.q, self.current = queue.Queue(), None
        threading.Thread(target=self._work, daemon=True).start()

    def put(self, runner, redo, only):
        self.q.put((runner, redo, only))

    def busy(self):
        return self.current is not None or not self.q.empty()

    def _work(self):
        while True:
            runner, redo, only = self.q.get()
            if runner.stop_flag or not runner.state.get('queued'):
                continue
            self.current = runner
            try:
                runner._run(redo, only)
            except Exception as e:
                runner.state.update(running=False, queued=False, message=f'error: {e}')
            self.current = None


_QUEUE = _Queue()


# --------------------------------------------------------------------------- drawing with corrections
def overlay(project, stem, width=1400, maps_only=False):
    """Annotated photo with the corrections applied (redrawn outlines, dish numbers, positions)."""
    p = project
    rec, v = p.record(stem), p.view(stem, detail=True)
    src = p.photo_by_stem(stem)
    if not rec or src is None or rec.get('status') != 'ok':
        return None
    bgr = _work_image(str(src), _mtime(src), rec['work_size'][0])
    leaves_m, cls_m = p.masks(stem)
    if leaves_m is None:
        return None
    lab = leaves_m.copy(); cls = cls_m.copy()
    cl = p.corrections().get(stem, {}).get('leaves') or {}
    for l in v['leaves']:
        e = cl.get(str(l['n']), {})
        if not (e.get('leaf_mask') or e.get('lesion_mask') or e.get('outlines')):
            continue
        got = p.leaf_masks(stem, rec, e, l['n'], leaves_m, cls_m)
        if not got:
            continue
        lf, les, c, (x, y) = got
        h, w = lf.shape
        if l['n'] < 1000:
            if e.get('outlines'):
                cls[lab == l['n']] = 0
            lab[lab == l['n']] = 0
        sub = lab[y:y + h, x:x + w]; sub[lf > 0] = l['n']
        csub = cls[y:y + h, x:x + w]
        if e.get('outlines'):
            csub[lab[y:y + h, x:x + w] == l['n']] = c[lab[y:y + h, x:x + w] == l['n']]
        else:
            csub[(lf > 0) & (les > 0) & ~np.isin(csub, LS.LESION)] = LS.CLASS['soaked']
            csub[(lf > 0) & (les == 0) & np.isin(csub, LS.LESION)] = LS.CLASS['healthy']
    leaves = [dict(n=l['n'], centroid=l['centroid'] or [0, 0], position=('×' if l['excluded'] else l['position']),
                   plug=l['plug']) for l in v['leaves']]
    for l, row in zip(leaves, v['leaves']):
        if row['n'] >= 1000:
            ys, xs = np.nonzero(lab == row['n'])
            if len(xs):
                l['centroid'] = [float(xs.mean()), float(ys.mean())]
    conts = [dict(rec_c, dish=d['sample_id'] or d['dish']) for rec_c, d in zip(rec['containers'], v['dishes'])]
    if maps_only:
        return lab, cls
    return LS.draw_qc(bgr, lab, cls, leaves, conts, None, width=width)


def tint_png(project, stem, width=1400):
    """Transparent PNG with each pixel class in its colour (water-soaked, necrotic, mycelium, chlorotic, plug),
    the classes inside the edited outlines, for the 'pixel colours' layer of the review page."""
    got = overlay(project, stem, width, maps_only=True)
    if got is None:
        return None
    lab, cls = got
    H, W = cls.shape
    hh = int(round(H * width / W))
    cc = cv2.resize(cls, (width, hh), interpolation=cv2.INTER_NEAREST)
    out = np.zeros((hh, width, 4), np.uint8)
    for c, col in LS.COLOURS.items():
        if c in (LS.CLASS['glare'],):
            continue
        out[cc == c, :3] = col
        out[cc == c, 3] = 255
    return cv2.imencode('.png', out)[1].tobytes()


@lru_cache(maxsize=8)
def _work_image(path, mtime, width):
    im = LS.load_image(path, LS.P['work_long_side'])
    if im.shape[1] != width:                       # same size as when measured
        im = cv2.resize(im, (width, int(round(im.shape[0] * width / im.shape[1]))), interpolation=cv2.INTER_AREA)
    return im


def contours(project, stem, n, kind):
    """Outline(s) of leaf n ('leaf') or its lesion ('lesion') in working pixels, for the outline editor."""
    p = project
    rec = p.record(stem)
    e = (p.corrections().get(stem, {}).get('leaves') or {}).get(str(n), {})
    got = p.leaf_masks(stem, rec, e, int(n))
    if not got:
        return []
    lf, les, _, (x, y) = got
    m = lf if kind == 'leaf' else les
    cs, _ = cv2.findContours(m.astype(np.uint8), cv2.RETR_CCOMP, cv2.CHAIN_APPROX_SIMPLE)
    return [(c.reshape(-1, 2) + [x, y]).tolist() for c in cs if len(c) >= 3]


# --------------------------------------------------------------------------- export
def export(project):
    """leaves.csv (+ hand_measurements.csv, dish_labels.csv) for one time point, corrections applied."""
    p = project
    rows = p.leaf_rows()
    if not rows:
        raise RuntimeError('nothing to export yet - measure some photos first')
    write_csv(p.path / 'leaves.csv', [{k: v for k, v in r.items() if k != 'dish_sort'} for r in rows])
    hand = []
    for stem, c in sorted(p.corrections().items()):
        for i, m in enumerate(c.get('measures') or [], 1):
            hand.append(dict(image=stem, n=i, kind=m.get('kind', ''), value=m.get('value', ''), unit=m.get('unit', ''),
                             used_for=m.get('label', ''), px_per_cm=m.get('px_per_cm', ''),
                             points_xy=json.dumps(m.get('pts', []))))
    if hand:
        write_csv(p.path / 'hand_measurements.csv', hand)
    labs = []
    for t in p.table():
        if t.get('status') == 'ok':
            v = p.view(t['stem'])
            for d in v['dishes']:
                labs.append(dict(image=v['image'], dish_in_photo=d['k'] + 1, dish=d['dish'], source=d['source'],
                                 automatic_read=d['guess'], confidence=d['conf']))
    if labs:
        write_csv(p.path / 'dish_labels.csv', labs)
    return p.path / 'leaves.csv'


def write_xlsx(path, sheets, readme):
    import openpyxl
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter
    wb = openpyxl.Workbook()
    ws = wb.active; ws.title = 'README'
    for line in readme:
        ws.append([line])
    ws.column_dimensions['A'].width = 120
    head = PatternFill('solid', fgColor='DCEFE4')
    for name, rows in sheets:
        if not rows:
            continue
        ws = wb.create_sheet(name)
        keys = []
        for r in rows:
            for k in r:
                if k not in keys:
                    keys.append(k)
        ws.append(keys)
        for c in ws[1]:
            c.font = Font(bold=True); c.fill = head
        for r in rows:
            ws.append([None if r.get(k) in ('', None) else (round(r[k], 4) if isinstance(r.get(k), float) else r.get(k)) for k in keys])
        ws.freeze_panes = 'B2'
        for i, k in enumerate(keys, 1):
            ws.column_dimensions[get_column_letter(i)].width = max(9, min(26, len(k) + 2))
        ws.auto_filter.ref = ws.dimensions
    wb.save(path)


README = [
    'LeavesTrack summary - detached-leaf assay, all time points of one experiment.',
    '',
    'leaves: one row per leaf (dish) and time point, hand corrections applied (excluded photos / leaves left out).',
    '  leaf_area_cm2, lesion_area_cm2, pct_diseased = lesion / leaf x 100.',
    '  lesion = water-soaked (duller green) + necrotic (tan / brown) tissue joined to the plug, with white mycelium',
    '  on it; the area under the plug counts as lesion once the lesion surrounds the plug (setting).',
    '  chlorotic_area_cm2 / pct_chlorotic: yellow halo outside the lesion, reported separately (not in the lesion).',
    '  other_discoloured_cm2: lesion-coloured patches not joined to the plug (not in the lesion; check if large).',
    '  lesion_length_cm / width_cm: longest caliper length and the width perpendicular to it.',
    '  lesion_radius_mm: mean distance from the plug centre to the lesion edge (max: largest);',
    '  lesion_radius_eq_mm: radius of a circle with the lesion area (used when no plug was found).',
    '  necrotic_area_cm2 / soaked_area_cm2: the automatic colour split inside the lesion.',
    '  hpi / dpi: hours / days from inoculation to the photo (photo time - inoculation time);',
    '  hours: nominal time point from the folder name.',
    'per_leaf: one row per leaf: values at each time point, growth between time points and overall',
    '  (least-squares slope) per day, AUDPC by trapezoids of % diseased (%-days), of lesion area as % of the leaf',
    '  area at the first time point (%-days; steadier when mycelium hides the leaf edge late), and of lesion area',
    '  (cm2-days); time_basis says whether photo times or folder names were used.',
    'per_genotype: mean, SD, SE and n of the per-leaf values by host x genotype x isolate x treatment.',
    'checks: leaves to look at (missing time points, leaf area changing > 25 %, a sample in two photos ...).',
    'photos: scale and notes per photo.',
]


# --------------------------------------------------------------------------- workspace = one experiment folder
def _photo_root(root):
    for d in ('photos', 'Photos', 'Raw_photo', 'raw_photos', 'Images', 'images', 'Pictures'):
        if (root / d).is_dir():
            return root / d
    return root


def samplemap_source(root):
    for d in ('samplemap', 'sample_map', 'samplemaps', 'Samplemap', 'SampleMap', 'sample map'):
        if (root / d).is_dir():
            return SM.find_source(root / d)
    files = [f for f in root.iterdir() if f.is_file() and f.suffix.lower() in ('.xlsx', '.csv')
             and not f.name.startswith(('~$', '.')) and re.search(r'sample|layout|map', f.name, re.I)]
    return files[0] if files else None


def _has_photos(d):
    return any(f.suffix.lower() in LS.IMG_EXT and not f.name.startswith('.') for f in d.rglob('*'))


def _is_experiment(d):
    """A folder whose photos sit in sub-folders (its time points), or that has its own sample map."""
    if any((d / x).is_dir() for x in ('samplemap', 'sample_map', 'photos')):
        return True
    loose = any(f.is_file() and f.suffix.lower() in LS.IMG_EXT for f in d.iterdir())
    subs = [x for x in d.iterdir() if x.is_dir() and not x.name.startswith('.') and x.name != OUT and _has_photos(x)]
    return bool(subs) and not loose


def scan_workspace(root):
    """Time-point photo folders and the sample sheet of one experiment folder. Nothing is written."""
    root = Path(root).expanduser()
    if not root.is_dir():
        raise RuntimeError(f'folder not found: {root}')
    proot = _photo_root(root)
    skip = {OUT, 'samplemap', 'sample_map', 'samplemaps'}
    tps = []
    for d in sorted(x for x in proot.iterdir() if x.is_dir() and not x.name.startswith('.') and x.name.lower() not in skip):
        n = sum(1 for f in d.rglob('*') if f.suffix.lower() in LS.IMG_EXT and not f.name.startswith('.'))
        if not n:
            continue
        h = hours_of(d.name)
        tps.append(dict(folder=str(d), name=d.name, n_photos=n, hours=h, label=tp_label(h) if h is not None else d.name,
                        out=str(root / OUT / 'results' / (tp_label(h) if h is not None else d.name))))
    if not tps:
        n = sum(1 for f in proot.iterdir() if f.suffix.lower() in LS.IMG_EXT)
        raise RuntimeError(f'no time-point folders in {proot}' + (f' ({n} photos lie loose there: put them in one '
                                                                   f'folder per time point, e.g. 24h/, 48h/, 72h/)' if n else ''))
    # a folder that holds several experiments (each with its own time-point folders) is not one experiment
    exps = [t for t in tps if _is_experiment(Path(t['folder']))]
    if exps and len(exps) * 2 >= len(tps) and not any(t['hours'] is not None for t in tps):
        return dict(root=str(root), experiments=[dict(folder=t['folder'], name=t['name'], n_photos=t['n_photos'],
                    n_timepoints=sum(1 for x in Path(t['folder']).iterdir() if x.is_dir() and _has_photos(x)),
                    set_up=(Path(t['folder']) / OUT / WS_FILE).exists()) for t in tps],
                    old_setup=(root / OUT / WS_FILE).exists())
    tps.sort(key=lambda t: (t['hours'] is None, t['hours'] or 0, t['name']))
    for t in tps:
        t['exists'] = (Path(t['out']) / 'project.json').exists()
    src = samplemap_source(root)
    uniform = root / OUT / 'samplemap' / 'samplemap.csv'
    sm = dict(source=str(src or ''), source_name=src.name if src else '', uniform_exists=uniform.exists())
    if uniform.exists():
        rows = SM.read_uniform(uniform)
        sm.update(status='ok', how='uniform sample map already in analysis (kept)', leaves=len(rows),
                  dishes=len(SM.by_dish(rows)), warnings=SM.check(rows))
    elif src:
        try:
            rows, how, warn = SM.convert(src)
            sm.update(status='ok', how=how, leaves=len(rows), dishes=len(SM.by_dish(rows)), warnings=warn)
        except Exception as e:
            sm.update(status='error', how='', leaves=0, warnings=[str(e)])
    else:
        sm.update(status='missing', how='', leaves=0, warnings=['no sample sheet: put it in samplemap/ (any layout, '
                                                                 'or the template the app makes)'])
    return dict(root=str(root), photo_root=str(proot), out=str(root / OUT), timepoints=tps, samplemap=sm,
                inoculated=date_of(root.name))


def create_workspace(root, timepoints, settings=None):
    """Make the sample map and one project per time point, and remember the experiment."""
    root = Path(root).expanduser()
    out = root / OUT
    (out / 'samplemap').mkdir(parents=True, exist_ok=True)
    if not (out / 'samplemap' / 'samplemap_template.xlsx').exists():
        SM.make_template(out / 'samplemap' / 'samplemap_template.xlsx')
    old = read_json(out / WS_FILE, {}) or {}
    st = dict(SETTINGS)
    st.update(old.get('settings') or {})
    st.update(settings or {})
    sm_info = _make_samplemap(root, from_source=False)
    projects = []
    for t in timepoints:
        h = t.get('hours')
        h = float(h) if h not in (None, '') else None
        res = Path(t['out'])
        if h is not None:
            res = out / 'results' / tp_label(h)
        if (res / 'project.json').exists():
            p = Project.get(res)
            p.save_cfg(photo_folders=[t['folder']], hours=h, timepoint=tp_label(h) if h is not None else t['label'],
                       samplemap=sm_info.get('csv', ''), workspace=str(root), settings=st)
        else:
            Project.create(res, f"{root.name} {tp_label(h) if h is not None else t['label']}", [t['folder']], h,
                           sm_info.get('csv', ''), str(root), st)
        projects.append(str(res))
    write_json(out / WS_FILE, dict(root=str(root), projects=projects, samplemap=sm_info, settings=st,
                                   updated=time.strftime('%Y-%m-%d %H:%M')))
    lst = [w for w in (read_json(RECENT_WS, []) or []) if w != str(root)]
    write_json(RECENT_WS, [str(root)] + lst[:9])
    return root


def _make_samplemap(root, from_source=False):
    out = Path(root) / OUT
    uniform = out / 'samplemap' / 'samplemap.csv'
    title = f'{Path(root).name} sample map'
    try:
        if uniform.exists() and not from_source:
            return SM.finish(None, out, 'uniform sample map (kept; edit it and press Update)', title=title)
        src = samplemap_source(Path(root))
        if not src:
            return dict(error='no sample sheet in samplemap/', warnings=['no sample sheet: put it in samplemap/'])
        return SM.build(src, out, title)
    except Exception as e:
        return dict(error=str(e), warnings=[str(e)])


def recent_workspaces():
    return [w for w in (read_json(RECENT_WS, []) or []) if (Path(w) / OUT / WS_FILE).exists()]


class Workspace:
    def __init__(self, root):
        self.root = Path(root).expanduser()
        self.out = self.root / OUT
        self.cfg = read_json(self.out / WS_FILE)
        if not self.cfg:
            raise RuntimeError(f'{self.root} is not set up as an experiment yet')
        self.summary = self.out / 'summary'

    @property
    def settings(self):
        return dict(SETTINGS, **(self.cfg.get('settings') or {}))

    def projects(self):
        ps = [Project.get(p) for p in self.cfg['projects'] if (Path(p) / 'project.json').exists()]
        return sorted(ps, key=lambda p: (p.cfg.get('hours') is None, p.cfg.get('hours') or 0))

    def project(self, label):
        return next((p for p in self.projects() if p.label == label), None)

    def samplemap(self):
        return self.cfg.get('samplemap', {})

    def update_samplemap(self, from_source=False):
        info = _make_samplemap(self.root, from_source)
        self.cfg['samplemap'] = info
        write_json(self.out / WS_FILE, self.cfg)
        for p in self.projects():
            p.save_cfg(samplemap=info.get('csv', ''))
        return info

    def save_settings(self, **kw):
        st = self.settings
        for k, v in kw.items():
            if k in SETTINGS:
                st[k] = type(SETTINGS[k])(v) if not isinstance(SETTINGS[k], bool) else bool(v)
        self.cfg['settings'] = st
        write_json(self.out / WS_FILE, self.cfg)
        for p in self.projects():
            p.save_cfg(settings=st)
        return st

    def measure_all(self, redo=False):
        return sum(1 for p in self.projects() if Runner.get(p).start(redo=redo))

    def stop_all(self):
        for p in self.projects():
            Runner.get(p).stop()

    def export_all(self):
        """Each time point's leaves.csv, then one workbook with all time points, growth and AUDPC."""
        rows, done, skipped, photos = [], [], [], []
        for p in self.projects():
            try:
                export(p)
            except RuntimeError as e:
                skipped.append(f'{p.label} ({e})')
                continue
            rows += p.leaf_rows()
            done.append(p.label)
            for t in p.table():
                photos.append(dict(timepoint=p.label, image=t['image'], status=t.get('status'), dishes=t.get('dishes', ''),
                                   leaves=t.get('n_leaves', ''), px_per_cm=t.get('px_per_cm', ''), flags=t.get('flags', ''),
                                   excluded='yes' if t.get('excluded') else '', reviewed='yes' if t.get('reviewed') else ''))
        if not rows:
            raise RuntimeError('nothing to export yet - measure some photos first')
        def when(label):                                  # time points in the order they were photographed
            h = [r['hpi'] for r in rows if r['timepoint'] == label and r.get('hpi') is not None]
            if h:
                return float(np.median(h))
            p = self.project(label)
            return (p.cfg.get('hours') or 0) if p else 0
        tps = sorted(((lab, None) for lab in done), key=lambda t: when(t[0]))
        leaves, checks = TC.per_leaf(rows, tps)
        dup = {}
        for r in rows:
            dup.setdefault((r['timepoint'], r['sample_id'] or f"{r['dish']}/{r['leaf_position']}"), []).append(r['image'])
        for (tp, sid), ims in dup.items():
            if len(ims) > 1:
                checks.append(dict(sample_id=sid, check=f'{tp}: measured in {len(ims)} photos ({", ".join(ims[:3])}): '
                                                        f'exclude the extra photo(s)'))
        for r in rows:
            if not r['sample_id']:
                checks.append(dict(sample_id=f"{r['timepoint']} {r['image']}", check=f"leaf with dish '{r['dish']}' position "
                                                                                       f"{r['leaf_position']} not in the sample map"))
        groups = TC.per_group(leaves)
        self.summary.mkdir(parents=True, exist_ok=True)
        clean = [{k: v for k, v in r.items() if k != 'dish_sort'} for r in rows]
        write_csv(self.summary / 'leaves_all_timepoints.csv', clean)
        write_csv(self.summary / 'per_leaf.csv', leaves)
        write_csv(self.summary / 'per_genotype.csv', groups)
        xl = self.summary / 'leavestrack_summary.xlsx'
        write_xlsx(xl, [('leaves', clean), ('per_leaf', leaves), ('per_genotype', groups),
                        ('checks', checks), ('photos', photos)],
                   README + ['', f"Experiment: {self.root}", f"Time points: {', '.join(done)}",
                             f"Settings: {json.dumps(self.settings)}", f"Made: {time.strftime('%Y-%m-%d %H:%M')}"])
        return dict(path=str(xl), folder=str(self.summary), done=done, skipped=skipped, checks=len(checks),
                    leaves=len(leaves))
