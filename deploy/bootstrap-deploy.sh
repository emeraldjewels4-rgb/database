#!/usr/bin/env bash
# deploy/bootstrap-deploy.sh
#
# One-shot installer for one node of the fiatgod multi-node sync stack.
#
# Operator entry points (README, "Install, upgrade, update" -- install and
# upgrade are deliberately the same entry point):
#
#   bootstrap-deploy.sh install <node>   fresh node, empty data directory:
#                                        database, Connect worker, connectors,
#                                        then 'make verify'
#   bootstrap-deploy.sh upgrade <node>   existing node, schema-only mode:
#                                        additive migrations only, no table
#                                        drops, connectors re-registered under
#                                        the same names
#
# 'update' is not a mode here: per the README it is 'make upgrade', which
# re-applies config and restarts only the affected connector.
#
#   bootstrap-deploy.sh gate              the pre-deploy gate on its own, no
#                                        node: selftests, explorer, coins,
#                                        highest severity wins
#
# 'verify' and 'recon' exist only so that 'make verify' / 'make recon' have one
# implementation to call. They are not separate operator procedures, and 'gate'
# is a property of the machine rather than of a node.
#
# Exit codes (README, "Exit codes"), shared with every other check in the
# bundle: 0 PASS, 1 FAIL, 2 HARNESS ERROR, 3 BLOCKED, 4 NOT RUN, 64 usage.
# Where several checks run, the worst severity wins. The README fixes the
# vocabulary and "worst wins" but not the ordering, so the ladder used here is
# spelled out in rc_rank() below: 1 > 2 > 3 > 4 > 0.
#
# Per-node secrets live in the one deploy/secrets.env. A key is written
# <KEY>__<NODE> for one node, and the bare <KEY> is the fallback a single-node
# file uses, so one node needs no suffixes at all. The suffix is the node name
# uppercased with '-' folded to '_', because '-' cannot appear in an env-file
# name. A node-qualified file fails closed (BLOCKED, 3) for a node it does not
# mention, and two node names that fold to one suffix are rejected, so a missing
# entry never falls back to a shared value that belongs to another node.
#
# THIS IS A SKELETON. Everything that depends on the pending deposit
# (sql/schema.sql, deploy/connect-distributed.properties, deploy/connectors/*.json, the
# DATABASE-OPTIONS.md command set, apply_consumer.py, recon_check.py) is marked
# PLACEHOLDER and reports NOT RUN (4) -- it never claims a pass. No connector
# config, SQL statement or credential value is invented here; the only key
# names used are the ones already in deploy/secrets.env.example.

set -uo pipefail

PROG=${0##*/}
DEPLOY_DIR=$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)
ROOT_DIR=$(cd -- "$DEPLOY_DIR/.." && pwd)
SECRETS_FILE=$DEPLOY_DIR/secrets.env

E_PASS=0
E_FAIL=1
E_HARNESS=2
E_BLOCKED=3
E_NOTRUN=4
E_USAGE=64

MODE=${1:-}
NODE=${2:-}

# ---------------------------------------------------------------- exit codes

# Name plus the numeric code, so a summary line is unambiguous even where the
# caller (make) rewrites the shell exit status of its own children.
rc_name() {
  case $1 in
    0) printf '%s\n' 'PASS (0)' ;;
    1) printf '%s\n' 'FAIL (1)' ;;
    2) printf '%s\n' 'HARNESS ERROR (2)' ;;
    3) printf '%s\n' 'BLOCKED (3)' ;;
    4) printf '%s\n' 'NOT RUN (4)' ;;
    64) printf '%s\n' 'usage (64)' ;;
    *) printf '%s\n' 'HARNESS ERROR (2)' ;;
  esac
}

# Severity ladder. Anything outside the vocabulary is treated as a harness
# error rather than silently ranking as a pass.
rc_rank() {
  case $1 in
    0) printf '%s\n' 0 ;;
    4) printf '%s\n' 1 ;;
    3) printf '%s\n' 2 ;;
    2) printf '%s\n' 3 ;;
    1) printf '%s\n' 4 ;;
    *) printf '%s\n' 3 ;;
  esac
}

norm() {
  case $1 in
    0|1|2|3|4) printf '%s\n' "$1" ;;
    *) printf '%s\n' "$E_HARNESS" ;;
  esac
}

