-- Schema for multi-node MariaDB/Kafka sync

-- ledger_entries: insert-only, per-node tracking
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

-- Trigger: maintain cached_balance on each INSERT to ledger_entries
CREATE TRIGGER balance_after_insert
AFTER INSERT ON ledger_entries
FOR EACH ROW
UPDATE cached_balance
SET balance = balance + NEW.amount,
    updated_at = NOW()
WHERE origin_node = NEW.origin_node;

-- Origin node enumeration
-- Values: 'windows', 'linux', 'x10'
-- Used by Debezium source to drop events from other nodes
-- Used by apply_consumer.py to exclude immutable columns
-- Used by x10_push.php in origin_node column