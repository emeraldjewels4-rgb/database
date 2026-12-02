# database

Deploy-ready bundle for the fiatgod multi-node sync stack: MariaDB on Windows, Linux and x10,
Kafka Connect (Debezium source, JDBC sink), a Python apply consumer, a PHP push endpoint,
and a read-only reconciliation job.

This repository is the distribution home for that stack. It is source-only: no credentials,
no runtime state and no database dumps are stored here.

## Status

| Item | State |
| --- | --- |
| Repository created | done (private) |
| Script and config deposit | partly landed: the working-project files are on `main` at their own paths (`deploy/connectors/*.json` without node suffixes, `deploy/cron.d/`, `deploy/logrotate.d/`, `docs/DATABASE-OPTIONS.md`); `deploy/DEPOSIT.md` describes the intended layout and the two do not agree yet |
| Install / upgrade paths | skeleton published (`deploy/bootstrap-deploy.sh`, `deploy/deploy`, `deploy/Makefile`); steps and checks report NOT RUN until the deposit matches the layout below |
| Deployment to the nodes | not run |

## Intended layout

```
/deploy
  bootstrap-deploy.sh          one-shot installer for a fresh node
  Makefile                     make install | upgrade | verify | recon | gate
  deploy                       same four targets as make, exits with the real code
  DEPOSIT.md                   ordered checklist for the working-project deposit
  connect-distributed.properties
  connectors/
    source-mariadb.json        Debezium source (one set for the project)
    sink-mutable.json          JDBC sink, mutable tables
    sink-ledger.json           JDBC sink, insert-only ledger
    # password fields are placeholders; the operator substitutes the
    # CONNECT_*_DB_PASSWORD values from deploy/secrets.env at registration
    source-mariadb-<node>.json and sink-<node>-{mutable,ledger}.json also accepted
  secrets.env.example          copy to deploy/secrets.env (untracked)
  cron.d/recon-wrapper         machine-side cron entry
  logrotate.d/recon-wrapper    rotation for /var/log/recon.log
/sql
  schema.sql                   insert-only ledger_entries + trigger-maintained cached_balance
/scripts
  apply_consumer.py            sink-side applier (mutable vs insert-only tables)
  recon_check.py               operator-supplied read-only drift report (DEPOSIT step 7)
  recon-wrapper.sh             validates config, passes the checker's code through
  x10_push.php                 batched push from x10, prepared statements, no id column
/kafka-connect
  OriginNodePredicate.java     fails closed on null/unknown origin_node
  pom.xml
/docs
  runbook.md                   one-page operator checklist
  DATABASE-OPTIONS.md          create/user/grant/ingest/refresh/verify commands
```

### Key Design Elements
- **Three hosts**: Windows VPS `108.181.154.182:10006`, Linux `93.127.143.98:10063`, x10
- **MariaDB per node**: `ledger_entries` (insert-only), `cached_balance` (trigger-maintained), `origin_node` includes `x10`
- **Kafka Connect**: Debezium source (drops `origin_node` events from other nodes), JDBC sinks (upsert for mutable, insert-only for `ledger_entries`), `OriginNodePredicate` fails closed on null/unknown origin
- **Exit-code convention**: `0` PASS, `1` FAIL, `2` HARNESS ERROR, `3` BLOCKED, `4` NOT RUN, `64` EX_USAGE; severity `0 < 4 < 1 < 3 < 64 < 2`
- **--coins-check**: exit `0` fresh, `1` stale, `2` unreadable timestamp, `3` refresh not configured, `4` unreachable, `64` usage; stale iff `age > max` (default 86400); durations `Hh Mm Ss`; millis floor to whole seconds; `0` after flooring is invalid
- **Pre-deploy gate**: selftests → explorer → coins, sequential, no short-circuit by default, aggregates by max severity; returns highest-severity child code unmodified; skips force `4`
- **Debezium sources**: must drop events whose `origin_node` is the other node
- **JDBC sinks**: upsert for mutable tables, insert-only for `ledger_entries`, DLQ, prefix-stripping `RegexRouter`
- **`apply_consumer.py`**: treats `transactions` as mutable, excludes immutable columns, retries failed applies, lazy connections, whitelists tables
- **`x10_push.php`**: prepared statements, omits `id`, checks errors, wraps batches in transactions
- **Test table**: 80 rows (1–80); rows 7, 56 corrected; 16–27 = `1`; 33–40 = `3`; harness-error, not-run, invalid-usage rows added
- **Runbook**: one-page operator checklist; pointers to the database-options commands and README cPanel section

## Install, upgrade, update

All three paths are the same entry point, so a node is never brought up by a different
procedure than the one used to patch it:

- **install**: fresh node, empty data directory. Run the pre-deploy gate first —
  `deploy/deploy gate`, no node: selftests, explorer, coins, worst severity wins, skipped
  checks named (a check that cannot run, or coins finding no timestamp provider, is
  `NOT RUN` rather than a failure) — then `deploy/bootstrap-deploy.sh` provisions the database, the Connect
  worker and the connectors and runs `make verify`. The gate is a separate target because its
  checks are about the machine (`pytest`, a probe script, a live coins endpoint), not
  prerequisites for provisioning a node; `install` names it and does not run it.
- **upgrade**: existing node, same command with schema-only mode; additive migrations only,
  no table drops, connectors re-registered with the same names.
- **update**: connector config or script change only; `make upgrade` re-applies config and
  restarts only the affected connector.

Secrets come from `deploy/secrets.env`, which is untracked. Nothing in this repository is a
credential, and nothing here should be edited to hold one.

## Exit codes

Every check in this bundle shares one vocabulary: `0` PASS, `1` FAIL, `2` HARNESS ERROR,
`3` BLOCKED, `4` NOT RUN, `64` usage. Where several checks run, the worst severity wins.

## What is not done yet

The install and upgrade run, and the connectors' registration on the three nodes, are still
outstanding. `scripts/recon_check.py` is not in this repository: it is **operator-supplied** from
the working project, and until it lands `recon` reports `3 BLOCKED` with `verify` inheriting that
code. What it has to do is stated in `deploy/DEPOSIT.md` step 7 — read-only, compares each node's
ledger against the others and reports divergence, takes `RECON_HOST`/`RECON_TOKEN` from the
config the wrapper exports, and returns only `0` PASS (compared, no drift), `1` FAIL (drift),
`2` HARNESS ERROR (could not read or compare), `3` BLOCKED, `4` NOT RUN or `64` usage, never
reporting `0` for "could not read". `scripts/explorer_check.py` is missing too, so that gate check
is skipped. The full list — including the credential-shaped literals in the connector
configs and docs and the missing `origin_node` — is under "Gaps in the deposit as it stands" in
`deploy/DEPOSIT.md`. Nothing has been deployed to or executed on any node.