worst() {
  local best=0 code
  for code in "$@"; do
    if [ "$(rc_rank "$code")" -gt "$(rc_rank "$best")" ]; then
      best=$code
    fi
  done
  printf '%s\n' "$best"
}

# ------------------------------------------------------------------ messages

note() { printf '%s\n' "$*"; }
blocked() { printf 'BLOCKED: %s\n' "$*" >&2; }

usage() {
  cat >&2 <<EOF
usage: $PROG <install|upgrade|verify|recon> <node>
       $PROG gate

  install   fresh node, empty data directory: provision the database, the
            Connect worker and the connectors, then run 'make verify'
  upgrade   existing node, schema-only mode: additive migrations only, no
            table drops, connectors re-registered under the same names
  verify    run this node's share of the common checks ('make verify')
  recon     read-only drift report ('make recon')
  gate      pre-deploy gate on its own: selftests, explorer, coins, worst
            severity wins; install and upgrade run it before anything else.
            No node: the gate checks the machine, not a node

  <node>    node name; the connector files are deploy/connectors/source-mariadb-<node>.json,
            deploy/connectors/sink-<node>-mutable.json and sink-<node>-ledger.json
            when the deposit carries one set per node, or the single-node
            source-mariadb.json / sink-mutable.json / sink-ledger.json

exit: 0 PASS, 1 FAIL, 2 HARNESS ERROR, 3 BLOCKED, 4 NOT RUN, 64 usage
EOF
}

# ------------------------------------------------------------------- secrets

# Key names below are exactly the ones deploy/secrets.env.example already
# defines; none are invented here. X10_* and RECON_SCHEDULE_MINS are left out
# because this installer does not use them (they belong to the x10 push and the
# recon cron entry).
#
# Each name resolves in two steps: <KEY>__<SUFFIX> for this node, then the bare
# <KEY> that a single-node file uses.
REQUIRED_KEYS=(
  MYSQL_HOST MYSQL_PORT MYSQL_USER MYSQL_PASSWORD
  KAFKA_CONNECT_HOST KAFKA_CONNECT_PORT KAFKA_CONNECT_USER KAFKA_CONNECT_PASSWORD
  CONNECT_SOURCE_DB_HOST CONNECT_SOURCE_DB_PORT
  CONNECT_SOURCE_DB_USER CONNECT_SOURCE_DB_PASSWORD
  CONNECT_SINK_DB_HOST CONNECT_SINK_DB_PORT
  CONNECT_SINK_DB_USER CONNECT_SINK_DB_PASSWORD
)

# Suffix for a node name: uppercased, with '-' folded to '_' because '-' is not
# legal in an environment-file name. That fold is why two node names differing
# only by '-' versus '_' cannot coexist; preflight rejects the collision.
suffix_for() {
  local suffix=${1^^}
  printf '%s' "${suffix//-/_}"
}

declare -A SECRET=()

load_secrets() {
  local line key value
  [ -f "$SECRETS_FILE" ] || return 1
  SECRET=()
  while IFS= read -r line || [ -n "$line" ]; do
    case $line in
      ''|'#'*) continue ;;
      *=*) ;;
      *) continue ;;
    esac
    key=${line%%=*}
    value=${line#*=}
    key=${key//[[:space:]]/}
    [ -n "$key" ] || continue
    SECRET[$key]=$value
  done < "$SECRETS_FILE"
  return 0
}

# BLOCKED lines are counted so preflight can report every problem at once.
PROBLEMS=0
problem() {
  blocked "$*"
  PROBLEMS=$((PROBLEMS + 1))
}

# Node names present in deploy/connectors/, parsed from the README's file naming scheme.
# A node name may itself contain '-', so only the known prefix/suffix is removed.
connector_nodes() {
  local file base node
  for file in "$ROOT_DIR"/deploy/connectors/*.json; do
    [ -e "$file" ] || continue
    base=${file##*/}
    base=${base%.json}
    case $base in
      source-mariadb-*) node=${base#source-mariadb-} ;;
      sink-*-mutable) node=${base#sink-}; node=${node%-mutable} ;;
      sink-*-ledger) node=${base#sink-}; node=${node%-ledger} ;;
      *) continue ;;
    esac
    [ -n "$node" ] && printf '%s\n' "$node"
  done | sort -u
}

