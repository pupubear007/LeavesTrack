"""
labelread.py - dish number of every dish in every photo, for the app to fill in and a person to check.
(Taken from SoyPheno's plot-number reader; 'plot' in the code below means the dish number.)

  1. Printed dish labels (labelcodes.py): the marker ID is the dish number - certain.
  2. Otherwise the crop of a handwritten label next to the dish (labels/<photo>_<k>.jpg) is read by
     Apple's on-device handwriting recognition (macOS Vision) or a local open vision model in Ollama,
     and the text is matched to the dish numbers in the sample map.
  3. The photo order is used: dishes are usually photographed in order (hidden Markov model, forward-backward,
     dish+1 favoured). A dish whose own label was not read clearly takes the dish suggested by its neighbours,
     and is always marked for checking.
"""
import re
from pathlib import Path

import cv2
import numpy as np

AUTO_MIN = 0.9        # posterior needed (with the photo's own read agreeing) to use a plot without checking


def neighbours(rows):
    """Plots likely photographed next: plot+1 / plot-1 and field neighbours (range/column from the plot map)."""
    pos = {}
    for r in rows:
        try:
            pos[str(r['plot'])] = (int(r['range']), int(r['column']))
        except (KeyError, ValueError, TypeError):
            pass
    nb = {}
    for p in pos:
        s = set()
        if p.isdigit():
            s |= {str(int(p) + 1), str(int(p) - 1)}
        r0, c0 = pos[p]
        s |= {q for q, (r, c) in pos.items() if abs(r - r0) + abs(c - c0) == 1}
        nb[p] = s & set(pos) - {p}
    return nb


def reliability(e):
    """How cleanly the best plot matched the digits read (0..1); poor reads count for little."""
    best = max(e.values())
    return 1.0 / (1.0 + np.exp(-1.5 * (best + 3.0)))


def smooth(emis, plots, nb=None, p_stay=0.8, alpha=1.0, beta=0.8, use_rel=True):
    """Forward-backward over photos in order. emis: list of {plot: log-score} or None.
    nb: {plot: set of plots likely next} (beta of the switch probability goes to them).
    Returns (best plot, posterior) per photo."""
    N, T = len(plots), len(emis)
    idx = {p: i for i, p in enumerate(plots)}
    E = np.zeros((T, N))
    for t, e in enumerate(emis):
        if e:
            v = np.full(N, -50.0)
            for p, sc in e.items():
                v[idx[p]] = sc
            w = reliability(e) if use_rel else 1.0
            E[t] = np.maximum(alpha * w * (v - v.max()), -50.0)
    A = np.full((N, N), (1 - p_stay) / max(1, N - 1))
    if nb:
        for p, qs in nb.items():
            if p not in idx:
                continue
            q = [idx[x] for x in qs if x in idx]
            if not q:
                continue
            i = idx[p]
            A[i, :] = max(1e-9, (1 - p_stay) * (1 - beta) / max(1, N - 1 - len(q)))
            A[i, q] = (1 - p_stay) * beta / len(q)
    np.fill_diagonal(A, p_stay)
    A /= A.sum(1, keepdims=True)
    LA = np.log(A)

    def lse(a, axis=None):
        m = a.max(axis=axis, keepdims=True)
        return (m + np.log(np.exp(a - m).sum(axis=axis, keepdims=True))).squeeze(axis)

    F = np.zeros((T, N)); B = np.zeros((T, N))
    F[0] = E[0] - lse(E[0])
    for t in range(1, T):
        F[t] = E[t] + lse(F[t - 1][:, None] + LA, axis=0); F[t] -= lse(F[t])
    for t in range(T - 2, -1, -1):
        B[t] = lse(LA + (B[t + 1] + E[t + 1])[None, :], axis=1); B[t] -= lse(B[t])
    out = []
    for t in range(T):
        post = F[t] + B[t]; post -= lse(post)
        k = int(post.argmax()); kf = int(F[t].argmax())
        # (smoothed plot, its probability, forward-only plot = from this photo and the ones before it)
        out.append((plots[k], float(np.exp(post[k])), plots[kf]))
    return out

