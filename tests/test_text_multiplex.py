"""Tests for GBS Playbook 10 // Sven: Text Hot-Join Multiplexer (v1.1)."""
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
import text_multiplex as tm  # noqa: E402

CLI = os.path.join(ROOT, "scripts", "text_multiplex.py")
DEMO = os.path.join(ROOT, "examples", "text_hot_join_demo.json")
DRY_RUN = os.path.join(ROOT, "examples", "dry_run.sh")


def run_cli(*args):
    env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
    p = subprocess.run([sys.executable, CLI] + list(args), stdout=subprocess.PIPE,
                       stderr=subprocess.PIPE, universal_newlines=True, env=env, cwd=ROOT)
    return p.returncode, p.stdout, p.stderr


def load(path):
    with open(path, "r", encoding="utf-8") as fh:
        return json.load(fh)


def demo():
    d = load(DEMO)
    return d["thread"], d["events"]


def events(*items):
    return {"schema": tm.EVENTS_SCHEMA, "events": list(items)}


def line(text, **kw):
    e = {"type": "line", "line": text}
    e.update(kw)
    return e


def reply(bot, priority=5, relevance=0.8, confidence=0.8, text="...", itype="answer"):
    return {"type": "reply", "bot": bot, "priority": priority, "relevance": relevance,
            "confidence": confidence, "interjection_type": itype, "text": text}


def actions(report, name=None):
    return [t for t in report["trace"] if name is None or t["action"] == name]


def simulate(thread, ev, **kw):
    return tm.TextMultiplexer(thread, ev, **kw).run()


class TempDirCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="text-multiplex-test-")
        self.thread, self.events = demo()

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def path(self, name):
        return os.path.join(self.tmp, name)

    def dump(self, name, obj):
        p = self.path(name)
        with open(p, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(obj, indent=2, sort_keys=True))
        return p

    def split_demo(self):
        return self.dump("thread.json", self.thread), self.dump("events.json", self.events)


# --------------------------------------------------------------------------
# 1. Address-bar parser
# --------------------------------------------------------------------------

class TestParser(unittest.TestCase):
    def test_multi_target_line(self):
        p = tm.parse_address_line("@Sven @DualSieve Please check the three open claims.")
        self.assertEqual(p["kind"], "addressed")
        self.assertEqual(p["targets"], ["Sven", "DualSieve"])
        self.assertEqual(p["message"], "Please check the three open claims.")
        self.assertEqual(p["errors"], [])

    def test_join_directive_with_role(self):
        p = tm.parse_address_line("+join @DualSieve:verifier")
        self.assertEqual(p["kind"], "directive")
        self.assertEqual(p["directives"], [{"op": "join", "mention": "DualSieve", "role": "verifier"}])
        self.assertEqual(p["message"], "")

    def test_join_directive_without_role_and_leave(self):
        self.assertEqual(tm.parse_address_line("+JOIN @DualSieve")["directives"],
                         [{"op": "join", "mention": "DualSieve"}])
        self.assertEqual(tm.parse_address_line("-leave @DualSieve")["directives"],
                         [{"op": "leave", "mention": "DualSieve"}])

    def test_directive_combined_with_targets_and_message(self):
        p = tm.parse_address_line("+join @DualSieve @Sven @DualSieve take a look")
        self.assertEqual(p["directives"][0]["mention"], "DualSieve")
        self.assertEqual(p["targets"], ["Sven", "DualSieve"])
        self.assertEqual(p["message"], "take a look")

    def test_mentions_inside_message_are_left_alone(self):
        p = tm.parse_address_line("@Sven email @DualSieve about it")
        self.assertEqual(p["targets"], ["Sven"])
        self.assertEqual(p["message"], "email @DualSieve about it")

    def test_duplicate_targets_collapse_case_insensitively(self):
        p = tm.parse_address_line("@Sven @sven @SVEN hi")
        self.assertEqual(p["targets"], ["Sven"])

    def test_plain_line_has_no_targets(self):
        p = tm.parse_address_line("Just keep going.")
        self.assertEqual(p["kind"], "plain")
        self.assertEqual(p["targets"], [])
        self.assertEqual(p["message"], "Just keep going.")

    def test_directive_errors(self):
        self.assertTrue(tm.parse_address_line("+join")["errors"])
        self.assertTrue(tm.parse_address_line("+join DualSieve")["errors"])
        self.assertTrue(tm.parse_address_line("-leave @DualSieve:verifier")["errors"])
        self.assertTrue(tm.parse_address_line("+join @DualSieve:")["errors"])

    def test_trailing_punctuation_on_target(self):
        p = tm.parse_address_line("@Sven. status?")
        self.assertEqual(p["targets"], ["Sven"])

    def test_non_string_rejected(self):
        with self.assertRaises(tm.MultiplexError):
            tm.parse_address_line(None)


