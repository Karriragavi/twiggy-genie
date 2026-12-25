#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
port="${TEST_PORT:-8000}"
tmp="$(mktemp -d)"
export TWIGGY_DB="$tmp/test.db" TWIGGY_EVAL_ENABLED=true TWIGGY_PUBLIC_URL="http://localhost:$port" TWIGGY_INTERNAL_URL="http://127.0.0.1:$port" TEST_BASE="http://127.0.0.1:$port"
unset LLM_API_KEY LLM_MODEL LLM_BASE_URL
export TWIGGY_LOCAL_LLM_ENABLED=false
python -m uvicorn twiggy.main:app --host 127.0.0.1 --port "$port" >"$tmp/server.log" 2>&1 &
pid=$!
cleanup(){ kill "$pid" 2>/dev/null || true; rm -rf "$tmp"; }
trap cleanup EXIT
for _ in $(seq 1 50); do
  if curl --noproxy '*' -fsS "$TEST_BASE/health" >/dev/null 2>&1; then break; fi
  sleep .2
done
python tests/test_intent.py
python tests/test_voice.py
python tests/test_integration.py
python tests/test_bonus.py
python scripts/eval.py --base "$TEST_BASE"
