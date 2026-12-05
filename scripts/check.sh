#!/usr/bin/env bash
# Maintainability gate: everything that must pass before a code commit counts.
# Runs the unit tests with the Hermes venv, then the same plugin validation
# catalog CI runs. No network sends.
set -euo pipefail
cd "$(dirname "$0")/.."   # repo root, not scripts/

PLUGIN_DIR="$PWD"
HERMES_CHECKOUT="${HERMES_CHECKOUT:-$HOME/.hermes/hermes-agent}"

echo "== unit tests =="
# Keep the plugin root off sys.path: its tools.py must not shadow Hermes's
# tools package. Discovery adds only the plugin tests directory.
(cd "$HERMES_CHECKOUT" && PYTHONPATH="$HERMES_CHECKOUT" "$HERMES_CHECKOUT/venv/bin/python" -m unittest discover -s "$PLUGIN_DIR/tests")

echo "== plugin validation (catalog CI equivalent) =="
hermes plugins validate "$PLUGIN_DIR" --install-deps

echo "== gate: PASS =="
