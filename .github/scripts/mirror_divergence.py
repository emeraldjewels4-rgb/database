#!/usr/bin/env python3
"""Report what replacing fiatlord's database/ wholesale would discard.

The mirror deletes `database/` in fiatlord's checkout and extracts this
repository's tree over it. A path fiatlord keeps there and this repository does
not have is deleted; a path both have with different content or mode is
reverted. Neither shows up in the resulting "Sync database/ with ..." commit as
anything but a routine change.

This compares fiatlord's tracked files under `database/` with the tree the
extraction will produce (this repository's HEAD, minus `.github/`) and reports
the paths that would be lost or reverted. It exits 1 unless `--allow`, so the
mirror fails instead of discarding them; with `--allow` it annotates the
divergence and lets the replacement proceed.

Only tracked paths are compared. Untracked files in fiatlord's checkout are not
part of what fiatlord publishes, so build output under `database/` does not
block a sync.

Usage:
    mirror_divergence.py --src src --dest dest [--allow]

Exit codes: 0 nothing to discard (or divergence allowed), 1 divergence found,
2 usage or git failure.
"""

from __future__ import annotations

import argparse
import subprocess
import sys

DATABASE = "database/"
# Enough to see the shape of a real divergence without flooding the log.
MAX_REPORTED = 100
MAX_ANNOTATIONS = 20


def _tracked(root: str, pathspec: list[str]) -> dict[str, tuple[str, str]]:
    """Map each tracked path to (mode, blob id), as git records it.

    `ls-files -s -z` reads the checkout's index, which for a fresh checkout is
    its HEAD tree -- what the replacement would discard. The NUL separator
    keeps paths with spaces or newlines intact.
    """
    try:
        done = subprocess.run(
            ["git", "-C", root, "ls-files", "-s", "-z", "--", *pathspec],
            capture_output=True,
            check=True,
        )
    except (OSError, subprocess.CalledProcessError) as error:
        detail = getattr(error, "stderr", b"") or b""
        message = detail.decode("utf-8", errors="replace").strip() or str(error)
        sys.exit(f"could not list tracked files in {root}: {message}")

    entries: dict[str, tuple[str, str]] = {}
    for record in done.stdout.split(b"\0"):
        if not record:
            continue
        meta, path = record.split(b"\t", 1)
        mode, blob, _stage = meta.decode().split()
        entries[path.decode("utf-8", "surrogateescape")] = (mode, blob)
    return entries


def _difference(destination: tuple[str, str], source: tuple[str, str]) -> str:
    if destination[1] != source[1]:
        return "content differs"
    return "file mode differs"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--src", required=True, help="this repository's checkout")
    parser.add_argument("--dest", required=True, help="fiatlord's checkout")
    parser.add_argument(
        "--allow",
        action="store_true",
        help="annotate the divergence and continue instead of failing",
    )
    args = parser.parse_args(argv)

    # This repository's tree as the extraction will produce it: every tracked
    # path, with .github/ excluded the same way git archive excludes it.
    source = _tracked(args.src, [".", ":(exclude).github"])
    destination = {
        path[len(DATABASE) :]: value
        for path, value in _tracked(args.dest, [DATABASE]).items()
        if path.startswith(DATABASE)
    }

    deleted = sorted(destination.keys() - source.keys())
    reverted = sorted(
        path
        for path in destination.keys() & source.keys()
        if destination[path] != source[path]
    )
    if not deleted and not reverted:
        print("fiatlord's database/ matches this repository's tree; nothing to discard.")
        return 0

    total = len(deleted) + len(reverted)
    print(
        f"fiatlord's database/ has {total} path(s) the replacement would discard:"
    )
    changes = [(path, "delete", "only fiatlord has it") for path in deleted] + [
        (path, "revert", _difference(destination[path], source[path]))
        for path in reverted
    ]
    for path, action, detail in changes[:MAX_REPORTED]:
        print(f"  {action:6}  {DATABASE}{path} ({detail})")
    if total > MAX_REPORTED:
        print(f"  ... and {total - MAX_REPORTED} more")

    level = "warning" if args.allow else "error"
    for path, action, detail in changes[:MAX_ANNOTATIONS]:
        print(f"::{level} file={DATABASE}{path}::{action}: {detail}")
    if level == "warning":
        print(
            f"::warning::{total} path(s) in fiatlord's database/ were deleted or "
            "reverted because allow_divergence was set for this run."
        )
        return 0

    print(
        f"::error::{total} path(s) in fiatlord's database/ would be deleted or "
        "reverted by the wholesale replacement, so the mirror stopped before "
        "touching it. Reconcile them in this repository, or run this workflow "
        "manually with allow_divergence=true when discarding them is intended."
    )
    return 1


if __name__ == "__main__":
    sys.exit(main())