def norm_id(text):
    """'MNSS6-8 Rar' -> 'MNSS6-8RAR': upper case, separators (- _ . / space) to '-', other characters dropped."""
    t = re.sub(r'[\s_./]+', '-', str(text).upper())
    return re.sub(r'[^A-Z0-9-]', '', t).strip('-')


def candidates(plot_key_rows):
    """Strings that may be written on a label -> dish: the dish number, and the sample ID (e.g. MNSS6-8, NC-3)."""
    c = {}
    for r in plot_key_rows:
        p = str(r.get('plot', '')).strip()
        if not p.isdigit() or r.get('type') == 'fill':
            continue
        pid = str(r.get('plot_id', '') or '').strip()
        if pid and re.search(r'[A-Za-z]', pid):
            c['#' + norm_id(pid)] = p                  # '#': compared letters and digits, not digits only
        elif pid:
            c[pid] = p                                  # numeric sample ID such as 1980-4
        else:
            c[p] = p                                    # no sample ID: the dish number is what is written
    return c


# --------------------------------------------------------------------------- text readers
# Apple's on-device handwriting recognition (macOS Vision framework) and local open models run by Ollama
# return text such as "1 01", "IO1-22" or "201"; text_emissions turns that into plot scores.
LOOKALIKE = str.maketrans({'O': '0', 'o': '0', 'D': '0', 'Q': '0', 'U': '0', 'I': '1', 'l': '1', '|': '1', 'i': '1',
                           '!': '1', '/': '1', ']': '1', '[': '1', 'L': '1', 'T': '7', 'Z': '2', 'z': '2', 'S': '5',
                           's': '5', 'B': '8', 'G': '6', 'b': '6', 'g': '9', 'q': '9', 'A': '4', '_': '-', '~': '-',
                           '\u2013': '-', '\u2014': '-'})


def normalise(text):
    t = str(text).translate(LOOKALIKE)
    return ''.join(ch for ch in t if ch.isdigit() or ch == '-').strip('-')


def _edit(a, b):
    d = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        prev, d[0] = d[0], i
        for j, cb in enumerate(b, 1):
            prev, d[j] = d[j], min(d[j] + 1, d[j - 1] + 1, prev + (ca != cb))
    return d[-1]


def text_emissions(texts, cand):
    """texts: [(text, confidence 0-1)] -> {plot: log-score} or None.
    Exact match of a plot (or plot id such as 101-22) scores log(confidence); each wrong / missing digit costs 2."""
    best = {}
    for tt in texts:
        text, conf = tt[0], tt[1]
        t, ta = normalise(text), norm_id(text)
        if not t and not ta:
            continue
        lc = float(np.log(max(min(conf, 1.0), 0.02)))
        for s, plot in cand.items():
            if s.startswith('#'):                       # sample ID with letters: edit distance on letters + digits
                sid = s[1:]
                if not ta:
                    continue
                if re.search(r'(?<![A-Z0-9])' + re.escape(sid) + r'(?![0-9])', ta):
                    sc = lc
                else:
                    # a window followed by more digits (NC-1 inside NC-16) costs one more edit
                    d = min(_edit(ta[k:k + n], sid) + (1 if ta[k + n:k + n + 1].isdigit() else 0)
                            for n in {len(sid) - 1, len(sid), len(sid) + 1} if n > 0
                            for k in range(0, max(1, len(ta) - n + 1)))
                    sc = lc - 1.5 * d
                if sc > best.get(plot, -1e9):
                    best[plot] = sc
                continue
            if not t:
                continue
            if s in t:
                sc = lc - (0.3 if len(t) > len(s) + 1 else 0.0)
            else:
                d = min(_edit(t[k:k + n], s) for n in {len(s) - 1, len(s), len(s) + 1} if n > 0
                        for k in range(0, max(1, len(t) - n + 1)))
                sc = lc - 2.0 * d
            if sc > best.get(plot, -1e9):
                best[plot] = sc
    return best or None


