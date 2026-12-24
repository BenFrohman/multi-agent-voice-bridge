#!/usr/bin/env python3
"""Regenerate the bundled example manifests for GBS Playbook 10 // Sven.

Usage: python3 examples/make_examples.py [output_dir]   (default: examples/)
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import voice_bridge as vb  # noqa: E402


def session():
    s = vb.starter_session()
    s["session_id"] = "conference-zero-cost"
    return s


def conference_events():
    return {
        "schema": vb.EVENTS_SCHEMA,
        "description": "Human + Sven + AgenTi_Cinema; Dual-Sieve Verifier joins mid-call; "
                       "simultaneous cues; human hard barge-in cancels an agent mid-sentence.",
        "events": [
            {"type": "list_participants"},
            {"type": "utterance", "speaker": "benjamin",
             "text": "Okay team, let's plan the next cut. Who wants to start?", "duration_ms": 3200},
            {"type": "cue", "agent": "sven", "intent": "raise_hand", "priority": 6, "relevance": 0.9,
             "confidence": 0.9, "interjection_type": "answer", "estimated_ms": 4000,
             "text": "I'd start with the preview pass so we lock pacing before any full render."},
            {"type": "cue", "agent": "agenti_cinema", "intent": "raise_hand", "priority": 5,
             "relevance": 0.8, "confidence": 0.85, "interjection_type": "creative_note",
             "estimated_ms": 3500,
             "text": "And I'd pitch the opening shot on the riverfront before the title card."},
            {"type": "agent_done", "agent": "sven"},
            {"type": "agent_done", "agent": "agenti_cinema"},
            {"type": "join", "participant": {"id": "dual_sieve_verifier",
                                             "display_name": "Dual-Sieve Verifier", "role": "agent"}},
            {"type": "list_participants"},
            {"type": "utterance", "speaker": "benjamin",
             "text": "Dual-Sieve just joined. Can someone check whether the shot list claims hold up?",
             "duration_ms": 3800},
            {"type": "cue", "agent": "sven", "intent": "raise_hand", "priority": 7, "relevance": 0.9,
             "confidence": 0.9, "interjection_type": "answer", "estimated_ms": 5000,
             "text": "Sure, I can walk through every shot and..."},
            {"type": "cue", "agent": "dual_sieve_verifier", "intent": "raise_hand", "priority": 5,
             "relevance": 0.95, "confidence": 0.9, "interjection_type": "fact_check",
             "estimated_ms": 3000,
             "text": "One claim in the shot list is still unverified; I'll flag it."},
            {"type": "cue", "agent": "agenti_cinema", "intent": "raise_hand", "priority": 4,
             "relevance": 0.6, "confidence": 0.7, "interjection_type": "creative_note",
             "estimated_ms": 3000, "text": "I have a note on the transition timing."},
            {"type": "utterance", "speaker": "benjamin",
             "text": "Hold on, before anyone answers, let me clarify what I meant.",
             "duration_ms": 2600},
            {"type": "utterance", "speaker": "benjamin",
             "text": "I only meant the three shots marked final. Go ahead.", "duration_ms": 2400},
            {"type": "cue", "agent": "dual_sieve_verifier", "intent": "raise_hand", "priority": 6,
             "relevance": 0.95, "confidence": 0.95, "interjection_type": "fact_check",
             "estimated_ms": 2800, "text": "Of the three final shots, all claims check out."},
            {"type": "cue", "agent": "sven", "intent": "raise_hand", "priority": 8, "relevance": 0.9,
             "confidence": 0.9, "interjection_type": "answer", "estimated_ms": 2500,
             "text": "Got it, I'll update the queue for those three."},
            {"type": "agent_done", "agent": "dual_sieve_verifier"},
            {"type": "agent_done", "agent": "sven"},
            {"type": "leave", "participant": "agenti_cinema"},
            {"type": "list_participants"},
        ],
    }


def over_budget_events():
    return {
        "schema": vb.EVENTS_SCHEMA,
        "description": "Same conference routed to a hosted paid voice backend; with the $0.00 "
                       "default ceiling the spend gate fails closed before the first paid turn.",
        "events": [
            {"type": "utterance", "speaker": "benjamin",
             "text": "Let's run this on the hosted voice API.", "duration_ms": 2500},
            {"type": "cue", "agent": "sven", "intent": "raise_hand", "priority": 5, "relevance": 0.8,
             "confidence": 0.8, "interjection_type": "answer", "estimated_ms": 3000,
             "text": "Ready when you are."},
        ],
    }


def main(argv):
    out = argv[1] if len(argv) > 1 else HERE
    os.makedirs(out, exist_ok=True)
    files = {
        "session_zero_cost.json": session(),
        "events_conference.json": conference_events(),
        "events_over_budget.json": over_budget_events(),
    }
    for name, obj in files.items():
        with open(os.path.join(out, name), "w", encoding="utf-8") as fh:
            fh.write(vb.pretty_json(obj))
    print("wrote %d example files" % len(files))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
