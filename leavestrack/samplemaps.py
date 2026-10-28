"""
samplemaps.py - turn the lab's sample sheet (any layout: title rows, odd headers, merged notes) or the standard
template into the uniform sample map the app uses, plus a picture of the dishes for checking.

Uniform sample map = one row per dish (one leaf per dish, as in the lab's assays), these columns:
  dish, sample_id, host, genotype, isolate, treatment, replicate, inoculation_time, leaf_position, notes

  dish            running number 1, 2, 3 ... = the number in the printed label's marker (0-999); numbered in sheet
                  order when the sheet has none
  sample_id       what is written on the dish, e.g. MNSS6-8 or NC-3; made from the dish number when empty
  host            Gm (soybean), Ha (sunflower) ...
  isolate, replicate   read from the sample ID when the sheet has no such columns (MNSS6-8 -> MNSS6, 8)
  treatment       'mock' for NC / negative-control dishes, else 'inoculated' (unless the sheet says otherwise)
  inoculation_time  'YYYY-MM-DD HH:MM'; with the photo times it gives the exact days after inoculation
  leaf_position   1 (several leaves in one dish: 1, 2, 3 ... in the order set on the experiment page)
"""
import csv, datetime as dt, re, sys
from collections import Counter, defaultdict
from pathlib import Path

COLS = ['dish', 'sample_id', 'host', 'genotype', 'isolate', 'treatment', 'replicate', 'inoculation_time', 'leaf_position', 'notes']
MOCK = re.compile(r'(^|[\s_])(nc|neg|mock|control|ctrl|agar|pda)\b|negative control|(^|[\s_])nc[-_ .]?\d*$', re.I)
SYN = {
    'sample_id': ['sample_id', 'sample id', 'sample', 'leaf id', 'id', 'code', 'sample no', 'sample #', 'label', 'dish label'],
    'host': ['host', 'crop', 'species', 'plant', 'host species'],
    'dish': ['dish', 'dish #', 'dish no', 'dish number', 'plate', 'plate #', 'plate no', 'petri dish', 'tray', 'tray #',
             'box', 'container', 'chamber'],
    'leaf_position': ['leaf_position', 'leaf position', 'position', 'pos', 'leaf', 'leaf #', 'leaf no', 'leaflet',
                      'leaflet #', 'spot'],
    'genotype': ['genotype', 'line', 'cultivar', 'variety', 'entry', 'accession', 'pi', 'germplasm'],
    'isolate': ['isolate', 'strain', 'pathogen', 'fungus', 'isolate id'],
    'treatment': ['treatment', 'trt', 'fungicide', 'condition'],
    'replicate': ['replicate', 'rep', 'block', 'rep #', 'run'],
    'inoculation_time': ['inoculation_time', 'inoculation time', 'inoculated', 'inoc time', 'inoculation',
                         'date inoculated', 'time inoculated', 'inoc', 'inoculation date'],
    'notes': ['notes', 'note', 'comments', 'comment', 'remarks'],
}
HELP = [
    ('dish', '1, 2, 3 ... one number per dish; it is the number in the printed label (left empty: sheet order)', 'recommended'),
    ('sample_id', 'what you write on the dish, e.g. MNSS6-8 (isolate-rep) or NC-3 (mock)', 'required'),
    ('host', 'Gm (soybean), Ha (sunflower) ...', 'required'),
    ('genotype', 'cultivar / line / PI of the host', 'recommended'),
    ('isolate', 'S. sclerotiorum isolate (left empty: taken from the sample ID; - for mock)', 'optional'),
    ('treatment', 'inoculated or mock (left empty: NC... = mock)', 'optional'),
    ('replicate', 'rep (left empty: the number at the end of the sample ID)', 'optional'),
    ('inoculation_time', 'YYYY-MM-DD HH:MM, when the plugs went on', 'recommended'),
    ('leaf_position', 'only if a dish holds more than one leaf: 1, 2, 3 ...', 'optional'),
    ('notes', '', 'optional'),
]


class NotThisFormat(Exception):
    pass


def _norm(h):
    return re.sub(r'\s+', ' ', str(h or '').strip().lower().replace('_', ' ').replace('.', ''))


