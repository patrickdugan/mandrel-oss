#!/usr/bin/env bash
# Run the native Goose MCP authorization probe using a private PostgreSQL container.
set -euo pipefail
umask 077
cd "$(dirname "$0")/../.."

if [[ $# != 2 || $1 != --run ]]; then
  echo 'usage: bash research/gdk06/run-mcp-probe.sh --run NEW_ABSOLUTE_REPORT_DIR' >&2
  exit 2
fi
report=$2
[[ $report == /* && ! -e $report && $report != *,* && $PWD != *,* ]] || exit 2
[[ -x mcp-server/node_modules/.bin/tsx ]] || exit 2
mkdir -m 700 -- "$report"
git rev-parse HEAD >"$report/commit.txt"

nonce=$(python3 -c 'import secrets; print(secrets.token_hex(10))')
export TEST_DB_HOST=127.0.0.1 TEST_DB_SWEEP=0
export GDK06_DATABASE="ci_gdk06_$nonce" TEST_DB_OWNER="gdk06-$nonce"
export TEST_DB_PASS=$(python3 -c 'import secrets; print(secrets.token_hex(24))')
docker_cmd=(env -u DOCKER_HOST -u DOCKER_CONTEXT -u DOCKER_TLS -u DOCKER_TLS_VERIFY
  -u DOCKER_CERT_PATH docker --host=unix:///var/run/docker.sock)
db_tools=$(mktemp -d)
db_name="mandrel-gdk06-mcp-pg-$nonce"
db_container=
provisioned=false
cleanup() {
  rc=$?
  trap - EXIT
  if [[ $provisioned == true ]]; then
    bash scripts/provision-test-db.sh "$GDK06_DATABASE" --drop >"$report/db-cleanup.private.log" 2>&1 || rc=1
  fi
  if [[ -z $db_container ]] &&
     [[ $("${docker_cmd[@]}" inspect --format '{{index .Config.Labels "org.mandrel.gdk06.probe"}}' "$db_name" 2>/dev/null) == "$nonce" ]]; then
    db_container=$db_name
  fi
  if [[ -n $db_container ]]; then
    "${docker_cmd[@]}" rm -fv "$db_container" >"$report/container-cleanup.private.log" 2>&1 || rc=1
  fi
  rm -rf -- "$db_tools" || rc=1
  printf '%s\n' "$rc" >"$report/exit-code.txt"
  exit "$rc"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM

python3 -c 'import secrets; print(secrets.token_hex(24))' >"$db_tools/postgres-password"
# The rootless image user must be able to read the bind-mounted file. The parent
# directory is private and the file is removed with the disposable cluster.
chmod 0444 "$db_tools/postgres-password"
extensions="$PWD/mcp-server/database/init/00-extensions.sql"
db_container=$("${docker_cmd[@]}" create --pull=never --name "$db_name" --label "org.mandrel.gdk06.probe=$nonce" \
  -p 127.0.0.1::5432 -e POSTGRES_HOST_AUTH_METHOD=scram-sha-256 \
  -e POSTGRES_PASSWORD_FILE=/run/postgres-password \
  --mount "type=bind,src=$db_tools/postgres-password,dst=/run/postgres-password,readonly" \
  --mount "type=bind,src=$extensions,dst=$extensions,readonly" \
  pgvector/pgvector@sha256:5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061 \
  2>"$report/postgres-create.private.log")
"${docker_cmd[@]}" start "$db_container" >"$report/postgres-start.private.log" 2>&1
binding=$("${docker_cmd[@]}" port "$db_container" 5432/tcp)
[[ $binding =~ ^127\.0\.0\.1:[0-9]+$ ]] || exit 1
export TEST_DB_PORT="${binding##*:}"
ready=false
for _ in {1..45}; do
  if "${docker_cmd[@]}" exec "$db_container" pg_isready -h 127.0.0.1 -U postgres -d postgres \
      >>"$report/postgres-health.private.log" 2>&1; then
    ready=true
    break
  fi
  sleep 1
done
if [[ $ready != true ]]; then
  "${docker_cmd[@]}" logs "$db_container" >"$report/postgres.private.log" 2>&1
  exit 1
fi

printf '%s\n' "$db_container" >"$db_tools/container"
cat >"$db_tools/psql" <<'PSQL_WRAPPER'
#!/usr/bin/env bash
set -euo pipefail
container=$(cat "$(dirname "$0")/container")
# Carry psql arguments (including temporary role credentials) on stdin so
# Docker exec lifecycle diagnostics do not expose them as command arguments.
{
  printf '%s\0' "$#"
  if (( $# )); then printf '%s\0' "$@"; fi
  if [[ ! -t 0 ]]; then cat; fi
} | env -u DOCKER_HOST -u DOCKER_CONTEXT -u DOCKER_TLS -u DOCKER_TLS_VERIFY \
  -u DOCKER_CERT_PATH docker --host=unix:///var/run/docker.sock exec -i "$container" bash -c '
    set -euo pipefail
    IFS= read -r -d "" argc
    args=()
    for (( i=0; i<argc; i++ )); do
      IFS= read -r -d "" arg
      args+=("$arg")
    done
    exec psql -X -U postgres "${args[@]}"
  '
PSQL_WRAPPER
chmod 0700 "$db_tools/psql"
export PATH="$db_tools:$PATH" PG_SUPERCMD=env
provisioned=true
bash scripts/provision-test-db.sh "$GDK06_DATABASE" >"$report/provision.private.log" 2>&1
assignments=$(bash scripts/provision-test-db.sh "$GDK06_DATABASE" --print-env 2>>"$report/provision.private.log")
eval "$assignments"
unset assignments
[[ $DATABASE_NAME == "$GDK06_DATABASE" && $DATABASE_HOST == 127.0.0.1 && $DATABASE_PORT == "$TEST_DB_PORT" ]] || exit 1
psql -d "$GDK06_DATABASE" -Atc 'SHOW server_version_num' >"$report/postgres-version.txt"

(cd mcp-server && env -i PATH="$PATH" LANG=C.UTF-8 \
  DATABASE_NAME="$DATABASE_NAME" DATABASE_USER="$DATABASE_USER" DATABASE_PASSWORD="$DATABASE_PASSWORD" \
  DATABASE_HOST="$DATABASE_HOST" DATABASE_PORT="$DATABASE_PORT" TEST_DB_OWNER="$TEST_DB_OWNER" \
  GDK06_DATABASE="$GDK06_DATABASE" MCP_AUTH_TOKEN="$(python3 -c 'import secrets; print(secrets.token_hex(32))')" \
  MCP_ALLOWED_HOSTS=127.0.0.1,localhost MCP_BRIDGE_AUTH_ENABLED=true \
  MANDREL_TASK_CLAIM_ENABLED=true MANDREL_SESSION_REQUIRE_ACTOR=true MANDREL_BELIEF_ENABLED=false \
  node_modules/.bin/tsx scripts/gdk06-mcp-staging.ts "$report") >"$report/staging.private.log" 2>&1
