# Runbook — Operator Checklist

## Overview
One-page operator checklist for pre-deploy gate, node provisioning, and reconciliation.

## Pointers (not duplicated commands)
- `deploy/DATABASE-OPTIONS.md` — DB create/user/grant/ingest/refresh/verify commands
- README cPanel section — cPanel host/user/token credentials path

## Pre-Deploy Gate (sequential, no short-circuit by default)
1. **Selftests** — local health checks
2. **Explorer** — network/reachability checks
3. **Coins** — `--coins-check` on all three nodes

## Aggregation
- Return the **highest-severity child code unmodified**
- **Severity order**: `0 < 4 < 1 < 3 < 64 < 2`
- **Skip force `4`** — if any child returns `4` (NOT RUN), it passes through as-is

## Coins Check (\`--coins-check\`)
- Exit `0` FRESH — age ≤ max (default 86400 s = 24h)
- Exit `1` STALE — age > max
- Exit `2` UNREADABLE TIMESTAMP — local timestamp unreadable
- Exit `3` REFRESH NOT CONFIGURED — 503 with "refresh is not configured"
- Exit `4` UNREACHABLE — server cannot be contacted
- Exit `64` USAGE — bad arguments
- Stale iff `age > max`; durations always `Hh Mm Ss`; default max age 86400
- Millisecond durations floor to whole seconds; `0` after flooring is invalid
- JSON status vocabulary: `fresh`, `stale`, `unreadable-timestamp`, `blocked`, `harness-error`, `not-run`, `invalid-usage`
- 503 with refresh phrase is `blocked` + `refresh-not-configured`

## Node Provisioning
### MariaDB per node
- Create database: `CREATE DATABASE fiatgodx_scan;`
- Create user: `CREATE USER 'scan'@'%' IDENTIFIED BY 'PASSWORD'`
- Grants: `GRANT SELECT, INSERT, UPDATE ON fiatgodx_scan.* TO 'scan'@'%'`
- `ledger_entries` insert-only; `cached_balance` trigger-maintained
- `origin_node` includes `x10`; PK collision avoidance via auto-increment offsets or UUIDs

### Kafka Connect (3-node distributed)
- `connect-distributed.properties` configured for 3 nodes
- Debezium source: drops events whose `origin_node` is the other node
- JDBC sinks: upsert for mutable tables, insert-only for `ledger_entries`
- DLQ, prefix-stripping `RegexRouter`
- `OriginNodePredicate` fails closed on null/unknown origin; config key `drop.origin.node`

### Scripts & Configs
- `apply_consumer.py`: mutable transactions, excludes immutable columns, retries failed applies, lazy connections, whitelists tables
- `x10_push.php`: prepared statements, omits `id`, checks errors, wraps batches in transactions
- Test table: 80 rows (1–80); rows 7, 56 corrected; 16–27 = `1`; 33–40 = `3`; harness-error, not-run, invalid-usage rows added

### Cron & Logrotate
- `scripts/cron/recon-wrapper.sh` — run recon job hourly
- `scripts/logrotate/recon` — rotate `/var/log/recon.log`, keep 7 days

### Recon Job Scheduling
- Cron entry: `0 * * * * root /opt/scripts/recon_check.py >> /var/log/recon.log 2>&1`

## Web9999
- `/api/web9999/coins` endpoint returns coin state
- 503 response: "refresh is not configured on this host"
- Coins: `stale: true`, age ~92157 s

### Remaining Open Items
- Full local project mirror (pending computer reachable)
- Node provisioning on three hosts
- `--coins-check` coding
- Pre-deploy gate coding
- Cron/logrotate setup
- Recon job scheduling
- Web9999 shard canvas
- .env CRLF normalization
- Rollback rehearsal