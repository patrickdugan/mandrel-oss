#!/usr/bin/env bash
# Local disposable PostgreSQL and CPU inference only.
set -euo pipefail
umask 077
cd "$(dirname "$0")/../.."

if [[ $# != 3 || $1 != --run ]]; then
  echo 'usage: bash research/gdk06/run-live.sh --run NEW_ABSOLUTE_REPORT_DIR ABSOLUTE_GGUF' >&2
  exit 2
fi
report=$2
weights=$3
[[ $report == /* && ! -e $report && $weights == /* && -f $weights ]] || exit 2
[[ ${TEST_DB_HOST:-127.0.0.1} == 127.0.0.1 || ${TEST_DB_HOST:-localhost} == localhost ]] || exit 2
[[ -x mcp-server/node_modules/.bin/tsx ]] || exit 2
mkdir -m 700 -- "$report"
printf '%s  %s\n' ebfd42b196c529c3b692c549585e62cc6e817b5a5aff8375b3724cdfbafa651a "$weights" \
  | sha256sum -c - >"$report/model-check.private.log" 2>&1

git rev-parse HEAD >"$report/commit.txt"
nonce=$(python3 -c 'import secrets; print(secrets.token_hex(10))')
export TEST_DB_HOST=127.0.0.1 TEST_DB_SWEEP=0
export GDK06_DATABASE="ci_gdk06_$nonce" TEST_DB_OWNER="gdk06-$nonce"
export TEST_DB_PASS=$(python3 -c 'import secrets; print(secrets.token_hex(24))')
model="mandrel-gdk06-model-$nonce"
docker_cmd=(env -u DOCKER_HOST -u DOCKER_CONTEXT -u DOCKER_TLS -u DOCKER_TLS_VERIFY
  -u DOCKER_CERT_PATH docker --host=unix:///var/run/docker.sock)
cleanup() {
  rc=$?
  trap - EXIT
  if "${docker_cmd[@]}" inspect "$model" >/dev/null 2>&1; then
    "${docker_cmd[@]}" logs "$model" >"$report/model.private.log" 2>&1 || true
    "${docker_cmd[@]}" rm -f "$model" >"$report/model-cleanup.private.log" 2>&1 || rc=1
  fi
  if ! bash scripts/provision-test-db.sh "$GDK06_DATABASE" --drop >"$report/db-cleanup.private.log" 2>&1; then
    rc=1
  fi
  printf '%s\n' "$rc" >"$report/exit-code.txt"
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

bash scripts/provision-test-db.sh "$GDK06_DATABASE" >"$report/provision.private.log" 2>&1
assignments=$(bash scripts/provision-test-db.sh "$GDK06_DATABASE" --print-env 2>>"$report/provision.private.log")
eval "$assignments"
unset assignments
[[ $DATABASE_NAME == "$GDK06_DATABASE" && $DATABASE_HOST == 127.0.0.1 ]] || exit 1

"${docker_cmd[@]}" run --pull=never -d --name "$model" --read-only --cap-drop ALL \
  --security-opt no-new-privileges --pids-limit 96 --memory 4g --cpus 3 \
  -p 127.0.0.1::8080 --mount "type=bind,src=$weights,dst=/model.gguf,readonly" \
  ghcr.io/ggml-org/llama.cpp@sha256:86d567c6939f23ead1d4383aca5f31fea923c82b65df462f6a929cc71b6b5861 \
  --model /model.gguf --alias gdk06-qwen3 --host 0.0.0.0 --port 8080 --ctx-size 8192 \
  --parallel 1 --threads 3 --n-gpu-layers 0 --no-webui --no-warmup --no-context-shift \
  >"$report/model-launch.private.log" 2>&1
binding=$("${docker_cmd[@]}" port "$model" 8080/tcp)
[[ $binding =~ ^127\.0\.0\.1:[0-9]+$ ]] || exit 1
model_base="http://$binding"
ready=false
for _ in {1..60}; do
  if curl --noproxy 127.0.0.1 -fsS --max-time 1 "$model_base/health" >>"$report/model-health.private.log" 2>&1; then
    ready=true
    break
  fi
  [[ $("${docker_cmd[@]}" inspect --format '{{.State.Running}}' "$model") == true ]] || break
  sleep 1
done
[[ $ready == true ]] || exit 1

(cd mcp-server && env -i PATH="$PATH" LANG=C.UTF-8 \
  DATABASE_NAME="$DATABASE_NAME" DATABASE_USER="$DATABASE_USER" DATABASE_PASSWORD="$DATABASE_PASSWORD" \
  DATABASE_HOST="$DATABASE_HOST" DATABASE_PORT="$DATABASE_PORT" TEST_DB_OWNER="$TEST_DB_OWNER" \
  GDK06_DATABASE="$GDK06_DATABASE" MCP_AUTH_TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(32))')" \
  MCP_BRIDGE_AUTH_ENABLED=true MANDREL_TASK_CLAIM_ENABLED=true MANDREL_SESSION_REQUIRE_ACTOR=true \
  MANDREL_BELIEF_ENABLED=false \
  node_modules/.bin/tsx scripts/gdk06-staging.ts "$report" "$model_base") >"$report/staging.private.log" 2>&1
