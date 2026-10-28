"""selftest.py - checks that a bundled app contains everything the measuring needs, and that it measures right.

Run: LeavesTrack.app/Contents/MacOS/LeavesTrack --selftest   (exit code 0 = ok)
Makes a small synthetic experiment (two dishes on white filter paper, three leaflets each, plugs, lesions that grow
from 24 to 72 h, glare, printed dish labels), measures it on two processor cores, checks the leaf and lesion areas
against the known answers, redraws one lesion outline, and writes the combined Excel summary with AUDPC.
"""
import csv, sys, tempfile, traceback
from pathlib import Path


def apple_check():
    """macOS only: is Apple's text recognition bundled and working? Reads a drawn label. Exit code 0 = ok."""
    import cv2, numpy as np
    from leavestrack import engine  # noqa: F401  (puts core/ on the path)
    import labelread
    print('Apple reader available:', labelread.apple_available())
    if not labelread.apple_available():
        return 1
    d = Path(tempfile.mkdtemp())
    note = np.full((400, 400, 3), (40, 40, 40), np.uint8)
    cv2.rectangle(note, (40, 40), (360, 360), (245, 245, 245), -1)
    cv2.putText(note, '17', (110, 240), cv2.FONT_HERSHEY_SIMPLEX, 3.5, (30, 30, 30), 9)
    cv2.imwrite(str(d / 'note.jpg'), note)
    texts = labelread.apple_texts(d / 'note.jpg')
    print('Apple read:', texts[:6])
    return 0 if any('17' in labelread.normalise(t) for t, _ in texts) else 1


