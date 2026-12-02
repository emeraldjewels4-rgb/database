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