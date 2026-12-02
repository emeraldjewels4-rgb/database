-- Soft delete for the two mutable captured tables.
--
-- Apply on each node, after sql/schema.sql:
--
--   mysql -h HOST -P 3306 -u scan -p fiatgodx_scan < sql/soft-delete.sql
--
-- `accounts` and `settings` are not defined in sql/schema.sql, deliberately:
-- both already exist on every node and neither column list nor key set is
-- recorded in this repository. This migration adds one column and one index to
-- each and claims nothing about the rest of either table, so it is additive and
-- installs nothing that the deposit would have had to supply.
--
-- Both statements are guarded, so re-running them is safe and so is running
-- them on a node where the table does not exist yet. MariaDB reports the repeat
-- cases as warnings rather than errors -- 1060 duplicate column, 1061 duplicate
-- key, 1146 missing table -- and `mysql` still exits 0 (verified on MariaDB
-- 11.4.2, which is also the version the guarded `ADD KEY IF NOT EXISTS` form
-- needs; it is MariaDB extension syntax, not MySQL).

ALTER TABLE IF EXISTS accounts
  ADD COLUMN IF NOT EXISTS deleted_at DATETIME NULL DEFAULT NULL,
  ADD KEY IF NOT EXISTS idx_accounts_deleted_at (deleted_at);

ALTER TABLE IF EXISTS settings
  ADD COLUMN IF NOT EXISTS deleted_at DATETIME NULL DEFAULT NULL,
  ADD KEY IF NOT EXISTS idx_settings_deleted_at (deleted_at);

-- NULL means live. A removal of either row is an ordinary UPDATE:
--
--   UPDATE accounts SET deleted_at = NOW() WHERE ...;
--
-- that is, data, carried to every node by the upsert sink (`insert.mode:
-- upsert`, `pk.mode: record_key` in deploy/connectors/sink-mutable.json) like
-- any other value change. A hard DELETE is not carried: the source connector's
-- `transforms.unwrap.delete.handling.mode` is `drop` and it sets no
-- `delete.enabled`, so a delete event never reaches the sink and the row simply
-- stays live elsewhere. Writers must soft-delete, and every reader must filter
-- `deleted_at IS NULL` -- on every node, in that node's own query. Filtering on
-- one side only turns a soft-deleted row into phantom drift.
--
-- `deleted_at` must stay out of IMMUTABLE_COLUMNS in scripts/apply_consumer.py
-- (`origin_node`, `created_at`) -- that set is stripped before an apply, so
-- adding it there would discard the marker and the column would never be set on
-- the replica.
--
-- `ledger_entries` gets no such column: a ledger row records that money moved
-- and is corrected by a reversal entry, not by being hidden.

-- Verify after applying, on the same host:
--
--   SELECT TABLE_NAME, COLUMN_NAME, COLUMN_TYPE, IS_NULLABLE, COLUMN_DEFAULT
--     FROM information_schema.COLUMNS
--    WHERE TABLE_SCHEMA = DATABASE() AND COLUMN_NAME = 'deleted_at';
--
--   SELECT TABLE_NAME, INDEX_NAME, COLUMN_NAME
--     FROM information_schema.STATISTICS
--    WHERE TABLE_SCHEMA = DATABASE()
--      AND INDEX_NAME IN ('idx_accounts_deleted_at', 'idx_settings_deleted_at');
--
-- Expect one column row and one index row per table that exists on this node;
-- a node with no such table reports nothing (the 1146 warning above). Then:
--
--   SELECT COUNT(*) FROM accounts WHERE deleted_at IS NULL;   -- live
--   SELECT COUNT(*) FROM accounts WHERE deleted_at IS NOT NULL;  -- hidden
--
-- Unique keys are untouched here, on purpose: a soft-deleted row keeps its key,
-- so re-creating it is an upsert that revives it --
--
--   INSERT INTO accounts (email, ...) VALUES (...) ON DUPLICATE KEY UPDATE
--     deleted_at = NULL, ...;
--
-- which is the path the stack already takes. Releasing the key would need a
-- generated live-key column, and then a duplicate live key must be ruled out
-- first (`... WHERE deleted_at IS NULL GROUP BY <key> HAVING COUNT(*) > 1`),
-- because the ALTER fails 1062 if any exist. Neither table's key is recorded
-- here, so that decision waits on sql/verify-keys.sql.
--
-- Rolling back: `ALTER TABLE ... DROP COLUMN deleted_at` restores the old
-- behaviour, but only after writers stop soft-deleting -- a soft-deleted row has
-- no other record that it should be gone, so dropping the column makes every
-- hidden row live again.
