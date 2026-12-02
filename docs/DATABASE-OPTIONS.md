# DATABASE-OPTIONS.md

## DB Create / User / Grant
```sql
-- Create database
CREATE DATABASE fiatgodx_scan;

-- Create user
CREATE USER 'scan'@'%' IDENTIFIED BY 'strong_password';

-- Grants
GRANT SELECT, INSERT, UPDATE ON fiatgodx_scan.* TO 'scan'@'%';
GRANT REPLICATION SLAVE, REPLICATION CLIENT ON *.* TO 'scan'@'%';
FLUSH PRIVILEGES;
```

## DB Ingest / Refresh
```sql
-- MariaDB has no materialized views, and sql/schema.sql defines no mv_balance.
-- cached_balance is trigger-maintained; re-read it directly:
SELECT * FROM fiatgodx_scan.cached_balance;

-- Coins freshness: age > 86400 s → stale, per --coins-check. The check is
-- handed an HTTP status/body or age; it never contacts a host itself.
```

## DB Verify
```sql
-- Verify user can connect
SELECT 1 FROM fiatgodx_scan.ledger_entries LIMIT 1;

-- Verify trigger on cached_balance
SELECT * FROM fiatgodx_scan.cached_balance;

-- Verify the soft-delete migration reached this node: one row per table that
-- has the column. A missing row means the migration was not applied here, or
-- that the table does not exist on this host — it does not mean the column is
-- optional.
SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT
  FROM information_schema.COLUMNS
 WHERE TABLE_SCHEMA = 'fiatgodx_scan'
   AND COLUMN_NAME = 'deleted_at'
 ORDER BY TABLE_NAME;

-- The index that goes with it
SELECT TABLE_NAME, INDEX_NAME, COLUMN_NAME
  FROM information_schema.STATISTICS
 WHERE TABLE_SCHEMA = 'fiatgodx_scan'
   AND INDEX_NAME IN ('idx_accounts_deleted_at', 'idx_settings_deleted_at');

-- Live versus soft-deleted rows. The first count is what every reader returns;
-- the second is what the target is deliberately keeping.
SELECT COUNT(*) AS live FROM fiatgodx_scan.accounts WHERE deleted_at IS NULL;
SELECT COUNT(*) AS soft_deleted FROM fiatgodx_scan.accounts WHERE deleted_at
  IS NOT NULL;

-- Before making a unique key reusable: live duplicates make the ALTER fail
-- with 1062, so they have to be resolved first. `email` stands in for whichever
-- column carries the key; substitute the real one from sql/verify-keys.sql.
SELECT email, COUNT(*) AS c FROM fiatgodx_scan.accounts
 WHERE deleted_at IS NULL
 GROUP BY email HAVING c > 1;

-- After reviving a row (INSERT … ON DUPLICATE KEY UPDATE deleted_at = NULL):
-- one row for the key, and it is live. `rows_for_key` above 1 means two
-- identities now share a key, which the plain-UNIQUE design is there to prevent.
SELECT email,
       COUNT(*)                      AS rows_for_key,
       SUM(deleted_at IS NULL)       AS live_rows
  FROM fiatgodx_scan.accounts
 WHERE email = 'the-key-just-revived'
 GROUP BY email;
```

