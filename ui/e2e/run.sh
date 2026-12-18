#!/bin/sh
# Starts a throwaway simulator stack, runs the browser tests against it and removes it.
set -eu
cd "$(dirname "$0")/.."
export AIRBAND_PORT="${E2E_PORT:-18090}"
compose() { docker compose -p airband-e2e -f ../deploy/compose.yaml "$@"; }
trap 'compose down -v --remove-orphans >/dev/null 2>&1' EXIT
compose up -d --build --wait
export BASE_URL="http://127.0.0.1:$AIRBAND_PORT"
npx playwright test
