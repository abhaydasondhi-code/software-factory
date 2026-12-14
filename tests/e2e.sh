#!/usr/bin/env bash
# End-to-end test of the factory's mechanics against the scripted mock model.
# It checks: plan, build, the standards gate catching a secret, the fix loop, commits,
# a change request arriving during the watch phase, review, and the report.
set -euo pipefail
export FACTORY_NO_NOTIFY=1   # no desktop pop-ups from tests
HERE="$(cd "$(dirname "$0")/.." && pwd)"
WORK="$(mktemp -d)"
PORT=18765
FLOOR_PORT=18766
trap 'kill $MOCK $FLOOR 2>/dev/null || true; rm -rf "$WORK"' EXIT

python3 "$HERE/tests/mock/mock_llm.py" $PORT & MOCK=$!
python3 "$HERE/tests/mock/floor_mock.py" $FLOOR_PORT "$WORK/floor.jsonl" & FLOOR=$!

mkdir -p "$WORK/repo" && cd "$WORK/repo"
git init -q && git config user.email factory@example.com && git config user.name factory
cat > calc.py <<'EOF'
def add(a, b):
    return a + b
EOF
cat > test_calc.py <<'EOF'
import unittest

import calc


class TestCalc(unittest.TestCase):
    def test_add(self):
        self.assertEqual(calc.add(2, 3), 5)


if __name__ == "__main__":
    unittest.main()
EOF
git add -A && git commit -qm init
# a remote, like the GitHub repo on the day: the factory must push its work to the default branch
git init -q --bare "$WORK/origin.git" && git remote add origin "$WORK/origin.git"
git push -q origin HEAD && git remote set-head origin -a >/dev/null
echo "Add subtract to calc, and a config loader for Potato login settings." > "$WORK/REQ.md"

cat > "$WORK/config.json" <<EOF
{ "llm": { "base_url": "http://127.0.0.1:$PORT/v1", "models": {"default": ["mock"]}, "retries": 1 },
  "commands": { "test": "python3 -m unittest -q" },
  "floor": { "url": "http://127.0.0.1:$FLOOR_PORT", "token": "test", "interval_s": 3 },
  "watch_until": "45s", "watch_interval_s": 2, "hard_stop": "15m", "question_timeout_s": 4 }
EOF

sleep 0.5
python3 "$HERE/run.py" run --repo "$WORK/repo" --req "$WORK/REQ.md" --config "$WORK/config.json" > "$WORK/out.log" 2>&1 & RUN=$!
# drop the change request once the first review has finished
for i in $(seq 1 40); do grep -q reviewed "$WORK/out.log" && break; sleep 0.5; done
printf "Also add multiply(a, b) to calc.\n" > "$WORK/repo/CHANGE_REQUEST.md"
wait $RUN
cat "$WORK/out.log"

