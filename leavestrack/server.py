"""server.py - the local web interface (Flask). Start with:  python -m leavestrack"""
import base64, io, threading, webbrowser
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from flask import Flask, jsonify, render_template, request, send_file, abort, url_for

from . import engine as E
from . import __version__

app = Flask(__name__)
_projects = {}


def pid(path):
    return base64.urlsafe_b64encode(str(path).encode()).decode().rstrip('=')


def _unpid(x):
    return base64.urlsafe_b64decode(x + '=' * (-len(x) % 4)).decode()


def project(p_id):
    if p_id not in _projects:
        path = _unpid(p_id)
        if not (Path(path) / 'project.json').exists():
            abort(404)
        _projects[p_id] = E.Project.get(path)
    return _projects[p_id]


def workspace(w_id):
    try:
        return E.Workspace(_unpid(w_id))
    except RuntimeError:
        abort(404)


@app.context_processor
def helpers():
    return dict(pid=pid, wid=pid, version=__version__)


# --------------------------------------------------------------------------- pages
@app.route('/')
def home():
    return render_template('home.html', recent=E.recent_projects(), recent_ws=E.recent_workspaces(), orders=E.ORDERS)


@app.route('/w/<w_id>')
def ws_page(w_id):
    return render_template('workspace.html', w=workspace(w_id), w_id=w_id, orders=E.ORDERS)


@app.route('/p/<p_id>')
def dashboard(p_id):
    return render_template('dashboard.html', p=project(p_id), p_id=p_id, orders=E.ORDERS)


@app.route('/p/<p_id>/photos')
def photos(p_id):
    return render_template('photos.html', p=project(p_id), p_id=p_id)


@app.route('/p/<p_id>/photo/<stem>')
def photo(p_id, stem):
    p = project(p_id)
    if p.record(stem) is None:
        abort(404)
    return render_template('photo.html', p=p, p_id=p_id, stem=stem)


@app.route('/p/<p_id>/labels')
def labels(p_id):
    return render_template('labels.html', p=project(p_id), p_id=p_id)


# --------------------------------------------------------------------------- experiment (workspace)
@app.post('/api/workspace/scan')
def api_ws_scan():
    try:
        return jsonify(E.scan_workspace((request.json.get('root') or '').strip()))
    except RuntimeError as e:
        return jsonify(error=str(e)), 400


@app.post('/api/workspace/create')
def api_ws_create():
    d = request.json
    tps = [t for t in d.get('timepoints', []) if t.get('use', True)]
    if not tps:
        return jsonify(error='Tick at least one time point.'), 400
    root = E.create_workspace(d['root'], tps, d.get('settings') or {})
    return jsonify(url=url_for('ws_page', w_id=pid(root)))


_COUNTS = {}


def _counts(p):
    key = (len(p.photos()), E._mtime(p.path / 'cache'), E._mtime(p.path / 'corrections.json'),
           E._mtime(p.path / 'dish_auto.json'), E._mtime(p.path / 'project.json'), E._mtime(p.cfg.get('samplemap') or '/x'))
    hit = _COUNTS.get(str(p.path))
    if hit and hit[0] == key:
        return hit[1]
    rows = p.table()
    ok = [v for v in rows if v.get('status') == 'ok' and v.get('role') != 'label']
    c = dict(photos=len(rows), measured=sum(v.get('status') == 'ok' for v in rows), label_photos=len(rows) - len(ok) - sum(v.get('status') != 'ok' for v in rows), failed=sum(v.get('status') == 'failed' for v in rows),
             flagged=sum(bool(v.get('flags')) or v.get('leaf_flags', 0) > 0 for v in ok),
             leaves=sum(v.get('n_leaves', 0) for v in ok if not v.get('excluded')),
             dish_ok=sum(bool(v.get('dish_checked')) for v in ok), reviewed=sum(bool(v.get('reviewed')) for v in rows),
             edited=sum(v.get('edited', 0) for v in ok), unmatched=sum(v.get('unmatched', 0) for v in ok))
    _COUNTS[str(p.path)] = (key, c)
    return c


