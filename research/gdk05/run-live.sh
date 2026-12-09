#!/usr/bin/env bash
# Explicit operator-run live gate. No provider calls and no shared database changes.
set -euo pipefail
umask 077
cd "$(dirname "$0")/../.."
if [[ ${1:-} != --run || $# != 2 ]]; then
  echo 'usage: bash research/gdk05/run-live.sh --run NEW_ABSOLUTE_REPORT_DIR' >&2
  exit 2
fi
report=$2
[[ $report == /* && ! -e $report ]] || { echo 'report directory must be new and absolute' >&2; exit 2; }
for tool in psql node python3 git timeout; do
  command -v "$tool" >/dev/null || { echo "missing prerequisite: $tool" >&2; exit 2; }
done
[[ -x mcp-server/node_modules/.bin/vitest && -x mcp-server/node_modules/.bin/tsx ]] || { echo 'install pinned mcp-server dependencies first' >&2; exit 2; }
[[ ${TEST_DB_HOST:-localhost} == localhost || ${TEST_DB_HOST:-localhost} == 127.0.0.1 ]] || { echo 'local disposable Postgres only' >&2; exit 2; }
mkdir -m 700 -- "$report"
export TEST_DB_HOST=127.0.0.1 TEST_DB_SWEEP=0
nonce=$(python3 -c 'import secrets; print(secrets.token_hex(10))')
export GDK05_DATABASE="ci_gdk05_$nonce" TEST_DB_OWNER="gdk05-$nonce"
export TEST_DB_PASS=$(python3 -c 'import secrets; print(secrets.token_hex(24))')
cleanup() {
  rc=$?
  trap - EXIT
  if ! bash scripts/provision-test-db.sh "$GDK05_DATABASE" --drop >"$report/cleanup.private.log" 2>&1; then
    echo 'disposable DB cleanup failed; inspect private receipt' >&2
    rc=1
  fi
  printf '%s\n' "$rc" >"$report/exit-code.txt"
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
# The provisioner may print credentials. Never tee or publish these logs.
bash scripts/provision-test-db.sh "$GDK05_DATABASE" >"$report/provision.private.log" 2>&1
assignments=$(bash scripts/provision-test-db.sh "$GDK05_DATABASE" --print-env 2>>"$report/provision.private.log")
eval "$assignments"
unset assignments
[[ $DATABASE_NAME == "$GDK05_DATABASE" && $DATABASE_HOST == 127.0.0.1 ]] || { echo 'database binding mismatch' >&2; exit 1; }
export GDK05_LIVE=1 MANDREL_TASK_CLAIM_ENABLED=true MANDREL_SESSION_REQUIRE_ACTOR=true MANDREL_BELIEF_ENABLED=false
export MANDREL_CLAIM_STRESS_REPORT="$report/stress.private.jsonl"
git rev-parse HEAD >"$report/commit.txt"
(cd mcp-server && timeout 300 node_modules/.bin/vitest run src/tests/gdk05Live.contract.test.ts) >"$report/live.private.log" 2>&1
grep '^GDK05_RECEIPT ' "$report/live.private.log" >"$report/live-receipt.txt"
# Run each upstream contract in a separate process against the owned DB.
(cd mcp-server && timeout 900 node_modules/.bin/vitest run src/tests/taskAtomicClaim.contract.test.ts) >"$report/claim-contract.private.log" 2>&1
(cd mcp-server && timeout 1800 node_modules/.bin/vitest run src/tests/taskAtomicClaimStress.contract.test.ts) >"$report/stress.private.log" 2>&1
printf 'live adapter and upstream claim suites passed\n' >"$report/result.txt"
