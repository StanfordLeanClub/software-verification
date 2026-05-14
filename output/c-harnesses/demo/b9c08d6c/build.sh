#!/usr/bin/env bash
# Compile the demo function as:
#   (a) a shared library libgcd.so for ctypes / fuzztest production use
#   (b) a JSON-IPC runner binary gcd_runner for the subprocess oracle
#
# Run from anywhere; resolves paths relative to this script's location.
set -euo pipefail

HERE="$(cd "$(dirname "$0")" && pwd)"
REPO_ROOT="$(cd "$HERE/../../../.." && pwd)"
SRC_GCD="$REPO_ROOT/inputs/c-targets/demo/gcd.c"
SRC_RUNNER="$HERE/gcd_runner_main.c"

gcc -O0 -g -Wall -Wextra -shared -fPIC "$SRC_GCD" -o "$HERE/libgcd.so"
gcc -O0 -g -Wall -Wextra "$SRC_GCD" "$SRC_RUNNER" -o "$HERE/gcd_runner"
echo "Built: $HERE/libgcd.so"
echo "Built: $HERE/gcd_runner"
