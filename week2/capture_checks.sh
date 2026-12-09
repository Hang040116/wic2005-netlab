#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")"

python_bin=../.venv/bin/python
if [[ ! -x "$python_bin" ]]; then
  echo "Python environment missing: $python_bin" >&2
  exit 1
fi

: > evidence/check.txt
if "$python_bin" build_topo.py bad.yaml > evidence/check.txt 2>&1; then
  echo "Expected rejection, but bad.yaml was accepted" >&2
  exit 1
fi
grep -q '^PROBLEM:' evidence/check.txt || { echo "build_topo.py failed without a validation problem" >&2; cat evidence/check.txt >&2; exit 1; }
echo 'Week 2 negative check captured and verified'