# Two node names that fold to one suffix would share a single credential block,
# so the fold is rejected here instead of resolved at lookup time.
check_suffix_collisions() {
  local node suffix
  declare -A owner=()
  while IFS= read -r node; do
    [ -n "$node" ] || continue
    suffix=$(suffix_for "$node")
    if [ -n "${owner[$suffix]+set}" ]; then
      problem "nodes '${owner[$suffix]}' and '$node' both fold to suffix $suffix; rename one ('-' and '_' fold to the same character)"
    else
      owner[$suffix]=$node
    fi
  done < <(connector_nodes)
}

# A file with no suffixed keys at all is a valid single-node file: every key
# falls back to its bare form. A file that is qualified for some nodes fails
# closed for a node it does not mention, rather than borrowing a value that
# belongs to another node -- the same stance OriginNodePredicate takes on an
# unknown origin_node.
check_secrets() {
  local key qualified suffix
  local -A seen=()

  suffix=$(suffix_for "$NODE")

  if [ ! -f "$SECRETS_FILE" ]; then
    problem "missing deploy/secrets.env (copy deploy/secrets.env.example; untracked, never committed)"
    return
  fi
  if ! load_secrets; then
    problem "cannot read deploy/secrets.env"
    return
  fi

  for key in "${!SECRET[@]}"; do
    case $key in
      *__*) seen[${key##*__}]=1 ;;
    esac
  done

  if [ "${#seen[@]}" -gt 0 ] && [ -z "${seen[$suffix]+set}" ]; then
    problem "unknown node '$NODE' (suffix $suffix): deploy/secrets.env is qualified for ${!seen[*]} and has no $suffix entries"
    return
  fi

  for key in "${REQUIRED_KEYS[@]}"; do
    qualified="${key}__${suffix}"
    if [ -n "${SECRET[$qualified]+set}" ]; then
      [ -n "${SECRET[$qualified]}" ] || problem "deploy/secrets.env: $qualified is empty"
    elif [ -n "${SECRET[$key]+set}" ]; then
      [ -n "${SECRET[$key]}" ] || problem "deploy/secrets.env: $key is empty (bare key, used by node '$NODE')"
    else
      problem "deploy/secrets.env: $qualified missing, and no bare $key fallback"
    fi
  done
}

# ----------------------------------------------------------------- preflight

# A connector triple may be written per node (…-<node>.json) or once for the
# whole project (source-mariadb.json, sink-mutable.json, sink-ledger.json). The
# deposit in this repository uses the second form, so a node-specific filename
# is preferred when present and otherwise the single set is used.
connector_file() {
  local per_node=$1 single=$2
  [ -f "$ROOT_DIR/deploy/connectors/$per_node.json" ] && return 0
  [ -f "$ROOT_DIR/deploy/connectors/$single.json" ] && return 0
  return 1
}

db_options_file() {
  [ -f "$ROOT_DIR/deploy/DATABASE-OPTIONS.md" ] || \
    [ -f "$ROOT_DIR/docs/DATABASE-OPTIONS.md" ]
}

# Presence only: this asks whether the deposit has landed and whether the
# untracked secrets file resolves for this node. It asserts nothing about a node.
preflight() {
  local file

  PROBLEMS=0
  check_suffix_collisions
  check_secrets

  # sql/ sits at the root; the worker properties and connector configs live
  # inside deploy/. The database-options command set is under deploy/ in the
  # README's layout and under docs/ in the working project; both are accepted.
  for file in \
    sql/schema.sql \
    deploy/connect-distributed.properties
  do
    if [ ! -f "$ROOT_DIR/$file" ]; then
      problem "missing $file (pending deposit)"
    fi
  done

  db_options_file || problem \
    "missing deploy/DATABASE-OPTIONS.md or docs/DATABASE-OPTIONS.md (pending deposit)"

  if ! connector_file "source-mariadb-$NODE" source-mariadb; then
    problem "missing deploy/connectors/source-mariadb-$NODE.json or deploy/connectors/source-mariadb.json (pending deposit)"
  fi
  if ! connector_file "sink-$NODE-mutable" sink-mutable; then
    problem "missing deploy/connectors/sink-$NODE-mutable.json or deploy/connectors/sink-mutable.json (pending deposit)"
  fi
  if ! connector_file "sink-$NODE-ledger" sink-ledger; then
    problem "missing deploy/connectors/sink-$NODE-ledger.json or deploy/connectors/sink-ledger.json (pending deposit)"
  fi

  if [ "$PROBLEMS" -gt 0 ]; then
    blocked "$PROBLEMS prerequisite(s) unresolved for node '$NODE'; nothing was changed"
    return "$E_BLOCKED"
  fi
  return "$E_PASS"
}

# -------------------------------------------------------------- deploy steps

PLACEHOLDER='PLACEHOLDER: command set lands with the deposit; reports NOT RUN (4)'

step_database() {
  # PLACEHOLDER. Intended: apply sql/schema.sql with the MYSQL_* credentials
  # from deploy/secrets.env. install creates an empty data directory's objects;
  # upgrade takes the schema-only path (additive migrations only, no drops).
  # The create/user/grant/ingest/refresh/verify command set lives in
  # docs/DATABASE-OPTIONS.md (deploy/DATABASE-OPTIONS.md is accepted too).
  note "$PLACEHOLDER"
  note "  database: sql/schema.sql over MYSQL_HOST/MYSQL_PORT (mode: $MODE)"
  return "$E_NOTRUN"
}

step_connect_worker() {
  # PLACEHOLDER. Intended: install connect-distributed.properties for this
  # worker and start it, using KAFKA_CONNECT_HOST/KAFKA_CONNECT_PORT.
  note "$PLACEHOLDER"
  note "  connect worker: connect-distributed.properties via KAFKA_CONNECT_HOST/KAFKA_CONNECT_PORT"
  return "$E_NOTRUN"
}

step_connectors() {
  # PLACEHOLDER. Intended: register the Debezium source and the two JDBC sinks
  # by name from deploy/connectors/, under the same names on upgrade, restarting only
  # the affected connector.
  note "$PLACEHOLDER"
  note "  connectors: the triplet in deploy/connectors/ (per node, or the single-node set)"
  return "$E_NOTRUN"
}

cmd_deploy() {
  local steps=() name rc

  printf '== %s node %s ==\n' "$MODE" "$NODE"

  # The pre-deploy gate comes first, as it did in main's bootstrap-deploy.sh,
  # before anything that touches a node. Its code stops the deploy when a check
  # ran and failed (1/2/3/64); 0 and 4 proceed, because 4 means nothing failed
  # -- either the gate is not deposited or the checks that could not run were
  # skipped, and the gate's summary names them.
  run_gate
  rc=$?
  case $rc in
    0|"$E_NOTRUN") ;;
    *)
      printf '== gate: %s; nothing was changed ==\n' "$(rc_name "$rc")" >&2
      return "$rc"
      ;;
  esac

  preflight
  rc=$?
  if [ "$rc" -ne "$E_PASS" ]; then
    printf '== preflight: %s ==\n' "$(rc_name "$rc")" >&2
    return "$rc"
  fi

  if [ "$MODE" = install ]; then
    steps=(database connect-worker connectors)
  else
    # upgrade: schema-only, no worker provisioning, connectors re-registered.
    steps=(database connectors)
  fi

  for name in "${steps[@]}"; do
    printf '\n-- %s --\n' "$name"
    "step_${name//-/_}"
    rc=$?
    if [ "$rc" -ne "$E_PASS" ]; then
      printf '\n== %s: %s; stopping (later steps depend on this one) ==\n' \
        "$name" "$(rc_name "$rc")" >&2
      return "$rc"
    fi
  done

  printf '\n-- verify --\n'
  # The README's install path ends here, on 'make verify'. Two deliberate
  # differences from entering the target: the checks run in-process, because
  # make rewrites a failed recipe's status to 2 and the check's own code would
  # be lost; and preflight is not repeated, because this run already passed it
  # above. 'make verify' remains the manual entry point and does its own
  # preflight.
  run_checks
  rc=$?
  printf '\n== verify: %s ==\n' "$(rc_name "$rc")" >&2
  return "$rc"
}