# --------------------------------------------------------------------------
# 2. Context snapshot
# --------------------------------------------------------------------------

class TestSnapshot(unittest.TestCase):
    def setUp(self):
        self.thread, _ = demo()

    def test_snapshot_is_deterministic_and_scoped(self):
        a = tm.build_snapshot(self.thread, "dualsieve", "verifier")
        b = tm.build_snapshot(self.thread, "dualsieve", "verifier")
        self.assertEqual(tm.canonical_json(a), tm.canonical_json(b))
        for key in ("thread_id", "turn_range", "summary_facts", "locked_invariants",
                    "context_snapshot_sha256"):
            self.assertIn(key, a)
        self.assertEqual(a["turn_range"], [19, 24])
        self.assertEqual(len(a["recent_turns"]), 6)
        self.assertEqual(a["locked_invariants"], self.thread["locked_invariants"])
        self.assertIn("read-only", a["scope"])

    def test_window_changes_turn_range(self):
        s = tm.build_snapshot(self.thread, "dualsieve", "verifier", window=3)
        self.assertEqual(s["turn_range"], [22, 24])
        big = tm.build_snapshot(self.thread, "dualsieve", "verifier", window=100)
        self.assertEqual(big["turn_range"], [1, 24])

    def test_summary_facts_include_tagged_history_lines(self):
        s = tm.build_snapshot(self.thread, "dualsieve", "verifier")
        self.assertIn("Open: three claims are still unverified.", s["summary_facts"])
        self.assertIn("Fact: the spend gate default is $0.00.", s["summary_facts"])

    def test_verify_ok(self):
        s = tm.build_snapshot(self.thread, "dualsieve", "verifier")
        self.assertEqual(tm.verify_snapshot(s, self.thread, "dualsieve"), (True, "SNAPSHOT_VERIFIED"))

    def test_tampered_content_fails_closed(self):
        s = tm.build_snapshot(self.thread, "dualsieve", "verifier")
        s["recent_turns"][0]["text"] = "rewritten"
        ok, reason = tm.verify_snapshot(s, self.thread)
        self.assertFalse(ok)
        self.assertEqual(reason, "SNAPSHOT_HASH_MISMATCH")

    def test_tampered_hash_fails_closed(self):
        s = tm.build_snapshot(self.thread, "dualsieve", "verifier")
        s["context_snapshot_sha256"] = "0" * 64
        self.assertEqual(tm.verify_snapshot(s)[1], "SNAPSHOT_HASH_MISMATCH")

    def test_missing_hash_fails_closed(self):
        s = tm.build_snapshot(self.thread, "dualsieve", "verifier")
        del s["context_snapshot_sha256"]
        ok, reason = tm.verify_snapshot(s)
        self.assertFalse(ok)
        self.assertEqual(reason, "MISSING_FIELD:context_snapshot_sha256")

    def test_resealed_snapshot_missing_required_invariant_fails_closed(self):
        s = tm.build_snapshot(self.thread, "dualsieve", "verifier")
        s["locked_invariants"] = s["locked_invariants"][1:]
        s["required_invariants"] = []
        payload = {k: v for k, v in s.items() if k != "context_snapshot_sha256"}
        s["context_snapshot_sha256"] = tm.sha256_of(payload)  # attacker reseals the hash
        ok, reason = tm.verify_snapshot(s, self.thread)
        self.assertFalse(ok)
        self.assertTrue(reason.startswith("MISSING_REQUIRED_INVARIANT:"))

    def test_wrong_thread_or_bot_fails_closed(self):
        s = tm.build_snapshot(self.thread, "dualsieve", "verifier")
        other = copy.deepcopy(self.thread)
        other["thread_id"] = "another-thread"
        self.assertEqual(tm.verify_snapshot(s, other)[1], "THREAD_ID_MISMATCH")
        self.assertEqual(tm.verify_snapshot(s, self.thread, "someone_else")[1], "SNAPSHOT_BOT_MISMATCH")

    def test_non_object_fails_closed(self):
        self.assertEqual(tm.verify_snapshot(["not", "a", "snapshot"])[1], "SNAPSHOT_NOT_AN_OBJECT")


