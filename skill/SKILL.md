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
