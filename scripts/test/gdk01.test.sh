#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
node research/gdk01/gym.mjs self-test
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT
node research/gdk01/gym.mjs prepare routing-1 "$tmp/trial"
if node research/gdk01/gym.mjs verify routing-1 "$tmp/trial/workspace"; then
  echo "unexpected pass before edit" >&2
  exit 1
fi
node --input-type=module -e 'import {writeFileSync} from "node:fs"; import {getFixture} from "./research/gdk01/core.mjs"; writeFileSync(process.argv[1],JSON.stringify(getFixture("routing-1").after))' "$tmp/trial/workspace/config.json"
node research/gdk01/gym.mjs verify routing-1 "$tmp/trial/workspace"
ln -s "$tmp/trial/workspace/config.json" "$tmp/trial/workspace/extra"
if node research/gdk01/gym.mjs verify routing-1 "$tmp/trial/workspace"; then
  echo "unexpected pass with extra file" >&2
  exit 1
fi
printf '[]\n' > "$tmp/empty.json"
set +e
node research/gdk01/gym.mjs grade "$tmp/empty.json" > "$tmp/grade.json"
status=$?
set -e
test "$status" -eq 2
node --input-type=module -e 'import {readFileSync} from "node:fs"; const r=JSON.parse(readFileSync(process.argv[1],"utf8")); if(r.missing.length!==128||r.verdict!=="COMPLETE_OR_AUDIT_RECEIPTS")process.exit(1)' "$tmp/grade.json"
