# LeavesTrack

A Mac app (runs locally, in its own window) that measures *Sclerotinia sclerotiorum* lesions in detached-leaf assays
from photos of Petri dishes, and follows each leaf over the time points of an experiment. McCaghey lab, University of
Minnesota. Built on the same design as [SoyPheno](https://github.com/pupubear007/soypheno_app).

**Measured per leaf and time point:**
- leaf area, lesion area and percent diseased
- chlorotic (yellow halo) area, reported apart from the lesion
- necrotic and water-soaked parts of the lesion
- lesion length and width
- lesion radius from the plug

**Across time points:** lesion growth per day, radial growth per day, AUDPC per leaf, and means per host × genotype ×
isolate × treatment.

## Install (no coding needed)

1. Download `LeavesTrack-<version>-mac-arm64.dmg` from the
   [Releases page](https://github.com/pupubear007/LeavesTrack/releases/latest). It is for Apple-silicon Macs (M1 or newer).
2. Open it and drag **LeavesTrack** onto **Applications**.
3. Double-click LeavesTrack. The first time, macOS says it cannot check the app. To allow it:
   - click **Done**
   - open **System Settings → Privacy & Security**
   - click **Open Anyway**, then **Open**

   This is needed only once.

Close the window to quit. The log is at `~/.leavestrack/log/app.log`.

## Experiment folder

One experiment = one folder = one inoculation day, with every time point inside it:

```
20270310_Gm_DLA01/                  inoculation date _ host _ experiment
  samplemap/<your sheet>.xlsx       one row per dish (any layout, or the template the app makes)
  photos/0dpi/  1dpi/  2dpi/ …      one folder per time point; one photo per dish
  analysis/                         made by the app - nothing else in the folder is changed
```

- Time-point folders may also sit straight in the experiment folder, as in 2025 (`20250526_Gm_4dpi`).
- The days after inoculation come from each photo's own time minus the inoculation time. The folder name is only a
  hint, so `4n5dpi` works too.

### Sample map (one row per dish)

| column | what to enter |
| --- | --- |
| `dish` | 1, 2, 3 … the number in the printed label (left empty: sheet order) |
| `sample_id` | what is written on the dish, e.g. `MNSS6-8` (isolate-rep) or `NC-3` (mock) |
| `host` | `Gm`, `Ha` … |
| `genotype` | cultivar / line of the host |
| `isolate`, `replicate` | left empty: taken from the sample ID (`MNSS6-8` → `MNSS6`, rep 8) |
| `treatment` | `inoculated` or `mock` (left empty: `NC…` = mock) |
| `inoculation_time` | `YYYY-MM-DD HH:MM` |
| `leaf_position` | only when a dish holds several leaves |

Other headers are recognised too (`Label`, `Plate`, `Cultivar`, `Rep`, `Inoculated` …). The app writes the uniform
`analysis/samplemap/samplemap.csv`, a picture of all dishes, and a blank `samplemap_template.xlsx`.

## Workflow

1. **Start page → Look inside** the experiment folder, check the time points and the sample map, then **Set up**.
2. **Print dish labels** (experiment page): one 2 × 2 in label per dish, with the sample ID large and a square marker
   the app reads, so the sample is certain. Print at 100 %.
3. **Measure all new photos.** Photos are measured on several processor cores, a few seconds each.
4. Open a time point:
   - **Dish labels:** one card per dish. Photos taken one after another of the same dish are grouped together: the
     closed dish with its label (lid on), then the open dish (lid off).
     - In a pair, the label photo only gives the sample ID; the open-dish photo is measured. A single lid-on photo
       with its label is measured as it is.
     - Handwritten labels are read with Apple's reader. Confirm a card with Enter, or type the sample ID.
     - Like SoyPheno: **not this sample** and **new sample from here** fix a card, **drag a photo onto another
       card** to give it that card's sample, and **↻** turns photos (also in the zoom view).
     - A photo's role can be changed on its page ("This photo only shows the label").
   - **Photos & review:** see the outlines on each photo, override a value, exclude a leaf or photo, **Measure by
     hand** (length, angle, set scale). Use **Undo last save** or **Reset to automatic** to go back.
   - **Redraw outline**, for a leaf or its lesion:
     - Polygon + / − and Brush + / − for larger changes.
     - **✥ Points** to edit the edge itself. Click a point, shift-click or drag a box to select several, then drag
       them to move them all; arrow keys nudge.
     - Double-click the edge to add a point; Delete removes the selected points.
     - Area, length and width update live while you move points.
5. **Export combined summary**: `analysis/summary/leavestrack_summary.xlsx` has these sheets:
   - leaves × time points
   - per-leaf growth and AUDPC
   - per-genotype means
   - leaves to check
   - photos

Corrections are kept apart from the automatic results, so re-measuring never loses them.

## How lesions are found

- **Dish and scale.** The dish edge is found and is the scale (90 mm dishes by default; one setting). Paper labels on
  or beside the dish are left out.
- **Leaf.** Everything inside the dish that is coloured and differs from the filter paper. Holes from the plug,
  glare or mycelium on the leaf are filled.
- **Tissue classes.** Each pixel is compared with the leaf's own healthy green by *hue and colour strength*, not
  brightness, so shaded healthy tissue stays healthy:
  - necrotic: hue turned towards yellow-brown
  - water-soaked: still green but dull
  - chlorotic: slightly yellower and *more* saturated than healthy (the halo)
  - white: mycelium
- **Lesion.** Necrotic plus water-soaked tissue joined to the plug (the clear agar plug is found as a round, pale
  disc), with mycelium on it. The plug counts once the lesion surrounds it. Discoloured patches away from the plug are
  reported separately and flagged when large.

Tested on synthetic photos with known answers: leaf area within 0.8 %, lesion area within 0.26 cm². Tuned on the lab's
2025 soybean and sunflower photos. See the validation plan for the comparison with hand measurement.

## Photo protocol (summary)

- Phone on a stand straight above the dish, at the same height every time, portrait.
- Lid **off**.
- A **matte dark card** under the dish (not the shiny steel bench), with the printed label beside the dish.
- Diffuse light from two sides, no flash.
- Moist white filter paper, or blue germination blotter for more contrast.
- One photo per dish per time point. Nothing else in the time-point folders.

## For developers

```
conda env create -f environment.yml && conda activate leavestrack
python -m leavestrack --window          # or double-click LeavesTrack.command
python -m leavestrack.selftest          # synthetic experiment, known answers
python tools/make_synthetic.py out/ && python tools/check_synthetic.py out/
```

**Build:** raise `__version__` in `leavestrack/__init__.py` and push to `main`. GitHub Actions
(`.github/workflows/build-mac.yml`) then builds the `.dmg` on a Mac, runs the self-test, and publishes a release.

**Layout:**
- `leavestrack/core/` holds the image analysis: `lesion.py` (measuring), `labelcodes.py` (labels, markers),
  `labelread.py` (handwriting) and `timecourse.py` (growth, AUDPC).
- `engine.py` holds projects, corrections and export.
- `server.py` and `templates/` are the pages.
- `desktop.py` is the window.

## Licence and citation

**All rights reserved.** Ownership is pending review by the University of Minnesota; see [LICENSE](LICENSE). Please
do not share the app further without permission. If you use it in research, cite it with GitHub's **Cite this
repository** button (from [CITATION.cff](CITATION.cff)).