@app.get('/api/w/<w_id>/status')
def api_ws_status(w_id):
    """?list=1: just the time points (fast); ?label=X: one time point; otherwise all with counts."""
    projects = workspace(w_id).projects()
    if request.args.get('list'):
        return jsonify(timepoints=[dict(label=p.label, p_id=pid(p.path)) for p in projects])
    if request.args.get('label'):
        projects = [p for p in projects if p.label == request.args['label']]
    return jsonify(timepoints=[dict(label=p.label, hours=p.cfg.get('hours'), p_id=pid(p.path), path=str(p.path),
                                    folder=Path((p.cfg.get('photo_folders') or [''])[0]).name,
                                    run=E.Runner.get(p).state, counts=_counts(p)) for p in projects])


@app.get('/api/w/<w_id>/samplemap')
def api_ws_samplemap(w_id):
    w = workspace(w_id)
    return jsonify(samplemap=w.samplemap(), template=str(w.out / 'samplemap' / 'samplemap_template.xlsx'),
                   folder=str(w.out / 'samplemap'))


@app.post('/api/w/<w_id>/samplemap')
def api_ws_samplemap_update(w_id):
    try:
        return jsonify(workspace(w_id).update_samplemap(from_source=bool((request.json or {}).get('from_source'))))
    except Exception as e:
        return jsonify(error=str(e)), 400


@app.post('/api/w/<w_id>/template')
def api_ws_template(w_id):
    w = workspace(w_id)
    t = w.out / 'samplemap' / 'samplemap_template.xlsx'
    if not t.exists():
        E.SM.make_template(t)
    return jsonify(path=str(t))


@app.post('/api/w/<w_id>/settings')
def api_ws_settings(w_id):
    return jsonify(settings=workspace(w_id).save_settings(**(request.json or {})))


@app.get('/wsimg/<w_id>')
def ws_img(w_id):
    f = workspace(w_id).out / 'samplemap' / 'samplemap.png'
    if not f.exists():
        abort(404)
    data = _jpeg(str(f), f.stat().st_mtime, int(request.args.get('w', 0)))
    return send_file(io.BytesIO(data), mimetype='image/jpeg', max_age=0)


@app.post('/api/w/<w_id>/run')
def api_ws_run(w_id):
    return jsonify(queued=workspace(w_id).measure_all(redo=(request.json or {}).get('redo', False)))


@app.post('/api/w/<w_id>/stop')
def api_ws_stop(w_id):
    workspace(w_id).stop_all()
    return jsonify(ok=True)


@app.post('/api/w/<w_id>/export')
def api_ws_export(w_id):
    try:
        return jsonify(workspace(w_id).export_all())
    except Exception as e:
        return jsonify(error=str(e)), 400


@app.post('/api/w/<w_id>/labels_pdf')
def api_ws_labels_pdf(w_id):
    import labelcodes
    w = workspace(w_id)
    csv_p = w.out / 'samplemap' / 'samplemap.csv'
    if not csv_p.exists():
        return jsonify(error='no uniform sample map yet'), 400
    return jsonify(labelcodes.make_pdf(E.SM.read_uniform(csv_p), w.out / 'samplemap' / 'dish_labels.pdf',
                                       f'{w.root.name} dish labels'))


@app.post('/api/labels_pdf')
def api_labels_pdf():
    """Printable dish labels from any sample sheet: before an experiment, no photos needed."""
    import labelcodes
    src = Path(((request.json or {}).get('source') or '').strip()).expanduser()
    if not src.is_file():
        return jsonify(error='Choose the sample sheet (any layout, or the template).'), 400
    try:
        rows, how, warn = E.SM.convert(src)
    except Exception as e:
        return jsonify(error=str(e)), 400
    info = labelcodes.make_pdf(rows, src.parent / f'dish_labels_{src.stem}.pdf', f'{src.stem} dish labels')
    info['warnings'] = warn
    return jsonify(info)