# -------------------------------------------------------------------- checks

CHECKS=(
  schema
  connect-worker
  source-connector
  sink-connectors
  apply-consumer
  recon
)

run_check() {
  case $1 in
    schema)
      note 'schema: NOT RUN -- verify commands pending docs/DATABASE-OPTIONS.md'
      return "$E_NOTRUN"
      ;;
    connect-worker)
      note 'connect-worker: NOT RUN -- worker probe pending deposit (KAFKA_CONNECT_HOST/PORT)'
      return "$E_NOTRUN"
      ;;
    source-connector)
      note 'source-connector: NOT RUN -- registration check pending deposit'
      return "$E_NOTRUN"
      ;;
    sink-connectors)
      note 'sink-connectors: NOT RUN -- registration check pending deposit'
      return "$E_NOTRUN"
      ;;
    apply-consumer)
      note 'apply-consumer: NOT RUN -- scripts/apply_consumer.py pending deposit'
      return "$E_NOTRUN"
      ;;
    recon)
      note 'recon: delegating to the read-only drift report'
      cmd_recon
      return "$?"
      ;;
    *)
      note "$1: HARNESS ERROR -- unknown check"
      return "$E_HARNESS"
      ;;
  esac
}

# The checks without preflight. cmd_deploy has already run preflight by the time
# it gets here, so it calls this and a blocked node states its problems once.
run_checks() {
  local codes=() id rc
  for id in "${CHECKS[@]}"; do
    run_check "$id"
    codes+=("$?")
  done
  # worst prints the code; capture it here so the callers get it as a status
  # without swallowing the check output.
  rc=$(worst "${codes[@]}")
  return "$rc"
}

