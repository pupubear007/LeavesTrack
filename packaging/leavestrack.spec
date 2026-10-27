# PyInstaller spec for LeavesTrack.app   (build with packaging/build_mac.sh)
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_submodules

ROOT = Path(SPECPATH).parent
PKG = ROOT / 'leavestrack'
sys.path.insert(0, str(ROOT))
from leavestrack import __version__ as VERSION

hidden = ['lesion', 'labelcodes', 'labelread', 'timecourse',            # engine, imported via sys.path
          'matplotlib.backends.backend_agg', 'matplotlib.backends.backend_pdf', 'leavestrack.samplemaps',
          'pillow_heif', 'openpyxl', 'scipy.ndimage', 'leavestrack.server', 'leavestrack.engine',
          'leavestrack.desktop', 'leavestrack.selftest', 'leavestrack._synthetic']
if sys.platform == 'darwin':
    hidden += ['webview', 'webview.platforms.cocoa', 'Vision', 'Foundation', 'Quartz']
    try:
        hidden += collect_submodules('Vision')
    except Exception:
        pass

a = Analysis(
    [str(ROOT / 'packaging' / 'launch.py')],
    pathex=[str(ROOT), str(PKG / 'core')],
    datas=[(str(PKG / 'templates'), 'leavestrack/templates'), (str(PKG / 'static'), 'leavestrack/static')],
    hiddenimports=hidden,
    excludes=['tkinter', 'PyQt5', 'PyQt6', 'PySide2', 'PySide6', 'IPython', 'jupyter', 'pytest',
              'pandas', 'sklearn', 'torch'],
    noarchive=False,
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, [], exclude_binaries=True, name='LeavesTrack', console=False,
          argv_emulation=False, target_arch=None, codesign_identity=None)
coll = COLLECT(exe, a.binaries, a.datas, strip=False, upx=False, name='LeavesTrack')

if sys.platform == 'darwin':
    icns = ROOT / 'build' / 'LeavesTrack.icns'
    app = BUNDLE(
        coll, name='LeavesTrack.app', icon=str(icns) if icns.exists() else None,
        bundle_identifier='edu.umn.leavestrack',
        info_plist={
            'CFBundleName': 'LeavesTrack', 'CFBundleDisplayName': 'LeavesTrack',
            'CFBundleShortVersionString': VERSION, 'CFBundleVersion': VERSION,
            'NSHighResolutionCapable': True, 'LSMinimumSystemVersion': '12.0',
            'NSHumanReadableCopyright': 'LeavesTrack - detached-leaf lesion measuring, University of Minnesota. All rights reserved, pending UMN review.',
        },
    )