@app.post('/api/template')
def api_template():
    """Blank sample map template next to a folder the user chooses."""
    folder = Path(((request.json or {}).get('folder') or '').strip()).expanduser()
    if not folder.is_dir():
        return jsonify(error='Choose a folder first.'), 400
    return jsonify(path=str(E.SM.make_template(folder / 'samplemap_template.xlsx')))


# --------------------------------------------------------------------------- one time point
@app.post('/api/pick')
def api_pick():
    kind = request.json.get('kind', 'folder')
    path = E.pick_file(request.json.get('prompt', 'Choose a file')) if kind == 'file' else E.pick_folder(request.json.get('prompt', 'Choose a folder'))
    return jsonify(path=path)


@app.post('/api/project/new')
def api_new():
    """One photo folder as a single project (no time course)."""
    d = request.json
    folder, out = (d.get('folder') or '').strip(), (d.get('out') or '').strip()
    if not folder or not out:
        return jsonify(error='Choose a photo folder and a results folder.'), 400
    if not Path(folder).expanduser().is_dir():
        return jsonify(error=f'Folder not found: {folder}'), 400
    hours = d.get('hours')
    try:
        hours = float(hours) if hours not in (None, '') else E.hours_of(Path(folder).name)
    except ValueError:
        return jsonify(error='Hours must be a number.'), 400
    sm = ''
    if d.get('samplemap'):
        try:
            info = E.SM.build(d['samplemap'], Path(out).expanduser(), 'sample map')
            sm = info['csv']
        except Exception as e:
            return jsonify(error=str(e)), 400
    st = {k: d[k] for k in E.SETTINGS if k in d}
    p = E.Project.create(out, d.get('name', ''), [folder], hours, sm, '', st)
    return jsonify(url=url_for('dashboard', p_id=pid(p.path)))


@app.post('/api/project/open')
def api_open():
    path = Path((request.json.get('path') or '').strip()).expanduser()
    if (path / 'analysis' / E.WS_FILE).exists():
        return jsonify(url=url_for('ws_page', w_id=pid(path)))
    if not (path / 'project.json').exists():
        return jsonify(error='That folder is not a LeavesTrack experiment or project.'), 400
    E.remember(path)
    return jsonify(url=url_for('dashboard', p_id=pid(path)))


@app.post('/api/p/<p_id>/settings')
def api_settings(p_id):
    p = project(p_id)
    d = request.json or {}
    st = p.settings
    for k in E.SETTINGS:
        if k in d:
            st[k] = type(E.SETTINGS[k])(d[k]) if not isinstance(E.SETTINGS[k], bool) else bool(d[k])
    kw = dict(settings=st)
    if 'hours' in d:
        kw.update(hours=float(d['hours']) if d['hours'] not in ('', None) else None)
        kw['timepoint'] = E.tp_label(kw['hours']) if kw['hours'] is not None else p.cfg.get('timepoint', '')
    p.save_cfg(**kw)
    return jsonify(ok=True)


@app.get('/api/p/<p_id>/status')
def api_status(p_id):
    p = project(p_id)
    return jsonify(run=E.Runner.get(p).state, counts=_counts(p))


@app.post('/api/p/<p_id>/run')
def api_run(p_id):
    p = project(p_id)
    d = request.json or {}
    discard = d.get('discard')                      # None, 'values' (keep dish numbers + positions) or 'all'
    n = p.discard_corrections(keep_ids=discard == 'values') if discard in ('values', 'all') else 0
    ok = E.Runner.get(p).start(redo=d.get('redo', False), only=d.get('only'))
    return jsonify(ok=ok, discarded=n)


@app.post('/api/p/<p_id>/undo_discard')
def api_undo_discard(p_id):
    return jsonify(ok=project(p_id).undo_discard())


@app.post('/api/p/<p_id>/stop')
def api_stop(p_id):
    E.Runner.get(project(p_id)).stop()
    return jsonify(ok=True)