## Per-Node Commands (for each of 3 hosts)
```bash
# MariaDB client connection
mysql -h HOST -u scan -p fiatgodx_scan

# Create ledger_entries table
CREATE TABLE ledger_entries (
  id BIGINT NOT NULL AUTO_INCREMENT,
  origin_node ENUM('windows', 'linux', 'x10') NOT NULL,
  amount DECIMAL(19,4) NOT NULL,
  timestamp DATETIME NOT NULL,
  PRIMARY KEY (id),
  KEY idx_origin (origin_node),
  KEY idx_ts (timestamp)
) ENGINE=InnoDB;

-- Create cached_balance table
CREATE TABLE cached_balance (
  origin_node ENUM('windows', 'linux', 'x10') NOT NULL,
  balance DECIMAL(19,4) NOT NULL DEFAULT 0,
  updated_at DATETIME NOT NULL,
  PRIMARY KEY (origin_node)
) ENGINE=InnoDB;

-- accounts and settings are not created here: their real columns and keys are
-- not recorded in this repository and both tables already exist on the nodes.
-- See sql/verify-keys.sql for the read-only check of their primary keys.
--
-- Soft delete for both tables, after sql/schema.sql, on each node:
--   mysql -h HOST -u scan -p fiatgodx_scan < sql/migrate-soft-delete.sql
-- Adds deleted_at (NULL = live) and an index on it, guarded so it can be
-- re-run; nothing else about either table is assumed.

-- Create trigger
CREATE TRIGGER balance_after_insert
AFTER INSERT ON ledger_entries
FOR EACH ROW
UPDATE cached_balance
SET balance = balance + NEW.amount,
    updated_at = NOW()
WHERE origin_node = NEW.origin_node;
```

## Kafka Connect Commands
```bash
# Create source connector (Debezium MariaDB)
curl -X POST -H "Content-Type: application/json" \
  http://connect:8083/connectors \
  -d '{
    "name": "mariadb-source-1",
    "config": {
      "connector.class": "io.debezium.connector.mysql.MySqlConnector",
      "database.hostname": "HOST",
      "database.port": 3306,
      "database.user": "scan",
      "database.password": "PLACEHOLDER",
      "database.database": "fiatgodx_scan",
      "database.server.id": "10063",
      "database.server.name": "fiatgodx",
      "plugin.name": "mysql",
      "tombstones.on.delete": "false",
      "transforms": "dropOrigin",
      "transforms.dropOrigin.type": "org.apache.kafka.connect.transforms.RemoveField$SPECIFIED",
      "transforms.dropOrigin.spec": "origin_node",
      "database.history.kafka.bootstrap.servers": "localhost:9072",
      "database.history.kafka.topic": "schema-changes-fiatgodx"
    }
  }'

# Create sink connector (JDBC, mutable tables)
curl -X POST -H "Content-Type: application/json" \
  http://connect:8083/connectors \
  -d '{
    "name": "jdbc-sink-mutable-1",
    "config": {
      "connector.class": "io.confluent.connect.jdbc.JdbcSinkConnector",
      "connection.url": "jdbc:mysql://HOST:3306/fiatgodx_scan",
      "connection.user": "scan",
      "connection.password": "PASSWORD",
      "insert.mode": "upsert",
      "pk.mode": "record_key",
      "pk.fields": "",
      "topics": "fiatgodx.accounts,fiatgodx.settings",
      "transforms": "route,stripPrefix",
      "transforms.route.type": "org.apache.kafka.connect.transforms.RegexRouter",
      "transforms.route.regex": "(fiatgodx\\.)?(.+)",
      "transforms.route.replacement": "$2",
      "transforms.stripPrefix.type": "org.apache.kafka.connect.transforms.RegexRouter",
      "transforms.stripPrefix.regex": "fiatgodx\\.",
      "transforms.stripPrefix.replacement": ""
    }
  }'

# Create sink connector (JDBC, ledger_entries insert-only)
curl -X POST -H "Content-Type: application/json" \
  http://connect:8083/connectors \
  -d '{
    "name": "jdbc-sink-ledger-1",
    "config": {
      "connector.class": "io.confluent.connect.jdbc.JdbcSinkConnector",
      "connection.url": "jdbc:mysql://HOST:3306/fiatgodx_scan",
      "connection.user": "scan",
      "connection.password": "PASSWORD",
      "insert.mode": "insert",
      "topics": "fiatgodx.ledger_entries",
      "transforms": "route,stripPrefix",
      "transforms.route.type": "org.apache.kafka.connect.transforms.RegexRouter",
      "transforms.route.regex": "(fiatgodx\\.)?(.+)",
      "transforms.route.replacement": "$2",
      "transforms.stripPrefix.type": "org.apache.kafka.connect.transforms.RegexRouter",
      "transforms.stripPrefix.regex": "fiatgodx\\.",
      "transforms.stripPrefix.replacement": ""
    }
  }'
```

