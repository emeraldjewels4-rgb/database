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

-- Create trigger (upsert: the first entry for an origin creates its row)
CREATE TRIGGER balance_after_insert
AFTER INSERT ON ledger_entries
FOR EACH ROW
INSERT INTO cached_balance (origin_node, balance, updated_at)
VALUES (NEW.origin_node, NEW.amount, NOW())
ON DUPLICATE KEY UPDATE
  balance = cached_balance.balance + NEW.amount,
  updated_at = NOW();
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
  -d '-d '{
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
      "transforms": "unwrap,route,stripPrefix",
      "transforms.unwrap.type": "io.debezium.transforms.ExtractNewRecordState",
      "transforms.unwrap.delete.handling.mode": "drop",
      "transforms.route.type": "org.apache.kafka.connect.transforms.RegexRouter",
      "transforms.route.regex": "(fiatgodx\\.)?(.+)",
      "transforms.route.replacement": "$2",
      "transforms.stripPrefix.type": "org.apache.kafka.connect.transforms.RegexRouter",
      "transforms.stripPrefix.regex": "fiatgodx\\.",
      "transforms.stripPrefix.replacement": ""
    }
  }''

# Create sink connector (JDBC, ledger_entries insert-only)
curl -X POST -H "Content-Type: application/json" \
  http://connect:8083/connectors \
  -d '-d '{
    "name": "jdbc-sink-ledger-1",
    "config": {
      "connector.class": "io.confluent.connect.jdbc.JdbcSinkConnector",
      "connection.url": "jdbc:mysql://HOST:3306/fiatgodx_scan",
      "connection.user": "scan",
      "connection.password": "PASSWORD",
      "insert.mode": "insert",
      "topics": "fiatgodx.ledger_entries",
      "transforms": "unwrap,route,stripPrefix",
      "transforms.unwrap.type": "io.debezium.transforms.ExtractNewRecordState",
      "transforms.unwrap.delete.handling.mode": "drop",
      "transforms.route.type": "org.apache.kafka.connect.transforms.RegexRouter",
      "transforms.route.regex": "(fiatgodx\\.)?(.+)",
      "transforms.route.replacement": "$2",
      "transforms.stripPrefix.type": "org.apache.kafka.connect.transforms.RegexRouter",
      "transforms.stripPrefix.regex": "fiatgodx\\.",
      "transforms.stripPrefix.replacement": ""
    }
  }''
```

The sinks select tables through `topics`: the JDBC sink has no `table.whitelist` property
(that is a source-side property), so the topic list is what bounds which tables it writes.
The upserting sink sets `pk.mode: record_key` with an empty `pk.fields` — every field of the
record key — which the connector requires for `insert.mode: upsert`. Both sinks run
`ExtractNewRecordState` first (`transforms.unwrap.type`), because Debezium publishes the row
inside an envelope (`before`, `after`, `op`) and the JDBC sink has no column of those names; the
transform hands the sink the row itself, which the two `RegexRouter` transforms then rename.
`transforms.unwrap.delete.handling.mode: drop` makes the transform discard delete events. Neither
sink enables `delete.enabled` and the source sets `tombstones.on.delete: false`, so no tombstone
reaches a sink, and a delete is not applied at the target: the source loses the row, the target
keeps it, and the two sides diverge. That is the intended state until delete propagation is
designed; nothing here reproduces a delete. Compaction does not change it, but that point is
conditional: it only applies to a compacted topic, and no `cleanup.policy` or
`delete.retention.ms` is configured in this repository.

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