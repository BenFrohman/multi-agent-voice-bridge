# Multi-Agent Voice Conference Bridge

**GBS Playbook 10 // Sven**

A deterministic, offline reference model of a **conference layer** for live voice calls: one human and any number of AI agents share a single session, every turn is broadcast to every joined agent at the same time, agents raise lightweight cue intents instead of talking over each other, and a floor controller decides who speaks next. The human can always cut in.

Instead of transferring a call from one agent to the next, you add agents to the call.

- Zero external dependencies: Python 3.9+ standard library only.
- No audio devices, network calls, or paid APIs are touched. The bridge simulates the control plane (rooms, cues, floor, spend, receipts) so the policy can be tested and receipted before it is wired to a real audio room (for example WebRTC / LiveKit or a SIP mixer) and real STT/TTS backends.
- MIT licensed.

## Architecture

| Layer | Component | What it does |
| --- | --- | --- |
| 1 | `ConferenceRoom` | One shared session: the human plus N agents (for example `Sven`, `AgenTi_Cinema`, `Dual-Sieve Verifier`). Agents `join` and `leave` mid-call; `list-participants` shows the room. No 1:1 transfers. |
| 2 | `CueBus` | Broadcasts every human utterance and agent turn to all joined agents with a speaker tag (`human:benjamin`, `agent:sven`), a logical tick, and a rolling shared transcript window. Agents answer with simultaneous cue intents: `intent` (`raise_hand`), `priority` (0-10), `relevance`, `confidence`, `interjection_type` (`answer`, `fact_check`, `creative_note`, `blocker`), `estimated_ms`. |
| 3 | `FloorController` | Deterministic turn-taking, hard human barge-in, anti-monopoly fairness, optional brief tagged overlap, and the spend gate. |
| 4 | Receipts | Every simulation writes a JSON report with a SHA-256 receipt over canonical JSON. The hashed payload contains only logical ticks, never wall-clock time or local paths. |

### Floor-control policy

1. **Human hard barge-in.** Any human utterance while an agent is speaking immediately cancels that agent's turn (`INTERRUPTED_BY_HUMAN`), supersedes queued or pending agent cues (`CUES_SUPERSEDED`), and yields the floor to the human (`FLOOR_YIELDED_TO_HUMAN`). `floor_control.human_hard_barge_in` must be `true`; validation rejects a session that turns it off.
2. **Simultaneous cues.** Cue intents raised back to back are collected into one batch and arbitrated together (`ARBITRATION`). Each cue is scored as

   `score = w_priority * priority + w_relevance * relevance + w_confidence * confidence - fairness_penalty`

   with default weights `1.0 / 2.0 / 1.0 / 3.0`. Ties break by priority, then by agent id, so the result is reproducible.
3. **Anti-monopoly fairness.** An agent granted the floor within the last `cooldown_ticks` takes a penalty (`cooldown`), and an agent that already holds `max_turns_per_window` grants inside `fairness_window_ticks` takes a further penalty (`monopoly_window`). When fairness changes who would have won, the trace records `FAIRNESS_DEFERRAL`.
4. **Sequencing vs. overlap.** By default the winner gets the floor and the others are `QUEUED` and promoted in re-ranked order as turns complete (`agent_done`). With `allow_brief_overlap: true`, a short interjection (`estimated_ms <= brief_overlap_max_ms`) may speak alongside the current speaker as `BRIEF_OVERLAP_GRANTED`, never exceeding `max_simultaneous_speakers`.
5. **Spend gate ($0.00 default).** Each human utterance is costed as STT audio seconds and each agent turn as one LLM turn plus TTS audio seconds on the active backend. The default backend is `local_open_weight` at $0.00. A `hosted_paid` backend fails closed (`BLOCKED_SPEND_GATE`, reason `PAID_BACKEND_NOT_ALLOWED`) unless paid use is explicitly opted in, and any turn that would push the total over `spend.max_cost_usd` (default `0.0`) fails closed with `CEILING_EXCEEDED`. Nothing after the block runs.

## Quick start

```bash
bash examples/dry_run.sh
python3 -m unittest discover -s tests -v
```

The dry run is offline and finishes in a few seconds. It covers init/validate, the full conference simulation, the fail-closed spend gate, paid opt-in, receipt verification, tamper detection, and example regeneration.

## CLI

