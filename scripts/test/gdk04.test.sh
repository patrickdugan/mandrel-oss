#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/../../research/gdk04"
PYTHONPATH=../gdk03 PYTHONDONTWRITEBYTECODE=1 PYTHONWARNINGS=error::ResourceWarning python3 -m unittest -v test_bridge
