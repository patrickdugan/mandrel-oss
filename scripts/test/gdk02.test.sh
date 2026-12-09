#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../.."
node research/gdk02/replay.mjs