# --------------------------------------------------------------------------
# 3. Simulation: mid-thread hot-join, fan-out, arbitration
# --------------------------------------------------------------------------

class TestSimulation(TempDirCase):
    def test_demo_validates(self):
        self.assertEqual(tm.validate_thread(self.thread), [])
        self.assertEqual(tm.validate_events(self.events, self.thread), [])
        self.assertEqual(len(self.thread["turns"]), 24)

    def test_hot_join_mid_thread_with_verified_snapshot(self):
        r = simulate(self.thread, self.events)
        self.assertEqual(r["status"], "COMPLETED")
        joined = actions(r, "HOT_JOINED")
        self.assertEqual(len(joined), 1)
        self.assertEqual(joined[0]["bot"], "dualsieve")
        self.assertEqual(joined[0]["role"], "verifier")
        self.assertGreater(joined[0]["joined_at_turn"], 20)
        self.assertFalse(joined[0]["primary_bot_skills_modified"])
        self.assertEqual(len(actions(r, "HOT_JOIN_SNAPSHOT_VERIFIED")), 1)
        snap = r["context_snapshots"]["dualsieve"]
        self.assertTrue(tm.verify_snapshot(snap, self.thread, "dualsieve")[0])
        self.assertEqual(r["hot_joins"][0]["context_snapshot_sha256"], snap["context_snapshot_sha256"])

    def test_primary_bot_skills_unchanged(self):
        r = simulate(self.thread, self.events)
        fp = r["skills_fingerprints"]
        self.assertTrue(fp["unchanged"])
        self.assertEqual(fp["before"], fp["after"])
        self.assertEqual(fp["before"]["sven"], tm.skills_fingerprint(self.thread["participants"][1]))
        self.assertEqual(self.thread["participants"][1]["skills"],
                         ["route-tasks", "draft-playbooks", "keep-thread-context"])

    def test_parallel_fan_out_delivers_snapshot_to_hot_joined_bot(self):
        r = simulate(self.thread, self.events)
        fan = [f for f in actions(r, "FAN_OUT_DISPATCHED") if f["mode"] == "parallel"]
        self.assertEqual(len(fan), 2)
        self.assertEqual(fan[0]["recipients"], ["dualsieve", "sven"])
        by_bot = {d["bot"]: d for d in fan[0]["deliveries"]}
        self.assertEqual(by_bot["dualsieve"]["context_snapshot_sha256"],
                         r["context_snapshots"]["dualsieve"]["context_snapshot_sha256"])
        self.assertEqual(by_bot["sven"]["context"], "own thread history")
        self.assertEqual(r["stats"]["parallel_fan_outs"], 2)

    def test_snapshot_checks_detect_tampering(self):
        r = simulate(self.thread, self.events)
        checks = actions(r, "SNAPSHOT_CHECK")
        self.assertEqual([c["verified"] for c in checks], [True, False])
        self.assertEqual(checks[1]["result"], "SNAPSHOT_HASH_MISMATCH")

    def test_arbitration_orders_by_score_then_fairness(self):
        r = simulate(self.thread, self.events)
        rounds = r["rounds"]
        self.assertEqual(rounds[1]["order"], ["agent:sven", "agent:dualsieve"])
        self.assertEqual(rounds[2]["order"], ["agent:dualsieve", "agent:sven"])
        deferrals = actions(r, "FAIRNESS_DEFERRAL")
        self.assertEqual(len(deferrals), 1)
        self.assertEqual(deferrals[0]["deferred"], "sven")
        self.assertEqual(deferrals[0]["favored"], "dualsieve")

    def test_merged_rounds_are_appended_in_rank_order(self):
        r = simulate(self.thread, self.events)
        merged = actions(r, "RESPONSES_MERGED")
        self.assertEqual(merged[2]["order"], ["agent:dualsieve", "agent:sven"])
        speakers = [t["speaker"] for t in r["turns"][24:]]
        self.assertEqual(speakers[:2], ["benjamin", "sven"])
        self.assertEqual(r["turns"][24]["turn"], 25)

    def test_leave_returns_to_1_1_thread(self):
        r = simulate(self.thread, self.events)
        self.assertEqual(len(actions(r, "BOT_LEFT")), 1)
        self.assertEqual(r["final_participants"], ["benjamin", "sven"])

    def test_zero_cost_default(self):
        r = simulate(self.thread, self.events)
        self.assertEqual(r["spend"]["total_cost_usd"], 0.0)
        self.assertEqual(r["spend"]["backend"], "local_open_weight")

    def test_untargeted_line_goes_to_all_present_bots(self):
        t = self.thread
        ev = events(line("+join @DualSieve"), line("Status check, everyone."),
                    reply("sven"), reply("dualsieve", itype="fact_check"))
        r = simulate(t, ev)
        fan = actions(r, "FAN_OUT_DISPATCHED")[0]
        self.assertEqual(fan["recipients"], ["dualsieve", "sven"])
        self.assertEqual(fan["mode"], "parallel")

    def test_reply_from_unaddressed_or_unknown_bot_rejected(self):
        ev = events(line("@Sven hello"), reply("dualsieve"), reply("DualSieve"))
        r = simulate(self.thread, ev)
        rejected = actions(r, "REPLY_REJECTED")
        self.assertEqual(len(rejected), 2)
        self.assertEqual(rejected[0]["reason"], "BOT_NOT_ADDRESSED")

    def test_reply_bot_names_resolve_case_insensitively(self):
        ev = events(line("@Sven hello"), reply("Sven"))
        r = simulate(self.thread, ev)
        self.assertEqual(r["stats"]["replies_collected"], 1)
        self.assertEqual(r["rounds"][0]["order"], ["agent:sven"])

    def test_reply_without_open_fan_out_rejected(self):
        r = simulate(self.thread, events(reply("sven")))
        self.assertEqual(actions(r, "REPLY_REJECTED")[0]["reason"], "NO_OPEN_FAN_OUT")

    def test_targeting_bot_not_in_thread_is_rejected(self):
        r = simulate(self.thread, events(line("@DualSieve are you there?")))
        rej = actions(r, "LINE_REJECTED")
        self.assertEqual(rej[0]["unknown_targets"], ["DualSieve"])
        r = simulate(self.thread, events(line("+join @DualSieve"), line("-leave @DualSieve"),
                                        line("@DualSieve are you still there?")))
        rej = actions(r, "LINE_REJECTED")
        self.assertEqual(rej[0]["targets_not_in_thread"], ["dualsieve"])
        r = simulate(self.thread, events(line("@Nobody hi")))
        self.assertEqual(actions(r, "LINE_REJECTED")[0]["unknown_targets"], ["Nobody"])

    def test_directive_rejections(self):
        ev = events(line("+join @Sven"), line("-leave @Sven"), line("-leave @DualSieve"),
                    line("+join @benjamin"), line("+join"))
        r = simulate(self.thread, ev)
        reasons = [d["reason"] for d in actions(r, "DIRECTIVE_REJECTED")]
        self.assertEqual(reasons, ["ALREADY_IN_THREAD", "PRIMARY_BOT_STAYS_IN_1_1_THREAD",
                                   "NOT_IN_THREAD", "TARGET_IS_HUMAN"])
        self.assertEqual(len(actions(r, "LINE_REJECTED")), 1)
        self.assertEqual(r["stats"]["hot_joins"], 0)

    def test_rejoin_after_leave(self):
        ev = events(line("+join @DualSieve"), line("-leave @DualSieve"), line("+join @DualSieve:auditor"))
        r = simulate(self.thread, ev)
        self.assertEqual(r["stats"]["hot_joins"], 2)
        self.assertEqual(r["context_snapshots"]["dualsieve"]["hot_joined_role"], "auditor")
        self.assertIn("dualsieve", r["final_participants"])

    def test_missing_reply_logged(self):
        ev = events(line("+join @DualSieve"), line("@Sven @DualSieve thoughts?"), reply("sven"))
        r = simulate(self.thread, ev)
        self.assertEqual(actions(r, "NO_REPLY")[0]["bots"], ["dualsieve"])

    def test_duplicate_replies_keep_best_candidate(self):
        ev = events(line("@Sven pick"), reply("sven", priority=2, text="low"),
                    reply("sven", priority=9, text="high"))
        r = simulate(self.thread, ev)
        self.assertEqual(r["rounds"][0]["merged"][0]["text"], "high")

    def test_tie_breaks_by_priority_then_bot_id(self):
        ev = events(line("+join @DualSieve"), line("@Sven @DualSieve tie?"),
                    reply("sven", priority=5, relevance=0.5, confidence=0.5),
                    reply("dualsieve", priority=5, relevance=0.5, confidence=0.5))
        r = simulate(self.thread, ev)
        self.assertEqual(r["rounds"][0]["order"], ["agent:dualsieve", "agent:sven"])


