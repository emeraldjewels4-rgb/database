# Runbook — Operator Checklist

## Overview
One-page operator checklist for the pre-deploy gate, node provisioning, and reconciliation.
Every claim below is checked against the file it names; where that file does not exist
yet, the line says so instead of assuming it.

## Pointers (not duplicated commands)
- `docs/DATABASE-OPTIONS.md` — DB create/user/grant and verify SQL, plus the connector POST bodies.
  Its "Ingest / Refresh" section is a placeholder: `mv_balance` appears in no schema file, and
  MariaDB has no `REFRESH MATERIALIZED VIEW`.
- `README.md` — layout and the exit-code summary. It has **no** cPanel section; the cPanel
  host/user/token path is not written down anywhere in this repository.
- `sql/schema.sql` — the tables and trigger that actually exist.
- `deploy/DEPOSIT.md` — what is still missing, and how each gap is proved.

## Pre-Deploy Gate (sequential, no short-circuit by default)
Two implementations, the same three checks in the same order: `deploy/deploy gate` (node-less;
`deploy/bootstrap-deploy.sh` runs it) and `scripts/gate.py` (reference implementation).

1. **Selftests** — `python3 -m pytest scripts/test_coins_check.py -v`. The shell path skips this
   with `4` when `pytest` cannot be imported, and names the reason.
2. **Explorer** — `python3 scripts/explorer_check.py --check`. That file is not in this
   repository, so the step is `4 NOT RUN` here; the shell path names it in the skipped list.
3. **Coins** — `scripts/coins_check.py --coins-check --json`. The shell path treats
   "unreadable-timestamp with no source" (no timestamp provider configured) as `4 NOT RUN` and
   uses any other code as-is; `gate.py` passes the checker no data at all, so its coins step is `2`.

A check that did not run is always named in the `== gate: <code>; skipped: <list> ==` line.

## Aggregation
The two implementations rank severity differently. Do not read one ladder into the other:

- `scripts/gate.py`: `0 < 4 < 1 < 3 < 64 < 2`
- `deploy/deploy gate` (`rc_rank`): `0 < 4 < 3 < 2 < 1`, and any unrecognised code ranks with `2`

Both return one child's code unmodified, never a synthesized value. `4` is **not** sticky: it
outranks only `0`, so a skipped check forces `4` only when every other check passed.

## Coins Check (`--coins-check`)
Two modes — signed attestation (preferred) and legacy numeric age:

- **Attestation**: `--attestation` JSON, or the individual `--shard-id`, `--merkle-root`,
  `--valid-until`, `--signature`. HMAC-SHA256 over the canonical `{shard_id, merkle_root,
  valid_until}`; secret from `--attestation-secret`, `COINS_ATTESTATION_SECRET` or
  `ATTESTATION_SECRET`; allowed shards from `--allowed-shards` or `ALLOWED_SHARDS`.
  First failure wins: bad signature → `64`, expired `valid_until` → `1`, `merkle_root` not
  64 hex characters → `2`, shard not allowed → `3`.
- **Legacy**: age from `--server-age`, else `--db-updated-at` against `--response-date`, else
  `COINS_LOCAL_AGE`.
- The script never contacts a host. Status and body are handed to it (`--http-status`,
  `--response-body`).

Exit codes:

- `0` FRESH — age ≤ max (default 86400 s = 24h)
- `1` STALE — age > max
- `2` UNREADABLE TIMESTAMP — no usable timestamp, or a malformed attestation field
- `3` BLOCKED — 503 whose body contains "refresh is not configured", or shard not in the allowed set
- `64` USAGE — bad arguments, invalid input, or a failed signature
- `4` is **never produced by this script**. It is a gate-level code for a check that could not
  run. There is no "unreachable" code: a caller that cannot reach a host must map that itself.

Stale iff `age > max`; durations always `Hh Mm Ss`; fractional seconds floor to whole seconds
and `0` is a valid age (fresh). JSON statuses emitted are exactly `fresh`, `stale`,
`unreadable-timestamp`, `blocked`, `invalid-usage`; a 503 with the refresh phrase is `blocked`
with `refresh_configured: false`, never plain `stale`.

