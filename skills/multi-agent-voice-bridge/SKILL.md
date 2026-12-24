---
name: multi-agent-voice-bridge
description: GBS Playbook 10 // Sven. Model and verify a multi-agent voice conference layer where one human and N AI agents share one session, every turn is broadcast to all joined agents, simultaneous agent cue intents are arbitrated by priority, relevance, and anti-monopoly fairness, human speech hard-barges in on agent turns, and a $0.00-default spend gate fails closed on unapproved paid voice backends. Uses scripts/voice_bridge.py.
license: MIT
---

# Multi-Agent Voice Conference Bridge (GBS Playbook 10 // Sven)

Use this skill when a task involves several agents on one live voice call, agents talking over each other, adding or removing an agent mid-call, barge-in behavior, or the cost of hosted voice backends.

## Components

- **ConferenceRoom**: one shared session with exactly one human and N agents. Agents join and leave mid-call; there are no 1:1 transfers.
- **CueBus**: broadcasts each human utterance and agent turn to every joined agent with a speaker tag, logical tick, and rolling transcript context. Agents respond with cue intents (`raise_hand`, priority, relevance, confidence, interjection type, estimated duration).
- **FloorController**: deterministic arbitration, human hard barge-in, fairness, optional brief overlap, and the spend gate.

## How to operate it

1. `python3 scripts/voice_bridge.py init session.json` writes a starter manifest.
2. `python3 scripts/voice_bridge.py validate session.json --events events.json` checks the room, participants, floor rules, and spend ceiling.
3. `python3 scripts/voice_bridge.py simulate session.json events.json --output report.json` runs the deterministic simulation and writes the trace plus SHA-256 receipt.
4. `python3 scripts/voice_bridge.py verify-receipt report.json` checks the receipt and catches tampering.
5. `bash examples/dry_run.sh` runs the offline end-to-end check.

## Rules

- Human hard barge-in is mandatory: human speech cancels active agent turns (`INTERRUPTED_BY_HUMAN`) and yields the floor to the human.
- Simultaneous cues are ranked by priority + relevance + confidence, minus fairness penalties (cooldown and monopoly window). Ties break by priority, then agent id.
- Without `allow_brief_overlap`, losing cues are queued and sequenced. With it, only short interjections may overlap, never above `max_simultaneous_speakers`.
- Default spend is $0.00 on the local open-weight backend. A hosted paid backend needs explicit `--allow-paid` and stays bounded by `--max-cost`; otherwise the run ends `BLOCKED_SPEND_GATE`.
- Never put credentials in session files, events, reports, or code; use environment variables for any future live backend.
- Report results from the generated trace and receipt. Do not claim real audio, STT/TTS, or network rooms were exercised: this tool models the control plane offline.
- Receipts hash logical ticks only, never wall-clock time or local paths.

## Text Hot-Join Multiplexer (v1.1)

Use `scripts/text_multiplex.py` when a task is about adding another bot to an already-running 1:1 text thread (mid-thread hot-join), addressing several bots from one text line, or handing a scoped context snapshot to a newly joined specialist.

1. `python3 scripts/text_multiplex.py parse "@Sven @DualSieve <message>" --thread thread.json` parses `@bot` targets, `+join @Bot[:role]` and `-leave @Bot` directives, and the message (put `--` before a line starting with `-leave`).
2. `python3 scripts/text_multiplex.py hot-join thread.json --bot DualSieve --role verifier [--window N]` prints the scoped context snapshot with `context_snapshot_sha256`.
3. `python3 scripts/text_multiplex.py verify-snapshot snapshot.json --thread thread.json` fails closed if the snapshot is tampered or a required invariant is missing.
4. `python3 scripts/text_multiplex.py simulate thread.json events.json --output report.json` runs the deterministic simulation: hot-join, parallel fan-out, arbitration, spend gate, receipt.
5. `python3 scripts/text_multiplex.py verify-receipt report.json` checks the receipt and re-verifies every embedded snapshot.

Text hot-join rules:

- A hot-join hands the incoming bot a read-only snapshot (`thread_id`, `turn_range`, `summary_facts`, `locked_invariants`, `context_snapshot_sha256`). It never edits the primary bot's skills or harness; the report records `skills_fingerprints.unchanged`.
- The primary bot of the 1:1 thread cannot be removed with `-leave`, and the human cannot be joined as a bot.
- Multi-target lines fan out in parallel; replies are ordered by priority + relevance + confidence minus fairness penalties, ties by priority then bot id.
- Same $0.00 default spend gate: paid backends need `--allow-paid` and stay bounded by `--max-cost`.
- This is an offline reference model; it does not modify the host app's address bar.
