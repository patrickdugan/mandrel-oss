# GDK-05: live claim infrastructure acceptance

Starting commit: `add794a1acd283862fa8c891af1e63cb37a9fb5f`.

GDK-05 is the live gate for GDK-04. It does not start a model provider or
require cloud credits. The real Express application, flat HTTP tool handler,
PostgreSQL claim transactions and audit table are used together with actual
Python GDK-04 calls. Embedding generation alone is stubbed, as in the existing
HTTP contract tests. This is a disposable local staging test, not a deployed
tenant or a Goose extension test.

## Host requirements and execution

Use a trusted isolated Linux checkout (or WSL), Node 22, Python 3, local
PostgreSQL with the extensions required by the existing provisioner,
and its documented local database administrator configuration. Review
AGENTS.md and the provisioner before running. Do not use a shared production
PostgreSQL server. Install the pinned dependencies with npm ci in mcp-server
if absent, and run type-check and lint there.

From the repository root:

```bash
bash research/gdk05/run-live.sh --run "$(mktemp -u /tmp/gdk05-report.XXXXXXXX)"
```

Supply a new private absolute report directory. The runner allocates a unique
owned ci_gdk05 database, disables the unrelated database sweep, uses the
repository provisioner, enables claims and actor enforcement, and records the
exit code after ownership-checked cleanup. It uses a loopback-only Express
listener, a fresh in-memory credential, and a private pipe for the Python
claim tokens. No forced claim or cleanup override. The test refuses to
create fixtures unless the database name and ownership stamp both match.
The runner relies on the provisioner's trusted local admin configuration.
Do not source arbitrary environment files or run on a machine with
production credentials. Keep all private logs outside the checkout.

The cloud qualification ran Node 22.23.5 with PostgreSQL 17.12 in the
following disposable image. For a cloud host with Docker and without
`psql`, this wrapper uses the container's client for the repository
provisioner's administrative calls. Node connects over a random port
published only to host loopback. The container sees the checkout on a
read-only mount so the provisioner can pass the extensions SQL to `psql`.
Run from the checkout root with Node 22 and the pinned dependencies on disk.

```bash
(
  set -euo pipefail
  umask 077
  runner=$(mktemp -d /tmp/gdk05-docker.XXXXXXXX)
  container="mandrel-$(basename "$runner")"
  trap 'docker rm -f "$container" >/dev/null 2>&1 || true; rm -rf -- "$runner"' EXIT
  image='pgvector/pgvector@sha256:5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061'
  export POSTGRES_PASSWORD=$(python3 -c 'import secrets; print(secrets.token_hex(24))')
  docker run --rm -d --name "$container" -e POSTGRES_PASSWORD \
    -e POSTGRES_HOST_AUTH_METHOD=scram-sha-256 -p 127.0.0.1::5432 \
    --mount "type=bind,src=$PWD,dst=$PWD,readonly" "$image" >/dev/null
  unset POSTGRES_PASSWORD
  timeout 40 bash -c 'until docker exec "$1" pg_isready -h 127.0.0.1 -U postgres; do sleep 1; done' _ "$container"
  port=$(docker port "$container" 5432/tcp)
  printf '%s\n' "$container" > "$runner/container"
  cat > "$runner/psql" <<'SH'
#!/usr/bin/env bash
set -euo pipefail
exec docker exec -i "$(cat "$(dirname "$0")/container")" psql -X -U postgres "$@"
SH
  chmod 700 "$runner/psql"
  PATH="$runner:$PATH" TEST_DB_PORT="${port##*:}" PG_SUPERCMD=env \
    bash research/gdk05/run-live.sh --run "$(mktemp -u /tmp/gdk05-report.XXXXXXXX)"
)
```

On Linux where PID 1 does not reap orphaned children, run the command under
`tini -s -- bash research/gdk05/run-live.sh --run <new-report-dir>` with the
same database configuration. The cloud run used Tini 0.19.0 amd64, verified
against SHA-256 `93dcc18adc78c65a028a84799ecf8ad40c936fdfc5f2a57b1acda5a8117fa82c`.
The stress harness requires the whole process group to disappear after
SIGKILL. The subreaper lets the existing check observe that disappearance.

## Acceptance

All of the following must pass with independent database observations:

* Missing or incorrect bearer and missing actor are refused without changing
  the task version.
* Conflicting project binding cannot acquire the other synthetic task.
* Eight independent Python claim subprocesses produce one winner and seven
  refused calls, with exactly one winning database audit event.
* Renewal and a claim-fenced receipt persist, and ordinary task reads do
  not reveal the server claim token.
* After controlled SQL expiry, a new claim replaces the old one. Stale
  renew, receipt update and release are refused with unchanged task state.
* The replacement records a second receipt and releases its claim. The
  audit counts substantiate both winners and rejected operations.
* Both existing database claim contract and multiprocess stress suites
  complete in separate test invocations.

SQL expiry is deliberate fixture manipulation. The upstream stress suite
covers wall-clock expiry and worker death. The eight Python processes
race real HTTP requests but have no synchronized arrival barrier; the
upstream stress suite supplies stronger barrier-based race evidence.

Do not interpret a skipped test as a pass. The new test is opt-in with
GDK05_LIVE=1, and the runner requires its explicit GDK05_RECEIPT line.
The receipt prints only aggregate event counts and check names. Review
all logs for credentials, claim IDs, database connection strings and
personal or internal data before sharing. Publish the safe receipt,
exit-code, commit, test counts and scrubbed stress summaries only.
If a phase fails, keep private logs, report the actual failure and
do not advance the gate. Run the canonical OSS gate separately.

## Historical starting result

Live PostgreSQL and actual Mandrel observations: zero. PostgreSQL tools
and Docker/Goose were absent locally, dependency network resolution
failed and no full checkout/dependency tree was available. The runner
correctly exited 2 on missing psql. Local GDK-03/04 replay passed 23
tests. The Python probe passed five subprocess checks using the GDK-04
HTTP contract fixture; TypeScript syntax, Python compilation and shell
syntax checks passed. Full TypeScript semantic checking, lint and real
server execution of the new contract are pending. This is an executable
handoff, with no inference, cloud deployment or production security claim.

## Cloud qualification

The initial live attempt reached real PostgreSQL and failed its actor check.
An authenticated `task_update` with no actor returned HTTP 200 and changed the
task version. The actor gate previously covered the three session-creation
actions. With `MANDREL_SESSION_REQUIRE_ACTOR=true`, the transport now also
requires an actor on task updates and the claim lifecycle. The rerun passed
its live HTTP contract and verified both owners against SQL audit rows.
The completed runner also passed all 61 claim contract tests and all 11
multiprocess stress tests. The barrier race recorded one winner in each of
20 rounds with 12 independent processes. A killed worker's lease expired in
a wall-clock test, and the old claim was refused on all four paths exercised.
An independent PostgreSQL catalog query found zero leftovers across eight
provisioned databases and their roles.
See [the sanitized HTTP receipt](receipts/live-http.json) and
[the claim stress receipts](receipts/claim-stress.json).