The sinks select tables through `topics`: the JDBC sink has no `table.whitelist` property
(that is a source-side property), so the topic list is what bounds which tables it writes.
The upserting sink sets `pk.mode: record_key` with an empty `pk.fields` — every field of the
record key — which the connector requires for `insert.mode: upsert`. Neither sink enables
`delete.enabled`; instead the source sets `tombstones.on.delete: false`, so no null-value
tombstone ever reaches a sink. A delete is therefore not applied at the target: the delete event
still carries the row's before-image, which the sinks write back — the upsert sink re-creates the
deleted row and the insert sink appends a duplicate of it. Compaction does not rescue this, but
that half is conditional: it only applies to a compacted topic, and no `cleanup.policy` or
`delete.retention.ms` is configured in this repository.

Neither connector file changes for a soft delete. `accounts` and `settings` carry `deleted_at`
(NULL = live), added by `sql/migrate-soft-delete.sql`; deleting a row of either is an `UPDATE` of that
column, and an update is an ordinary value record, so the upsert sink above propagates it with
nothing configured differently. A real DELETE is the case described in the previous paragraph —
its before-image is written back and the row returns. `ledger_entries` has no `deleted_at`: a
ledger row records that money moved and is corrected by a reversal entry, not hidden. Readers
filter `deleted_at IS NULL` on every node; `deleted_at` must stay out of `IMMUTABLE_COLUMNS` in
`scripts/apply_consumer.py`, or the marker is stripped before the apply and never reaches a
replica. Unique keys are left exactly as they are, and re-creating a deleted row revives it:
`INSERT … ON DUPLICATE KEY UPDATE deleted_at = NULL` leaves one live row. That is the stack's
existing behaviour (`sink-mutable.json` is `insert.mode: upsert`; `apply_consumer.py` applies both
tables with `ON DUPLICATE KEY UPDATE` over every non-immutable column), and it keeps a deleted
row's identity — and the ledger history hanging off it — from passing to a different account.
Releasing a key would need a generated live-key column plus a unique index, and that column has to
be stripped from the capture or the sink fails with `1906`; `sql/migrate-soft-delete.sql` keeps
that as the documented fallback. `sql/verify-keys.sql` lists the secondary `UNIQUE` indexes that
decide which keys are involved.

## Exit-Code Convention
| Code | Meaning | Severity |
|------|---------|----------|
| `0` | PASS | 0 |
| `4` | NOT RUN | 4 |
| `1` | FAIL | 1 |
| `3` | BLOCKED | 3 |
| `64` | EX_USAGE | 64 |
| `2` | HARNESS ERROR | 2 |

Severity order: `0 < 4 < 1 < 3 < 64 < 2` (lower = less severe, but `2` is worst)

## `--coins-check` Exit Codes
| Code | Meaning | Condition |
|------|---------|-----------|
| `0` | FRESH | age ≤ max (default 86400 s)
| `1` | STALE | age > max
| `2` | UNREADABLE TIMESTAMP | no usable timestamp, or a malformed attestation field
| `3` | BLOCKED | 503 + "refresh is not configured", or shard not in the allowed set
| `64` | USAGE | bad arguments, invalid input, or a failed signature

`scripts/coins_check.py` never emits `4`. `4` is a gate-level code for a check
that could not run; a caller that cannot reach a host must map that itself.

Stale iff `age > max`; default max age 86400 (24h); durations `Hh Mm Ss`;
fractional seconds floor to whole seconds and `0` is a valid age (fresh)

JSON status vocabulary: `fresh`, `stale`, `unreadable-timestamp`, `blocked`,
`invalid-usage`

503 with the refresh phrase is `blocked` + `refresh-not-configured`, not plain `stale`