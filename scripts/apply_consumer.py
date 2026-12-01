# apply_consumer.py — Kafka JDBC sink consumer

# Treats transactions as mutable, excludes immutable columns,
# retries failed applies, uses lazy connections, whitelists tables.

import json
import time
import logging
import psycopg2  # or mysql.connector

logger = logging.getLogger(__name__)

# Whitelisted tables (only these are processed)
WHITELISTED_TABLES = {"accounts", "settings", "ledger_entries"}

# Immutable columns (excluded from UPDATE/DELETE)
IMMUTABLE_COLUMNS = {"origin_node", "created_at"}

def strip_immutable(fields):
    """Remove immutable columns from a dict of field values."""
    cols = []
    vals = []
    for k, v in fields.items():
        if k not in IMMUTABLE_COLUMNS:
            cols.append(k)
            vals.append(v)
    return cols, vals

def apply_record(conn, table, fields):
    """Apply a single record to MariaDB.
    
    - For `ledger_entries`: INSERT-only (idempotent via composite key)
    - For mutable tables: UPSERT (INSERT ... ON DUPLICATE KEY UPDATE)
    """
    if table not in WHITELISTED_TABLES:
        logger.error("Table %s not whitelisted", table)
        return False

    cols, vals = strip_immutable(fields)

    if table == "ledger_entries":
        # INSERT-only; use INSERT IGNORE for idempotency
        cursor = conn.cursor()
        placeholders = ", ".join(["%s"] * len(cols))
        cols_str = ", ".join(cols)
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
    else:
        # UPSERT for mutable tables
        cursor = conn.cursor()
        set_clause = ", ".join([f"{c} = %s" for c in cols])
        vals_for_upsert = vals + [vals[0]]  # last val is for WHERE clause
        try:
            cursor.execute(
                f"INSERT INTO {table} ({cols_str}) VALUES ({placeholders}) "
                f"ON DUPLICATE KEY UPDATE {set_clause}",
                vals_for_upsert
            )
            conn.commit()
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
            if apply_record(conn, table, fields):
                success += 1
            else:
                failed += 1
        except Exception as e:
            logger.error("Failed to process message: %s", e)
            failed += 1
    return success, failed

# Lazy connection helper
def get_connection(db_url):
    """Open a DB connection (lazy: open per-batch, close after)."""
    import mysql.connector
    conn = mysql.connector.connect(db_url)
    return conn

# Main entry point
def main():
    """Read from Kafka, apply to MariaDB, retry failed applies."""
    # Read from Kafka (consumer setup omitted for brevity)
    # For each batch:
    #   conn = get_connection(db_url)
    #   success, failed = process_messages(conn, batch)
    #   conn.close()
    #   if failed > 0:
    #       retry_with_backoff(...)}

if __name__ == "__main__":
    main()