# --------------------------------------------------------------------------
# 4. Spend gate
# --------------------------------------------------------------------------

class TestSpendGate(TempDirCase):
    def test_paid_backend_fails_closed_by_default(self):
        r = tm.TextMultiplexer(self._paid(), self.events).run()
        self.assertEqual(r["status"], "BLOCKED_SPEND_GATE")
        self.assertEqual(r["spend_block"]["reason"], "PAID_BACKEND_NOT_ALLOWED")
        self.assertEqual(r["stats"]["rounds_arbitrated"], 0)

    def _paid(self):
        t = copy.deepcopy(self.thread)
        t["spend"]["active_backend"] = "hosted_text_api"
        return t

    def test_allow_paid_still_bounded_by_zero_ceiling(self):
        r = tm.TextMultiplexer(self._paid(), self.events, allow_paid=True).run()
        self.assertEqual(r["status"], "BLOCKED_SPEND_GATE")
        self.assertEqual(r["spend_block"]["reason"], "CEILING_EXCEEDED")

    def test_explicit_opt_in_with_ceiling_completes(self):
        r = tm.TextMultiplexer(self._paid(), self.events, allow_paid=True, max_cost=1.0).run()
        self.assertEqual(r["status"], "COMPLETED")
        self.assertGreater(r["spend"]["paid_cost_usd"], 0.0)
        self.assertLessEqual(r["spend"]["paid_cost_usd"], 1.0)

    def test_per_line_backend_override_blocks(self):
        ev = events(line("@Sven hi"), reply("sven"),
                    line("@Sven hosted?", backend="hosted_text_api"), reply("sven"))
        r = simulate(self.thread, ev)
        self.assertEqual(r["status"], "BLOCKED_SPEND_GATE")
        self.assertEqual(r["spend_block"]["reason"], "PAID_BACKEND_NOT_ALLOWED")
        self.assertEqual(r["stats"]["rounds_arbitrated"], 1)

    def test_block_stops_later_events(self):
        r = tm.TextMultiplexer(self._paid(), self.events).run()
        self.assertEqual(r["stats"]["lines"], 1)
        self.assertEqual(r["stats"]["hot_joins"], 0)