@app.get('/api/p/<p_id>/table')
def api_table(p_id):
    return jsonify(rows=project(p_id).table())


@app.get('/api/p/<p_id>/leaves')
def api_leaves(p_id):
    return jsonify(rows=project(p_id).leaf_rows())


@app.post('/api/p/<p_id>/export')
def api_export(p_id):
    p = project(p_id)
    try:
        f = E.export(p)
    except Exception as e:
        return jsonify(error=str(e)), 400
    return jsonify(ok=True, path=str(f), folder=str(p.path))


@app.get('/api/p/<p_id>/photo/<stem>')
def api_photo(p_id, stem):
    p = project(p_id)
    rec, v = p.record(stem), p.view(stem)
    if rec is None:
        abort(404)
    names = [f.stem for f in p.photos()]
    i = names.index(stem) if stem in names else -1
    cor = p.corrections().get(stem, {})
    dishes = [dict(dish=r['dish'], sample_id=r['sample_id']) for r in p.samplemap() if r['leaf_position'] in ('1', '')]
    return jsonify(view=v, status=rec.get('status'), work=rec.get('work_size'), measures=cor.get('measures', []),
                   history=p.history_len(stem), samplemap_dishes=dishes,
                   prev=names[i - 1] if i > 0 else None, next=names[i + 1] if 0 <= i < len(names) - 1 else None)


@app.get('/api/p/<p_id>/photo/<stem>/outline')
def api_outline(p_id, stem):
    n, kind = request.args.get('n'), request.args.get('kind', 'leaf')
    return jsonify(contours=E.contours(project(p_id), stem, n, kind))


@app.post('/api/p/<p_id>/photo/<stem>/outline_from_mask')
def api_outline_from_mask(p_id, stem):
    """Editable points of a drawn mask: {png (data URL, white/opaque = inside)} -> contours in working px, simplified
    to about one point per 0.25 mm of edge so they can be selected and moved."""
    p = project(p_id)
    rec = p.record(stem)
    if rec is None:
        abort(404)
    raw = base64.b64decode((request.json or {}).get('png', '').split(',', 1)[-1])
    im = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_UNCHANGED)
    if im is None:
        return jsonify(contours=[])
    m = ((im[..., 3] if im.ndim == 3 and im.shape[2] == 4 else (im if im.ndim == 2 else im[..., 0])) > 127).astype(np.uint8)
    W, H = rec['work_size']
    if m.shape != (H, W):
        m = cv2.resize(m, (W, H), interpolation=cv2.INTER_NEAREST)
    eps = max(1.0, float((request.json or {}).get('eps_cm', 0.025)) * float(rec['px_per_cm']))
    cs, _ = cv2.findContours(m, cv2.RETR_CCOMP, cv2.CHAIN_APPROX_NONE)
    out = []
    for c in cs:
        if cv2.contourArea(c) < 4 * eps * eps:
            continue
        a = cv2.approxPolyDP(c, eps, True).reshape(-1, 2)
        if len(a) >= 3:
            out.append(a.tolist())
    return jsonify(contours=out)


@app.post('/api/p/<p_id>/photo/<stem>')
def api_photo_save(p_id, stem):
    p = project(p_id)
    d = request.json
    kw = {}
    if 'note' in d:
        kw['note'] = (d['note'] or '').strip() or None
    for k in ('excluded', 'reviewed'):
        if k in d:
            kw[k] = True if d[k] else None
    if 'measures' in d:
        kw['measures'] = d['measures'] or None
    if 'role' in d:
        kw['role'] = d['role'] if d['role'] in ('label', 'dish') else None
    leaves = {}
    for n, e in (d.get('leaves') or {}).items():
        f = {}
        if 'position' in e:
            f['position'] = str(e['position']).strip() or None
        if 'excluded' in e:
            f['excluded'] = True if e['excluded'] else None
        if 'values' in e:
            vals = {k: float(v) for k, v in (e['values'] or {}).items() if v not in ('', None)}
            f['values'] = vals or None
        leaves[n] = f
    p.set_correction(stem, leaves=leaves or None, dishes=d.get('dishes'), **kw)
    return jsonify(ok=True, view=p.view(stem))


