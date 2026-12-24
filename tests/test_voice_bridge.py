"""Tests for GBS Playbook 10 // Sven: Multi-Agent Voice Conference Bridge."""
import copy
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
import voice_bridge as vb  # noqa: E402

CLI = os.path.join(ROOT, "scripts", "voice_bridge.py")
EX = os.path.join(ROOT, "examples")
SESSION = os.path.join(EX, "session_zero_cost.json")
CONF = os.path.join(EX, "events_conference.json")
OVER = os.path.join(EX, "events_over_budget.json")


def run_cli(*args):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run([sys.executable, CLI] + list(args), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True, env=env, cwd=ROOT)
    return p.returncode, p.stdout, p.stderr


def load(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def events(*items):
    return {"schema": vb.EVENTS_SCHEMA, "events": list(items)}


def cue(agent, priority=5, relevance=0.8, confidence=0.8, itype="answer", ms=2000, text="..."):
    return {"type": "cue", "agent": agent, "intent": "raise_hand", "priority": priority,
            "relevance": relevance, "confidence": confidence, "interjection_type": itype,
            "estimated_ms": ms, "text": text}


def human(text="hello", ms=2000):
    return {"type": "utterance", "speaker": "benjamin", "text": text, "duration_ms": ms}


def actions(report, name=None):
    return [t for t in report["trace"] if name is None or t["action"] == name]


def simulate(session, ev, **kw):
    return vb.FloorController(session, ev, **kw).run()


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="voice-bridge-test-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def path(self, name):
        return os.path.join(self.tmp, name)

    def dump(self, name, obj):
        p = self.path(name)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(obj, indent=2, sort_keys=True))
        return p


class TestRoom(unittest.TestCase):
    def test_initial_participants(self):
        room = vb.ConferenceRoom("s", vb.starter_session()["participants"])
        self.assertEqual(room.agents(), ["agenti_cinema", "sven"])
        self.assertEqual(room.humans(), ["benjamin"])

    def test_dynamic_join_and_leave(self):
        room = vb.ConferenceRoom("s", vb.starter_session()["participants"])
        room.join({"id": "dual_sieve_verifier", "role": "agent"})
        self.assertIn("dual_sieve_verifier", room.agents())
        self.assertEqual(room.participants["dual_sieve_verifier"]["display_name"], "dual_sieve_verifier")
        room.leave("sven")
        self.assertNotIn("sven", room.agents())
        self.assertEqual([p["id"] for p in room.list_participants()],
                         ["agenti_cinema", "benjamin", "dual_sieve_verifier"])

    def test_duplicate_join_and_unknown_leave_rejected(self):
        room = vb.ConferenceRoom("s", vb.starter_session()["participants"])
        with self.assertRaises(vb.BridgeError):
            room.join({"id": "sven", "role": "agent"})
        with self.assertRaises(vb.BridgeError):
            room.leave("nobody")

    def test_mid_call_join_receives_later_broadcasts(self):
        s = load(SESSION)
        ev = events(human("first"),
                    {"type": "join", "participant": {"id": "dual_sieve_verifier", "role": "agent"}},
                    human("second"))
        r = simulate(s, ev)
        broadcasts = [b for b in actions(r, "CUE_BROADCAST") if b["speaker_tag"] == "human:benjamin"]
        self.assertEqual(broadcasts[0]["delivered_to"], ["agenti_cinema", "sven"])
        self.assertEqual(broadcasts[1]["delivered_to"], ["agenti_cinema", "dual_sieve_verifier", "sven"])
        self.assertEqual(r["stats"]["joins"], 1)

    def test_leave_mid_turn_and_rejections(self):
        s = load(SESSION)
        ev = events(human(), cue("sven"), {"type": "leave", "participant": "sven"},
                    {"type": "leave", "participant": "benjamin"},
                    {"type": "leave", "participant": "ghost"},
                    {"type": "join", "participant": {"id": "agenti_cinema", "role": "agent"}},
                    cue("sven"))
        r = simulate(s, ev)
        self.assertEqual(len(actions(r, "TURN_ENDED")), 1)
        reasons = sorted(t["reason"] for t in actions(r, "EVENT_REJECTED"))
        self.assertEqual(reasons, ["ALREADY_JOINED", "HUMAN_CANNOT_LEAVE_SESSION", "NOT_IN_ROOM"])
        self.assertEqual(len(actions(r, "CUE_REJECTED")), 1)
        self.assertEqual(r["stats"]["leaves"], 1)