# --------------------------------------------------------------------------
# 5. Receipts
# --------------------------------------------------------------------------

class TestReceipts(TempDirCase):
    def test_receipt_deterministic(self):
        a = simulate(self.thread, self.events)
        b = simulate(copy.deepcopy(self.thread), copy.deepcopy(self.events))
        self.assertEqual(tm.pretty_json(a), tm.pretty_json(b))
        self.assertTrue(tm.verify_receipt(a)[0])
        self.assertEqual(a["receipt"]["schema"], tm.RECEIPT_SCHEMA)

    def test_receipt_detects_tampering(self):
        r = simulate(self.thread, self.events)
        r["trace"][0]["action"] = "EDITED"
        self.assertFalse(tm.verify_receipt(r)[0])

    def test_receipt_detects_snapshot_tampering(self):
        r = simulate(self.thread, self.events)
        r["context_snapshots"]["dualsieve"]["summary_facts"].append("injected")
        self.assertTrue(tm.verify_report_snapshots(r))
        r["receipt"] = tm.make_receipt(r)
        self.assertTrue(tm.verify_receipt(r)[0])  # resealed receipt, but snapshot check fails
        self.assertTrue(tm.verify_report_snapshots(r))

    def test_verify_receipt_rejects_bad_shapes(self):
        self.assertFalse(tm.verify_receipt([])[0])
        self.assertFalse(tm.verify_receipt({})[0])
        r = simulate(self.thread, self.events)
        r["receipt"]["schema"] = "other"
        self.assertFalse(tm.verify_receipt(r)[0])


