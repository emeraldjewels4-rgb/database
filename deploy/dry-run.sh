#!/bin/bash
# deploy/dry-run.sh — replay deploy/DEPOSIT.md against a throwaway deposit
#
# Copies this checkout to a temporary directory, lays down what the checklist
# deposits (one connector triple per node, the script and doc files, and
# deploy/secrets.env from the example), then runs the checks the checklist
# names and the four deploy commands.
#
# Covers steps 1, 5, 7, 9, 10 and 15 of DEPOSIT.md. Step 14's staging guards
# are not replayed: they need a commit, and nothing here writes to this
# checkout.
#
# Exit: 0 every check passed, 1 a check failed, 2 the harness could not run,
#       64 usage. NODE=<name> builds the deposit for another node; KEEP=1
#       keeps the temporary tree and prints its path.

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
NODE=${NODE:-dryrun}

for tool in git tar python3; do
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

# ---------------------------------------------------------------- deposit

mkdir -p deploy/connectors scripts/cron scripts/logrotate

# The checklist names one triple per node. Files left from an earlier layout
# do not match those names and would also break the step 5 count.
rm -f deploy/connectors/source-mariadb.json \
      deploy/connectors/sink-mutable.json \
      deploy/connectors/sink-ledger.json

printf '{"name":"source-mariadb-%s","origin_node":"%s"}\n' "$NODE" "$NODE" \
  > "deploy/connectors/source-mariadb-$NODE.json"
printf '{"name":"sink-%s-mutable"}\n' "$NODE" > "deploy/connectors/sink-$NODE-mutable.json"
printf '{"name":"sink-%s-ledger"}\n' "$NODE" > "deploy/connectors/sink-$NODE-ledger.json"

printf '# Database options\ncreate / user / grant / ingest / refresh / verify commands\n' \
  > deploy/DATABASE-OPTIONS.md

printf 'import sys\nsys.exit(0)\n' > scripts/recon_check.py

LOG=$WORK/recon.log
cat > scripts/cron/recon-wrapper.sh <<EOF
#!/bin/sh
set -u
here=\$(cd "\$(dirname "\$0")" && pwd)
. "\$here/../../deploy/secrets.env"
[ "\${RECON_SCHEDULE_MINS:-0}" -gt 0 ] || exit 4
python3 "\$here/../recon_check.py" >> "$LOG" 2>&1
EOF
chmod +x scripts/cron/recon-wrapper.sh

printf '%s {\n  weekly\n  rotate 4\n  missingok\n  su %s %s\n}\n' \
  "$LOG" "$(id -un)" "$(id -gn)" > scripts/logrotate/recon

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

nodes=$(ls deploy/connectors/*-*.json 2>/dev/null | wc -l)
check "step 5: connector count for one node" 3 "$nodes"

# ---------------------------------------------------------------- step 7

deploy/deploy recon NODE="$NODE" >"$WORK/recon-direct.log" 2>&1
check "step 7: recon passes recon_check.py's code through" 0 $?

# ---------------------------------------------------------------- step 9

test -x scripts/cron/recon-wrapper.sh
check "step 9: test -x scripts/cron/recon-wrapper.sh" 0 $?

python3 scripts/recon_check.py >/dev/null 2>&1
alone=$?
wrapped_err=$( cd / && "$WORK/scripts/cron/recon-wrapper.sh" 2>&1 >/dev/null )
wrapped=$?
check "step 9: wrapper run from / returns recon's code" "$alone" "$wrapped"
case $wrapped_err in
  *secrets*) fail "step 9: wrapper could not read deploy/secrets.env from /" ;;
  *) pass "step 9: wrapper reads deploy/secrets.env without the cwd" ;;
esac

if grep -qE '\|[[:space:]]*(tee|cat)' scripts/cron/recon-wrapper.sh; then
  fail "step 9: wrapper pipes recon through tee/cat without pipefail"
else
  pass "step 9: wrapper logs by redirection, not through a pipe"
fi

# ---------------------------------------------------------------- step 10

wrapper_log=$(grep -oE '/[^" ]*\.log' scripts/cron/recon-wrapper.sh | head -n 1)
rotate_log=$(grep -oE '^/[^ ]*\.log' scripts/logrotate/recon | head -n 1)
check "step 10: logrotate path matches the wrapper's log path" "$wrapper_log" "$rotate_log"

# ---------------------------------------------------------------- step 15

for target in install upgrade verify; do
  deploy/deploy "$target" NODE="$NODE" >"$WORK/$target.log" 2>&1
  check "step 15: $target" 4 $?
done
deploy/deploy recon NODE="$NODE" >"$WORK/recon.log" 2>&1
check "step 15: recon" 0 $?

# ---------------------------------------------------------------- result

if [ "$fails" -eq 0 ]; then
  printf '\nall checks passed: install/upgrade/verify/recon = 4/4/4/0\n'
else
  printf '\n%d check(s) failed\n' "$fails" >&2
  printf 'logs from the last run are in %s\n' "$WORK" >&2
  KEEP=1
fi
[ "${KEEP:-0}" = 1 ] && printf 'scratch tree kept at %s\n' "$WORK"
[ "$fails" -eq 0 ] && exit 0
exit 1
