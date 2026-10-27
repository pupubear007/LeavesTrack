"""Make a synthetic detached-leaf experiment with known answers. Usage: python tools/make_synthetic.py <out> [--paper blue]"""
import sys
from pathlib import Path
sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from leavestrack._synthetic import main

if __name__ == '__main__':
    main()