# --------------------------------------------------------------------------
# 6. Validation
# --------------------------------------------------------------------------

class TestValidation(TempDirCase):
    def test_thread_requires_primary_bot_and_one_human(self):
        t = copy.deepcopy(self.thread)
        t["primary_bot"] = "nobody"
        self.assertTrue(any(e.startswith("primary_bot") for e in tm.validate_thread(t)))
        t = copy.deepcopy(self.thread)
        t["participants"][0]["role"] = "agent"
        self.assertTrue(any("exactly one human" in e for e in tm.validate_thread(t)))

    def test_thread_turn_numbering_and_schema(self):
        t = copy.deepcopy(self.thread)
        t["turns"][3]["turn"] = 9
        self.assertTrue(any("numbered" in e for e in tm.validate_thread(t)))
        t = copy.deepcopy(self.thread)
        t["schema"] = "x"
        self.assertTrue(tm.validate_thread(t))
        self.assertTrue(tm.validate_thread([]))

    def test_required_invariant_must_be_locked(self):
        t = copy.deepcopy(self.thread)
        t["required_invariants"] = ["not locked"]
        self.assertTrue(any("required_invariants" in e for e in tm.validate_thread(t)))

    def test_alias_collision_and_window(self):
        t = copy.deepcopy(self.thread)
        t["participants"].append({"id": "other", "role": "agent", "aliases": ["SVEN"]})
        self.assertTrue(any("collides" in e for e in tm.validate_thread(t)))
        t = copy.deepcopy(self.thread)
        t["snapshot_window"] = 0
        self.assertTrue(any("snapshot_window" in e for e in tm.validate_thread(t)))

    def test_spend_rules_shared_with_voice_bridge(self):
        t = copy.deepcopy(self.thread)
        t["spend"]["backends"]["local_open_weight"]["llm_usd_per_turn"] = 0.5
        self.assertTrue(any("must cost 0" in e for e in tm.validate_thread(t)))

    def test_events_validation(self):
        self.assertTrue(tm.validate_events({"schema": "x", "events": []}))
        self.assertTrue(tm.validate_events({"schema": tm.EVENTS_SCHEMA, "events": [{"type": "nope"}]}))
        self.assertTrue(tm.validate_events(events(line(5))))
        self.assertTrue(tm.validate_events(events(reply("sven", priority=11))))
        self.assertTrue(tm.validate_events(events(line("@Sven", backend="missing")), self.thread))
        self.assertTrue(tm.validate_events([]))


# --------------------------------------------------------------------------
# 7. CLI
# --------------------------------------------------------------------------