# --------------------------------------------------------------------------- free reading (no sample map)
# Labels such as "Gm / NC-1 / 20250501 HW", "Ha 1980-2", "WI47-1 5.22.25 Rao": a host on its own line, then the
# sample ID (isolate or NC, a separator, the replicate); dates and initials are ignored.
HOST_LOOK = {'6M': 'GM', 'GN': 'GM', 'CM': 'GM', 'GRN': 'GM', 'HQ': 'HA', 'HO': 'HA', 'H4': 'HA', 'HG': 'HA'}
ID_RE = re.compile(r'(?<![A-Z0-9])([A-Z]{1,6}[0-9]{0,4}|[0-9]{3,5})(\s*[-_.~\u2013\u2014]\s*| )([0-9OIL|]{1,3})(?![0-9A-Z])')
DATE_LIKE = re.compile(r'^(\d{8}|\d{1,2}[./-]\d{1,2}[./-]\d{2,4})$')


TURN = {1: 0, 3: 180, 6: 90, 8: 270}      # degrees (clockwise) that make the writing upright on screen


def _digits(t):
    return t.translate(str.maketrans({'O': '0', 'I': '1', 'L': '1', '|': '1'}))


def parse_label(texts, hosts=('Gm', 'Ha')):
    """texts: [(text, confidence) or (text, confidence, orientation)] -> (sample ID such as 'Gm NC-1', score 0-1,
    host, orientation) or ('', 0, '', 0) when nothing like an ID was read. Reads of the same orientation are
    combined. Orientation: macOS CGImagePropertyOrientation (1 upright, 3 upside down, 6 / 8 turned)."""
    hosts = [h for h in hosts if h]
    hmap = {h.upper(): h for h in hosts}
    groups = {}
    for t in texts:
        groups.setdefault(t[2] if len(t) > 2 else 0, []).append((str(t[0]), float(t[1])))
    best = ('', 0.0, '', 0)
    for orient, lines in groups.items():
        host, hconf = '', 0.0
        for text, conf in lines:
            for w in re.findall(r'[A-Za-z0-9]+', text):
                W = HOST_LOOK.get(w.upper(), w.upper())
                if W in hmap and conf > hconf:
                    host, hconf = hmap[W], conf
        for text, conf in lines:
            T0 = re.sub(r'\s+', ' ', text.upper()).strip()
            # 'MN SS6_9': letters split by a space inside an isolate name are joined again (not after a host: 'GM NC-1')
            T1 = re.sub(r'\b([A-Z]+) (?=[A-Z]+[0-9]*[-_.~])',
                        lambda m: m.group(0) if HOST_LOOK.get(m.group(1), m.group(1)) in hmap else m.group(1), T0)
            for T in dict.fromkeys((T1, T0)):
                for m in ID_RE.finditer(T):
                    got = _score_id(m, conf, host, hconf, hmap)
                    if got and got[1] > best[1]:
                        best = got + (orient,)
    return best


def _score_id(m, conf, host, hconf, hmap):
    stem, rep = m.group(1), _digits(m.group(3))
    real = re.search(r'[0-9]', m.group(3)) or (m.group(2).strip() and len(m.group(3)) <= 2)   # 'NC_lO' = NC-10
    if not rep.isdigit() or not real or DATE_LIKE.match(m.group(0).replace(' ', '')):
        return None
    if stem.upper() in hmap or (stem.isdigit() and len(stem) == 4 and stem.startswith('20') and len(rep) == 2):
        return None                                        # "Gm 1" or a year
    sc = conf * (1.0 if any(c.isalpha() for c in stem) or len(stem) >= 4 else 0.8) * (0.8 if not m.group(2).strip() else 1.0)
    if host:
        sc = min(1.0, sc + 0.1 * hconf)
    sid = f'{stem}-{int(rep)}'
    return (f'{host} {sid}' if host else sid), round(sc, 3), host



def apple_available():
    try:
        import Vision  # noqa: F401  (pyobjc-framework-Vision, macOS only)
        return True
    except Exception:
        return False


def apple_texts(path):
    """macOS Vision text recognition at 4 orientations -> [(text, confidence)]."""
    import Vision
    from Foundation import NSURL
    url = NSURL.fileURLWithPath_(str(path))
    out = []
    for orient in (1, 3, 6, 8):            # up, 180 degrees, 90 cw, 90 ccw (CGImagePropertyOrientation)
        req = Vision.VNRecognizeTextRequest.alloc().init()
        req.setRecognitionLevel_(0)        # accurate
        req.setUsesLanguageCorrection_(False)
        req.setMinimumTextHeight_(0.05)
        h = Vision.VNImageRequestHandler.alloc().initWithURL_orientation_options_(url, orient, None)
        ok = h.performRequests_error_([req], None)
        if not (ok[0] if isinstance(ok, tuple) else ok):
            continue
        for obs in (req.results() or []):
            for c in obs.topCandidates_(3):
                out.append((str(c.string()), float(c.confidence()), orient))
    return out


