#!/usr/bin/env bash
# Offline dry run of GBS Playbook 10 // Sven: Multi-Agent Voice Conference Bridge.
# No network, no audio devices, no tokens, nothing published. Writes only into a temporary folder.
set -uo pipefail
cd "$(dirname "$0")/.."
WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
BRIDGE="python3 scripts/voice_bridge.py"
SESSION=examples/session_zero_cost.json
STATUS=0

expect() {  # expect <expected-exit> <label> <cmd...>
  local want="$1" label="$2"; shift 2
  "$@" > "$WORK/out.txt" 2>&1
  local got=$?
  if [ "$got" = "$want" ]; then
    echo "  ok   $label (exit $got)"
  else
    echo "  FAIL $label (exit $got, expected $want)"; cat "$WORK/out.txt"; STATUS=1
  fi
}

has_action() {  # has_action <report.json> <ACTION> <label>
  if python3 -c 'import json,sys; r=json.load(open(sys.argv[1])); sys.exit(0 if any(t["action"]==sys.argv[2] for t in r["trace"]) else 1)' "$1" "$2"; then
    echo "  ok   $3"
  else
    echo "  FAIL $3 (no $2 in trace)"; STATUS=1
  fi
}

field_is() {  # field_is <report.json> <dotted.path> <expected> <label>
  local got
  got="$(python3 -c 'import json,sys
r=json.load(open(sys.argv[1]))
for k in sys.argv[2].split("."): r=r[k]
print(json.dumps(r) if not isinstance(r,str) else r)' "$1" "$2")"
  if [ "$got" = "$3" ]; then echo "  ok   $4 ($2=$got)"; else echo "  FAIL $4 ($2=$got, expected $3)"; STATUS=1; fi
}

echo "== 1. init + validate"
expect 0 "init writes a starter session" $BRIDGE init "$WORK/session.json"
expect 0 "starter session validates" $BRIDGE validate "$WORK/session.json"
expect 2 "init refuses to overwrite without --force" $BRIDGE init "$WORK/session.json"
expect 0 "bundled zero-cost session + conference events validate" $BRIDGE validate "$SESSION" --events examples/events_conference.json
expect 0 "list-participants shows the shared room" $BRIDGE list-participants "$SESSION"
python3 - "$WORK/bad.json" <<'PY'
import json, sys
s = json.load(open("examples/session_zero_cost.json"))
s["participants"] = [p for p in s["participants"] if p["role"] != "human"]
json.dump(s, open(sys.argv[1], "w"))
PY
expect 1 "session without a human participant is rejected" $BRIDGE validate "$WORK/bad.json"

echo
echo "== 2. simulate: multi-agent conference on the \$0.00 local backend"
expect 0 "conference simulation completes" $BRIDGE simulate "$SESSION" examples/events_conference.json --output "$WORK/conf.json"
has_action "$WORK/conf.json" PARTICIPANT_JOINED "Dual-Sieve Verifier joins mid-call"
has_action "$WORK/conf.json" ARBITRATION "simultaneous agent cues are arbitrated"
has_action "$WORK/conf.json" FAIRNESS_DEFERRAL "anti-monopoly fairness defers a repeat speaker"
has_action "$WORK/conf.json" INTERRUPTED_BY_HUMAN "human hard barge-in cancels an agent mid-sentence"
has_action "$WORK/conf.json" PARTICIPANT_LEFT "an agent leaves the shared room"
field_is "$WORK/conf.json" status COMPLETED "conference status"
field_is "$WORK/conf.json" spend.total_cost_usd 0.0 "zero-cost run stays at \$0.00"
field_is "$WORK/conf.json" stats.human_barge_ins 1 "one human barge-in recorded"

echo
echo "== 3. spend gate: hosted paid backend fails closed at the \$0.00 default"
expect 1 "paid backend blocked without --allow-paid" $BRIDGE simulate "$SESSION" examples/events_over_budget.json --backend hosted_voice_api --output "$WORK/blocked.json"
field_is "$WORK/blocked.json" status BLOCKED_SPEND_GATE "blocked status"
field_is "$WORK/blocked.json" spend_block.reason PAID_BACKEND_NOT_ALLOWED "block reason"
field_is "$WORK/blocked.json" stats.agent_turns_granted 0 "no turn ran after the block"
expect 1 "paid backend opt-in still bounded by the \$0.00 ceiling" $BRIDGE simulate "$SESSION" examples/events_over_budget.json --backend hosted_voice_api --allow-paid
expect 0 "explicit --allow-paid --max-cost 1.00 permits the paid run" $BRIDGE simulate "$SESSION" examples/events_over_budget.json --backend hosted_voice_api --allow-paid --max-cost 1.00 --output "$WORK/paid.json"
field_is "$WORK/paid.json" status COMPLETED "paid opt-in status"

echo
echo "== 4. receipts are deterministic and detect tampering"
$BRIDGE simulate "$SESSION" examples/events_conference.json --output "$WORK/conf2.json" > /dev/null
if cmp -s "$WORK/conf.json" "$WORK/conf2.json"; then echo "  ok   two runs produce byte-identical reports"; else echo "  FAIL reports differ"; STATUS=1; fi
expect 0 "conference receipt verifies" $BRIDGE verify-receipt "$WORK/conf.json"
expect 0 "blocked-run receipt verifies" $BRIDGE verify-receipt "$WORK/blocked.json"
python3 - "$WORK/conf.json" <<'PY'
import json, sys
p = sys.argv[1]
r = json.load(open(p))
for t in r["trace"]:
    if t["action"] == "INTERRUPTED_BY_HUMAN":
        t["action"] = "TURN_COMPLETED"
        break
json.dump(r, open(p, "w"), indent=2, sort_keys=True)
PY
expect 1 "tampered trace fails receipt check" $BRIDGE verify-receipt "$WORK/conf.json"

echo
echo "== 5. examples match their generator"
mkdir -p "$WORK/regen"
python3 examples/make_examples.py "$WORK/regen" > /dev/null
for f in session_zero_cost.json events_conference.json events_over_budget.json; do
  if cmp -s "examples/$f" "$WORK/regen/$f"; then echo "  ok   $f matches generator"; else echo "  FAIL $f differs from generator"; STATUS=1; fi
done

echo
if [ "$STATUS" = 0 ]; then
  echo "Dry run complete: shared room join/leave, simultaneous cue arbitration, fairness, human hard barge-in, fail-closed spend gate, receipts verified, tampering detected."
else
  echo "Dry run FAILED."
fi
exit "$STATUS"
