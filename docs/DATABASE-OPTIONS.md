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
      "tombstones.on.delete": "true",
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
      "delete.enabled": "true",
      "topics": "fiatgodx.accounts,fiatgodx.settings",
      "transforms": "unwrap,route,stripPrefix",
      "transforms.unwrap.type": "io.debezium.transforms.ExtractNewRecordState",
      "transforms.unwrap.drop.tombstones": "false",
      "transforms.unwrap.delete.handling.mode": "drop",
      "transforms.route.type": "org.apache.kafka.connect.transforms.RegexRouter",
      "transforms.route.regex": "(fiatgodx\\.)?(.+)",
      "transforms.route.replacement": "$2",
      "transforms.stripPrefix.type": "org.apache.kafka.connect.transforms.RegexRouter",
      "transforms.stripPrefix.regex": "fiatgodx\\.",
      "transforms.stripPrefix.replacement": ""
    }
  }'

# Create sink connector (JDBC, ledger_entries insert-only; deletes filtered out)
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
      "transforms": "unwrap,route,stripPrefix",
      "transforms.unwrap.type": "io.debezium.transforms.ExtractNewRecordState",
      "transforms.unwrap.drop.tombstones": "true",
      "transforms.unwrap.delete.handling.mode": "drop",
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
Both sinks run the same three transforms in the same order: `unwrap`, `route`, `stripPrefix`.
`unwrap` is Debezium's `io.debezium.transforms.ExtractNewRecordState`, and it is what makes the
sink see a row at all — without it the value is the change-event envelope (`before`, `after`,
`op`, `source`, and so on) and no column name matches. `delete.handling.mode: drop` applies to
both: it discards the delete change event, whose value would otherwise be the before-image.

The two sinks then differ, because the tables differ in kind:

- `sink-mutable.json` keeps the tombstone (`drop.tombstones: false`) and sets `delete.enabled:
  true`. The tombstone is the only record that says "delete", so it becomes a `DELETE` by primary
  key and an `accounts`/`settings` removal reaches every node.
- `sink-ledger.json` drops the tombstone too (`drop.tombstones: true`) and therefore sets neither
  `delete.enabled` nor `pk.mode`. `ledger_entries` stays insert-only: the ledger sink sees inserts
  and updates only, never a delete, so an audit row cannot be removed or overwritten by
  replication. The cost is divergence — a row deleted on its origin stays in the other nodes'
  ledgers, and reconciliation has to expect that difference instead of treating it as drift.

Compaction is **conditional**: the tombstone is what would let a compacted topic drop the key, but
no `cleanup.policy` or `delete.retention.ms` is set in this repository, so whether and when such a
key is purged is decided outside it.

Only the mutable sink sets `pk.mode: record_key` with an empty `pk.fields` — every field of the
record key — which the connector requires for `insert.mode: upsert` and which `delete.enabled`
requires in turn; it also sets `delete.enabled: true`, so its tombstone becomes a `DELETE` by
primary key. The ledger sink sets neither, and its `insert.mode` stays `insert`: with the
tombstone dropped before it, `ledger_entries` sees inserts and updates only, so no replicated
record can overwrite or remove an audit row. `sql/schema.sql` has no `AFTER DELETE` trigger: a
ledger row records that money moved, so a wrong entry is corrected by inserting a reversal row
(`amount = -original_amount`), which `balance_after_insert` applies and which every node receives
through the normal insert path.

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