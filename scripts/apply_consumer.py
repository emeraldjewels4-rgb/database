#!/usr/bin/env python3
"""Apply Kafka sink records to MariaDB.

This is the sink-side helper for environments that use a consumer instead of
the JDBC sink connectors. It applies only whitelisted tables, keeps
`ledger_entries` insert-only, upserts the mutable tables, strips immutable
columns, and refuses mutable records that do not carry a Kafka
`(partition, offset)` position newer than the one already applied to that row.

Identifiers are validated before they are interpolated into SQL.

The command-line entry point reads a JSON object, a JSON array of objects, or
one object per line from stdin (or `--input FILE`) and prints a JSON summary.
Connection settings come from MYSQL_HOST, MYSQL_PORT, MYSQL_USER,
MYSQL_PASSWORD and MYSQL_DATABASE; no credentials are read from this file.
"""

import argparse
import json
import logging
import os
import re
import sys
import time

logger = logging.getLogger(__name__)

# Whitelisted tables (only these are processed)
WHITELISTED_TABLES = {"accounts", "settings", "ledger_entries"}

# Immutable columns (excluded from UPDATE/DELETE)
IMMUTABLE_COLUMNS = {"origin_node", "created_at"}

# A SQL identifier, not a quoted name and not an expression. Table names come
# from the whitelist; column names come from the Kafka record and must match
# this before they are placed in the statement.
IDENTIFIER = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")

# Monotonic apply guard, one watermark per row: (table, record key) -> the
# highest Kafka (partition, offset) this process has committed for that row.
#
# An upsert with no ordering check writes whatever value the record carries,
# and one of those values is `deleted_at`. A record that is replayed, a batch
# retried after a newer record for the same row already landed, or any other
# reordering therefore clears `deleted_at` and revives a soft-deleted row —
# with the row's *older* column values. Kafka orders a partition, not a
# retry queue, so the offset is the only monotonic fact every record carries.
# Anything at or below the watermark for its row is stale and is not applied.
#
# The watermark is per process. On restart the consumer resumes from its
# committed offset, so it sees that record again or later ones, not an older
# one; a rewind replays the partition in order and ends at the newest record.
# What it cannot see across a restart is a retry queue left behind by the
# previous process — that window is closed only while the process lives.
APPLIED_AT = {}


def record_identity(table, fields, key=None):
    """Stable per-row guard key.

    The record key is the row's primary key (`sink-mutable.json` uses
    `pk.mode: record_key`). Without one, fall back to the first column, which
    is the key this applier already upserts on.
    """
    if key is not None:
        try:
            return (table, json.dumps(key, sort_keys=True, default=str))
        except (TypeError, ValueError):
            return (table, repr(key))
    first = next(iter(fields), None)
    return (table, repr(fields.get(first)))


def valid_columns(fields):
    """Return the column names, or raise when one cannot be interpolated."""
    if not isinstance(fields, dict) or not fields:
        raise ValueError("fields must be a non-empty object")
    for column in fields:
        if not isinstance(column, str) or not IDENTIFIER.fullmatch(column):
            raise ValueError(f"invalid column name: {column!r}")
    return list(fields)


def strip_immutable(fields):
    """Remove immutable columns from a dict of field values."""
    cols = []
    vals = []
    for k, v in fields.items():
        if k not in IMMUTABLE_COLUMNS:
            cols.append(k)
            vals.append(v)
    return cols, vals


def apply_record(conn, table, fields, key=None, position=None):
    """Apply a single record to MariaDB.

    - For `ledger_entries`: INSERT-only (idempotent via composite key)
    - For mutable tables: UPSERT (INSERT ... ON DUPLICATE KEY UPDATE), refused
      when `position` is not newer than what this process already applied to
      that row

    `position` is the record's Kafka (partition, offset). Mutable tables
    require it: without it the apply cannot be ordered, so it fails closed
    rather than writing a value that may predate a soft delete.

    A skipped record returns True, not False: it will never become applicable,
    so counting it as a failure would keep the consumer retrying it forever.
    """
    if not isinstance(table, str) or table not in WHITELISTED_TABLES:
        logger.error("Table %s not whitelisted", table)
        return False

    try:
        valid_columns(fields)
    except ValueError as error:
        logger.error("Refusing %s record: %s", table, error)
        return False

    cols, vals = strip_immutable(fields)
    if not cols:
        logger.error("Record for %s carries no columns", table)
        return False

    placeholders = ", ".join(["%s"] * len(cols))
    cols_str = ", ".join(cols)

    if table == "ledger_entries":
        # INSERT-only; use INSERT IGNORE for idempotency
        cursor = conn.cursor()
        try:
            cursor.execute(
                f"INSERT IGNORE INTO {table} ({cols_str}) VALUES ({placeholders})",
                vals
            )
            conn.commit()
            return True
        except Exception as e:
            logger.error("INSERT failed for %s: %s", table, e)
            conn.rollback()
            return False

    # UPSERT for mutable tables, behind the monotonic guard
    if position is None:
        logger.error(
            "Refusing unordered upsert into %s: no (partition, offset) supplied",
            table
        )
        return False

    guard_key = record_identity(table, fields, key)
    applied = APPLIED_AT.get(guard_key)
    if applied is not None and position <= applied:
        logger.warning(
            "Skipping stale %s record at partition/offset %s: %s already applied, "
            "and an older value would overwrite a newer row (including deleted_at)",
            table, position, applied
        )
        return True

    cursor = conn.cursor()
    set_clause = ", ".join([f"{c} = %s" for c in cols])
    # Two parameters per column: one in the VALUES list, one in the assignment.
    try:
        cursor.execute(
            f"INSERT INTO {table} ({cols_str}) VALUES ({placeholders}) "
            f"ON DUPLICATE KEY UPDATE {set_clause}",
            vals + vals
        )
        conn.commit()
        APPLIED_AT[guard_key] = position
        return True
    except Exception as e:
        logger.error("UPSERT failed for %s: %s", table, e)
        conn.rollback()
        return False


