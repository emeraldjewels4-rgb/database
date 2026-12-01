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
-- Refresh materialized view / re-read
REFRESH MATERIALIZED VIEW IF EXISTS mv_balance;

-- Or per the recon logic: age > 86400 → stale, trigger --coins-check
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
    "connector.class": "io.debezium.connector.mysql.MySqlConnector",
    "database.hostname": "HOST",
    "database.port": 3306,
    "database.user": "scan",
    "database.password": "PASSWORD",
    "database.database": "fiatgodx_scan",
    "database.server.id": "10063",
    "database.server.name": "fiatgodx",
    "plugin.name": "mysql",
    "tombstones.on.delete": "true",
    "transforms": "dropOrigin",
    "transforms.dropOrigin.type": "org.apache.kafka.connect.transforms.RemoveField$SPECIFIED",
    "transforms.dropOrigin.spec": "origin_node",
    "database.history.kafka.bootstrap.servers": "kafka:9072",
    "database.history.kafka.topic": "schema-changes fiatgodx"
  }'\

# Create sink connector (JDBC, mutable tables)
curl -X POST -H "Content-Type: application/json" \
  http://connect:8083/connectors \
  -d '{
    "name": "jdbc-sink-mutable-1",
    "connector.class": "io.confluent.jdbc.JdbcSinkConnector",
    "connection.url": "jdbc:mysql://HOST:3306/fiatgodx_scan",
    "connection.user": "scan",
    "connection.password": "PASSWORD",
    "insert.mode": "upsert",
    "table.whitelist": "accounts,settings",
    "mode": "upsert",
    "update.key": "id"
  }'\

# Create sink connector (JDBC, ledger_entries insert-only)
curl -X POST -H "Content-Type: application/json" \
  http://connect:8083/connectors \
  -d '{
    "name": "jdbc-sink-ledger-1",
    "connector.class": "io.confluent.jdbc.JdbcSinkConnector",
    "connection.url": "jdbc:mysql://HOST:3306/fiatgodx_scan",
    "connection.user": "scan",
    "connection.password": "PASSWORD",
    "insert.mode": "insert",
    "table.whitelist": "ledger_entries",
    "mode": "insert"
  }'\
```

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
| `2` | UNREADABLE TIMESTAMP | local timestamp unreadable
| `3` | REFRESH NOT CONFIGURED | 503 + "refresh is not configured"
| `4` | UNREACHABLE | server cannot be contacted
| `64` | USAGE | bad arguments

Stale iff `age > max`; default max age 86400 (24h); durations `Hh Mm Ss`;
millis floor to whole seconds; `0` after flooring is invalid

JSON status vocabulary: `fresh`, `stale`, `unreadable-timestamp`, `blocked`,
`harness-error`, `not-run`, `invalid-usage`

503 with refresh phrase is `blocked` + `refresh-not-configured`, not plain `stale`