## Node Provisioning
### MariaDB per node
Source of truth: `sql/schema.sql`, with DB/user/grant SQL in `docs/DATABASE-OPTIONS.md`.

- Database `fiatgodx_scan`, user `'scan'@'%'`.
- Grants: the documented pair is `SELECT, INSERT, UPDATE ON fiatgodx_scan.*` **and**
  `REPLICATION SLAVE, REPLICATION CLIENT ON *.*`. The replication pair is what Debezium's binlog
  reader needs; a host granted only the first line leaves the source connector unable to read.
- `ledger_entries` is insert-only: `BIGINT AUTO_INCREMENT` primary key,
  `origin_node ENUM('windows','linux','x10')`, indexes on origin and timestamp. The sink only
  inserts: it never updates, and it drops both the delete event and the tombstone, so a row
  appears on insert or on a replicated insert and is never removed by replication. A row here
  records that money moved, so a wrong entry is corrected by inserting a reversal row
  (`amount = -original_amount`) rather than by deleting the original.
- `cached_balance` holds one row per `origin_node`, maintained by the single trigger
  `balance_after_insert` (`balance + NEW.amount`). There is no delete trigger: nothing
  compensates a removal because replication never removes a ledger row, and a local hard delete
  of an audit row must not look like a supported operation. The trigger only updates a row that
  already exists, and nothing in this repository seeds those rows — the table starts empty.
- Cross-node id collisions are **not** solved here: `sql/schema.sql` uses plain
  `AUTO_INCREMENT`, and no `auto_increment_offset`/`increment` is set anywhere. Two nodes can
  mint the same `id`.

### Kafka Connect
- `deploy/connect-distributed.properties` is a placeholder, not a 3-node worker config: a single
  `member.id=connect-1`, `bootstrap.servers=localhost:9072`, and keys no Connect worker reads
  (`file.list.class`, `drop.origin.node.*`, `route.*`, `dlq.topic.name`). Nothing in this
  repository has run it against a cluster.
- Source `deploy/connectors/source-mariadb.json` applies `RemoveField$SPECIFIED` to
  `origin_node` — it strips the field from every event; it does **not** drop another node's
  events. Its `database.history.kafka.topic` is `"schema-changes fiatgodx"`, which contains a
  space and is not a legal topic name.
- Sinks: `sink-ledger.json` uses `insert.mode: insert` on `fiatgodx.ledger_entries`;
  `sink-mutable.json` uses `insert.mode: upsert` on `fiatgodx.accounts`/`fiatgodx.settings` with
  `pk.mode: record_key` and an empty `pk.fields` (every field of the record key), which `upsert`
  requires. Both select their topics with `topics`: the JDBC sink has no `table.whitelist` (that
  is a source-side property). Both apply RegexRouter transforms that strip a `fiatgodx.` prefix.
- Tombstones are on at the source (`tombstones.on.delete: true`): Debezium emits the delete event
  (which carries the before-image) and then a tombstone with the same key and a null value. What
  each sink does with them differs, and that asymmetry is deliberate:
  - `sink-mutable.json` keeps the tombstone and sets `delete.enabled: true` (with the
    `pk.mode: record_key`/`pk.fields` that `delete.enabled` requires), so the tombstone becomes a
    `DELETE` by primary key and an `accounts`/`settings` removal reaches every node.
  - `sink-ledger.json` stays insert-only on purpose: it drops the tombstone
    (`drop.tombstones: true`) and sets neither `delete.enabled` nor `pk.mode`, so
    `ledger_entries` only ever receives inserts and updates. A delete therefore cannot remove or
    overwrite a ledger row through replication — and equally, a re-delivered value record
    collides with the key already there: with `errors.tolerance: all` and
    `errors.deadletterqueue.topic.name: connect-dlq` set on this connector, the record is written
    to the DLQ and the task keeps running, instead of silently overwriting an audit row the way
    an `upsert` would. Quarantine is not application: the row is still not written.
  - Consequence to expect: a ledger row deleted on its origin **stays** in the other nodes'
    ledgers. Ledger row counts diverge by design after a delete; reconciliation must not treat
    that as drift. `sql/schema.sql` has no `AFTER DELETE` trigger: a ledger row records that money
    moved, so a wrong entry is corrected by inserting a reversal row (`amount = -original_amount`)
    rather than by deleting the original.
  - Compaction: the tombstone is what would let a compacted topic drop the key, but whether a
    captured topic is compacted at all is decided outside this repository — nothing here sets
    `cleanup.policy` or `delete.retention.ms`. Any purge is therefore **conditional** on that
    configuration, not something these files guarantee.
