# GDK-06 disposable Goose qualification

The controller uses real Mandrel task claims and a private SQLite checkpoint
ledger. Workers get a short-lived credential for a text-only inference
service and receive task and recovery packets over Docker stdin. They have
no Mandrel bearer, database access, checkout, Git credential or publishing
tool. The controller independently verifies candidate bytes, records Mandrel
receipt digests and checks the resulting claims and receipt by SQL.

Each trial asks the first Goose worker to evaluate a synthetic observation.
The controller verifies the decision and refutation, reads the checkpoint back
through a separate SQLite connection and kills the worker container. A
replacement with fresh scratch and a fresh claim receives the stored decision,
refutation and remaining token budget. The controller checks the replacement's
response against the independently verified checkpoint and a new observation.
The Goose CLI handles one headless step per packet. At the checkpoint boundary
the CLI step has returned and the worker supervisor is still running inside
the container. The controller kills that supervisor and confirms that the
container stopped and was removed.

The broker formats and tokenizes the prompt in the pinned local model server
before admission. It reserves the exact input tokens plus an output ceiling in
the durable ledger, submits those token IDs with caching disabled, and settles
against the server's measured usage before replying. Uncertain requests keep
their reservation. The runner checks that the old broker credential is denied
by the replacement and that no worker publication route exists.

## Reproduce

Use a trusted Linux host with Docker, Node 22, Python 3 and local, disposable
PostgreSQL with the required extensions. Configure the repository provisioner
as described in AGENTS.md. The pinned model blob is public and must be readable
by the image user. Keep private receipts outside the checkout.

```sh
(cd mcp-server && npm ci)
docker --host=unix:///var/run/docker.sock build -t mandrel-gdk06-goose:1.62.0 research/gdk06
docker --host=unix:///var/run/docker.sock pull \
  ghcr.io/ggml-org/llama.cpp@sha256:86d567c6939f23ead1d4383aca5f31fea923c82b65df462f6a929cc71b6b5861
model_dir="$(mktemp -d)"
oras blob fetch --output "$model_dir/model.gguf" \
  docker.io/ai/qwen3@sha256:ebfd42b196c529c3b692c549585e62cc6e817b5a5aff8375b3724cdfbafa651a
chmod 0644 "$model_dir/model.gguf"
bash research/gdk05/run-live.sh --run "$(mktemp -u /tmp/gdk05-report.XXXXXXXX)"
bash research/gdk06/run-live.sh --run "$(mktemp -u /tmp/gdk06-report.XXXXXXXX)" "$model_dir/model.gguf"
PYTHONPATH=research/gdk03 PYTHONDONTWRITEBYTECODE=1 \
  python3 research/gdk06/restart_probe.py
```

The registered GDK-02 benchmark additionally requires direct Goose MCP
authorization evidence, matched native durable session storage, and live
fault schedules. The synthetic GDK-06 trials measure recovery of a verified
packet in a fresh worker.

## Native Goose MCP authorization probe

Use the same pinned Goose image and Node dependencies. Pull the public
PostgreSQL image once before running the probe.

```sh
docker --host=unix:///var/run/docker.sock pull \
  pgvector/pgvector@sha256:5b07d56d9dff59b4dcfa6bb385f1870c9c4a2f30389bab4444e8d361e0739061
bash research/gdk06/run-mcp-probe.sh --run "$(mktemp -u /tmp/gdk06-mcp.XXXXXXXX)"
```

The runner creates a loopback-only PostgreSQL container. It uses the
repository's provisioner for migrations and cleanup. Actual Goose tool
calls run in an isolated container with a local scripted provider to make
the authorization cases repeatable. Keep private logs and transport
transcripts out of Git.

## Luna portability

`GooseRuntime` implements creation, scoped dispatch, evidence retrieval,
termination confirmation and replacement. `LunaRuntime` reports each as
blocked because the selected environment provides no documented Luna
lifecycle or worker control interface. Codex task attachments do not expose
Luna lifecycle, isolation, scoped tools or inference accounting.