class TestCueBus(unittest.TestCase):
    def test_broadcast_tags_and_rolling_context(self):
        bus = vb.CueBus(window=2)
        bus.broadcast(1, "benjamin", "human", "a", ["sven"], "human_utterance")
        bus.broadcast(2, "sven", "agent", "b", [], "agent_turn")
        d = bus.broadcast(3, "benjamin", "human", "c", ["sven"], "human_utterance")
        self.assertEqual(d["speaker_tag"], "human:benjamin")
        self.assertEqual([c["text"] for c in d["context"]], ["b", "c"])
        self.assertEqual(len(bus.transcript), 3)

    def test_example_transcript_has_speaker_tags_and_ticks(self):
        r = simulate(load(SESSION), load(CONF))
        tags = {t["speaker_tag"] for t in r["transcript"]}
        self.assertIn("human:benjamin", tags)
        self.assertIn("agent:sven", tags)
        self.assertIn("agent:dual_sieve_verifier", tags)
        ticks = [t["tick"] for t in r["transcript"]]
        self.assertEqual(ticks, sorted(ticks))


class TestArbitration(unittest.TestCase):
    def test_example_conference_outcomes(self):
        r = simulate(load(SESSION), load(CONF))
        self.assertEqual(r["status"], "COMPLETED")
        self.assertEqual(r["stats"]["simultaneous_cue_batches"], 3)
        self.assertEqual(r["stats"]["human_barge_ins"], 1)
        self.assertEqual(r["stats"]["agent_turns_interrupted"], 1)
        self.assertEqual(r["stats"]["fairness_deferrals"], 1)
        self.assertEqual(r["spend"]["total_cost_usd"], 0.0)

    def test_higher_priority_and_relevance_wins(self):
        r = simulate(load(SESSION), events(human(), cue("sven", priority=2, relevance=0.3),
                                           cue("agenti_cinema", priority=8, relevance=0.9)))
        grants = actions(r, "FLOOR_GRANTED")
        self.assertEqual(grants[0]["agent"], "agenti_cinema")

    def test_tie_breaks_deterministically_by_agent_id(self):
        r = simulate(load(SESSION), events(human(), cue("sven"), cue("agenti_cinema")))
        self.assertEqual(actions(r, "FLOOR_GRANTED")[0]["agent"], "agenti_cinema")

    def test_simultaneous_cues_are_sequenced_not_overlapped(self):
        r = simulate(load(SESSION), events(human(), cue("sven"), cue("agenti_cinema"),
                                           {"type": "agent_done", "agent": "agenti_cinema"},
                                           {"type": "agent_done", "agent": "sven"}))
        self.assertEqual(actions(r, "BRIEF_OVERLAP_GRANTED"), [])
        queued = actions(r, "QUEUED")
        self.assertEqual([q["agent"] for q in queued], ["sven"])
        order = [(t["action"], t.get("agent")) for t in r["trace"]
                 if t["action"] in ("FLOOR_GRANTED", "TURN_COMPLETED")]
        self.assertEqual(order, [("FLOOR_GRANTED", "agenti_cinema"), ("TURN_COMPLETED", "agenti_cinema"),
                                 ("FLOOR_GRANTED", "sven"), ("TURN_COMPLETED", "sven")])

    def test_duplicate_cues_from_one_agent_count_once(self):
        r = simulate(load(SESSION), events(human(), cue("sven", priority=3), cue("sven", priority=6)))
        arb = actions(r, "ARBITRATION")[0]
        self.assertEqual(len(arb["ranking"]), 1)
        self.assertEqual(arb["ranking"][0]["priority"], 6)

    def test_brief_overlap_when_enabled_and_capped(self):
        s = load(SESSION)
        s["floor_control"]["allow_brief_overlap"] = True
        s["floor_control"]["max_simultaneous_speakers"] = 2
        s["participants"].append({"id": "dual_sieve_verifier", "role": "agent"})
        r = simulate(s, events(human(), cue("sven", priority=9, ms=4000),
                               cue("agenti_cinema", priority=6, ms=900, itype="fact_check"),
                               cue("dual_sieve_verifier", priority=5, ms=800, itype="blocker"),
                               cue("agenti_cinema", priority=1, ms=5000)))
        overlaps = actions(r, "BRIEF_OVERLAP_GRANTED")
        self.assertEqual([o["agent"] for o in overlaps], ["agenti_cinema"])
        self.assertEqual(overlaps[0]["overlap_with"], ["sven"])
        self.assertEqual(r["stats"]["overlaps_allowed"], 1)

    def test_long_interjection_cannot_overlap(self):
        s = load(SESSION)
        s["floor_control"]["allow_brief_overlap"] = True
        r = simulate(s, events(human(), cue("sven", priority=9, ms=4000),
                               cue("agenti_cinema", priority=6, ms=3000)))
        self.assertEqual(actions(r, "BRIEF_OVERLAP_GRANTED"), [])