@app.post('/api/p/<p_id>/photo/<stem>/mask')
def api_photo_mask(p_id, stem):
    """A redrawn outline: {n, kind: 'leaf'|'lesion', png: data URL (white = inside) or null = back to automatic,
    new: {container, position} for a leaf the app missed}."""
    p = project(p_id)
    d = request.json or {}
    rec = p.record(stem)
    kind = d.get('kind')
    if kind not in ('leaf', 'lesion') or rec is None:
        abort(400)
    n = d.get('n')
    fields = {}
    if d.get('new'):
        used = [int(k) for k in (p.corrections().get(stem, {}).get('leaves') or {})] + [1000 - 1]
        n = max(x for x in used if x >= 999) + 1
        fields.update(container=int(d['new'].get('container', 0)), position=str(d['new'].get('position', '')) or None)
    if d.get('png'):
        raw = base64.b64decode(d['png'].split(',', 1)[1])
        im = cv2.imdecode(np.frombuffer(raw, np.uint8), cv2.IMREAD_UNCHANGED)
        if im is None:
            return jsonify(error='could not read the drawing'), 400
        m = (im[..., 3] if im.ndim == 3 and im.shape[2] == 4 else (im if im.ndim == 2 else im[..., 0])) > 127
        W, H = rec['work_size']
        if m.shape != (H, W):
            m = cv2.resize(m.astype(np.uint8), (W, H), interpolation=cv2.INTER_NEAREST) > 0
        if not m.any():
            return jsonify(error='the outline is empty'), 400
        fields[f'{kind}_mask'] = p.save_mask(stem, n, kind, m)
    else:
        fields[f'{kind}_mask'] = None                       # back to the automatic outline
    p.set_correction(stem, leaves={str(n): fields})
    return jsonify(ok=True, n=n, view=p.view(stem))


def _clean_polys(v):
    out = []
    for q in v or []:
        q = [[round(float(a), 1), round(float(b), 1)] for a, b in q]
        if len(q) >= 3:
            out.append(q)
    return out


@app.get('/api/p/<p_id>/photo/<stem>/parts')
def api_parts(p_id, stem):
    """Editable outlines of every leaf in the photo: leaf, lesion, necrotic, chlorotic (working-image pixels)."""
    p = project(p_id)
    rec = p.record(stem)
    if not rec or rec.get('status') != 'ok':
        abort(404)
    v = p.view(stem, detail=True)
    cl = p.corrections().get(stem, {}).get('leaves') or {}
    leaves_m, cls_m = p.masks(stem)
    out = []
    for l in v['leaves']:
        e = cl.get(str(l['n']), {})
        outl, _ = p.outlines(stem, rec, e, l['n'], leaves_m, cls_m)
        out.append(dict(n=l['n'], outlines=outl, edited=sorted((e.get('outlines') or {}).keys()), plug=l['plug'],
                        excluded=l['excluded'], container=l['container'], sample_id=l['sample_id'], dish=l['dish']))
    return jsonify(work=rec['work_size'], ppc=rec['px_per_cm'], leaves=out,
                   dishes=[dict(xy=c['xy'], r=c.get('r_px')) for c in rec.get('containers', []) if c.get('kind') == 'dish'])


