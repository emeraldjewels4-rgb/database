#!/bin/bash
# deploy/dry-run.sh — replay deploy/DEPOSIT.md against this repository
#
# Copies this checkout to a temporary directory, writes deploy/secrets.env from
# the example, then runs the checks DEPOSIT.md names against the deposit as it
# stands here — no stub files and no invented connector names — plus the four
# deploy commands from step 15.
#
# Covers steps 1, 5, 9, 10 and 15. Step 14's staging guards need a commit and
# are not replayed; nothing here writes to this checkout. install and upgrade
# are checked against the pre-deploy gate's own code, since a gate that fails
# stops them with that code and one that passes or did not run leaves them at
# 4 (checks that cannot run are skipped and named, not failed). recon is
# checked against its own code too: 3 while scripts/recon_check.py is missing,
# and verify against the worst of that and its NOT RUN checks.
#
# Exit: 0 every check passed,
#       1 a check failed, 2 the harness could not run, 64 usage.
#       NODE=<name> runs the four commands for another node; KEEP=1 keeps the
#       temporary tree and prints its path.

set -u

usage() {
  sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'
  exit 64
}

case ${1:-} in
  -h | --help) usage ;;
  '') ;;
  *) printf 'usage: %s [-h]\n' "$0" >&2; exit 64 ;;
esac

ROOT=$(cd "$(dirname "$0")/.." && pwd) || exit 2
NODE=${NODE:-linux}

for tool in git tar; do
  command -v "$tool" >/dev/null 2>&1 || {
    printf 'HARNESS ERROR: %s is not installed\n' "$tool" >&2
    exit 2
  }
done

WORK=$(mktemp -d "${TMPDIR:-/tmp}/deposit-dry-run.XXXXXX") || {
  printf 'HARNESS ERROR: cannot create a temporary directory\n' >&2
  exit 2
}
cleanup() { [ "${KEEP:-0}" = 1 ] || rm -rf "$WORK"; }
trap cleanup EXIT

fails=0
pass() { printf 'PASS  %s\n' "$1"; }
fail() { printf 'FAIL  %s\n' "$1"; fails=$((fails + 1)); }
check() { # label expected actual
  if [ "$2" = "$3" ]; then
    pass "$1 -> $3"
  else
    fail "$1 -> got '$3', want '$2'"
  fi
}

tar --exclude=./.git --exclude=./node_modules --exclude=./deploy/secrets.env \
  -cf - -C "$ROOT" . | tar -xf - -C "$WORK" || {
  printf 'HARNESS ERROR: cannot copy %s to %s\n' "$ROOT" "$WORK" >&2
  exit 2
}

cd "$WORK" || exit 2
git init -q
git add -A

# ---------------------------------------------------------------- step 1

cp deploy/secrets.env.example deploy/secrets.env
check "step 1: cp deploy/secrets.env.example exits 0" 0 $?
sed -i -E '/^[A-Z_]+=/ s/=.*/=placeholder/' deploy/secrets.env
sed -i 's/^RECON_SCHEDULE_MINS=placeholder/RECON_SCHEDULE_MINS=15/' deploy/secrets.env

out=$(git check-ignore -v deploy/secrets.env)
check "step 1: git check-ignore exits 0" 0 $?
case $out in
  *.gitignore:*deploy/secrets.env) pass "step 1: ignore rule matches ($out)" ;;
  *) fail "step 1: ignore rule does not name deploy/secrets.env (got '$out')" ;;
esac
check "step 1: git status --porcelain prints nothing" "" \
  "$(git status --porcelain -- deploy/secrets.env)"

# ---------------------------------------------------------------- step 5

count=$(ls deploy/connectors/*.json 2>/dev/null | wc -l)
check "step 5: connector count is a whole number of triples" 0 "$((count % 3))"
if [ "$count" -ge 3 ]; then
  pass "step 5: connector count is $count (3 per node set)"
else
  fail "step 5: connector count is $count, want at least 3"
fi

# ---------------------------------------------------------------- step 9

test -x scripts/recon-wrapper.sh
check "step 9: test -x scripts/recon-wrapper.sh" 0 $?

RECON_CONFIG="$WORK/no-such-config" RECON_LOG="$WORK/recon.log" \
  scripts/recon-wrapper.sh >/dev/null 2>&1
check "step 9: wrapper fails closed (2) without its config" 2 $?

if grep -qE '\|[[:space:]]*(tee|cat)' scripts/recon-wrapper.sh; then
  fail "step 9: wrapper pipes the check through tee/cat"
else
  pass "step 9: wrapper passes the check's code, not a logger's"
fi

# ---------------------------------------------------------------- step 10

wrapper_log=$(sed -n 's/.*RECON_LOG:-\([^}]*\)}.*/\1/p' scripts/recon-wrapper.sh | head -n 1)
rotate_log=$(grep -oE '^/[^ ]*\.log' deploy/logrotate.d/recon-wrapper | head -n 1)
check "step 10: logrotate path matches the wrapper's log path" "$wrapper_log" "$rotate_log"

if grep -qE '^[0-9*].*root [^ ]*recon-wrapper\.sh' deploy/cron.d/recon-wrapper; then
  pass "step 10: cron entry calls the wrapper as root"
else
  fail "step 10: cron entry does not run the wrapper as root"
fi
if grep -qE 'create 0640 root adm' deploy/logrotate.d/recon-wrapper; then
  pass "step 10: rotated log is recreated as root, the cron user"
else
  fail "step 10: logrotate does not recreate the log as the cron user"
fi

# ---------------------------------------------------------------- step 15

deploy/deploy gate NODE="$NODE" >"$WORK/gate.log" 2>&1
gate_rc=$?
pass "step 15: gate reports $gate_rc"
case $gate_rc in
  0|4) expected_deploy=4 ;; # nothing failed, so install reaches its NOT RUN steps
  *) expected_deploy=$gate_rc ;; # the gate's code stops the deploy
esac

for target in install upgrade; do
  deploy/deploy "$target" NODE="$NODE" >"$WORK/$target.log" 2>&1
  check "step 15: $target (gate $gate_rc)" "$expected_deploy" $?
done
# recon: 3 when the checker is not in the tree, otherwise its own code.
if [ -f scripts/recon_check.py ]; then
  python3 scripts/recon_check.py >"$WORK/recon-check.log" 2>&1
  recon_rc=$?
  case $recon_rc in
    0|1|2|3|4) ;;
    *) recon_rc=2 ;;
  esac
else
  recon_rc=3
fi
# verify folds recon's code in; every other check is NOT RUN (4).
case $recon_rc in
  0|4) expected_verify=4 ;;
  *) expected_verify=$recon_rc ;;
esac

deploy/deploy recon NODE="$NODE" >"$WORK/recon.log" 2>&1
check "step 15: recon" "$recon_rc" $?
deploy/deploy verify NODE="$NODE" >"$WORK/verify.log" 2>&1
check "step 15: verify (recon $recon_rc)" "$expected_verify" $?

# ---------------------------------------------------------------- result

if [ "$fails" -eq 0 ]; then
  printf '\nall checks passed: gate %s, install/upgrade %s, verify %s, recon %s\n' \
    "$gate_rc" "$expected_deploy" "$expected_verify" "$recon_rc"
else
  printf '\n%d check(s) failed\n' "$fails" >&2
  KEEP=1
fi
[ "${KEEP:-0}" = 1 ] && printf 'scratch tree kept at %s\n' "$WORK"
[ "$fails" -eq 0 ] && exit 0
exit 1