def map_header(header):
    idx = {}
    hs = [_norm(h) for h in header]
    for col, names in SYN.items():
        for n in names:
            n = _norm(n)
            if n in hs and col not in idx and hs.index(n) not in idx.values():
                idx[col] = hs.index(n)
                break
    return idx


def _cell(v):
    if v is None:
        return ''
    if isinstance(v, dt.datetime):
        return v.strftime('%Y-%m-%d %H:%M')
    if isinstance(v, dt.date):
        return v.strftime('%Y-%m-%d')
    if isinstance(v, dt.time):
        return v.strftime('%H:%M')
    if isinstance(v, float) and v.is_integer():
        return str(int(v))
    return str(v).strip()


def table_rows(rows_iter):
    """First row (of the first 30) with a dish column = header; rows below it = leaves."""
    rows = [list(r) for r in rows_iter]
    for i, r in enumerate(rows[:30]):
        idx = map_header(r)
        if ('dish' in idx or 'sample_id' in idx) and len(idx) >= 2:
            out = []
            for v in rows[i + 1:]:
                get = lambda k: _cell(v[idx[k]]) if k in idx and idx[k] < len(v) else ''
                if not get('dish') and not get('sample_id'):
                    continue
                out.append({k: get(k) for k in COLS})
            return out, sorted(idx)
    raise NotThisFormat('no table with a "dish" or "sample" column')


def read_any(path):
    path = Path(path)
    if path.suffix.lower() == '.csv':
        with open(path, newline='', encoding='utf-8-sig') as fh:
            return table_rows(csv.reader(fh))
    import openpyxl
    wb = openpyxl.load_workbook(path, data_only=True, read_only=True)
    sheets = sorted(wb.worksheets, key=lambda ws: ws.title.lower() not in ('samples', 'sample map', 'samplemap', 'layout'))
    for ws in sheets:
        try:
            return table_rows(ws.iter_rows(values_only=True))
        except NotThisFormat:
            continue
    raise NotThisFormat('no sheet with a "dish" or "sample" column')


def _time(s):
    """'2026-10-20 09:00', '10/20/2026 9:00 AM', '2026-10-20' ... -> 'YYYY-MM-DD HH:MM' or '' (and False if unreadable)."""
    s = str(s or '').strip()
    if not s:
        return ''
    for f in ('%Y-%m-%d %H:%M', '%Y-%m-%d %H:%M:%S', '%Y-%m-%d', '%m/%d/%Y %H:%M', '%m/%d/%Y %I:%M %p', '%m/%d/%Y',
              '%m/%d/%y %H:%M', '%m/%d/%y', '%Y/%m/%d %H:%M', '%d %b %Y %H:%M'):
        try:
            return dt.datetime.strptime(s, f).strftime('%Y-%m-%d %H:%M')
        except ValueError:
            pass
    return False