@app.post('/api/p/<p_id>/photo/<stem>/parts')
def api_parts_save(p_id, stem):
    """{leaves: {n: {kind: [polygons] or null (= automatic)}}, new: [{container, outlines}]} -> saved (undoable)."""
    p = project(p_id)
    rec = p.record(stem)
    if rec is None:
        abort(404)
    d = request.json or {}
    cl = p.corrections().get(stem, {}).get('leaves') or {}
    leaves = {}
    for n, kinds in (d.get('leaves') or {}).items():
        cur = dict((cl.get(str(n)) or {}).get('outlines') or {})
        for k, polys in kinds.items():
            if k not in E.LS.PARTS:
                continue
            if polys is None:
                cur.pop(k, None)
            else:
                cur[k] = _clean_polys(polys)
        if int(n) >= 1000 and not cur.get('leaf'):
            leaves[str(n)] = {'outlines': None, 'container': None, 'position': None, 'leaf_mask': None,
                              'lesion_mask': None, 'values': None, 'excluded': None}
            continue
        leaves[str(n)] = {'outlines': cur or None}
    used = [int(k) for k in cl] + [999]
    nxt = max(x for x in used if x >= 999) + 1
    for nl in d.get('new') or []:
        o = {k: _clean_polys(v) for k, v in (nl.get('outlines') or {}).items() if k in E.LS.PARTS}
        if o.get('leaf'):
            leaves[str(nxt)] = dict(outlines=o, container=int(nl.get('container', 0)), position=str(nl.get('position') or '') or None)
            nxt += 1
    if leaves:
        p.set_correction(stem, leaves=leaves)
    return jsonify(ok=True, view=p.view(stem))


@app.post('/api/p/<p_id>/photo/<stem>/parts_preview')
def api_parts_preview(p_id, stem):
    """{outlines} of one leaf -> its traits (not saved), for live numbers while editing."""
    p = project(p_id)
    rec = p.record(stem)
    if rec is None:
        abort(404)
    d = request.json or {}
    outl = {k: _clean_polys(v) for k, v in (d.get('outlines') or {}).items() if k in E.LS.PARTS}
    W, H = rec['work_size']
    box = E.LS.outline_box(outl, 4, (H, W))
    if not box or not outl.get('leaf'):
        return jsonify(traits={})
    x, y, w, h = box
    _, cls_m = p.masks(stem)
    lf, les, cls = E.LS.parts_masks(outl, (h, w), (x, y), cls_m[y:y + h, x:x + w] if cls_m is not None else None)
    plug = d.get('plug')
    pl = (plug[0] - x, plug[1] - y, plug[2]) if plug else None
    return jsonify(traits=E.LS.traits(lf, les, cls, rec['px_per_cm'], pl))


@app.post('/api/p/<p_id>/photo/<stem>/undo')
def api_photo_undo(p_id, stem):
    return jsonify(ok=project(p_id).undo_save(stem))


@app.post('/api/p/<p_id>/photo/<stem>/reset')
def api_photo_reset(p_id, stem):
    return jsonify(ok=project(p_id).reset_auto(stem))


@app.post('/api/p/<p_id>/remeasure/<stem>')
def api_remeasure(p_id, stem):
    """Measure this one photo again (e.g. after changing a setting); corrections are kept."""
    p = project(p_id)
    return jsonify(ok=E.Runner.get(p).start(only=[stem]))


# ---- dish labels
_detect_jobs = {}


@app.get('/api/p/<p_id>/readers')
def api_readers(p_id):
    import labelread
    p = project(p_id)
    av = labelread.available_readers()
    cur = p.cfg.get('dish_reader') or labelread.default_reader()
    return jsonify(readers=av, current=cur if cur in av else labelread.default_reader())


@app.post('/api/p/<p_id>/detect_dishes')
def api_detect(p_id):
    p = project(p_id)
    reader = (request.json or {}).get('reader')
    if reader:
        p.save_cfg(dish_reader=reader)
    job = _detect_jobs.get(p_id)
    if job and job['running']:
        return jsonify(ok=False, message='already reading')
    job = _detect_jobs[p_id] = dict(running=True, done=0, total=0, message='starting', error='')

    def prog(i, n):
        job.update(done=i, total=n, message=f'read {i} of {n} labels')

    def work():
        try:
            out = p.detect_dishes(reader=reader, progress=prog)
            job.update(message=f"read {len(out)} dishes: {sum(1 for a in out.values() if a.get('auto'))} certain or clear, "
                               f"the rest need checking")
        except Exception as e:
            job.update(error=str(e), message=f'error: {e}')
        job['running'] = False
    threading.Thread(target=work, daemon=True).start()
    return jsonify(ok=True)


