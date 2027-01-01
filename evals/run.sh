#!/bin/sh
# Run a Promptfoo suite against the running gateway: evals/run.sh [security.yaml|factuality.yaml]
set -eu
cd "$(dirname "$0")/.."
key() { docker compose exec -T gateway python -m app.keys "$@"; }
EVAL_KEY=$(key eval)
EVAL_BROKE_KEY=$(key eval-broke --budget 0)
EVAL_CONFIG=${1:-security.yaml}
export EVAL_KEY EVAL_BROKE_KEY EVAL_CONFIG
docker compose --profile evals run --rm -T evals