class TestFairness(unittest.TestCase):
    def test_cooldown_defers_repeat_speaker(self):
        s = load(SESSION)
        ev = events(human("q1"), cue("sven", priority=8), {"type": "agent_done", "agent": "sven"},
                    human("q2"), cue("sven", priority=6, relevance=0.8),
                    cue("agenti_cinema", priority=5, relevance=0.6))
        r = simulate(s, ev)
        grants = [g["agent"] for g in actions(r, "FLOOR_GRANTED")]
        self.assertEqual(grants[0], "sven")
        self.assertEqual(grants[1], "agenti_cinema")
        self.assertEqual(r["stats"]["fairness_deferrals"], 1)

    def test_without_fairness_penalty_repeat_speaker_wins(self):
        s = load(SESSION)
        s["floor_control"]["weights"] = {"fairness_penalty": 0.0}
        ev = events(human("q1"), cue("sven", priority=8), {"type": "agent_done", "agent": "sven"},
                    human("q2"), cue("sven", priority=6, relevance=0.8),
                    cue("agenti_cinema", priority=5, relevance=0.6))
        r = simulate(s, ev)
        grants = [g["agent"] for g in actions(r, "FLOOR_GRANTED")]
        self.assertEqual(grants[:2], ["sven", "sven"])
        self.assertEqual(r["stats"]["fairness_deferrals"], 0)

    def test_fairness_expires_after_cooldown(self):
        s = load(SESSION)
        s["floor_control"]["cooldown_ticks"] = 1
        s["floor_control"]["max_turns_per_window"] = 5
        ev = events(human("q1"), cue("sven", priority=8), {"type": "agent_done", "agent": "sven"},
                    human("q2"), cue("sven", priority=8, relevance=0.9),
                    cue("agenti_cinema", priority=5, relevance=0.6))
        r = simulate(s, ev)
        self.assertEqual([g["agent"] for g in actions(r, "FLOOR_GRANTED")][:2], ["sven", "sven"])