```bash
# Write a starter multi-agent conference session manifest
python3 scripts/voice_bridge.py init session.json

# Validate room config, participants, floor-control rules, and spend ceiling
python3 scripts/voice_bridge.py validate examples/session_zero_cost.json --events examples/events_conference.json

# List who is in the room
python3 scripts/voice_bridge.py list-participants examples/session_zero_cost.json

# Simulate the conference (default: $0.00 local open-weight backend)
python3 scripts/voice_bridge.py simulate examples/session_zero_cost.json examples/events_conference.json --output report.json

# Route to a hosted paid backend: blocked at the $0.00 default
python3 scripts/voice_bridge.py simulate examples/session_zero_cost.json examples/events_over_budget.json --backend hosted_voice_api

# Explicit paid opt-in, still bounded by a ceiling
python3 scripts/voice_bridge.py simulate examples/session_zero_cost.json examples/events_over_budget.json \
    --backend hosted_voice_api --allow-paid --max-cost 1.00

# Verify a report's SHA-256 receipt (detects tampering)
python3 scripts/voice_bridge.py verify-receipt report.json
```

### Exit codes

| Code | Meaning |
| --- | --- |
| 0 | Success: valid input, simulation `COMPLETED`, or receipt verified |
| 1 | Invalid manifest, simulation `BLOCKED_SPEND_GATE`, or receipt mismatch |
| 2 | Usage error: missing/unreadable file, invalid events, refused overwrite, unknown backend |

## Session manifest

```json
{
  "schema": "gbs.voice-bridge.session.v1",
  "session_id": "conference-zero-cost",
  "participants": [
    {"id": "benjamin", "display_name": "Benjamin", "role": "human"},
    {"id": "sven", "display_name": "Sven", "role": "agent"}
  ],
  "floor_control": {
    "human_hard_barge_in": true,
    "allow_brief_overlap": false,
    "max_simultaneous_speakers": 2,
    "cooldown_ticks": 6,
    "max_turns_per_window": 2,
    "fairness_window_ticks": 12,
    "brief_overlap_max_ms": 1500
  },
  "spend": {
    "max_cost_usd": 0.0,
    "allow_paid": false,
    "active_backend": "local_open_weight",
    "backends": {
      "local_open_weight": {"kind": "local_open_weight", "stt_usd_per_audio_second": 0.0,
                            "tts_usd_per_audio_second": 0.0, "llm_usd_per_turn": 0.0}
    }
  },
  "transcript_window": 8
}
```

Exactly one participant must have `role: "human"`. A `local_open_weight` backend must have zero costs.

## Events file

```json
{
  "schema": "gbs.voice-bridge.events.v1",
  "events": [
    {"type": "utterance", "speaker": "benjamin", "text": "Who wants to start?", "duration_ms": 3200},
    {"type": "cue", "agent": "sven", "priority": 6, "relevance": 0.9, "confidence": 0.9,
     "interjection_type": "answer", "estimated_ms": 4000, "text": "I'll start."},
    {"type": "join", "participant": {"id": "dual_sieve_verifier", "role": "agent"}},
    {"type": "agent_done", "agent": "sven"},
    {"type": "leave", "participant": "dual_sieve_verifier"},
    {"type": "list_participants"}
  ]
}
```

The position of each event is its logical tick. Consecutive `cue` events form one simultaneous batch.

## Examples

| File | Purpose |
| --- | --- |
| `examples/session_zero_cost.json` | Human + Sven + AgenTi_Cinema, $0.00 local backend |
| `examples/events_conference.json` | Mid-call join of Dual-Sieve Verifier, three simultaneous cue batches, human hard barge-in cancelling Sven mid-sentence, a fairness deferral, and a leave |
| `examples/events_over_budget.json` | A short call that is blocked when routed to the hosted paid backend at the $0.00 default |
| `examples/make_examples.py` | Regenerates the three JSON files; CI checks they match |
| `examples/dry_run.sh` | Offline end-to-end dry run |

## Tokens and secrets

The simulator needs no credentials. If you later connect a real audio room or a hosted STT/TTS provider, keep every key in environment variables (for example `VOICE_BACKEND_API_KEY`), never in session files, reports, or code, and keep paid backends behind `--allow-paid --max-cost <USD>`.

## Scope and honesty

This repository models and verifies the conference control plane deterministically. It does not capture microphones, run speech recognition or synthesis, or open network rooms. Real-time audio transport, streaming STT/TTS, and latency behavior are integration work on top of this policy layer. Adding a bot to a call inside a host voice app remains a feature of that app.

## Tests

`tests/test_voice_bridge.py` covers dynamic join/leave, cue-bus broadcasts and rolling context, simultaneous cue arbitration and tie-breaking, sequencing vs. brief overlap, anti-monopoly fairness, human hard barge-in, the spend gate (fail-closed, `--allow-paid`, ceiling), deterministic receipts, tamper detection, validation, CLI exit codes, and the dry run. CI runs it on `ubuntu-24.04` with Python 3.9 and 3.12 and fails on any skipped test.

## License

MIT. Copyright (c) 2026 Benjamin Stanley Frohman.
