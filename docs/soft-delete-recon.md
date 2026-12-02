# Reconciliation with soft-deleted rows

Design note for the soft-delete work, written before any of it lands. **No code
is changed by this note**; it records what `scripts/recon_check.py` (the
operator-supplied checker) has to compare for `accounts` and `settings`, and
where the `deleted_at IS NULL` filter belongs.

Soft delete itself is `sql/migrate-soft-delete.sql`: one nullable `deleted_at
DATETIME NULL DEFAULT NULL` plus an index per table, `NULL` meaning live, and a
removal becoming an ordinary `UPDATE`. Neither table's column list or key set is
recorded in this repository, and this note does not invent them.

## What reconciliation compares today

Only the ledger. `deploy/DEPOSIT.md` step 7 states the contract: "each node's
ledger entries against the others over the same window, reporting divergence
with counts per node pair". `accounts` and `settings` are not compared at all,
so soft delete does not change an existing comparison — it introduces one.

## The failure this comparison must avoid

A soft delete is a replicated `UPDATE`, so between the origin's write and the
replica's apply there is a window in which the row is live on one node and
`deleted_at`-set on the other. Any comparison that looks at row existence
without the live-row filter reports that as **missing on the replica** — phantom
drift produced by ordinary replication lag, not by anything being wrong.

The same mistake has a permanent form: filtering on one side only. Then every
soft-deleted row is drift forever, on every run, on the node that did not
filter. That is the one thing this note exists to prevent.

## What must be compared, per table

Both tables are compared the same way, over the same window.

1. **The set of live keys on each node** — the primary key of every row where
   `deleted_at IS NULL`. A key live on one node and absent on the other is
   real drift. A key soft-deleted everywhere is in neither set, so it cannot
   appear here at all.
2. **The compared columns for each live key** — a per-key digest over the
   columns that are supposed to agree. Excluded from that digest:
   - `deleted_at` itself: the row is live on both sides by construction, so the
     value is `NULL` on both; including it adds nothing and invites comparing a
     filtered-out column.
   - `created_at`, and `updated_at` if the table has one: written at the origin
     and not guaranteed identical across nodes.
   - `origin_node`: the source connector strips it and `apply_consumer.py`
     treats it as immutable.
   - `id` only where it is the key (it is compared as the key, not as a value);
     an auto-increment that is not part of the key is not comparable across
     nodes and must be excluded deliberately, not by accident.
3. **Nothing about deleted rows.** They contribute no keys, no values, no
   hashes, and no counts to the drift decision.
4. **Counts, only after filtering.** `SELECT COUNT(*)` without the predicate is
   meaningless for this comparison: it counts rows that are deliberately hidden.

Optional, and informational rather than drift: the set of keys with `deleted_at
IS NOT NULL` on each node. A key deleted on one node and still live on another
already shows up in (1) as a live key on one side only, so this set is not
needed to detect drift — it is useful for reporting *which* rows are deleted,
and for spotting an un-delete (revival) that only some nodes applied.

## Where the filter belongs, on each node

**In the read query that node's rows come from**, as SQL, on every node:

```sql
-- per node, per table; key columns come from that node's PRIMARY KEY
SELECT <key columns>, <compared columns>
  FROM accounts
 WHERE deleted_at IS NULL;
```

Concretely:

- It belongs in the `WHERE` clause of the snapshot query sent to each node's
  MariaDB, so the snapshot is exactly the live view a reader sees and the
  `idx_accounts_deleted_at` / `idx_settings_deleted_at` index from the
  migration is used.
- It must be applied on **every** node, not on the origin, not on "the node
  being verified", and not on only one side of a pair. `RECON_NODE` says which
  node the report is about; it does not say which node gets filtered.
- It does **not** belong anywhere else:
  - not in the diff/compare layer as a post-filter on rows fetched unfiltered —
    correct in principle, but it puts the decision in the one place where
    forgetting it produces permanent phantom drift, and it pulls deleted rows
    over the wire for nothing;
  - not in the ledger comparison, and not in `cached_balance`, which has no
    `deleted_at` and none is planned;
  - **not in the capture or apply path.** The source connector must see the
    column, so no `WHERE deleted_at IS NULL` on the source and no column filter:
    a delete that never replicates is drift that recon can no longer explain.
    On the apply side, `deleted_at` must stay out of `IMMUTABLE_COLUMNS` in
    `apply_consumer.py` so the marker is written to replicas rather than
    stripped.
  - not in a trigger or a view that hides rows from replication.

Read-time predicates hide rows; they never stop them replicating.

## Key identity

Compare keyed on each table's **actual `PRIMARY KEY`**, read from the node
(`sql/verify-keys.sql` prints it), because `sink-mutable.json` uses
`pk.mode: record_key` — the Kafka record key *is* that primary key — and because
neither table's DDL is in this repository. A checker that guesses a key column
compares the wrong rows. A node reporting `** NO PRIMARY KEY **` is not "no
drift": the comparison cannot be keyed, so it has to fail closed.

## Transience

Reads on different nodes happen at different instants, so a soft delete in
flight is legitimate, temporary divergence. Compare over a bounded window with a
grace period keyed on the replicated update timestamp: a key live on one node
and newly deleted on another **inside** the grace window is not `FAIL`; the same
pair **outside** it is real drift. A delete that never arrived is the permanent
case, and it appears as a live key on the lagging node — no separate rule needed.

## Exit codes for this comparison

- `0` PASS — both nodes read, live key sets and digests agree.
- `1` FAIL — live key sets or digests disagree outside the grace window.
- `2` HARNESS ERROR — a node could not be read or the comparison could not run.
- `3` BLOCKED — a prerequisite is missing: `deleted_at` absent on a node (the
  migration has not been applied there), no usable primary key, no config or
  credential.
- `4` NOT RUN — nothing to read yet. A missing table is **not** this: an absent
  `accounts` on a node that should have one is a gap, so it is `3`.
- `64` usage.

Never `0` for a node whose tables could not be read, and never `0` because the
filtered sets happened to be empty.

## Not decided here

- The two tables' columns and keys: unknown until `sql/verify-keys.sql` is run
  and the real DDL is recorded. Until then the excluded-column list above is
  the contract, and the compared columns are "every column except those".
- Whether the deleted-key set should ever be `FAIL`, rather than reported.
- The grace interval, and the update timestamp to key it on — both belong to
  the working project's schema.