class TestCLI(TempDirCase):
    def test_parse_cli(self):
        tp, _ = self.split_demo()
        code, out, _ = run_cli("parse", "@Sven @DualSieve check this", "--thread", tp, "--json")
        self.assertEqual(code, 0)
        p = json.loads(out)
        self.assertEqual(p["targets"], ["Sven", "DualSieve"])
        self.assertEqual(p["resolved"][0], {"mention": "Sven", "bot": "sven"})
        code, out, _ = run_cli("parse", "+join @DualSieve:verifier")
        self.assertEqual(code, 0)
        self.assertIn("join @DualSieve:verifier", out)
        code, _, _ = run_cli("parse", "--", "-leave")
        self.assertEqual(code, 1)

    def test_hot_join_cli_outputs_verified_snapshot(self):
        tp, _ = self.split_demo()
        code, out, err = run_cli("hot-join", tp, "--bot", "@DualSieve", "--role", "verifier",
                                 "--window", "4", "--output", self.path("snap.json"))
        self.assertEqual(code, 0)
        snap = json.loads(out)
        self.assertEqual(snap["turn_range"], [21, 24])
        self.assertEqual(snap["hot_joined_role"], "verifier")
        self.assertIn(snap["context_snapshot_sha256"], err)
        self.assertEqual(load(self.path("snap.json")), snap)
        code, out, _ = run_cli("verify-snapshot", self.path("snap.json"), "--thread", tp)
        self.assertEqual(code, 0)
        snap["summary_facts"] = []
        self.dump("snap.json", snap)
        code, out, _ = run_cli("verify-snapshot", self.path("snap.json"), "--thread", tp)
        self.assertEqual(code, 1)
        self.assertIn("SNAPSHOT_HASH_MISMATCH", out)

    def test_hot_join_cli_role_suffix(self):
        tp, _ = self.split_demo()
        code, out, _ = run_cli("hot-join", tp, "--bot", "@DualSieve:auditor")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["hot_joined_role"], "auditor")

    def test_hot_join_cli_refusals_and_usage(self):
        tp, _ = self.split_demo()
        self.assertEqual(run_cli("hot-join", tp, "--bot", "Sven")[0], 1)
        self.assertEqual(run_cli("hot-join", tp, "--bot", "benjamin")[0], 1)
        self.assertEqual(run_cli("hot-join", tp, "--bot", "DualSieve", "--window", "0")[0], 2)
        self.assertEqual(run_cli("hot-join", self.path("missing.json"), "--bot", "x")[0], 2)
        bad = copy.deepcopy(self.thread)
        bad["primary_bot"] = "ghost"
        self.assertEqual(run_cli("hot-join", self.dump("bad.json", bad), "--bot", "x")[0], 1)

    def test_simulate_cli_and_receipt(self):
        tp, ep = self.split_demo()
        out = self.path("report.json")
        code, stdout, _ = run_cli("simulate", tp, ep, "--output", out)
        self.assertEqual(code, 0)
        self.assertIn("HOT_JOINED", stdout)
        code, stdout, _ = run_cli("simulate", tp, ep, "--json")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout)["receipt"], load(out)["receipt"])
        self.assertEqual(run_cli("verify-receipt", out)[0], 0)
        r = load(out)
        r["status"] = "EDITED"
        self.dump("report.json", r)
        self.assertEqual(run_cli("verify-receipt", out)[0], 1)

    def test_verify_receipt_cli_catches_resealed_snapshot_tamper(self):
        tp, ep = self.split_demo()
        out = self.path("report.json")
        run_cli("simulate", tp, ep, "--output", out)
        r = load(out)
        r["context_snapshots"]["dualsieve"]["locked_invariants"] = []
        r["receipt"] = tm.make_receipt(r)
        self.dump("report.json", r)
        code, stdout, _ = run_cli("verify-receipt", out)
        self.assertEqual(code, 1)
        self.assertIn("snapshot check failed", stdout)

    def test_simulate_cli_spend_gate_and_errors(self):
        tp, ep = self.split_demo()
        self.assertEqual(run_cli("simulate", tp, ep, "--backend", "hosted_text_api")[0], 1)
        self.assertEqual(run_cli("simulate", tp, ep, "--backend", "hosted_text_api", "--allow-paid")[0], 1)
        self.assertEqual(run_cli("simulate", tp, ep, "--backend", "hosted_text_api", "--allow-paid",
                                 "--max-cost", "1.00")[0], 0)
        self.assertEqual(run_cli("simulate", tp, ep, "--backend", "nope")[0], 2)
        self.assertEqual(run_cli("simulate", tp, ep, "--max-cost", "-1")[0], 2)
        self.assertEqual(run_cli("simulate", tp, self.path("missing.json"))[0], 2)
        bad = copy.deepcopy(self.events)
        bad["events"][0]["type"] = "bogus"
        self.assertEqual(run_cli("simulate", tp, self.dump("bad_events.json", bad))[0], 2)
        self.assertEqual(run_cli("verify-receipt", self.path("missing.json"))[0], 2)
        self.assertEqual(run_cli()[0], 2)
        self.assertEqual(run_cli("--version")[0], 0)

    def test_dry_run_passes(self):
        env = dict(os.environ, PYTHONDONTWRITEBYTECODE="1")
        p = subprocess.run(["bash", DRY_RUN], stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                           universal_newlines=True, env=env, cwd=ROOT)
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn("Dry run complete", p.stdout)
        self.assertNotIn("FAIL", p.stdout)


if __name__ == "__main__":
    unittest.main()