def process_messages(conn, messages):
    """Process a batch of Kafka messages."""
    success = 0
    failed = 0
    for msg in messages:
        try:
            payload = json.loads(msg.value)
            table = payload.get("table")
            fields = payload.get("fields", {})
            key = payload.get("key")
            if isinstance(key, str):
                try:
                    key = json.loads(key)
                except ValueError:
                    pass
            partition = getattr(msg, "partition", None)
            offset = getattr(msg, "offset", None)
            position = None
            if partition is not None and offset is not None:
                position = (partition, offset)
            if apply_record(conn, table, fields, key=key, position=position):
                success += 1
            else:
                failed += 1
        except Exception as e:
            logger.error("Failed to process message: %s", e)
            failed += 1
    return success, failed


def parse_messages(raw):
    """Parse a JSON object, JSON array, or one JSON object per line."""
    raw = raw.strip()
    if not raw:
        return []

    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        payload = [json.loads(line) for line in raw.splitlines() if line.strip()]

    if isinstance(payload, dict):
        payload = [payload]
    if not isinstance(payload, list):
        raise ValueError("input must be a JSON object, array, or one object per line")
    for message in payload:
        if not isinstance(message, dict):
            raise ValueError("every input record must be an object")
    return payload


def process(conn, messages, retries=3):
    """Apply parsed records, retrying failed applies with backoff."""
    applied = 0
    failed = []

    for message in messages:
        table = message.get("table")
        fields = message.get("fields", {})
        key = message.get("key")
        if isinstance(key, str):
            try:
                key = json.loads(key)
            except ValueError:
                pass
        partition = message.get("partition")
        offset = message.get("offset")
        position = None
        if partition is not None and offset is not None:
            position = (partition, offset)

        # Permanent input errors are not retried: only the database apply is.
        try:
            if not isinstance(table, str) or table not in WHITELISTED_TABLES:
                raise ValueError(f"table is not whitelisted: {table!r}")
            valid_columns(fields)
            if table != "ledger_entries" and position is None:
                raise ValueError("mutable record has no (partition, offset)")
        except ValueError as error:
            failed.append({"table": table, "error": str(error)})
            logger.error("refusing table %s: %s", table, error)
            continue

        for attempt in range(1, retries + 1):
            if apply_record(conn, table, fields, key=key, position=position):
                applied += 1
                break
            if attempt == retries:
                failed.append({"table": table, "error": "apply_record returned false"})
                logger.error("giving up on table %s after %s attempts", table, retries)
            else:
                logger.warning("retrying table %s (%s/%s)", table, attempt, retries)
                time.sleep(min(2 ** (attempt - 1), 8))

    return applied, failed


def connect():
    """Open a MariaDB connection from the MYSQL_* environment."""
    try:
        import mysql.connector
    except ImportError as error:
        raise RuntimeError(
            "mysql-connector-python is required (pip install mysql-connector-python)"
        ) from error

    return mysql.connector.connect(
        host=os.environ.get("MYSQL_HOST", "127.0.0.1"),
        port=int(os.environ.get("MYSQL_PORT", "3306")),
        user=os.environ.get("MYSQL_USER", ""),
        password=os.environ.get("MYSQL_PASSWORD", ""),
        database=os.environ.get("MYSQL_DATABASE", "fiatgodx_scan"),
        connection_timeout=10,
    )


def main(argv=None):
    """Read records, apply them to MariaDB, and report the result."""
    parser = argparse.ArgumentParser(description="Apply Kafka sink records to MariaDB")
    parser.add_argument("--input", help="JSON file; defaults to stdin")
    parser.add_argument("--retries", type=int, default=3)
    args = parser.parse_args(argv)

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")

    if args.retries < 1:
        parser.error("--retries must be at least 1")

    try:
        if args.input:
            with open(args.input, encoding="utf-8") as handle:
                raw = handle.read()
        else:
            raw = sys.stdin.read()
        messages = parse_messages(raw)
    except (OSError, ValueError, json.JSONDecodeError) as error:
        logger.error("%s", error)
        return 2

    try:
        conn = connect()
    except Exception as error:
        logger.error("%s", error)
        return 2

    try:
        applied, failed = process(conn, messages, args.retries)
    finally:
        conn.close()

    print(json.dumps({"applied": applied, "failed": failed}, indent=2))
    return 0 if not failed else 1


if __name__ == "__main__":
    sys.exit(main())