class TestBargeIn(unittest.TestCase):
    def test_human_cancels_active_agent_mid_sentence(self):
        r = simulate(load(SESSION), events(human(), cue("sven"), human("wait, stop")))
        interrupts = actions(r, "INTERRUPTED_BY_HUMAN")
        self.assertEqual(len(interrupts), 1)
        self.assertEqual(interrupts[0]["agent"], "sven")
        idx_int = r["trace"].index(interrupts[0])
        after = r["trace"][idx_int + 1:]
        self.assertIn("FLOOR_YIELDED_TO_HUMAN", [t["action"] for t in after])

    def test_barge_in_supersedes_queued_cues(self):
        r = simulate(load(SESSION), events(human(), cue("sven", priority=9), cue("agenti_cinema"),
                                           human("hold on")))
        sup = actions(r, "CUES_SUPERSEDED")
        self.assertEqual(sup[0]["agents"], ["agenti_cinema"])
        self.assertEqual([g["agent"] for g in actions(r, "FLOOR_GRANTED")], ["sven"])

    def test_no_interrupt_when_nobody_speaking(self):
        r = simulate(load(SESSION), events(human("a"), human("b")))
        self.assertEqual(actions(r, "INTERRUPTED_BY_HUMAN"), [])
        self.assertEqual(r["stats"]["human_barge_ins"], 0)

    def test_agent_utterance_without_floor_rejected(self):
        r = simulate(load(SESSION), events({"type": "utterance", "speaker": "sven", "text": "hi"},
                                           {"type": "utterance", "speaker": "ghost", "text": "?"},
                                           {"type": "agent_done", "agent": "sven"}))
        reasons = [t["reason"] for t in actions(r, "EVENT_REJECTED")]
        self.assertEqual(reasons, ["AGENT_UTTERANCE_WITHOUT_FLOOR", "UNKNOWN_SPEAKER", "AGENT_NOT_SPEAKING"])


class TestSpendGate(unittest.TestCase):
    def test_local_default_is_zero(self):
        r = simulate(load(SESSION), load(CONF))
        self.assertEqual(r["spend"]["total_cost_usd"], 0.0)
        self.assertEqual(r["spend"]["backend_kind"], "local_open_weight")

    def test_paid_backend_fails_closed_by_default(self):
        s = load(SESSION)
        s["spend"]["active_backend"] = "hosted_voice_api"
        r = simulate(s, load(OVER))
        self.assertEqual(r["status"], "BLOCKED_SPEND_GATE")
        self.assertEqual(r["spend_block"]["reason"], "PAID_BACKEND_NOT_ALLOWED")
        self.assertEqual(r["spend"]["total_cost_usd"], 0.0)
        self.assertEqual(r["transcript"], [])

    def test_allow_paid_still_respects_ceiling(self):
        s = load(SESSION)
        s["spend"]["active_backend"] = "hosted_voice_api"
        r = simulate(s, load(OVER), allow_paid=True)
        self.assertEqual(r["status"], "BLOCKED_SPEND_GATE")
        self.assertEqual(r["spend_block"]["reason"], "CEILING_EXCEEDED")

    def test_allow_paid_with_ceiling_completes(self):
        s = load(SESSION)
        s["spend"]["active_backend"] = "hosted_voice_api"
        r = simulate(s, load(OVER), allow_paid=True, max_cost=1.0)
        self.assertEqual(r["status"], "COMPLETED")
        self.assertGreater(r["spend"]["paid_cost_usd"], 0.0)
        self.assertLessEqual(r["spend"]["total_cost_usd"], 1.0)

    def test_gate_blocks_mid_session_when_ceiling_reached(self):
        s = load(SESSION)
        s["spend"]["active_backend"] = "hosted_voice_api"
        # One 2.5 s human utterance costs 0.00025; the agent turn adds more.
        r = simulate(s, load(OVER), allow_paid=True, max_cost=0.0003)
        self.assertEqual(r["status"], "BLOCKED_SPEND_GATE")
        self.assertEqual(r["spend_block"]["turn"], "agent_turn:sven")
        self.assertAlmostEqual(r["spend"]["total_cost_usd"], 0.00025, places=6)

    def test_cli_paid_opt_in_exit_codes(self):
        code, out, _ = run_cli("simulate", SESSION, OVER, "--backend", "hosted_voice_api")
        self.assertEqual(code, 1)
        self.assertIn("BLOCKED_SPEND_GATE", out)
        code, _, _ = run_cli("simulate", SESSION, OVER, "--backend", "hosted_voice_api", "--allow-paid")
        self.assertEqual(code, 1)
        code, out, _ = run_cli("simulate", SESSION, OVER, "--backend", "hosted_voice_api",
                               "--allow-paid", "--max-cost", "1")
        self.assertEqual(code, 0)
        self.assertIn("Status: COMPLETED", out)