def convert(src):
    """Original sheet -> (uniform rows, how it was read, warnings)."""
    src = Path(src)
    try:
        rows, found = read_any(src)
    except NotThisFormat as e:
        raise RuntimeError(f'could not read {src.name} ({e}). Copy the dishes into samplemap_template.xlsx '
                           f'(columns dish, sample_id, host ...) and put that file in samplemap/ instead.')
    warn = []
    if 'dish' not in found:
        for i, r in enumerate(rows, 1):
            r['dish'] = str(i)
        warn.append(f'no dish column: dishes numbered 1-{len(rows)} in sheet order (print the labels from this map)')
    if 'leaf_position' not in found:
        seen = Counter()
        for r in rows:
            seen[r['dish']] += 1
            r['leaf_position'] = str(seen[r['dish']])
    bad_t, derived = set(), 0
    for r in rows:
        r['dish'] = r['dish'].lstrip('#').strip()
        m = re.fullmatch(r'[A-Za-z_ -]*?(\d+)', r['dish'])
        if m:
            r['dish'] = str(int(m.group(1)))
        m = re.fullmatch(r'[A-Za-z_ -]*?(\d+)', r['leaf_position'] or '1')
        r['leaf_position'] = str(int(m.group(1))) if m else (r['leaf_position'] or '1')
        t = _time(r['inoculation_time'])
        if t is False:
            bad_t.add(r['inoculation_time']); t = ''
        r['inoculation_time'] = t
        sid = r['sample_id'].strip()
        if not sid:
            sid = f"D{int(r['dish']):02d}" if r['dish'].isdigit() else r['dish']
            if Counter(x['dish'] for x in rows)[r['dish']] > 1:
                sid += f"-L{r['leaf_position']}"
        r['sample_id'] = sid
        mock = bool(MOCK.search(sid) or MOCK.search(r['isolate']) or MOCK.search(r['treatment']))
        m = re.fullmatch(r'(.+?)[-_. ]+(\d+)', sid)              # MNSS6-8 -> isolate MNSS6, rep 8
        if m and not mock:
            if not r['isolate']:
                r['isolate'] = m.group(1).strip(); derived += 1
            if not r['replicate']:
                r['replicate'] = m.group(2)
        elif m and mock and not r['replicate']:
            r['replicate'] = m.group(2)
        if mock:
            r['isolate'] = r['isolate'] if r['isolate'] and not MOCK.search(r['isolate']) else '-'
        if not r['treatment']:
            r['treatment'] = 'mock' if mock else 'inoculated'
    # the same ID on two hosts (Gm NC-1 and Ha NC-1 in one experiment): the host becomes part of the ID
    by_id = {}
    for r in rows:
        by_id.setdefault(r['sample_id'].upper(), set()).add(r['host'])
    clash = [r for r in rows if len(by_id[r['sample_id'].upper()]) > 1 and r['host'] and
             not r['sample_id'].upper().startswith(r['host'].upper())]
    for r in clash:
        r['sample_id'] = f"{r['host']} {r['sample_id']}"
    if clash:
        warn.append(f'{len(clash)} sample IDs used on two hosts: written with the host, e.g. {clash[0]["sample_id"]}')
    if derived:
        warn.append(f'isolate and rep taken from {derived} sample IDs (e.g. MNSS6-8 -> MNSS6, rep 8): check them')
    if bad_t:
        warn.append('inoculation times not understood (use YYYY-MM-DD HH:MM): ' + ', '.join(sorted(bad_t)[:5]))
    rows.sort(key=lambda r: (int(r['dish']) if r['dish'].isdigit() else 10 ** 6, r['dish'],
                             int(r['leaf_position']) if r['leaf_position'].isdigit() else 99))
    how = f"read {len(found)} columns ({', '.join(found)})"
    return rows, how, warn + check(rows)


def from_id(sid, inoculation_time=''):
    """A sample known only from its label ('Gm NC-1', 'Ha 1980-2', 'MNSS6-8') -> one uniform row."""
    sid = str(sid or '').strip()
    host = ''
    m = re.match(r'([A-Z][a-z])\s+(.+)$', sid)
    if m:
        host, rest = m.group(1), m.group(2)
    else:
        rest = sid
    mock = bool(MOCK.search(rest))
    r = dict(dish=sid, sample_id=sid, host=host, genotype='', isolate='', treatment='mock' if mock else 'inoculated',
             replicate='', inoculation_time=inoculation_time, leaf_position='1', notes='from the label (no sample map)')
    m = re.fullmatch(r'(.+?)[-_. ]+(\d+)', rest)
    if m:
        r['replicate'] = m.group(2)
        r['isolate'] = '-' if mock else m.group(1).strip()
    elif mock:
        r['isolate'] = '-'
    return r


def check(rows):
    """Problems a person should look at (they do not stop the conversion)."""
    w = []
    dup = sorted(k for k, n in Counter(f"{r['dish']}/{r['leaf_position']}" for r in rows).items() if n > 1)
    if dup:
        w.append(f"the same dish / leaf position twice: {', '.join(dup[:8])}")
    bad = sorted({r['dish'] for r in rows if not r['dish'].isdigit() or int(r['dish']) > 999})
    if bad:
        w.append(f"dish numbers that are not 0-999 (no printed label possible): {', '.join(bad[:8])}")
    noh = [r['sample_id'] for r in rows if not r['host']]
    if noh:
        w.append(f"{len(noh)} dish(es) without a host (Gm, Ha ...): {', '.join(noh[:6])}")
    ids = [k for k, n in Counter(r['sample_id'] for r in rows).items() if n > 1]
    if ids:
        w.append(f"sample IDs used twice: {', '.join(ids[:6])}")
    return w