cmd_verify() {
  local prereq rc

  printf '== verify node %s ==\n' "$NODE"
  note 'note: NOT RUN is not a pass; this node is only verified once every check returns PASS'

  preflight
  prereq=$?
  run_checks
  rc=$(worst "$prereq" "$?")

  printf '\n== verify: %s ==\n' "$(rc_name "$rc")" >&2
  return "$rc"
}

cmd_recon() {
  local script=$ROOT_DIR/scripts/recon_check.py rc

  printf '== recon node %s ==\n' "$NODE"
  # A missing checker is BLOCKED, not NOT RUN: "verify" folds recon's code in,
  # and 3 outranks 4 on the ladder, so a deposit whose read-only check never
  # ran cannot report the checklist's pass condition.
  if [ ! -f "$script" ]; then
    blocked 'scripts/recon_check.py missing (pending deposit); nothing was read'
    printf '== recon: %s ==\n' "$(rc_name "$E_BLOCKED")" >&2
    return "$E_BLOCKED"
  fi
  if ! command -v python3 >/dev/null 2>&1; then
    blocked 'python3 is missing; cannot run scripts/recon_check.py'
    printf '== recon: %s ==\n' "$(rc_name "$E_BLOCKED")" >&2
    return "$E_BLOCKED"
  fi
  # Argument wiring (node name, connection details) lands with the script; the
  # report is read-only and must use the same exit-code convention.
  python3 "$script"
  rc=$(norm "$?")
  printf '== recon: %s ==\n' "$(rc_name "$rc")" >&2
  return "$rc"
}

# -------------------------------------------------------- pre-deploy gate

# main's bootstrap-deploy.sh ran the gate as three sequential calls under
# `set -e`: selftests, then the explorer check, then the coins check, stopping
# at the first failure. The sequence and the highest-severity result are kept;
# the short-circuit is deliberately dropped, so one failure does not hide the
# state of the other two checks. A check that cannot run at all (pytest not
# installed, its script absent) is skipped and reported as NOT RUN, and is named
# in the summary; a check that runs keeps its own code.
#
# scripts/gate.py is the project's implementation of the sequence and is used
# whenever all three checks are runnable. The wrapper runs them itself only to
# add the skip behaviour gate.py does not have.

gate_check() { # label, skip reason (empty when it can run), command...
  local label=$1 reason=$2
  shift 2

  if [ -n "$reason" ]; then
    note "$label: NOT RUN -- $reason"
    skipped+=("$label ($reason)")
    codes+=("$E_NOTRUN")
    return
  fi
  note "$label: running $*"
  ( cd "$ROOT_DIR" && "$@" )
  codes+=("$(norm "$?")")
}

