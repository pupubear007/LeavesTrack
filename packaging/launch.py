"""Entry point of the bundled Mac app (PyInstaller)."""
import multiprocessing
import sys

if __name__ == '__main__':
    multiprocessing.freeze_support()          # measuring uses worker processes (spawn); needed in the bundled app
    if '--check-apple' in sys.argv:
        from leavestrack.selftest import apple_check
        sys.exit(apple_check())
    if '--selftest' in sys.argv:
        from leavestrack.selftest import main
    else:
        from leavestrack.desktop import main
    main()
