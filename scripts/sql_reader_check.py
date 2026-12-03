#!/usr/bin/env python3
"""
sql_reader_check.py — fail when a reader of `accounts`/`settings` forgets
`deleted_at`.

A soft-deleted row still exists on every node: `deleted_at` is set instead of
the row being removed. A reader that does not constrain that column therefore
reports removed rows as if they were live, which is exactly the mistake
`sql/soft-delete.sql` exists to prevent. This check makes that a CI failure
instead of something a reviewer has to notice.

What it scans:

  * `scripts/` — Python string literals (module-level constants, f-strings and
    `+` concatenation included), and `.sh`/`.php` text split on `;`.
  * `docs/` — fenced code blocks in `.md` that are anchored `sql`, `mysql`,
    `mariadb`, or unlabelled.

A statement is flagged when it is a SELECT that reads `accounts` or `settings`
(optionally schema-qualified, optionally backticked, as a FROM or JOIN target)
and does not constrain `deleted_at`.

`deleted_at IS NOT NULL` counts as constrained: the DB Verify block counts
removed rows on purpose, and a query that states which side of the flag it
wants is not an unfiltered reader. Anything else — no predicate at all — is a
failure.

Statement splitting is textual, on `;`, so a `;` inside a string literal ends a
statement early. SQL assembled from variables (for example a table name held in
a tuple and interpolated) is out of scope: the table name never appears next to
FROM, so nothing can be matched. Both limits are deliberate; this is a
convention guard, not a SQL parser.

Exit codes, following the repository's convention:
    0  PASS          every reader found constrains deleted_at
    1  FAIL          at least one reader does not
    2  HARNESS ERROR a file could not be read or a Python file did not parse

Usage: python3 scripts/sql_reader_check.py [PATH ...]

Paths default to `scripts` and `docs`; files are accepted as well as
directories, so a caller can check one file.
"""

import ast
import os
import re
import sys

PASS = 0
FAIL = 1
HARNESS_ERROR = 2

DEFAULT_PATHS = ("scripts", "docs")

SQL_SUFFIXES = (".sql",)
PY_SUFFIXES = (".py",)
RAW_SUFFIXES = (".sh", ".php")
MARKDOWN_SUFFIXES = (".md",)

SQL_KEYWORD = re.compile(r"\bselect\b", re.I)
TABLE_REF = re.compile(
    r"\b(?:from|join)\s+(?:`?\w+`?\s*\.\s*)?`?(?:accounts|settings)`?\b",
    re.I,
)
PREDICATE = re.compile(r"`?\bdeleted_at\b`?\s+is\s+(?:not\s+)?null\b", re.I)
FENCE = re.compile(r"^```([^\n`]*)$", re.M)


def snippet(text, limit=120):
    """One line of the statement, short enough to read in a CI log."""
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


def split_statements(text):
    """Textual split on `;`, yielding (offset, statement).

    Its limits are documented: a `;` inside a literal ends a statement early.
    """
    offset = 0
    for part in text.split(";"):
        if part.strip():
            yield offset, part
        offset += len(part) + 1


def scan_chunk(chunk, path, base_line, findings):
    """Inspect one piece of text: flag readers that ignore deleted_at."""
    for offset, statement in split_statements(chunk):
        if not SQL_KEYWORD.search(statement) or not TABLE_REF.search(statement):
            continue
        if not PREDICATE.search(statement):
            line = base_line + chunk.count("\n", 0, offset + len(statement) - len(statement.lstrip()))
            findings.append(((path, line), snippet(statement)))


# --- Python -------------------------------------------------------------------


def node_text(node):
    """The string a node evaluates to, as text, or None.

    Formatted values keep their braces and expression, so an interpolated table
    name stays `{table}` and cannot be mistaken for a literal `accounts`.
    """
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return node.value
    if isinstance(node, ast.JoinedStr):
        parts = []
        for value in node.values:
            if isinstance(value, ast.Constant) and isinstance(value.value, str):
                parts.append(value.value)
            elif isinstance(value, ast.FormattedValue):
                try:
                    parts.append("{" + ast.unparse(value.value) + "}")
                except Exception:  # pragma: no cover - unparse is best effort
                    parts.append("{…}")
        return "".join(parts)
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = node_text(node.left), node_text(node.right)
        if left is not None and right is not None:
            return left + right
    return None


def scan_python(node, path, findings):
    """Walk string-producing expressions; stop at each so nothing is doubled."""
    text = node_text(node)
    if text is not None:
        scan_chunk(text, path, getattr(node, "lineno", 0), findings)
        return
    for child in ast.iter_child_nodes(node):
        scan_python(child, path, findings)


# --- Markdown -----------------------------------------------------------------


def markdown_sql_blocks(text):
    """Yield (line_offset, block_body) for fenced blocks that may hold SQL."""
    offset = 0
    open_fence = None
    body = []
    for line in text.splitlines(keepends=True):
        match = FENCE.match(line.rstrip("\n"))
        if open_fence is None:
            if match:
                open_fence = match.group(1).strip().lower()
                body = []
        elif line.rstrip("\n").startswith("```"):
            if open_fence in ("", "sql", "mysql", "mariadb"):
                yield offset - len(body) + 1, "".join(body)
            open_fence = None
            body = []
        else:
            body.append(line)
        offset += 1
    if open_fence is not None and open_fence in ("", "sql", "mysql", "mariadb"):
        yield offset - len(body) + 1, "".join(body)


# --- Driver -------------------------------------------------------------------


def files_under(path):
    if os.path.isdir(path):
        for root, dirs, names in os.walk(path):
            dirs[:] = sorted(d for d in dirs if not d.startswith("."))
            for name in sorted(names):
                yield os.path.join(root, name)
    else:
        yield path


def scan_file(path, findings):
    suffix = os.path.splitext(path)[1].lower()
    if suffix not in PY_SUFFIXES + RAW_SUFFIXES + MARKDOWN_SUFFIXES + SQL_SUFFIXES:
        return 0
    try:
        with open(path, encoding="utf-8") as handle:
            text = handle.read()
    except OSError as error:
        print(f"sql_reader_check.py: cannot read {path}: {error}", file=sys.stderr)
        return -1

    if suffix in PY_SUFFIXES:
        try:
            tree = ast.parse(text, filename=path)
        except SyntaxError as error:
            print(f"sql_reader_check.py: {path}: {error}", file=sys.stderr)
            return -1
        scan_python(tree, path, findings)
        return 1
    if suffix in MARKDOWN_SUFFIXES:
        for base_line, body in markdown_sql_blocks(text):
            if body.strip():
                scan_chunk(body, path, base_line, findings)
        return 1
    scan_chunk(text, path, 1, findings)
    return 1


def main(argv):
    paths = argv[1:] or list(DEFAULT_PATHS)
    findings = []
    scanned = 0
    for path in paths:
        for name in files_under(path):
            if name.endswith((".py", ".sh", ".php", ".md", ".sql")):
                result = scan_file(name, findings)
                if result < 0:
                    return HARNESS_ERROR
                scanned += result

    if not findings:
        print(f"OK     {scanned} file(s): every reader of accounts/settings constrains deleted_at")
        return PASS

    for (path, line), detail in findings:
        print(f"::error file={path},line={line}::reader without a deleted_at predicate: {detail}")
        print(f"FAIL   {path}:{line}: {detail}")
    print("")
    print(
        f"{len(findings)} reader(s) of accounts/settings do not constrain deleted_at; "
        "a removed row would be reported as live."
    )
    return FAIL


if __name__ == "__main__":
    sys.exit(main(sys.argv))