def read_uniform(path):
    with open(path, newline='', encoding='utf-8-sig') as fh:
        rows = [{k: (r.get(k) or '').strip() for k in COLS} for r in csv.DictReader(fh)]
    if not rows:
        raise RuntimeError(f'{Path(path).name} is empty')
    return rows


def write_uniform(rows, path):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with open(path, 'w', newline='') as fh:
        w = csv.DictWriter(fh, COLS); w.writeheader()
        for r in rows:
            w.writerow({k: r.get(k, '') for k in COLS})


def by_dish(rows):
    """{dish: {position: row}}"""
    d = defaultdict(dict)
    for r in rows:
        d[r['dish']][r['leaf_position']] = r
    return d


def leaves_per_dish(rows):
    return {k: len(v) for k, v in by_dish(rows).items()}


def draw(rows, png_path, title):
    """Picture of every dish with its leaves (position: genotype), for checking the sample map by eye."""
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    dishes = by_dish(rows)
    keys = sorted(dishes, key=lambda k: (int(k) if k.isdigit() else 10 ** 6, k))
    ncol = min(8, max(1, len(keys)))
    nrow = (len(keys) + ncol - 1) // ncol
    for r in rows:
        r['_colour'] = 'mock' if r['treatment'] == 'mock' else f"{r['host']} {r['isolate']}"
    genos = sorted({r['_colour'] for r in rows})
    cmap = plt.get_cmap('tab20')
    col = {g: cmap(i % 20) for i, g in enumerate(genos)}
    col.update({g: (0.85, 0.85, 0.85, 1) for g in genos if g.startswith('mock')})
    fig, axs = plt.subplots(nrow, ncol, figsize=(1.9 * ncol, 2.0 * nrow + 0.6), squeeze=False)
    for ax in axs.ravel():
        ax.axis('off')
    for i, k in enumerate(keys):
        ax = axs[i // ncol][i % ncol]
        ax.set_xlim(-1.2, 1.2); ax.set_ylim(-1.2, 1.25); ax.set_aspect('equal')
        ax.add_patch(plt.Circle((0, 0), 1, fill=False, lw=1.2, color='#555'))
        ax.text(0, 1.12, f'dish {k}', ha='center', fontsize=8, weight='bold')
        leaves = sorted(dishes[k].items(), key=lambda kv: int(kv[0]) if kv[0].isdigit() else 99)
        n = len(leaves)
        for j, (pos, r) in enumerate(leaves):
            y = 0.62 - 1.24 * j / max(1, n - 1) if n > 1 else 0
            ax.add_patch(plt.Rectangle((-0.85, y - (0.45 if n == 1 else 0.17)), 1.7, 0.9 if n == 1 else 0.34, color=col[r['_colour']], alpha=0.85))
            txt = r['sample_id'] if n == 1 else f"{pos}: {r['sample_id']}"
            ax.text(-0.78, y + (0.08 if n == 1 else 0), txt[:15], va='center', fontsize=7 if n == 1 else 6.5, weight='bold' if n == 1 else None)
            if n == 1:
                ax.text(-0.78, y - 0.3, f"{r['host']} {r['genotype']}"[:18], va='center', fontsize=6)
    fig.suptitle(title, fontsize=10)
    fig.tight_layout()
    Path(png_path).parent.mkdir(parents=True, exist_ok=True)
    fig.savefig(png_path, dpi=110)
    plt.close(fig)
    return png_path


def build(src, out_dir, title='sample map'):
    """Convert the original sheet; write analysis/samplemap/samplemap.csv + .png. Returns info dict."""
    rows, how, warn = convert(src)
    return finish(rows, out_dir, how, warn, src, title)


def finish(rows, out_dir, how='uniform sample map (edited)', warn=None, src=None, title='sample map'):
    d = Path(out_dir) / 'samplemap'
    csv_p, png_p = d / 'samplemap.csv', d / 'samplemap.png'
    if rows is None:
        rows = read_uniform(csv_p)
        warn = check(rows)
    else:
        write_uniform(rows, csv_p)
    draw(rows, png_p, title)
    return dict(csv=str(csv_p), png=str(png_p), how=how, leaves=len(rows), dishes=len(by_dish(rows)),
                genotypes=len({r['genotype'] for r in rows}), warnings=warn or [], source=str(src or ''))


def find_source(folder_or_file):
    """samplemap/ folder (take its spreadsheet: the template first) or a file."""
    p = Path(folder_or_file)
    if p.is_file():
        return p
    if p.is_dir():
        files = sorted(f for f in p.iterdir() if f.suffix.lower() in ('.xlsx', '.xlsm', '.csv')
                       and not f.name.startswith(('~$', '.')))
        std = [f for f in files if 'template' in f.name.lower() or f.name.lower().startswith('samplemap')]
        return (std or files or [None])[0]
    return None


def make_template(path):
    """Blank standard sample map (Excel) with an instruction sheet."""
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment
    wb = openpyxl.Workbook()
    ws = wb.active; ws.title = 'samples'
    ws.append(COLS)
    head = PatternFill('solid', fgColor='2F7D5B')
    for i, c in enumerate(ws[1], 1):
        c.font = Font(bold=True, color='FFFFFF'); c.fill = head; c.alignment = Alignment(horizontal='center')
        ws.column_dimensions[c.column_letter].width = max(11, len(COLS[i - 1]) + 4)
    ws.column_dimensions['B'].width = 16; ws.column_dimensions['D'].width = 18; ws.column_dimensions['H'].width = 20
    ws.column_dimensions['J'].width = 26
    from openpyxl.worksheet.datavalidation import DataValidation
    dv = DataValidation(type='list', formula1='"inoculated,mock"', allow_blank=True)
    ws.add_data_validation(dv); dv.add('F2:F2000')
    ws.freeze_panes = 'A2'
    h = wb.create_sheet('how to fill')
    h.append(['LeavesTrack standard sample map: one row per dish on the "samples" sheet. Save it in the '
              'experiment folder as samplemap/samplemap_<experiment>.xlsx.'])
    h['A1'].font = Font(bold=True)
    h.append([])
    h.append(['column', 'what to enter', 'needed'])
    for c in h[3]:
        c.font = Font(bold=True)
    for r in HELP:
        h.append(list(r))
    h.append([])
    h.append(['example rows (copy the pattern, not these values):'])
    h.append(COLS)
    h.append(['1', 'MNSS6-1', 'Gm', 'Williams 82', 'MNSS6', 'inoculated', '1', '2027-03-02 09:30', '', ''])
    h.append(['2', 'MNSS6-2', 'Gm', 'Williams 82', 'MNSS6', 'inoculated', '2', '2027-03-02 09:30', '', ''])
    h.append(['3', 'WI47-1', 'Gm', 'Williams 82', 'WI47', 'inoculated', '1', '2027-03-02 09:35', '', ''])
    h.append(['4', 'NC-1', 'Gm', 'Williams 82', '-', 'mock', '1', '2027-03-02 09:40', '', 'agar plug only'])
    h.column_dimensions['A'].width = 18; h.column_dimensions['B'].width = 80; h.column_dimensions['C'].width = 14
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    wb.save(path)
    return path


def main():
    """Command line:  python -m leavestrack.samplemaps <original sheet> --out analysis
                      python -m leavestrack.samplemaps --template samplemap_template.xlsx"""
    import argparse
    ap = argparse.ArgumentParser(description=main.__doc__)
    ap.add_argument('src', nargs='?')
    ap.add_argument('--out', default='analysis')
    ap.add_argument('--template')
    a = ap.parse_args()
    if a.template:
        print(make_template(a.template)); return
    if not a.src:
        ap.error('give the original sheet or --template')
    info = build(find_source(a.src), a.out)
    print(f"{info['leaves']} leaves in {info['dishes']} dishes ({info['how']}) -> {info['csv']}")
    for w in info['warnings']:
        print('check:', w)


if __name__ == '__main__':
    main()