- **`delete.enabled` is independent of `insert.mode`; it requires only `pk.mode: record_key`.**
  Confluent's JDBC Sink connector says so twice: the Delete mode section reads "Deletes can be
  enabled with `delete.enabled=true`, but only when the `pk.mode` is set to `record_key` …
  Enabling delete mode does not affect the `insert.mode`", and the configuration reference
  defines `delete.enabled` as "Whether to treat `null` record values as deletes. Requires
  `pk.mode` to `record_key`." Neither page names an `insert.mode` requirement.
  - Checked verbatim in the 10.1, 10.7 and current (10.9) docs; the wording is the same in all
    three, so no version constraint applies to those. Versions older than 10.1 were not
    examined, so an install that far back is unverified here rather than excluded.
  - This repository pins no JDBC connector version, so it cannot state a minimum that binds a
    node: `deploy/connect-distributed.properties` is the placeholder described above, and neither
    connector JSON names one. The only Confluent pin is `kafka-connect/pom.xml`'s
    `kafka-schema-registry-client` 7.5.0, which does not select the connector build. The
    constraint therefore lives on the worker (which plugin ZIP is installed), not in these files.
  - What this does **not** mean: delete mode turns tombstones into `DELETE`s, so it does not make
    `insert.mode: insert` absorb a re-delivered *value* record — that still fails as a duplicate
    key, which is what the ledger sink's dead-letter queue above is for. `upsert` is the mode that
    makes re-processing idempotent; the docs recommend it for that reason, not for deletes.
  - So the mutable sink's pairing of `insert.mode: upsert` with `delete.enabled` is a choice for
    idempotence, not a requirement for delete propagation. The ledger sink could set
    `delete.enabled: true` with `insert.mode: insert` by these rules, and still should not: it
    drops tombstones (`drop.tombstones: true`), so there is no delete record left to act on.
- Both sinks run `unwrap` first: `io.debezium.transforms.ExtractNewRecordState` with
  `delete.handling.mode: drop`. Without it a sink receives the change-event envelope (`before`,
  `after`, `op`, `source`, …) instead of a row, and no column matches. After unwrapping:
  - insert and update (`op: c` / `op: u`) — value is the flat row; the key is untouched
    (`{"id": …}`), which is what `pk.mode: record_key` reads on the mutable sink.
  - delete (`op: d`) — **never reaches a sink**: `delete.handling.mode: drop` removes the record,
    so its before-image can never be written back as a row.
  - tombstone — value `null`, key unchanged. `sink-mutable.json` keeps it
    (`drop.tombstones: false`) and `delete.enabled` turns it into a `DELETE` by key;
    `sink-ledger.json` discards it (`drop.tombstones: true`) and never sets `delete.enabled`.
    Flipping the mutable sink to the default `drop.tombstones: true` would silently stop
    `accounts`/`settings` delete propagation while inserts keep working.
  `ExtractNewRecordState` ships in `debezium-core`, already on the worker's classpath for the
  source connector, so the sinks need no extra plugin. `drop.tombstones` and
  `delete.handling.mode` are deprecated from Debezium 2.5 and **removed in 3.2**; on 3.2+ replace
  both with `delete.tombstone.handling.mode: tombstone`, which is the same behaviour in one
  property. None of this has run against a Connect worker.