@app.get('/api/p/<p_id>/detect_status')
def api_detect_status(p_id):
    return jsonify(_detect_jobs.get(p_id) or dict(running=False, done=0, total=0, message='', error=''))


@app.get('/api/p/<p_id>/dishcards')
def api_dishcards(p_id):
    """One card per dish in a photo, in photo order, for the Dish labels page."""
    p = project(p_id)
    out = []
    for t in p.table():
        if t.get('status') != 'ok':
            continue
        v = p.view(t['stem'])
        for d in v['dishes']:
            out.append(dict(stem=t['stem'], image=t['image'], k=d['k'], n_in_photo=len(v['dishes']), dish=d['dish'],
                            sample_id=d['sample_id'], guess_sample=d['guess_sample'],
                            source=d['source'], guess=d['guess'], conf=d['conf'], n_leaves=d['n_leaves'],
                            has_crop=bool(d['label_crop'])))
    dishes = [dict(dish=r['dish'], sample_id=r['sample_id']) for r in p.samplemap() if r['leaf_position'] in ('1', '')]
    return jsonify(cards=out, dishes=dishes)


@app.get('/api/p/<p_id>/labelrows')
def api_labelrows(p_id):
    """One row per photo (per dish when a photo holds several), in photo order, for the Dish labels page."""
    p = project(p_id)
    info, runs = p.runs()
    cors = p.corrections()
    auto = p.dish_auto()
    out = []
    for r in runs:
        for st in r:
            rec = p.record(st)
            v = p.view(st, cors)
            for d in v['dishes']:
                own = (cors.get(st, {}).get('dishes') or {}).get(str(d['k']))
                weak = d['source'] not in ('checked', 'marker', 'auto') and (not d['guess'] or
                                                                              float(d['conf'] or 0) < 0.3)
                state = 'checked' if d['source'] == 'checked' else 'marker' if d['source'] == 'marker' else \
                    'auto' if d['source'] == 'auto' else 'none' if weak else 'check'
                if weak:                                   # a blind guess from the photo order alone: not shown
                    d = dict(d, guess='', guess_sample='')
                out.append(dict(item=f"{st}#{d['k']}", stem=st, k=d['k'], image=v['image'], run=info[st]['run'],
                                role=info[st]['role'], has_label=info[st]['has_label'], has_crop=bool(d['label_crop']),
                                label_name=f"{st}_{d['k']}", value=d['sample_id'] or d['dish'],
                                guess=d['guess_sample'] or d['guess'], conf=d['conf'], state=state, own=bool(own),
                                n_leaves=d['n_leaves'], turn=(auto.get(f"{st}#{d['k']}") or {}).get('turn', 0),
                                read=(auto.get(f"{st}#{d['k']}") or {}).get('raw', '')))
    dishes = [dict(dish=r['dish'], sample_id=r['sample_id']) for r in p.samplemap() if r['leaf_position'] in ('1', '')]
    if not dishes:                                   # no sample map: the IDs read or typed so far
        ids = sorted({x for o in out for x in (o['value'], o['guess']) if x and not str(x).isdigit()})
        dishes = [dict(dish=x, sample_id=x) for x in ids]
    return jsonify(rows=out, dishes=dishes, has_map=bool(p.samplemap()))


@app.post('/api/p/<p_id>/cards')
def api_cards(p_id):
    """{cards: [{items: ['<stem>#<k>', ...], value: 'MNSS6-8' or dish number}]}: each card is one sample."""
    p = project(p_id)
    done = [p.assign(c['items'], c.get('value')) for c in (request.json or {}).get('cards', []) if c.get('items')]
    return jsonify(ok=True, dishes=done)