OLLAMA = 'http://127.0.0.1:11434'


def ollama_models():
    """Models installed in a running Ollama (empty list if Ollama is not running)."""
    import json, urllib.request
    try:
        with urllib.request.urlopen(OLLAMA + '/api/tags', timeout=2) as r:
            return [m['name'] for m in json.load(r).get('models', [])]
    except Exception:
        return []


def ollama_texts(path, model_name, valid):
    """Ask a local vision model to read the plot number; the valid plot numbers are given as a hint."""
    import base64, json, urllib.request
    b64 = base64.b64encode(Path(path).read_bytes()).decode()
    hint = ', '.join(valid[:250])
    prompt = ('This photo shows a handwritten label of a Petri dish from a detached-leaf assay. '
              'Read the sample name on it (an isolate and replicate such as MNSS6-8, or NC-3 for a control). '
              'The writing may be rotated or upside down. '
              f'It should be one of: {hint}. '
              'Answer with JSON only: {"plot": "<what is written>", "confidence": <0 to 1>}. '
              'If nothing is written or it cannot be read, use "plot": "".')
    body = json.dumps(dict(model=model_name, prompt=prompt, images=[b64], stream=False, format='json',
                           options=dict(temperature=0, num_ctx=16384))).encode()
    req = urllib.request.Request(OLLAMA + '/api/generate', data=body, headers={'Content-Type': 'application/json'})
    with urllib.request.urlopen(req, timeout=300) as r:
        ans = json.load(r).get('response', '')
    try:
        d = json.loads(ans)
        text, conf = str(d.get('plot', '')), float(d.get('confidence', 0.6) or 0.6)
    except Exception:
        text, conf = ans, 0.4
    return [(text, conf)] if text.strip() else []



READERS = {'apple': 'Apple handwriting recognition (built into macOS)'}


def available_readers():
    r = {}
    if apple_available():
        r['apple'] = READERS['apple']
    for m in ollama_models():
        r[f'ollama:{m}'] = f'Ollama: {m} (local open model)'
    return r


def default_reader():
    """Apple's reader on a Mac, else the first Ollama model, else None (printed markers and typing only)."""
    av = available_readers()
    return next(iter(av), None)


def read_texts(path, reader, valid=()):
    """All text read from one label crop -> [(text, confidence[, orientation])]."""
    if not reader or path is None or not Path(path).exists():
        return []
    if reader == 'apple':
        return apple_texts(path)
    if reader.startswith('ollama:'):
        return ollama_texts(path, reader.split(':', 1)[1], list(valid))
    return []


def read_one(path, reader, cand):
    """One label crop -> ({plot: log-score} or None, text read, all texts)."""
    texts = read_texts(path, reader, sorted((k.lstrip('#') for k in cand), key=lambda x: (len(x), x)))
    e = text_emissions(texts, cand) if cand else None
    shown = max(texts, key=lambda t: t[1])[0] if texts else ''
    return e, shown, texts


def read_free(crops, reader=None, progress=None, hosts=('Gm', 'Ha')):
    """No sample map: each label is read on its own and its sample ID taken from the text (always checked)."""
    reader = reader or default_reader()
    out = {}
    for i, (name, path) in enumerate(crops):
        try:
            texts = read_texts(path, reader)
            sid, sc, _, orient = parse_label(texts, hosts)
            raw = ' / '.join(dict.fromkeys(t[0] for t in sorted(texts, key=lambda t: -t[1])[:4]))
        except Exception as ex:
            sid, sc, raw, orient = '', 0.0, f'error: {ex}', 0
        if sid:
            out[name] = dict(plot=sid, conf=sc, raw=raw[:60], own=True, auto=False, reader=reader, free=True,
                             turn=TURN.get(orient, 0))
        if progress:
            progress(i + 1, len(crops))
    return out