def main():
    ok = True
    try:
        import cv2, numpy as np, scipy.ndimage, PIL, flask, openpyxl, matplotlib  # noqa: F401
        import pillow_heif  # noqa: F401
        from leavestrack import engine as E, server, samplemaps  # noqa: F401
        import lesion, labelcodes, labelread, timecourse  # noqa: F401
        print('imports ok')
        d = Path(tempfile.mkdtemp())
        # synthetic experiment (the generator lives in tools/ in the source, and is bundled as leavestrack._synthetic)
        from leavestrack import _synthetic as syn
        syn.main([str(d / 'exp'), '--dishes', '2', '--seed', '3'])
        print('synthetic experiment made')
        sc = E.scan_workspace(d / 'exp')
        assert [t['label'] for t in sc['timepoints']] == ['1dpi', '2dpi', '3dpi'], sc['timepoints']
        assert sc['samplemap']['status'] == 'ok', sc['samplemap']
        root = E.create_workspace(sc['root'], sc['timepoints'], dict(leaf_order='columns', dish_mm=150.0, leaves_per_dish=3))
        w = E.Workspace(root)
        E.n_workers = lambda n: 2 if n > 1 else 1
        for p in w.projects():
            run = E.Runner(p); run._run(False, None)
            print(p.label, run.state['message'])
            logs = ''.join(f.read_text() for f in (p.path / 'log').glob('*.log'))
            assert 'worker failed' not in logs, 'worker processes did not start (fell back to one core)'
        print('worker processes ok (2 workers)')
        truth = {(r['dish'], r['leaf_position'], r['hours']): r for r in csv.DictReader(open(d / 'exp' / 'truth.csv'))}
        worst_leaf = worst_les = 0.0
        n = 0
        for p in w.projects():
            for r in p.leaf_rows():
                t = truth[(r['dish'], r['leaf_position'], str(int(p.cfg['hours'])))]   # truth is keyed by hours
                worst_leaf = max(worst_leaf, abs(r['leaf_area_cm2'] / float(t['leaf_area_cm2']) - 1))
                worst_les = max(worst_les, abs(r['lesion_area_cm2'] - float(t['lesion_area_cm2'])))
                n += 1
        print(f'{n} leaves measured; worst leaf-area error {100 * worst_leaf:.2f} %, worst lesion-area error {worst_les:.3f} cm2')
        assert n == 18, f'expected 18 leaf x time points, got {n}'
        assert worst_leaf < 0.02 and worst_les < 0.3, 'measurements off'
        # a person redraws one lesion: half of it -> lesion area about halves
        p = w.projects()[-1]
        stem = p.photos()[0].stem
        v = p.view(stem); lf = v['leaves'][0]
        rec = p.record(stem)
        leaves_m, cls_m = p.masks(stem)
        les = (np.isin(cls_m, lesion.LESION) & (leaves_m == lf['n'])).astype(np.uint8)
        ys, xs = np.nonzero(les)
        les[:, :int(np.median(xs))] = 0
        p.set_correction(stem, leaves={str(lf['n']): dict(lesion_mask=p.save_mask(stem, lf['n'], 'lesion', les))})
        new = next(l for l in p.view(stem)['leaves'] if l['n'] == lf['n'])
        print(f"redrawn lesion: {lf['lesion_area_cm2']:.2f} -> {new['lesion_area_cm2']:.2f} cm2")
        assert 0.3 < new['lesion_area_cm2'] / lf['lesion_area_cm2'] < 0.7, 'redrawn outline not used'
        assert p.undo_save(stem) and abs(next(l for l in p.view(stem)['leaves'] if l['n'] == lf['n'])['lesion_area_cm2'] - lf['lesion_area_cm2']) < 1e-6
        print('outline redraw and undo ok')
        # the outline editor: shrink the lesion outline to half its width -> smaller lesion; necrotic part edited
        from leavestrack import server as S
        c = S.app.test_client(); pid = S.pid(str(p.path))
        j = c.get(f'/api/p/{pid}/photo/{stem}/parts').get_json()
        L0 = next(l for l in j['leaves'] if l['n'] == lf['n'])
        assert set(L0['outlines']) == set(lesion.PARTS) and L0['outlines']['leaf'] and L0['outlines']['lesion'], L0['outlines'].keys()
        les_poly = np.array(max(L0['outlines']['lesion'], key=len), float)
        cx = les_poly.mean(0)
        small = (cx + (les_poly - cx) * [0.5, 1.0]).tolist()
        pv = c.post(f'/api/p/{pid}/photo/{stem}/parts_preview', json=dict(outlines=dict(L0['outlines'], lesion=[small]))).get_json()['traits']
        r = c.post(f'/api/p/{pid}/photo/{stem}/parts', json=dict(leaves={str(lf['n']): dict(lesion=[small], necrotic=[])}))
        assert r.status_code == 200, r.data
        new = next(l for l in p.view(stem)['leaves'] if l['n'] == lf['n'])
        print(f"edited lesion outline: {lf['lesion_area_cm2']:.2f} -> {new['lesion_area_cm2']:.2f} cm2 (preview {pv['lesion_area_cm2']:.2f}), necrotic {new['necrotic_area_cm2']:.2f}")
        assert 0.35 < new['lesion_area_cm2'] / lf['lesion_area_cm2'] < 0.65 and abs(pv['lesion_area_cm2'] - new['lesion_area_cm2']) < 1e-6
        assert new['necrotic_area_cm2'] == 0 and new['soaked_area_cm2'] > 0
        assert c.get(f'/img/{pid}/tint/{stem}?w=600').status_code == 200
        c.post(f'/api/p/{pid}/photo/{stem}/parts', json=dict(leaves={str(lf['n']): dict(lesion=None, necrotic=None)}))
        back = next(l for l in p.view(stem)['leaves'] if l['n'] == lf['n'])
        assert abs(back['lesion_area_cm2'] - lf['lesion_area_cm2']) < 1e-6, (back['lesion_area_cm2'], lf['lesion_area_cm2'])
        # a leaf the app missed, drawn by hand
        sq = [[100, 100], [400, 100], [400, 400], [100, 400]]
        c.post(f'/api/p/{pid}/photo/{stem}/parts', json=dict(new=[dict(container=0, outlines=dict(leaf=[sq]))]))
        added = [l for l in p.view(stem)['leaves'] if l['n'] >= 1000]
        assert len(added) == 1 and abs(added[0]['leaf_area_cm2'] - 300 * 300 / rec['px_per_cm'] ** 2) < 0.05, added
        assert p.undo_save(stem) and not [l for l in p.view(stem)['leaves'] if l['n'] >= 1000]
        print('outline editor (lesion, necrotic, new leaf, undo) ok')
        assert E.overlay(p, stem, 800) is not None
        info = w.export_all()
        print('export:', info['path'], info['leaves'], 'leaves,', info['checks'], 'checks')
        assert info['leaves'] == 6, info
        wb = openpyxl.load_workbook(info['path'])
        assert {'leaves', 'per_leaf', 'per_genotype'} <= set(wb.sheetnames), wb.sheetnames
        rows = list(csv.DictReader(open(Path(info['folder']) / 'per_leaf.csv')))
        assert all(float(r['audpc_pct_days']) > 0 for r in rows), 'AUDPC missing'
        print('AUDPC ok, e.g.', rows[0]['sample_id'], round(float(rows[0]['audpc_pct_days']), 1), '%-days')
        # a lid-on photo with its label, then the lid-off photo without it: one sample, only the second is measured
        pair = d / 'pair'; pair.mkdir()
        src = sorted((d / 'exp' / 'photos').rglob('*.jpg'))[0]
        im = cv2.imread(str(src)); cv2.imwrite(str(pair / 'IMG_0001.jpg'), im)
        im2 = im.copy(); im2[700:1500, 2300:2900] = (105, 108, 110); cv2.imwrite(str(pair / 'IMG_0002.jpg'), im2)
        pp = E.Project.create(d / 'pair_out', 'pair', [str(pair)], 24.0, '', '', dict(dish_mm=150.0, leaves_per_dish=3))
        run = E.Runner(pp); run._run(False, None)
        info, runs = pp.runs()
        print('photo pair:', runs, {k: v['role'] for k, v in info.items()})
        assert runs == [['IMG_0001', 'IMG_0002']] and info['IMG_0001']['role'] == 'label' and info['IMG_0002']['role'] == 'dish'
        assert {r['image'] for r in pp.leaf_rows()} == {'IMG_0002.jpg'}, 'label photo should not be measured'
        assert pp.view('IMG_0002')['dishes'][0]['dish'] == pp.view('IMG_0001')['dishes'][0]['dish'] != ''
        print('label photo + open-dish photo pairing ok')
        pdf = labelcodes.make_pdf(samplemaps.read_uniform(w.out / 'samplemap' / 'samplemap.csv'), d / 'labels.pdf', 'test')
        assert pdf['labels'] == 2
        print('dish labels ok')
        with server.app.test_client() as c:
            assert c.get('/').status_code == 200
            assert c.get(f'/w/{server.pid(root)}').status_code == 200
            pp = server.pid(p.path)
            for u in (f'/p/{pp}', f'/p/{pp}/photos', f'/p/{pp}/labels', f'/p/{pp}/photo/{stem}', f'/img/{pp}/qc/{stem}?w=600'):
                assert c.get(u).status_code == 200, u
        print('web pages ok')
    except Exception:
        traceback.print_exc()
        ok = False
    print('SELFTEST', 'OK' if ok else 'FAILED')
    sys.exit(0 if ok else 1)


if __name__ == '__main__':
    main()
