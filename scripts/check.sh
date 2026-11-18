#!/usr/bin/env bash
# Maintainability gate: everything that must pass before a code commit counts.
# Runs the unit tests with the Hermes venv, then the same plugin validation
# catalog CI runs. No network sends.
set -euo pipefail
cd "$(dirname "$0")/.."   # repo root, not scripts/

HERMES_CHECKOUT="${HERMES_CHECKOUT:-$HOME/.hermes/hermes-agent}"

echo "== unit tests =="
# Absolute -s/-t anchors the 'tests' package at this repo, so the hermes
# checkout on PYTHONPATH can't shadow it with its own tests/ suite.
PYTHONPATH="$HERMES_CHECKOUT" "$HERMES_CHECKOUT/venv/bin/python" -m unittest discover -s "$PWD/tests" -t "$PWD"

echo "== plugin validation (catalog CI equivalent) =="
hermes plugins validate "$(pwd)" --install-deps

echo "== gate: PASS =="
