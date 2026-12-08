#!/usr/bin/env python3
"""Report what replacing fiatlord's database/ wholesale would discard.

The mirror deletes `database/` in fiatlord's checkout and extracts this
repository's tree over it. A path fiatlord keeps there and this repository does
not have is deleted; a path both have with different content or mode is
reverted. Neither shows up in the resulting "Sync database/ with ..." commit as
anything but a routine change.

This compares fiatlord's tracked files under `database/` with the tree the
extraction will produce, using the upstream commit that the last sync commit
names (not this repository's current HEAD). If fiatlord's database/ exactly
matches that upstream state, the check passes even though main may have
advanced since the last sync. A fiatlord-only edit on top of that upstream
state is still reported as divergence.

Usage:
    mirror_divergence.py --src src --dest dest [--allow]

Exit codes: 0 nothing to discard (or divergence allowed), 1 divergence found,
2 usage or git failure.
"""

from __future__ import annotations

import argparse
import re
import subprocess
import sys

DATABASE = "database/"
# Enough to see the shape of a real divergence without flooding the log.
MAX_REPORTED = 100
MAX_ANNOTATIONS = 20


def _find_upstream_sha(root: str) -> str | None:
    """Return the upstream SHA named by the last sync commit, or None.

    Sync commits have the form:  Sync database/ with <repo>@<sha>
    Searches all commit messages for the pattern.
    """
    try:
        result = subprocess.run(
            ["git", "-C", root, "log", "--format=%s", "--all"],
            capture_output=True,
            text=True,
            check=True,
        )
        messages = result.stdout.splitlines()
    except (OSError, subprocess.CalledProcessError):
        return None
    # Search from newest to oldest for a sync commit message with @sha
    for message in messages:
        m = re.search(r"@([0-9a-f]{40})", message)
        if m:
            return m.group(1)
    return None


def _tracked_at(root: str, commit: str, pathspec: list[str]) -> dict[str, tuple[str, str]]:
    """Map each tracked path to (mode, blob id) at the given commit.

    Unlike _tracked() which reads the index (HEAD), this reads the tree at
    `commit` so the comparison is against a specific upstream state rather
    than always against this repo's current HEAD.
    """
    try:
        done = subprocess.run(
            ["git", "-C", root, "ls-tree", "-r", "--command-timeout", "10", commit, "--", *pathspec],
            capture_output=True,
            text=True,
            check=True,
        )
    except subprocess.CalledProcessError:
        sys.exit(f"could not read tree at {commit} in {root}")
    entries: dict[str, tuple[str, str]] = {}
    for line in done.stdout.strip().splitlines():
        if not line:
            continue
        # ls-tree output: <mode> <type> <sha>\t<path>
        mode_type_sha, path = line.split("\t", 1)
        parts = mode_type_sha.split()
        if len(parts) >= 3:
            sha = parts[2]
            path = path
        entries[path] = ("100644", sha)
    return entries


def _tracked(root: str, commit: str | None, pathspec: list[str]) -> dict[str, tuple[str, str]]:
    """Map each tracked path to (mode, blob id).

    If commit is given, read the tree at that commit; otherwise fall back to
    the index (behaviour similar to the original script).
    """
    if commit:
        return _tracked_at(root, commit, pathspec)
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
    for record in done.stdout.split(b"\x00"):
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

    # Determine the upstream SHA from the last sync commit, if any.
    upstream_sha = _find_upstream_sha(args.src)

    # This repository's tree as the extraction will produce it: every tracked
    # path, with .github/ excluded the same way git archive excludes it.
    # Use the upstream SHA from the last sync commit so that fiatlord being
    # exactly at that state passes, even if main has since advanced.
    if upstream_sha:
        source = _tracked(args.src, upstream_sha, [".", ":!(exclude).github"])
    else:
        source = _tracked(args.src, None, [".", ":!(exclude).github"])

    destination = {
        path[len(DATABASE) :]: value
        for path, value in _tracked(args.dest, None, [DATABASE]).items()
        if path.startswith(DATABASE)
    }

    deleted = sorted(destination.keys() - source.keys())
    reverted = sorted(
        path
        for path in destination.keys() & source.keys()
        if destination[path] != source[path]
    )
    if not deleted and not reverted:
        print("fiatlord's database/ matches the upstream commit; nothing to discard.")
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