- `pk.mode: record_key` needs a non-null record key, so a captured table without a primary key
  fails the sink. `accounts` and `settings` have no recorded definition anywhere — this repository
  has never held one, and neither does `lovewebconnection-cli` — so `sql/schema.sql` deliberately
  defines neither: a guessed three-column table would be wrong on a fresh node, and
  `CREATE TABLE IF NOT EXISTS` would silently leave it in place. The requirement stands on its
  own: each of the two must have a primary key, because the record key is derived from it.
  `sql/verify-keys.sql` prints every table's primary key and flags tables that have none — run it
  on a node to settle this, and add the real DDL to `sql/schema.sql` once the answer is known.
  `apply_consumer.py` suggests what the shape may look like (it names `origin_node` and
  `created_at` immutable and upserts on the record's first column), but that is a hint about the
  contract, not a definition.
- Still open: `pk.mode: record_key` needs a non-null record key, so a captured table with no
  primary key fails the sink — `accounts` and `settings` have no DDL in this repository, so
  their keys are unverified; and none of this has run against a Connect worker.
- **The ledger sink quarantines record-level errors; nothing else does.** `sink-ledger.json` sets
  `errors.tolerance: all`, `errors.log.enable: true`,
  `errors.deadletterqueue.topic.name: connect-dlq` and
  `errors.deadletterqueue.context.headers.enable: true`, so a record the sink cannot write — the
  re-delivered ledger row above is the expected case — goes to `connect-dlq` with the error
  context in its headers and the task stays `RUNNING`. The caveats matter more than the setting:
  - `errors.tolerance: all` is not duplicate-key-specific. It covers every record-level error at
    every stage (key/value conversion, each transform, the sink write), so a malformed ledger
    record, a type mismatch or a transform failure now also lands in the DLQ instead of stopping
    the connector. The DLQ becomes the place to look for **all** bad ledger records, not just
    collisions.
  - It does not cover non-record errors: a wrong password, an unreachable broker or a dropped
    connection still fails the task. Quarantine only covers records that were read and could not
    be written.
  - The topic has to exist. Create `connect-dlq` with replication 3 before deploying; otherwise
    the sink depends on broker auto-creation, and with auto-creation off the first tolerated
    failure makes the task fail anyway — the DLQ write is the thing that throws.
    `errors.deadletterqueue.topic.replication.factor` is a worker property, not a connector one,
    and is unset here, so a topic Connect creates itself may have whatever default the worker
    uses (commonly 1) — a single-broker DLQ in a three-node stack.
  - `errors.log.include.messages` is deliberately **not** set: the ledger carries money amounts,
    and that property copies record values into the Connect log. Context headers carry the topic,
    partition, offset and exception instead.
  - A quarantined record is kept, not applied. The node stays behind until someone replays or
    discards it; the DLQ is an ordinary Kafka topic, so ordinary retention applies and a record
    can expire unread. Quarantine trades a stopped task for an invisible gap — alert on the DLQ
    topic's lag, not on the sink's state.
  - DLQ records keep the original key, so a replay after the cause is fixed re-uses the same key.
  - `sink-mutable.json` sets none of this: its `upsert` absorbs a re-delivered record, so it has
    no duplicate-key failure to quarantine.
- `dlq.topic.name` in `deploy/connect-distributed.properties` is still not the connector
  property: the connector reads `errors.deadletterqueue.topic.name`. The worker file's key is the
  placeholder named above, kept so the two names line up by value (`connect-dlq`), not because a
  worker reads it.
- None of the connector section above has run against a Connect worker.
- `kafka-connect/OriginNodePredicate.java` is source only, and not wired in: no connector or
  properties file references it (the properties' `drop.origin.node.*` point at `RemoveField`),
  it uses `Map`, `Configured` and `Config` that it never imports, and `pom.xml` names a main
  class in a package the file does not declare and has no `src/main/java` tree, so Maven builds
  nothing from it. Its logic does fail closed on a null/unknown origin and honours
  `drop.origin.node` (default `none` = drop nothing).

### Scripts & Configs
- `scripts/apply_consumer.py` — per-record apply: `INSERT IGNORE` for `ledger_entries`,
  `INSERT … ON DUPLICATE KEY UPDATE` for the other whitelisted tables (`accounts`, `settings`,
  `ledger_entries`); `origin_node` and `created_at` are stripped before apply; one commit per
  record. Not runnable as committed: it imports `psycopg2` (a PostgreSQL driver) while
  `get_connection` calls `mysql.connector`, and `main()` is a stub — the Kafka consumer and the
  retry loop exist only as comments, so "retries failed applies" is a design note, not behaviour.
- `scripts/x10_push.php` — one prepared `INSERT` per record that omits `id`, all inside a single
  transaction that rolls back on exception. Also not runnable as committed: the file opens
  `<?php` twice at the top, and `$records` is never assigned.
- The "80-row table" is not a fixture in this repository — no file contains those rows. The
  executed spec is `scripts/test_coins_check.py` (pytest): age-source parsing, the exit codes
  and statuses above, and the floor-to-zero case.

### Recon Checker (`scripts/recon_check.py`, operator-supplied)

- Not in this repository: until it is supplied, `recon` and `verify` report
  `3 BLOCKED`. The contract is in `deploy/DEPOSIT.md` step 7.
- **Neither caller passes positional arguments.** Node and connection details
  reach the checker through the environment, so the two paths give it the same
  inputs:
  - `RECON_HOST`, `RECON_TOKEN` — required. `/etc/recon/config` supplies them
    (override the path with `RECON_CONFIG`); it is sourced with `set -a`, so both
    are exported to the checker. The hourly wrapper does that, and
    `deploy/deploy recon NODE=<node>` sources the same file and exports them the
    same way. Missing file, unreadable file, or either variable empty: exit `2`
    on both paths, because the check cannot reach a node and must not report
    PASS.
  - `RECON_NODE` — optional. `deploy/deploy recon NODE=<node>` sets it to the
    node being verified; the cron path has no node concept (one machine is one
    node), so the checker must not require it.
- Exit codes, one at a time: `0` PASS — read and compared, no drift; `1` FAIL —
  drift found; `2` HARNESS ERROR — could not read or compare; `3` BLOCKED — a
  prerequisite is missing; `4` NOT RUN — nothing to read yet; `64` usage. The
  wrapper maps any other code to `2`. The deploy path reports a missing checker
  as `3`, because there the gap is the deposit, not a broken install.
- Read-only: no writes, no DDL, no connector restarts.
- How it is launched differs, its input does not: the deploy path runs
  `python3 scripts/recon_check.py`, the wrapper execs the installed file
  directly (`/usr/local/bin/recon_check.py`, which it requires to be executable).
  A `#!/usr/bin/env python3` shebang satisfies both, and neither passes
  arguments.

### Cron & Logrotate
- `deploy/cron.d/recon-wrapper` — install to `/etc/cron.d/recon-wrapper`
  (`chmod 0644`); hourly as root, runs `/usr/local/bin/recon-wrapper.sh` with no
  arguments and discards cron output. The wrapper logs `BEGIN`/`END rc=` to
  `/var/log/recon.log` and passes the checker's code through.
- `deploy/logrotate.d/recon-wrapper` — install to
  `/etc/logrotate.d/recon-wrapper`; daily rotation of `/var/log/recon.log`, 7
  kept, compressed, recreated `0640 root adm`.

## Web9999
- Nothing in this repository serves, models or tests web9999: there is no route, handler or
  fixture for `/api/web9999/coins`, so its behaviour cannot be checked from here.
- What this repository does define is the consumer side: `scripts/coins_check.py` is handed an
  HTTP status and body, and treats `503` whose body contains "refresh is not configured" as
  `blocked`. Whatever serves that 503 is outside this repository.
- Earlier revisions of this checklist recorded a live response (`stale: true`, age ~92157 s).
  That was one host's observation, not a property of the code, and cannot be reproduced from
  this repository.

### Remaining Open Items
- Full local project mirror (pending computer reachable)
- Node provisioning on three hosts
- Install `deploy/cron.d/recon-wrapper` and `deploy/logrotate.d/recon-wrapper` on the hosts
- Supply `scripts/recon_check.py` — the schedule is in place, the checker is not
- `scripts/explorer_check.py` — the gate's explorer step is `4 NOT RUN` until it exists
- Hand the coins check a live status/body — the gate supplies neither today
- Cross-node `id` allocation — the schema has no offset or UUID strategy
- Kafka Connect: a real 3-node worker config, DLQ/`errors.*` settings, origin filtering as
  intended rather than `RemoveField`, and JDBC sink primary-key config
- Make `scripts/apply_consumer.py` and `scripts/x10_push.php` runnable
- Web9999 shard canvas
- .env CRLF normalization
- Rollback rehearsal
