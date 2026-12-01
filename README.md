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
| Script and config deposit | pending: `deploy/DEPOSIT.md` is the ordered checklist; the working-project files are not mirrored yet |
| Install / upgrade paths | skeleton published (`deploy/bootstrap-deploy.sh`, `deploy/deploy`, `deploy/Makefile`); steps and checks report NOT RUN until the deposit lands |
| Deployment to the nodes | not run |

The scripts already exist in the working project on the operator's machine. They are mirrored
here in one commit once that machine is reachable, so this repo and the project never diverge.

## Intended layout

```
/deploy
  bootstrap-deploy.sh          one-shot installer for a fresh node
  Makefile                     make install | upgrade | verify | recon
  deploy                       same four targets as make, exits with the real code
  DEPOSIT.md                   ordered checklist for the working-project deposit
  DATABASE-OPTIONS.md          create/user/grant/ingest/refresh/verify commands
  connect-distributed.properties
  connectors/
    source-mariadb-<node>.json
    sink-<node>-mutable.json
    sink-<node>-ledger.json
  secrets.env.example          copy to deploy/secrets.env (untracked)
/sql
  schema.sql                   insert-only ledger_entries + trigger-maintained cached_balance
/scripts
  apply_consumer.py            sink-side applier (mutable vs insert-only tables)
  recon_check.py               read-only drift report, convention exit codes
  x10_push.php                 batched push from x10, prepared statements, no id column
  cron/recon-wrapper.sh
  logrotate/recon
/kafka-connect
  OriginNodePredicate.java     fails closed on null/unknown origin_node
  pom.xml
/docs
  runbook.md                   one-page operator checklist
```

## Install, upgrade, update

All three paths are the same entry point, so a node is never brought up by a different
procedure than the one used to patch it:

- **install**: fresh node, empty data directory, `deploy/bootstrap-deploy.sh` provisions the
  database, the Connect worker and the connectors, then runs `make verify`.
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

The deposit, the install and the upgrade run, and the connectors' registration on the three
nodes are all still outstanding. Nothing has been deployed to or executed on any node.
