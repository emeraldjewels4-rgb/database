#!/usr/bin/env python3
"""
Pre-deploy gate.

Runs selftests, explorer-check and coins_check in sequence and exits
with the highest-severity child exit code.

Severity ordering (from coins_check.py):
    0 fresh (PASS) < 4 not-run < 1 stale (FAIL) < 3 blocked
    < 64 invalid-usage < 2 unreadable-timestamp

The gate exits with the code that is highest in this ordering.
"""

import subprocess
import sys

# Severity ordering: index = severity rank, higher index = more severe
SEVERITY = [0, 4, 1, 3, 64, 2]

def rank(code):
    """Return the severity rank of an exit code; lower rank = less severe."""
    try:
        return SEVERITY.index(code)
    except ValueError:
        return len(SEVERITY)  # unknown codes go after known ones

def highest_severity(*codes):
    """Return the exit code with the highest severity among the given codes."""
    if not codes:
        return 0
    return max(codes, key=rank)

def run_check(label, cmd):
    """Run a check via subprocess and return its exit code."""
    print(f"  [{label}] running: {' '.join(cmd)}", file=sys.stderr)
    try:
        result = subprocess.run(cmd, capture_output=True, text=True)
        code = result.returncode
        print(f"  [{label}] exit code: {code}", file=sys.stderr)
        return code
    except Exception as e:
        print(f"  [{label}] failed to run: {e}", file=sys.stderr)
        return 4  # not-run

def main():
    codes = []

    # 1. Selftests
    codes.append(
        run_check(
            "selftests",
            [sys.executable, "-m", "pytest", "scripts/test_coins_check.py", "-v"],
        )
    )

    # 2. Explorer check
    codes.append(
        run_check(
            "explorer-check",
            [sys.executable, "scripts/explorer_check.py", "--check"],
        )
    )

    # 3. Coins check
    codes.append(
        run_check(
            "coins_check",
            [sys.executable, "scripts/coins_check.py", "--coins-check"],
        )
    )

    exit_code = highest_severity(*codes)
    print(f"Pre-deploy gate: exiting with code {exit_code} (highest severity)", file=sys.stderr)
    sys.exit(exit_code)


if __name__ == "__main__":
    main()
