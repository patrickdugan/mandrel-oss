# Mandrel + Goose Dev Kit (GDK)

This directory packages native **Goose Dev Kit (GDK / `aaif-goose/goose` / `oi-kit`)** integration for Mandrel:

1. **Direct Streamable HTTP MCP Extension** — connects Goose directly to Mandrel's `/mcp` gateway endpoint without a separate bridge process.
2. **Validated Goose Recipes** (`goose/recipes/`) — portable YAML workflows for interactive sessions, punch planning, unattended workers, and independent critics.
3. **Goose Harness in `mandrel-loop`** — `loop/` defaults to `harness: "goose"`, executing planner, worker, and critic lanes via `goose run -i - --no-session --output-format json` with `GOOSE_MODE=auto`, allow-listed child environments, and `metadata.cost_usd` cost accounting.
4. **Repository Hints** (`.goosehints`) — project conventions loaded automatically by Goose in this repository.

---

## 1. Connect Goose to Mandrel MCP

### Quick install

**Linux / macOS:**
```bash
export MANDREL_URL=http://localhost:8080
./goose/install-goose-extension.sh
```

**Windows (PowerShell):**
```powershell
.\goose\install-goose-extension.ps1 -MandrelUrl http://localhost:8080
```

Or copy the snippet from [goose-extension.yaml](goose-extension.yaml) into your Goose `config.yaml`.

### One-off CLI session with Mandrel MCP

```bash
goose run --with-streamable-http-extension http://localhost:8080/mcp \
  -t "Call discover({action:'catalog'}) and summarize the active Mandrel project"
```

---

## 2. Run `mandrel-loop` with the Goose Dev Kit Harness

`mandrel-loop` defaults to `harness: "goose"`. Copy [loop/mandrel-loop.config.goose.example.json](../loop/mandrel-loop.config.goose.example.json) to `mandrel-loop.config.json`:

```json
{
  "harness": "goose",
  "goose": {
    "provider": "openai",
    "workerProvider": "openai",
    "criticProvider": "anthropic",
    "mode": "auto",
    "builtins": ["developer"],
    "noProfile": true,
    "mcpExtension": false
  },
  "mandrel": { "url": "http://localhost:8080", "project": "my-project" },
  "repos": {
    "my-repo": { "path": "./my-repo", "gate": "bash scripts/oss-gate.sh" }
  },
  "models": { "worker": "gpt-5.4", "critic": "claude-opus-4-1" },
  "merge": { "mode": "pr" }
}
```

Then run:
```bash
export MANDREL_TOKEN="<your-mandrel-token>"
export OPENAI_API_KEY="<your-worker-key>"
export ANTHROPIC_API_KEY="<your-critic-key>"
mandrel-loop doctor
mandrel-loop once
```

Override the Goose binary path (e.g. a sandbox wrapper or custom `oi-kit` build) with `MANDREL_LOOP_GOOSE_BIN`.
Set `"harness": "claude"` in `mandrel-loop.config.json` to switch back to Claude Code CLI.

---

## 3. Goose Recipes

Validate all recipes with the Goose CLI:

```bash
goose recipe validate goose/recipes/mandrel-session.yaml
goose recipe validate goose/recipes/mandrel-planner.yaml
goose recipe validate goose/recipes/mandrel-worker.yaml
goose recipe validate goose/recipes/mandrel-critic.yaml
```

Run an interactive Mandrel-backed Goose session:
```bash
goose run --recipe goose/recipes/mandrel-session.yaml --params project=my-project
```
