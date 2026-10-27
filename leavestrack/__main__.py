import argparse

from .server import main as serve


def main():
    ap = argparse.ArgumentParser(description='LeavesTrack - detached-leaf lesion auto-measure (local app)')
    ap.add_argument('--port', type=int, default=8765)
    ap.add_argument('--no-browser', action='store_true')
    ap.add_argument('--window', action='store_true', help='open in its own app window (needs pywebview)')
    a = ap.parse_args()
    if a.window:
        from .desktop import main as desktop
        return desktop(['--port', str(a.port)])
    serve(port=a.port, open_browser=not a.no_browser)


if __name__ == '__main__':
    main()
