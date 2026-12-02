#!/usr/bin/env bash
# Exercise the Python CLI with simulated compositor and streaming processes.
set -euo pipefail
repo=$(cd -- "$(dirname -- "$0")/.." && pwd)
cd "$repo"
exec env TAPTOP_TEST_PYTHON=1 ./tests/test-m0.sh
