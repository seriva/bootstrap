#!/usr/bin/env python3
"""Run every tests/test_*.py module in parallel (one process each); exit non-zero if any fails.

Usage: tests/run.py [test_name ...]   (e.g. tests/run.py test_install test_scaffold)
"""

from __future__ import annotations

import concurrent.futures
import glob
import os
import subprocess
import sys
import time

TESTS_DIR = os.path.dirname(os.path.realpath(__file__))


def run(module: str) -> tuple[str, int, str, float]:
    start = time.monotonic()
    res = subprocess.run([sys.executable, "-m", "unittest", module], cwd=TESTS_DIR, text=True, capture_output=True)
    return module, res.returncode, res.stderr, time.monotonic() - start


def main() -> int:
    modules = sys.argv[1:] or sorted(os.path.basename(p)[:-3] for p in glob.glob(os.path.join(TESTS_DIR, "test_*.py")))
    failed = 0
    with concurrent.futures.ThreadPoolExecutor(max_workers=len(modules)) as pool:
        for module, code, err, secs in pool.map(run, modules):
            summary = err.strip().splitlines()[-1] if err.strip() else ""
            print(f"{'ok  ' if code == 0 else 'FAIL'} {module} ({secs:.1f}s) {summary}")
            if code != 0:
                failed += 1
                print(err, file=sys.stderr)
    print(f"[{'FAIL' if failed else 'PASS'}] {len(modules) - failed}/{len(modules)} test modules passed.")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