class TestReceipts(TempDirCase):
    def test_deterministic_reports(self):
        a, b = self.path("a.json"), self.path("b.json")
        self.assertEqual(run_cli("simulate", SESSION, CONF, "--output", a)[0], 0)
        self.assertEqual(run_cli("simulate", SESSION, CONF, "--output", b)[0], 0)
        with open(a, "rb") as fa, open(b, "rb") as fb:
            self.assertEqual(fa.read(), fb.read())

    def test_receipt_payload_has_no_wall_clock_or_paths(self):
        p = self.path("r.json")
        run_cli("simulate", SESSION, CONF, "--output", p)
        text = json.dumps(load(p))
        for bad in ("timestamp", "generated_at", "/work" + "space", "/ho" + "me/", self.tmp):
            self.assertNotIn(bad, text)

    def test_verify_and_tamper(self):
        p = self.path("r.json")
        run_cli("simulate", SESSION, CONF, "--output", p)
        self.assertEqual(run_cli("verify-receipt", p)[0], 0)
        r = load(p)
        r["stats"]["human_barge_ins"] = 0
        self.dump("r.json", r)
        code, out, _ = run_cli("verify-receipt", p)
        self.assertEqual(code, 1)
        self.assertIn("mismatch", out)

    def test_receipt_field_tamper_and_missing_receipt(self):
        p = self.path("r.json")
        run_cli("simulate", SESSION, CONF, "--output", p)
        r = load(p)
        r2 = copy.deepcopy(r)
        r2["receipt"]["sha256"] = "0" * 64
        self.assertEqual(run_cli("verify-receipt", self.dump("t2.json", r2))[0], 1)
        r3 = copy.deepcopy(r)
        del r3["receipt"]
        self.assertEqual(run_cli("verify-receipt", self.dump("t3.json", r3))[0], 1)
        r4 = copy.deepcopy(r)
        r4["receipt"]["schema"] = "other"
        self.assertEqual(run_cli("verify-receipt", self.dump("t4.json", r4))[0], 1)

    def test_events_change_changes_receipt(self):
        a, b = self.path("a.json"), self.path("b.json")
        run_cli("simulate", SESSION, CONF, "--output", a)
        ev = load(CONF)
        ev["events"][1]["text"] = "different"
        run_cli("simulate", SESSION, self.dump("ev.json", ev), "--output", b)
        self.assertNotEqual(load(a)["receipt"]["sha256"], load(b)["receipt"]["sha256"])


class TestValidation(TempDirCase):
    def test_starter_valid(self):
        self.assertEqual(vb.validate_session(vb.starter_session()), [])

    def test_requires_exactly_one_human(self):
        s = vb.starter_session()
        s["participants"].append({"id": "other", "role": "human"})
        self.assertTrue(any("exactly one human" in e for e in vb.validate_session(s)))
        s = vb.starter_session()
        s["participants"] = [p for p in s["participants"] if p["role"] == "agent"]
        self.assertTrue(any("exactly one human" in e for e in vb.validate_session(s)))

    def test_duplicate_ids_bad_ceiling_and_unknown_backend(self):
        s = vb.starter_session()
        s["participants"].append({"id": "sven", "role": "agent"})
        s["spend"]["max_cost_usd"] = -1
        s["spend"]["active_backend"] = "missing"
        errs = vb.validate_session(s)
        self.assertTrue(any("duplicate" in e for e in errs))
        self.assertTrue(any("max_cost_usd" in e for e in errs))
        self.assertTrue(any("active_backend" in e for e in errs))

    def test_local_backend_cannot_carry_cost_and_barge_in_mandatory(self):
        s = vb.starter_session()
        s["spend"]["backends"]["local_open_weight"]["tts_usd_per_audio_second"] = 0.01
        s["floor_control"]["human_hard_barge_in"] = False
        errs = vb.validate_session(s)
        self.assertTrue(any("must cost 0" in e for e in errs))
        self.assertTrue(any("barge-in is mandatory" in e for e in errs))

    def test_bad_events_rejected(self):
        s = vb.starter_session()
        bad = events({"type": "dance"}, cue("sven", itype="shout"), {"type": "cue", "agent": "sven", "relevance": 2})
        errs = vb.validate_events(bad, s)
        self.assertEqual(len(errs), 3)
        self.assertTrue(vb.validate_events({"schema": "x", "events": "nope"}, s))

    def test_cli_validation_exit_codes(self):
        self.assertEqual(run_cli("validate", SESSION, "--events", CONF)[0], 0)
        s = load(SESSION)
        s["schema"] = "wrong"
        self.assertEqual(run_cli("validate", self.dump("bad.json", s))[0], 1)
        self.assertEqual(run_cli("simulate", SESSION, self.dump("bad_ev.json", events({"type": "dance"})))[0], 2)
        self.assertEqual(run_cli("validate", self.path("missing.json"))[0], 1)
        self.assertEqual(run_cli()[0], 2)


