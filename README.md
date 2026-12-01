# database

## Multi-node MariaDB/Kafka sync + reconciliation stack

### Overview
This repository contains deploy-ready scripts and configs for a multi-node MariaDB/Kafka reconciliation system spanning Windows, Linux, and x10 nodes.

### Repository Layout
```
README.md          # This file
LICENSE           # MIT license
.gitignore        # Ignores deploy/secrets.env, dist/, node_modules/
dev/
  bootstrap-deploy.sh   # Bootstrap deployment script
  Makefile              # Build/deploy Makefile
  DATABASE-OPTIONS.md   # DB create/user/grant/ingest/refresh/verify commands
  connect-distributed.properties  # Kafka Connect 3-node config
  connectors/
    source-mariadb.json   # Debezium source config
    sink-mutable.json     # JDBC sink upsert config
    sink-ledger.json      # JDBC sink insert-only config
secrets.env.example   # Placeholder keys (repo is public)
sql/
  schema.sql            # DB schema (ledger_entries, cached_balance)
scripts/
  apply_consumer.py     # Kafka sink consumer
  recon_check.py        # Recon check CLI
  x10_push.php          # Node-specific pusher
docs/
  runbook.md            # Operator checklist
  DATABASE-OPTIONS.md   # Referenced by runbook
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
- **Runbook**: one-page operator checklist; pointers to `deploy/DATABASE-OPTIONS.md` and README cPanel section

### Deployment Status
- ✅ Repo created (private → public)
- ✅ MIT LICENSE added
- ✅ .gitignore added (ignores `deploy/secrets.env`, `dist/`, `node_modules`)
- ✅ `deploy/secrets.env.example` added (placeholder keys)
- ✅ Secret scanning and push protection enabled
- ⏳ Full local project mirror (pending when computer is awake with Freebuff Desktop open)
- ⏳ Node provisioning on three hosts
- ⏳ MariaDB database creation, users, grants
- ⏳ Kafka Connect deployment with Debezium source and JDBC sinks
- ⏳ `--coins-check` implementation
- ⏳ Pre-deploy gate implementation
- ⏳ Cron wrapper and logrotate for recon job
- ⏳ Recon job scheduling
- ⏳ Web9999 shard canvas
- ⏳ .env CRLF normalization
- ⏳ Rollback rehearsal

---
*Last updated: 2026-12-01. See deploy/DATABASE-OPTIONS.md for command references.*