@app.post('/api/p/<p_id>/dishes')
def api_dishes(p_id):
    """{items: {'<stem>#<k>': dish}} -> checked dish numbers."""
    p = project(p_id)
    by = {}
    for item, dish in (request.json.get('items') or {}).items():
        stem, k = item.rsplit('#', 1)
        by.setdefault(stem, {})[k] = (str(dish).strip() or None) if dish is not None else None
    for stem, ds in by.items():
        p.set_correction(stem, dishes=ds)
    return jsonify(ok=True)


@app.post('/api/p/<p_id>/reveal')
def api_reveal(p_id):
    import subprocess, sys
    target = request.json.get('path') or str(project(p_id).path)
    if sys.platform == 'darwin':
        subprocess.run(['open', target])
    return jsonify(ok=True)


# --------------------------------------------------------------------------- images
@lru_cache(maxsize=256)
def _jpeg(path, mtime, width):
    im = cv2.imread(path)
    if im is None:
        return None
    if width and im.shape[1] > width:
        s = width / im.shape[1]
        im = cv2.resize(im, None, fx=s, fy=s, interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode('.jpg', im, [cv2.IMWRITE_JPEG_QUALITY, 85])
    return buf.tobytes() if ok else None


@lru_cache(maxsize=32)
def _photo_jpeg(path, mtime, width):
    im = E.LS.load_image(path, max(400, min(width, 4000)))
    return cv2.imencode('.jpg', im, [cv2.IMWRITE_JPEG_QUALITY, 88])[1].tobytes()


_QC = {}


@app.get('/img/<p_id>/<kind>/<stem>')
def img(p_id, kind, stem):
    p = project(p_id)
    w = int(request.args.get('w', 0))
    if kind == 'photo':                                    # the original photo at working size (measure / outline tools)
        src = p.photo_by_stem(stem)
        if src is None:
            abort(404)
        return send_file(io.BytesIO(_photo_jpeg(str(src), src.stat().st_mtime, w or 3000)), mimetype='image/jpeg', max_age=0)
    if kind == 'qc':                                       # drawn fresh with the corrections applied
        key = (stem, w, E._mtime(p.path / 'corrections.json'), E._mtime(p.cache_file(stem)))
        hit = _QC.get(str(p.path) + stem)
        if not hit or hit[0] != key:
            im = E.overlay(p, stem, width=w or 1400)
            if im is None:
                abort(404)
            hit = _QC[str(p.path) + stem] = (key, cv2.imencode('.jpg', im, [cv2.IMWRITE_JPEG_QUALITY, 86])[1].tobytes())
            if len(_QC) > 64:
                _QC.pop(next(iter(_QC)))
        return send_file(io.BytesIO(hit[1]), mimetype='image/jpeg', max_age=0)
    if kind == 'tint':                                     # pixel colours (automatic classes, edits applied), RGBA
        key = (stem, 'tint', w, E._mtime(p.path / 'corrections.json'), E._mtime(p.cache_file(stem)))
        hit = _QC.get(str(p.path) + stem + '#tint')
        if not hit or hit[0] != key:
            im = E.tint_png(p, stem, width=w or 1400)
            if im is None:
                abort(404)
            hit = _QC[str(p.path) + stem + '#tint'] = (key, im)
        return send_file(io.BytesIO(hit[1]), mimetype='image/png', max_age=0)
    if kind == 'label':                                    # stem = <photo>_<k>
        f = p.path / 'labels' / f'{stem}.jpg'
    else:
        abort(404)
    if not f.exists():
        abort(404)
    data = _jpeg(str(f), f.stat().st_mtime, w)
    if data is None:
        abort(404)
    return send_file(io.BytesIO(data), mimetype='image/jpeg', max_age=0)


def serve(port):
    """Run the web server (blocking). Used by main() and by the desktop app."""
    app.run(host='127.0.0.1', port=port, debug=False, threaded=True, use_reloader=False)


def main(port=8765, open_browser=True):
    url = f'http://127.0.0.1:{port}/'
    if open_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()
    print(f'LeavesTrack is running at {url}  (close this window to quit)')
    app.run(host='127.0.0.1', port=port, debug=False, threaded=True)
