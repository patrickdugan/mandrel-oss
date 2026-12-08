#!/usr/bin/env bash
set -euo pipefail

# Registers Mandrel as a Streamable HTTP MCP extension in Goose config.yaml.
# Usage:
#   MANDREL_URL=http://localhost:8080 ./goose/install-goose-extension.sh

MANDREL_URL="${MANDREL_URL:-http://localhost:8080}"
MANDREL_ACTOR_ID="${MANDREL_ACTOR_ID:-goose}"
GOOSE_CONFIG="${GOOSE_CONFIG_DIR:-$HOME/.config/goose}/config.yaml"

# Normalize /mcp suffix
case "$MANDREL_URL" in
  */mcp) MCP_URI="$MANDREL_URL" ;;
  */)    MCP_URI="${MANDREL_URL}mcp" ;;
  *)     MCP_URI="${MANDREL_URL}/mcp" ;;
esac

mkdir -p "$(dirname "$GOOSE_CONFIG")"

if [ -f "$GOOSE_CONFIG" ] && grep -qE '^  mandrel:' "$GOOSE_CONFIG"; then
  echo "Mandrel extension is already present in $GOOSE_CONFIG"
  exit 0
fi

if [ ! -f "$GOOSE_CONFIG" ] || ! grep -qE '^extensions:' "$GOOSE_CONFIG"; then
  printf 'extensions:\n' >> "$GOOSE_CONFIG"
fi

cat >> "$GOOSE_CONFIG" <<YAML
  mandrel:
    enabled: true
    type: streamable_http
    name: mandrel
    display_name: Mandrel Memory Graph
    description: Persistent typed-edge knowledge graph, decisions, tasks, and story recall (Treewalker)
    uri: ${MCP_URI}
    timeout: 60
    headers:
      Authorization: "Bearer \${MANDREL_TOKEN}"
      X-Actor-ID: "${MANDREL_ACTOR_ID}"
    bundled: false
YAML

echo "Registered Mandrel MCP extension (${MCP_URI}) in ${GOOSE_CONFIG}"
echo "Export MANDREL_TOKEN before starting Goose, or run: goose session"
