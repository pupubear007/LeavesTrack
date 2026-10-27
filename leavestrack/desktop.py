"""desktop.py - LeavesTrack as a normal Mac app: one window, no Terminal, no browser.

The web interface (server.py) runs on a free local port in a background thread and is shown
inside a native window (pywebview, WebKit). Closing the window quits the app.
If pywebview is not available the default browser is used instead.
Log: ~/.leavestrack/log/app.log
"""
import logging, os, socket, sys, threading, time, urllib.request, webbrowser
from pathlib import Path

LOG_DIR = Path.home() / '.leavestrack' / 'log'
LOG_DIR.mkdir(parents=True, exist_ok=True)


def _quiet_streams():
    """A double-clicked app has no Terminal: send print/log output to the log file."""
    if getattr(sys, 'frozen', False) or sys.stdout is None or sys.stderr is None:
        f = open(LOG_DIR / 'app.log', 'a', buffering=1, encoding='utf-8')
        sys.stdout = sys.stderr = f
    logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s',
                        handlers=[logging.FileHandler(LOG_DIR / 'app.log', encoding='utf-8')])


def free_port(preferred=8765):
    for port in [preferred] + list(range(8766, 8800)):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            try:
                s.bind(('127.0.0.1', port))
                return port
            except OSError:
                continue
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0))
        return s.getsockname()[1]


def wait_until_up(url, seconds=60):
    t0 = time.time()
    while time.time() - t0 < seconds:
        try:
            urllib.request.urlopen(url, timeout=1)
            return True
        except Exception:
            time.sleep(0.25)
    return False


def main(argv=None):
    import argparse
    ap = argparse.ArgumentParser(description='LeavesTrack desktop app')
    ap.add_argument('--no-window', action='store_true', help='server only (for testing)')
    ap.add_argument('--port', type=int, default=0)
    a, _ = ap.parse_known_args(argv)
    _quiet_streams()
    from . import server, engine, __version__
    port = a.port or free_port()
    url = f'http://127.0.0.1:{port}/'
    logging.info('LeavesTrack %s starting on %s (frozen=%s)', __version__, url, getattr(sys, 'frozen', False))
    threading.Thread(target=server.serve, args=(port,), daemon=True).start()
    if a.no_window:
        print(url, flush=True)
        while True:
            time.sleep(3600)
    wait_until_up(url)
    try:
        import webview
    except Exception as e:                                  # no pywebview: fall back to the browser
        logging.warning('pywebview not available (%s); opening the browser', e)
        webbrowser.open(url)
        while True:
            time.sleep(3600)
    win = webview.create_window('LeavesTrack', url, width=1440, height=920, min_size=(1000, 700))
    folder_kind = getattr(getattr(webview, 'FileDialog', None), 'FOLDER', None) or webview.FOLDER_DIALOG
    open_kind = getattr(getattr(webview, 'FileDialog', None), 'OPEN', None) or webview.OPEN_DIALOG

    def pick(kind):
        def f(prompt=''):
            r = win.create_file_dialog(kind, allow_multiple=False)
            if not r:
                return ''
            return (r[0] if isinstance(r, (list, tuple)) else r).rstrip('/')
        return f
    engine.DIALOGS.update(folder=pick(folder_kind), file=pick(open_kind))
    webview.start()
    logging.info('window closed, quitting')
    os._exit(0)                                             # stop the server and any measuring thread


if __name__ == '__main__':
    main()