gate_report() { # rc
  if [ "${#skipped[@]}" -gt 0 ]; then
    printf '== gate: %s; skipped: %s ==\n' "$(rc_name "$1")" "${skipped[*]}" >&2
  else
    printf '== gate: %s ==\n' "$(rc_name "$1")" >&2
  fi
}

run_gate() {
  local rc script=$ROOT_DIR/scripts/gate.py
  local -a codes=() skipped=()

  printf '== pre-deploy gate ==\n'

  if [ -f "$script" ]; then
    if ! command -v python3 >/dev/null 2>&1; then
      blocked 'python3 is missing; cannot run the gate'
      gate_report "$E_BLOCKED"
      return "$E_BLOCKED"
    fi

    # The probes look where the checks will run: the repository root, not the
    # directory this wrapper happens to be invoked from.
    local pytest_reason= explorer_reason= coins_reason=
    ( cd "$ROOT_DIR" && python3 -c 'import pytest' ) >/dev/null 2>&1 || \
      pytest_reason='pytest not installed'
    [ -f "$ROOT_DIR/scripts/explorer_check.py" ] || explorer_reason='scripts/explorer_check.py missing'
    [ -f "$ROOT_DIR/scripts/coins_check.py" ] || coins_reason='scripts/coins_check.py missing'

    if [ -z "$pytest_reason$explorer_reason$coins_reason" ]; then
      ( cd "$ROOT_DIR" && python3 scripts/gate.py )
      rc=$(norm "$?")
      gate_report "$rc"
      return "$rc"
    fi

    gate_check selftests "$pytest_reason" python3 -m pytest scripts/test_coins_check.py -q
    gate_check explorer "$explorer_reason" python3 scripts/explorer_check.py --check
    gate_check coins "$coins_reason" python3 scripts/coins_check.py --coins-check

    rc=$(worst "${codes[@]}")
    gate_report "$rc"
    return "$rc"
  fi

  # No gate.py in this checkout: fall back to the machine-side commands main's
  # bootstrap-deploy.sh called, with the same sequence and aggregation.
  if [ -x /opt/scripts/selftest.sh ]; then
    local cmd
    for cmd in /opt/scripts/selftest.sh /opt/scripts/explorer.sh /opt/scripts/coins-check.sh; do
      if [ -x "$cmd" ]; then
        note "$cmd: running"
        bash "$cmd"
        codes+=("$(norm "$?")")
      else
        note "$cmd: NOT RUN -- not executable"
        skipped+=("${cmd##*/} (not executable)")
        codes+=("$E_NOTRUN")
      fi
    done
    rc=$(worst "${codes[@]}")
    gate_report "$rc"
    return "$rc"
  fi

  note 'gate: NOT RUN -- neither scripts/gate.py nor /opt/scripts/selftest.sh is present'
  gate_report "$E_NOTRUN"
  return "$E_NOTRUN"
}

# ---------------------------------------------------------------------- main

case $MODE in
  install|upgrade|verify|recon|gate) ;;
  ''|-h|--help|help)
    usage
    exit "$E_USAGE"
    ;;
  *)
    printf '%s: unknown subcommand %s\n' "$PROG" "$MODE" >&2
    usage
    exit "$E_USAGE"
    ;;
esac

# The gate is a property of the machine, so it takes no node; the other four
# targets act on exactly one named node.
if [ "$MODE" = gate ]; then
  [ -n "$NODE" ] && note "gate: ignoring node '$NODE' (the gate checks the machine, not a node)"
else
  if [ -z "$NODE" ]; then
    printf '%s: %s needs a node name\n' "$PROG" "$MODE" >&2
    usage
    exit "$E_USAGE"
  fi

  case $NODE in
    *[!A-Za-z0-9_-]*|[-_]*)
      printf '%s: node name %s must match [A-Za-z0-9][A-Za-z0-9_-]*\n' "$PROG" "$NODE" >&2
      exit "$E_USAGE"
      ;;
  esac
fi

case $MODE in
  install|upgrade) cmd_deploy ;;
  verify) cmd_verify ;;
  recon) cmd_recon ;;
  gate) run_gate ;;
esac
exit $?
