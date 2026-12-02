-- Which captured tables have a primary key, and which columns form it.
--
-- sink-mutable.json uses `pk.mode: record_key` with an empty `pk.fields`, so
-- the Kafka record key of every upserted table is that table's PRIMARY KEY.
-- A captured table without one yields null keys, and the JDBC sink rejects
-- the record. Run this on each node to settle `accounts` and `settings`
-- instead of trusting the candidate keys in sql/schema.sql:
--
--   mysql -h HOST -u scan -p fiatgodx_scan < sql/verify-keys.sql
--
-- Any row whose primary_key reads '** NO PRIMARY KEY **' is a table the
-- mutable sink cannot upsert until it is given one.

SELECT
  t.TABLE_NAME AS table_name,
  COALESCE(
    GROUP_CONCAT(k.COLUMN_NAME ORDER BY k.ORDINAL_POSITION SEPARATOR ', '),
    '** NO PRIMARY KEY **'
  ) AS primary_key
FROM information_schema.TABLES AS t
LEFT JOIN information_schema.KEY_COLUMN_USAGE AS k
  ON k.TABLE_SCHEMA = t.TABLE_SCHEMA
 AND k.TABLE_NAME = t.TABLE_NAME
 AND k.CONSTRAINT_NAME = 'PRIMARY'
WHERE t.TABLE_SCHEMA = DATABASE()
  AND t.TABLE_TYPE = 'BASE TABLE'
GROUP BY t.TABLE_NAME
ORDER BY t.TABLE_NAME;

-- Secondary UNIQUE indexes, which the query above does not show and which the
-- primary key alone cannot tell you. These are the keys that block re-creating
-- a soft-deleted row: with `deleted_at` added by sql/migrate-soft-delete.sql, a
-- plain INSERT of the same value fails 1062 on every index listed here, so
-- re-creation has to go through ON DUPLICATE KEY UPDATE (see that file). A table
-- with no row here has only its primary key to collide with.

SELECT
  s.TABLE_NAME AS table_name,
  s.INDEX_NAME AS index_name,
  GROUP_CONCAT(s.COLUMN_NAME ORDER BY s.SEQ_IN_INDEX SEPARATOR ', ') AS columns_list
FROM information_schema.STATISTICS AS s
JOIN information_schema.TABLES AS t
  ON t.TABLE_SCHEMA = s.TABLE_SCHEMA
 AND t.TABLE_NAME = s.TABLE_NAME
WHERE s.TABLE_SCHEMA = DATABASE()
  AND s.NON_UNIQUE = 0
  AND s.INDEX_NAME <> 'PRIMARY'
GROUP BY s.TABLE_NAME, s.INDEX_NAME
ORDER BY s.TABLE_NAME, s.INDEX_NAME;
