#!/bin/sh
# test-pi-math.sh — pin the behaviour that cost the 2026-11-27 cycle (task #529).
#
# A Laya timeout used to kill the whole run, and every rerun repaid ~9 s per paper. The pins:
#   1. a failing/hanging layaq leaves those papers *unscored*, never "no", and never aborts;
#   2. a scored paper is never re-scored (score cache), so a rerun costs no forward pass;
#   3. the control guard distinguishes "classifier down" (exit 1) from "budget spent" (exit 0).
# Runs against stubs and fixtures only: no network, no model, ~5 s.
set -eu
cd "$(dirname "$0")/.."
ROOT=$PWD
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
export PI_MATH_CACHE="$TMP/scores"
export PI_MATH_LAYA_TIMEOUT=2
export PI_MATH_CHUNK=2
export PI_MATH_BUDGET=60

# --- stub layaq: ok | fail | hang ; counts invocations -------------------------------
cat > "$TMP/layaq" <<'EOF'
#!/bin/sh
n=$(cat "$STUB_COUNT" 2>/dev/null || echo 0); echo $((n + 1)) > "$STUB_COUNT"
case "$STUB_MODE" in
  fail) exit 3 ;;
  hang) sleep 30; exit 0 ;;
esac
# ok: one answer per input line, echoing the answer shape pi-math parses
python3 - "$2" <<'PY'
import json, sys
for line in open(sys.argv[1]):
    if line.strip():
        print(json.dumps({"answers": {"resolves": {"noul": 0.9}}}))
PY
EOF
chmod +x "$TMP/layaq"
export LAYA="$TMP/layaq" STUB_COUNT="$TMP/count"

fail() { echo "FAIL: $*" >&2; exit 1; }

# --- 1. a hanging layaq leaves items unscored and triage still exits 0 ---------------
: > "$STUB_COUNT"; export STUB_MODE=hang
out=$(python3 tools/pi-math.py triage cdc-control --fixture fixtures/control.json)
echo "$out" | grep -q "unscored" || fail "hang: no unscored verdict printed"
echo "$out" | grep -q "candidate" && fail "hang: invented a candidate from no answer"

# --- 2. a cache hit survives a broken layaq (no second forward pass) -----------------
: > "$STUB_COUNT"; export STUB_MODE=ok
python3 tools/pi-math.py triage cdc-control --fixture fixtures/control.json >/dev/null
first=$(cat "$STUB_COUNT")
[ "$first" -ge 1 ] || fail "cache: stub never ran on the cold pass"
export STUB_MODE=fail
out=$(python3 tools/pi-math.py triage cdc-control --fixture fixtures/control.json)
[ "$(cat "$STUB_COUNT")" = "$first" ] || fail "cache: rescored papers that were already scored"
echo "$out" | grep -q "unscored" && fail "cache: warm pass produced unscored rows"

# --- 3. guard semantics: classifier down = exit 1; budget spent = exit 0 ------------
mkdir -p "$TMP/repo/problems" "$TMP/repo/attempts" "$TMP/repo/cache" "$TMP/repo/fixtures"
cp problems/queue.jsonl "$TMP/repo/problems/"
cp cache/*.json "$TMP/repo/cache/" 2>/dev/null || true
cp fixtures/control.json "$TMP/repo/fixtures/"
export PI_MATH_ROOT="$TMP/repo" PI_MATH_CACHE="$TMP/cyc"
: > "$STUB_COUNT"; export STUB_MODE=hang
set +e
out=$(python3 tools/pi-math.py cycle --max 1 --offline 2>&1); rc=$?
set -e
echo "$out" | grep -q "GUARD UNSCORED" || fail "guard: a dead classifier did not raise GUARD UNSCORED"
[ "$rc" = 1 ] || fail "guard: dead classifier exited $rc, expected 1"

: > "$STUB_COUNT"; export STUB_MODE=ok
set +e
out=$(python3 tools/pi-math.py cycle --max 1 --offline --budget 0 2>&1); rc=$?
set -e
echo "$out" | grep -q "GUARD NOT RUN" || fail "guard: budget deferral not reported"
[ "$rc" = 0 ] || fail "guard: budget deferral exited $rc, expected 0"

echo "PASS: timeouts degrade to unscored, scores are cached, the guard says which failure it saw"
