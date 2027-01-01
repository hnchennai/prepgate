#!/bin/sh
# Writes the readiness fixtures of the web tests with the real engine (slice 4b). Synthetic
# data only: the generator's clean_small_utf8.csv tape, all three use cases.
#   defaults/  Inspect, then Apply on the defaults.
#   reviewed/  the same, with loanAccountNumber confirmed as the loan id and kept with a
#              reason, as a person would in the review, so every credit gate is met.
# Each folder gets the engine's scores.json, columns.json and findings.json, byte for byte.
# Run from anywhere: sh web/tests/fixtures/readiness/make.sh
set -eu
HERE=$(cd "$(dirname "$0")" && pwd)
REPO=$(cd "$HERE/../../../.." && pwd)
WORK=$(mktemp -d)
trap 'rm -rf "$WORK"' EXIT
# A made-up workspace key, the one the engine tests use. Never a real one.
export PREPGATE_WORKSPACE_KEY_WS_FIXTURE=8f3a1c5e7b9d2046a1c3e5f708192a3b4c5d6e7f8091a2b3c4d5e6f70f1e2d3c
(cd "$REPO/synth" && uv run prepgate-synth build --set ci --out "$WORK/ci" >/dev/null)
TAPE="$WORK/ci/clean_small_utf8.csv"
run() {
  out="$WORK/$1"
  shift
  (cd "$REPO/engine" && uv run prepgate-engine run --input "$TAPE" --out "$out" --config ../config \
    --phase inspect --workspace ws-fixture --as-of 2026-10-31 --outcome convertedFlag \
    --outcome-meaning converted --use-case credit_model --use-case rag_llm \
    --use-case collections_bot >/dev/null 2>&1)
  if [ "$#" -gt 0 ]; then
    python3 -c "
import json, sys
path = sys.argv[1]
columns = json.load(open(path))
columns['loanAccountNumber'].update(role='loan_id', masking_action='keep', action_source='user', keep_reason='Synthetic loan numbers, reviewed')
json.dump(columns, open(sys.argv[2], 'w'))
" "$out/columns.json" "$WORK/reviewed-columns.json"
    extra="--columns $WORK/reviewed-columns.json"
  else
    extra=""
  fi
  # shellcheck disable=SC2086
  (cd "$REPO/engine" && uv run prepgate-engine run --input "$TAPE" --out "$out" --config ../config \
    --phase apply --workspace ws-fixture --raw-retention keep $extra >/dev/null 2>&1)
}
run defaults
run reviewed edit
for name in defaults reviewed; do
  mkdir -p "$HERE/$name"
  for file in scores.json columns.json findings.json; do cp "$WORK/$name/$file" "$HERE/$name/$file"; done
done
echo "wrote $HERE/defaults and $HERE/reviewed"