echo; echo "=== assertions"
fail=0
check() { if eval "$2"; then echo "PASS $1"; else echo "FAIL $1"; fail=1; fi; }
check "subtract implemented"      "grep -q 'def subtract' calc.py"
check "multiply implemented (CR)" "grep -q 'def multiply' calc.py"
check "secret removed by fix loop" "! grep -q abcdef1234567890 config.py"
check "standards gate caught it"  "grep -q SEC-001 .factory/log.jsonl || grep -q '\"SEC-001' .factory/state.json"
check "tests pass"                "python3 -m unittest -q 2>/dev/null"
check "one commit per task"       "[ \$(git log --oneline | grep -c 'factory(') -eq 3 ]"
check "report committed"          "git show --stat HEAD | grep -q FACTORY.md"
check "CR in report"              "grep -q 'CR1' FACTORY.md"
check "pushed to the remote"      "[ \"\$(git rev-parse HEAD)\" = \"\$(git --git-dir=$WORK/origin.git rev-parse HEAD)\" ]"
check "worked on the default branch" "[ \"\$(git rev-parse --abbrev-ref HEAD)\" = \"\$(git --git-dir=$WORK/origin.git symbolic-ref --short HEAD)\" ]"
check "fresh clone check passed"  "grep -q 'all steps pass' FACTORY.md"
check "CR file counted as human"  "grep -q '| Human interventions | 1 |' FACTORY.md"
check "FACTORY.md has the 4 sections" "grep -q '## 1. How the factory works' FACTORY.md && grep -q '## 3. How it tested its own work' FACTORY.md && grep -q '## 4. Decisions it made' FACTORY.md && grep -q '## 5. Where it got stuck' FACTORY.md"
check "factory-logs/ committed"   "git ls-files factory-logs | grep -q log.jsonl"
check "live log: model calls start and stream" "grep -q 'llm_start' $WORK/out.log && grep -q 'reply_chars' $WORK/out.log"
check "streamed replies were applied (no empty replies)" "! grep -q 'empty reply' $WORK/out.log"
check "prompts saved per call"    "[ \$(git ls-files factory-logs/prompts | grep -c '.md') -ge 5 ] && grep -q '## User prompt' \$(git ls-files factory-logs/prompts | head -1)"
check "browser stage (real app, real browser, fix and re-run)" "python3 $HERE/tests/browser_check_test.py > $WORK/browser.log 2>&1 || { cat $WORK/browser.log; false; }"
check "question asked, nobody answered: factory decided" "grep -q 'Asked Q1' FACTORY.md && grep -q 'decided by the factory' FACTORY.md"
check "answers added to the requirement" "grep -q 'Answers to the factory' .factory/state.json"
check "floor: waiting_on_human while asking" "grep -q 'waiting_on_human' $WORK/floor.jsonl"
check "questions: answer, timeout, re-analysis" "python3 $HERE/tests/questions_test.py > $WORK/questions.log 2>&1 || { cat $WORK/questions.log; false; }"
check "security: no secrets to project code or logs" "python3 $HERE/tests/security_test.py > $WORK/security.log 2>&1 || { cat $WORK/security.log; false; }"
check "README updated by the factory" "[ \$(git log --format=%s | grep -c 'factory: README') -ge 1 ] && grep -q 'potato_config' README.md && grep -qF 'README:** updated' FACTORY.md"
check "model calls: time limit per call and at the run's end" "python3 $HERE/tests/llm_timeout_test.py > $WORK/timeout.log 2>&1 || { cat $WORK/timeout.log; false; }"
check "setup repair: env files, allowlist, known fixes" "python3 $HERE/tests/setup_repair_test.py > $WORK/setup.log 2>&1 || { cat $WORK/setup.log; false; }"
check "guards: no deleting, scope, leftovers set aside" "python3 $HERE/tests/guards_test.py > $WORK/guards.log 2>&1 || { cat $WORK/guards.log; false; }"
check "provider limits: fallback at once, wait when asked" "python3 $HERE/tests/llm_limits_test.py > $WORK/limits.log 2>&1 || { cat $WORK/limits.log; false; }"
check "Sunset rules found in every package layout" "python3 $HERE/tests/sunset_rules_test.py > $WORK/sunset.log 2>&1 || { cat $WORK/sunset.log; false; }"
check "floor: stages sent"        "grep -q '\"type\": \"pipeline\"' $WORK/floor.jsonl"
check "floor: heartbeats sent"    "[ \$(grep -c '\"type\": \"heartbeat\"' $WORK/floor.jsonl) -ge 3 ]"
check "floor: done sent"          "grep -q '\"type\": \"done\"' $WORK/floor.jsonl"
check "floor: tokens reported"    "grep -q 'input_tokens' $WORK/floor.jsonl"
check "floor: no rejected message" "! grep -q '\"problems\": \\[\"' $WORK/floor.jsonl"
echo; git log --oneline; echo
cat FACTORY.md
exit $fail
