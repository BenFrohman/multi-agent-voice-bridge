#!/usr/bin/env python3
"""Write examples/text_hot_join_demo.json deterministically (stdlib only).

Usage: python3 examples/make_text_demo.py [output_dir]
"""
import json
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "scripts"))
import voice_bridge as vb  # noqa: E402
import text_multiplex as tm  # noqa: E402

SVEN_SKILLS = ["route-tasks", "draft-playbooks", "keep-thread-context"]

HISTORY = [
    ("benjamin", "Kicking off the repo scaffold for the new playbook. Keep it stdlib only."),
    ("sven", "Scaffold drafted: skill file, CLI, tests, CI. No third-party packages."),
    ("benjamin", "Decision: tokens stay in environment variables, never in code."),
    ("sven", "Locked that in. The CLI reads credentials only from the environment."),
    ("benjamin", "Fact: the first dry run passed on the local machine."),
    ("sven", "Good. Next I'll add the receipt check so reports are reproducible."),
    ("benjamin", "Add SHA-256 receipts to every report."),
    ("sven", "Receipts added over canonical JSON, logical ticks only."),
    ("benjamin", "Week two: let's write the paper draft from the passing build."),
    ("sven", "Paper draft outlined from the build logs and test output."),
    ("benjamin", "Todo: keep the README consistent with the repo."),
    ("sven", "README updated to match the CLI and the examples."),
    ("benjamin", "Fact: CI is green on Python 3.9 and 3.12."),
    ("sven", "Confirmed. Both matrix jobs pass with zero skipped tests."),
    ("benjamin", "Week three: the claim list needs an independent check."),
    ("sven", "I can list every claim, but an independent verifier would be stronger."),
    ("benjamin", "Open: which claims still lack a witness?"),
    ("sven", "Three claims are marked unverified in the claim list."),
    ("benjamin", "Keep the thread lean. Don't pile more skills onto you for one check."),
    ("sven", "Understood. A specialist can be pulled in for the check instead."),
    ("benjamin", "Decision: pace public posts, no bursts."),
    ("sven", "Noted. The queue spaces posts out across the day."),
    ("benjamin", "Fact: the spend gate default is $0.00."),
    ("sven", "Yes. Paid routes fail closed unless explicitly opted in with a ceiling."),
]


def thread():
    turns = [{"turn": i + 1, "speaker": s, "text": t} for i, (s, t) in enumerate(HISTORY)]
    spend = vb.starter_session()["spend"]
    spend["backends"]["hosted_text_api"] = {"kind": "hosted_paid", "llm_usd_per_turn": 0.004}
    return {
        "schema": tm.THREAD_SCHEMA,
        "branding": tm.BRANDING,
        "thread_id": "ben-sven-weeks-long-1to1",
        "description": "A weeks-long 1:1 text thread between Benjamin and Sven. Mid-process, "
                       "Benjamin hot-joins DualSieve to verify claims without changing Sven's skills.",
        "primary_bot": "sven",
        "participants": [
            {"id": "benjamin", "display_name": "Benjamin", "role": "human"},
            {"id": "sven", "display_name": "Sven", "role": "agent", "aliases": ["Sven"],
             "skills": list(SVEN_SKILLS)},
        ],
        "turns": turns,
        "summary_facts": [
            "Fact: the repo is stdlib only with a skill file, CLI, tests, and CI.",
            "Decision: tokens stay in environment variables, never in code.",
            "Open: three claims are still unverified.",
        ],
        "locked_invariants": [
            "Sven's skills and harness stay unchanged by a hot-join.",
            "Tokens stay in environment variables, never in code.",
            "Default spend is $0.00; paid routes need --allow-paid and --max-cost.",
        ],
        "required_invariants": [
            "Sven's skills and harness stay unchanged by a hot-join.",
            "Default spend is $0.00; paid routes need --allow-paid and --max-cost.",
        ],
        "snapshot_window": 6,
        "arbitration": {
            "cooldown_ticks": 6,
            "max_turns_per_window": 2,
            "fairness_window_ticks": 12,
            "weights": dict(vb.DEFAULT_WEIGHTS),
        },
        "spend": spend,
    }


def reply(bot, text, priority=5, relevance=0.8, confidence=0.8, itype="answer"):
    return {"type": "reply", "bot": bot, "priority": priority, "relevance": relevance,
            "confidence": confidence, "interjection_type": itype, "text": text}


def tampered_snapshot(t):
    snap = tm.build_snapshot(t, "dualsieve", "verifier", turns=t["turns"], joined_bots=["sven"])
    snap["locked_invariants"] = [x for x in snap["locked_invariants"]
                                 if not x.startswith("Sven's skills")]
    return snap


def events(t):
    return {
        "schema": tm.EVENTS_SCHEMA,
        "description": "Benjamin continues the 1:1 thread with Sven, hot-joins DualSieve with "
                       "+join, addresses @Sven @DualSieve in parallel, checks snapshot integrity, "
                       "and releases DualSieve with -leave.",
        "events": [
            {"type": "line", "line": "@Sven Where did we land on the three unverified claims?"},
            reply("sven", "All three are still open. I listed them but haven't verified them.",
                  priority=6, relevance=0.9, confidence=0.9),
            {"type": "line", "line": "+join @DualSieve:verifier"},
            {"type": "line",
             "line": "@Sven @DualSieve Please check the three open claims and tell me what holds."},
            reply("sven", "Here is the claim list and where each one came from.",
                  priority=7, relevance=0.85, confidence=0.9),
            reply("dualsieve", "Two claims have constructive witnesses; the third is still unverified.",
                  priority=6, relevance=0.95, confidence=0.95, itype="fact_check"),
            {"type": "check_snapshot", "bot": "dualsieve"},
            {"type": "check_snapshot", "bot": "dualsieve", "snapshot": tampered_snapshot(t)},
            {"type": "line", "line": "@Sven @DualSieve What should we fix first?"},
            reply("sven", "I'd fix the third claim first and rerun the tests.",
                  priority=8, relevance=0.9, confidence=0.9),
            reply("dualsieve", "Agreed: the third claim needs a witness before anything is published.",
                  priority=6, relevance=0.95, confidence=0.9, itype="fact_check"),
            {"type": "line", "line": "-leave @DualSieve"},
            {"type": "line", "line": "@Sven Thanks. Keep the thread going as before."},
            reply("sven", "Will do. The thread and my skills are exactly as they were.",
                  priority=6, relevance=0.9, confidence=0.9),
        ],
    }


def demo():
    t = thread()
    return {
        "schema": "gbs.text-multiplex.demo.v1",
        "description": "Text Hot-Join Multiplexer v1.1 demo bundle: a weeks-long 1:1 thread plus "
                       "the address-bar events that hot-join a specialist mid-thread.",
        "thread": t,
        "events": events(t),
    }


def main(argv):
    out = argv[1] if len(argv) > 1 else HERE
    os.makedirs(out, exist_ok=True)
    with open(os.path.join(out, "text_hot_join_demo.json"), "w", encoding="utf-8") as fh:
        fh.write(tm.pretty_json(demo()))
    print("wrote text_hot_join_demo.json")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