class TestCli(TempDirCase):
    def test_init_and_no_overwrite(self):
        p = self.path("s.json")
        self.assertEqual(run_cli("init", p)[0], 0)
        self.assertEqual(run_cli("validate", p)[0], 0)
        self.assertEqual(run_cli("init", p)[0], 2)
        self.assertEqual(run_cli("init", p, "--force")[0], 0)

    def test_list_participants_json(self):
        code, out, _ = run_cli("list-participants", SESSION, "--json")
        self.assertEqual(code, 0)
        self.assertEqual([p["id"] for p in json.loads(out)], ["agenti_cinema", "benjamin", "sven"])

    def test_simulate_json_output(self):
        code, out, _ = run_cli("simulate", SESSION, CONF, "--json")
        self.assertEqual(code, 0)
        r = json.loads(out)
        self.assertEqual(r["branding"], "GBS Playbook 10 // Sven")
        self.assertTrue(vb.verify_receipt(r)[0])

    def test_unknown_backend_and_negative_cost(self):
        self.assertEqual(run_cli("simulate", SESSION, CONF, "--backend", "nope")[0], 2)
        self.assertEqual(run_cli("simulate", SESSION, CONF, "--max-cost", "-1")[0], 2)

    def test_dry_run_script(self):
        p = subprocess.run(["bash", os.path.join(EX, "dry_run.sh")], stdout=subprocess.PIPE,
                           stderr=subprocess.PIPE, universal_newlines=True, cwd=ROOT,
                           env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("Dry run complete", p.stdout)
        self.assertNotIn("FAIL", p.stdout)


class TestExamplesAndHygiene(unittest.TestCase):
    def test_examples_match_generator(self):
        tmp = tempfile.mkdtemp(prefix="voice-bridge-regen-")
        try:
            subprocess.run([sys.executable, os.path.join(EX, "make_examples.py"), tmp], check=True,
                           stdout=subprocess.PIPE, env=dict(os.environ, PYTHONDONTWRITEBYTECODE="1"))
            for name in ("session_zero_cost.json", "events_conference.json", "events_over_budget.json"):
                with open(os.path.join(EX, name), "rb") as a, open(os.path.join(tmp, name), "rb") as b:
                    self.assertEqual(a.read(), b.read(), name)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_required_layout(self):
        for rel in ("LICENSE", "README.md", "skill/SKILL.md", "scripts/voice_bridge.py",
                    "examples/dry_run.sh", "tests/test_voice_bridge.py",
                    ".github/workflows/ci.yml", ".gitignore"):
            self.assertTrue(os.path.isfile(os.path.join(ROOT, rel)), rel)
        with open(os.path.join(ROOT, "LICENSE"), encoding="utf-8") as fh:
            self.assertIn("Copyright (c) 2026 Benjamin Stanley Frohman", fh.read())


if __name__ == "__main__":
    unittest.main()
