-- Schema for multi-node MariaDB/Kafka sync

-- ledger_entries: insert-only per-node tracking. The ledger sink upserts nothing and
-- applies no deletes -- its unwrap drops both the delete event and the tombstone -- so
-- a re-delivered insert cannot overwrite a row and no replicated delete can remove one.
CREATE TABLE ledger_entries (
  id BIGINT NOT NULL AUTO_INCREMENT,
  origin_node ENUM('windows', 'linux', 'x10') NOT NULL,
  amount DECIMAL(19,4) NOT NULL,
  timestamp DATETIME NOT NULL,
  PRIMARY KEY (id),
  KEY idx_origin (origin_node),
  KEY idx_ts (timestamp)
) ENGINE=InnoDB;

-- cached_balance: trigger-maintained running balance
CREATE TABLE cached_balance (
  origin_node ENUM('windows', 'linux', 'x10') NOT NULL,
  balance DECIMAL(19,4) NOT NULL DEFAULT 0,
  updated_at DATETIME NOT NULL,
  PRIMARY KEY (origin_node)
) ENGINE=InnoDB;

-- accounts and settings: captured by the source and upserted by sink-mutable.json,
-- but deliberately not defined here. Neither table's columns or key are recorded
-- anywhere in this repository, both already exist on every node, and a guessed
-- definition would be wrong on a fresh install while `CREATE TABLE IF NOT
-- EXISTS` would silently leave it there. What the sink does require is that each
-- table has a primary key -- `pk.mode: record_key` derives the Kafka record key
-- from it -- so run sql/verify-keys.sql on a node to see the keys it actually
-- has, and add the real DDL here once it is known.

-- Trigger: maintain cached_balance on each INSERT to ledger_entries
CREATE TRIGGER balance_after_insert
AFTER INSERT ON ledger_entries
FOR EACH ROW
UPDATE cached_balance
SET balance = balance + NEW.amount,
    updated_at = NOW()
WHERE origin_node = NEW.origin_node;

-- There is deliberately no DELETE trigger and no balance_after_delete.
-- A propagated delete never reaches this table (the ledger sink drops both the
-- delete event and the tombstone), and a row here records that money moved: it
-- stays. A wrong entry is corrected by inserting a reversal row with
-- amount = -original_amount, which balance_after_insert already applies and
-- which every node converges on through the normal insert path. Erasing the row
-- instead would leave the balance with no entry accounting for it.

-- Origin node enumeration
-- Values: 'windows', 'linux', 'x10'
-- Used by Debezium source to drop events from other nodes
-- Used by apply_consumer.py to exclude immutable columns
-- Used by x10_push.php in origin_node column