def read_all(crops, plot_key_rows, reader=None, progress=None, markers=None, p_stay=0.15, hosts=('Gm', 'Ha')):
    """crops: list of (name, path or None) in photo order -> {name: dict(plot, conf, raw, own, auto)}.

    plot: smoothed over the photo order when this photo's own label supports it; otherwise the plot of the
    photos before it (never a later plot copied backwards), and then it is always a 'check' suggestion."""
    reader = reader or default_reader()
    markers = markers or {}                       # name -> list of plot-marker IDs found in the photo
    cand = candidates(plot_key_rows)
    plots = sorted(set(cand.values()), key=int)
    nb = {p: {str(int(p) + 1), str(int(p) - 1)} & set(plots) for p in plots}      # dishes photographed in order
    if not plots:
        return read_free(crops, reader, progress, hosts)
    emis, names, texts, by_marker, notes, frees = [], [], [], {}, {}, {}
    valid = set(plots)
    for i, (name, path) in enumerate(crops):
        ok = [str(m) for m in markers.get(name, []) if str(m) in valid]
        if len(set(ok)) == 1:                         # printed plot label: certain, no reading needed
            by_marker[name] = ok[0]
            e, txt = {ok[0]: 0.0}, f'marker {ok[0]}'
        else:
            if len(set(ok)) > 1:
                notes[name] = 'several plot markers: ' + ', '.join(sorted(set(ok)))
            elif markers.get(name):
                notes[name] = 'marker not in the plot map: ' + ', '.join(map(str, markers[name]))
            try:
                e, txt, alltx = read_one(path, reader, cand)
                frees[name] = parse_label(alltx, hosts)
            except Exception as ex:                   # one bad crop never stops the run
                e, txt = None, f'error: {ex}'
        emis.append(e); names.append(name); texts.append(txt)
        if progress:
            progress(i + 1, len(crops))
    sm = smooth(emis, plots, nb=nb, p_stay=p_stay)
    own_flags = []
    for name, e, (p, c, pf) in zip(names, emis, sm):
        own_flags.append(name in by_marker or (bool(e) and reliability(e) > 0.5 and p in e and e[p] >= max(e.values()) - 0.5))
    own_plot = [by_marker.get(n) or (sm[k][0] if own_flags[k] else None) for k, n in enumerate(names)]
    out = {}
    for k, (name, e, txt, (p, c, pf)) in enumerate(zip(names, emis, texts, sm)):
        if name in by_marker:
            out[name] = dict(plot=by_marker[name], conf=1.0, raw=txt, own=True, auto=True, reader='marker')
            continue
        own = own_flags[k]
        fr = frees.get(name)
        if not own and fr and fr[0] and fr[1] >= 0.5 and not (e and max(e.values()) > -2):
            # clearly written but not in the sample map: show what is written (a person checks it)
            out[name] = dict(plot=fr[0], conf=fr[1], raw=str(txt)[:40], own=True, auto=False, reader=reader,
                             free=True, note='not in the sample map', turn=TURN.get(fr[3], 0))
            continue
        if not own:
            # no clear read of its own: the plot of the last photo before it whose own label was read
            # (the first photos of a folder take the next one); always checked by a person
            prev = next((own_plot[i] for i in range(k - 1, -1, -1) if own_plot[i]), None)
            nxt = next((own_plot[i] for i in range(k + 1, len(names)) if own_plot[i]), None)
            p, c = (prev or nxt or pf), min(c, 0.5)
        out[name] = dict(plot=p, conf=round(float(c), 3), raw=str(txt)[:40], own=bool(own),
                         auto=bool(own and c >= AUTO_MIN), reader=reader, note=notes.get(name, ''),
                         turn=TURN.get(fr[3], 0) if fr and fr[0] else 0)
    return out


def test_reader(crops, truth, plot_key_rows, reader=None, progress=None):
    """Compare a reader with plots a person already checked: {photos, correct, auto, auto_correct}."""
    got = read_all(crops, plot_key_rows, reader, progress)
    n = ok = au = auok = 0
    for name, _ in crops:
        t = str(truth.get(name, '')).split('-')[0]
        if not t or name not in got:
            continue
        g = got[name]; n += 1; ok += g['plot'] == t
        if g['auto']:
            au += 1; auok += g['plot'] == t
    return dict(photos=n, correct=ok, auto=au, auto_correct=auok, reader=reader or default_reader())
