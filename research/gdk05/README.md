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

## Current result

Live PostgreSQL and actual Mandrel observations: zero. PostgreSQL tools
and Docker/Goose were absent locally, dependency network resolution
failed and no full checkout/dependency tree was available. The runner
correctly exited 2 on missing psql. Local GDK-03/04 replay passed 23
tests. The Python probe passed five subprocess checks using the GDK-04
HTTP contract fixture; TypeScript syntax, Python compilation and shell
syntax checks passed. Full TypeScript semantic checking, lint and real
server execution of the new contract are pending. This is an executable
handoff, with no inference, cloud deployment or production security claim.
