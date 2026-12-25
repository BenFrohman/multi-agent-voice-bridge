#!/usr/bin/env python3
"""GBS Playbook 10 // Sven: Text Hot-Join Multiplexer (v1.1).

A deterministic, stdlib-only reference model of a text multiplex layer for an
already-running 1:1 thread (human + one bot, possibly weeks in progress):

  * AddressBarParser  - parses `@bot1 @bot2 <message>` plus `+join @Bot[:role]`
                        and `-leave @Bot` directives from one address-bar line
  * ContextSnapshot   - compact, deterministic, SHA-256-sealed handoff for a
                        specialist bot pulled into the thread mid-process; the
                        handoff fails closed if the snapshot is tampered or a
                        required locked invariant is missing
  * TextMultiplexer   - parallel fan-out of a multi-recipient line to every named
                        participant, candidate reply collection, deterministic
                        ordering by priority + relevance + anti-monopoly
                        fairness, and the same $0.00-default spend gate as the
                        voice bridge

Hot-joining never edits any bot's skills or harness: the multiplexer records a
read-only fingerprint of each bot's skill set before and after and reports
whether it changed.

No network, model, or paid API is touched. Time is a logical tick (event
sequence number), so reports and SHA-256 receipts are reproducible byte for byte.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import voice_bridge as vb  # noqa: E402  (same-repo sibling: canonical JSON + spend gate)

TOOL = "text-hot-join-multiplexer"
TOOL_VERSION = "1.1.0"
BRANDING = vb.BRANDING
THREAD_SCHEMA = "gbs.text-multiplex.thread.v1"
EVENTS_SCHEMA = "gbs.text-multiplex.events.v1"
SNAPSHOT_SCHEMA = "gbs.text-multiplex.snapshot.v1"
REPORT_SCHEMA = "gbs.text-multiplex.report.v1"
RECEIPT_SCHEMA = "gbs.text-multiplex.receipt.v1"

ID_RE = vb.ID_RE
MENTION_RE = re.compile(r"^@([A-Za-z0-9][A-Za-z0-9_.:-]*)$")
INTERJECTION_TYPES = vb.INTERJECTION_TYPES
EVENT_TYPES = ("line", "reply", "check_snapshot")

DEFAULT_WINDOW = 6
MAX_WINDOW = 200
MAX_FACTS = 12
MAX_FACT_CHARS = 240
FACT_PREFIXES = ("fact:", "decision:", "locked:", "todo:", "open:")

DEFAULT_ARBITRATION = {
    "cooldown_ticks": 6,
    "max_turns_per_window": 2,
    "fairness_window_ticks": 12,
    "weights": dict(vb.DEFAULT_WEIGHTS),
}

EXIT_OK = 0
EXIT_GATE = 1     # invalid input, refused handoff, blocked spend gate, or receipt mismatch
EXIT_USAGE = 2


class MultiplexError(Exception):
    """A user-facing input error."""


canonical_json = vb.canonical_json
pretty_json = vb.pretty_json
sha256_of = vb.sha256_of
is_number = vb.is_number
is_int = vb.is_int
usd = vb.usd
load_json = vb.load_json
write_text = vb.write_text


def norm_key(name):
    """Case- and separator-insensitive key: 'DualSieve', 'dual_sieve', 'dual-sieve' match."""
    return re.sub(r"[^a-z0-9]", "", name.lower())


def text_sha256(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# --------------------------------------------------------------------------
# 1. Address-bar parser
# --------------------------------------------------------------------------

def parse_address_line(line):
    """Parse one address-bar line into directives, @targets, and the message.

    Leading tokens are directives (`+join @Bot` / `+join @Bot:role` /
    `-leave @Bot`) or `@Bot` targets. The message starts at the first token
    that is neither, so an `@` inside the message text is left untouched.
    """
    if not isinstance(line, str):
        raise MultiplexError("address line must be a string")
    tokens = line.split()
    directives = []
    targets = []
    errors = []
    i = 0
    while i < len(tokens):
        tok = tokens[i]
        low = tok.lower()
        if low in ("+join", "-leave"):
            op = "join" if low == "+join" else "leave"
            if i + 1 >= len(tokens):
                errors.append("%s needs an @Bot target" % low)
                i += 1
                continue
            nxt = tokens[i + 1]
            m = MENTION_RE.match(nxt)
            if not m:
                errors.append("%s target must be an @Bot mention (got %r)" % (low, nxt))
                i += 1
                continue
            mention = m.group(1)
            role = None
            if ":" in mention:
                mention, _, role = mention.partition(":")
                if op == "leave":
                    errors.append("-leave does not take a :role suffix")
                elif not role or not ID_RE.match(role):
                    errors.append("+join role must be 1-64 letters, digits, '_', '.', '-'")
                    role = None
            if not mention or not ID_RE.match(mention):
                errors.append("%s target %r is not a valid bot name" % (low, m.group(1)))
            else:
                d = {"op": op, "mention": mention}
                if role:
                    d["role"] = role
                directives.append(d)
            i += 2
            continue
        m = MENTION_RE.match(tok)
        if m:
            mention = m.group(1).rstrip(".")
            if ID_RE.match(mention):
                if norm_key(mention) not in {norm_key(t) for t in targets}:
                    targets.append(mention)
            else:
                errors.append("target %r is not a valid bot name" % tok)
            i += 1
            continue
        break
    message = " ".join(tokens[i:])
    if directives:
        kind = "directive"
    elif targets:
        kind = "addressed"
    else:
        kind = "plain"
    return {
        "line": line,
        "kind": kind,
        "directives": directives,
        "targets": targets,
        "message": message,
        "errors": errors,
    }


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def _check_id(value, where, errors):
    if not (isinstance(value, str) and ID_RE.match(value)):
        errors.append("%s: must be an id of 1-64 letters, digits, '_', '.', '-'" % where)
        return False
    return True


def _check_str_list(value, where, errors, allow_empty=True):
    if not isinstance(value, list) or not all(isinstance(x, str) and x.strip() for x in value):
        errors.append("%s: must be a list of non-empty strings" % where)
        return False
    if not allow_empty and not value:
        errors.append("%s: must not be empty" % where)
        return False
    return True


def validate_thread(t):
    """Return validation errors for a text thread manifest (empty = valid)."""
    errors = []
    if not isinstance(t, dict):
        return ["thread: must be a JSON object"]
    if t.get("schema") != THREAD_SCHEMA:
        errors.append("schema: must be %r" % THREAD_SCHEMA)
    _check_id(t.get("thread_id"), "thread_id", errors)

    parts = t.get("participants")
    if not isinstance(parts, list) or not parts:
        errors.append("participants: must be a non-empty list")
        parts = []
    ids = {}
    keys = {}
    humans = 0
    for i, p in enumerate(parts):
        where = "participants[%d]" % i
        if not isinstance(p, dict):
            errors.append("%s: participant must be an object" % where)
            continue
        ok = _check_id(p.get("id"), where + ".id", errors)
        if p.get("role") not in ("human", "agent"):
            errors.append("%s.role: must be 'human' or 'agent'" % where)
        elif p.get("role") == "human":
            humans += 1
        if "display_name" in p and not isinstance(p["display_name"], str):
            errors.append("%s.display_name: must be a string" % where)
        if "skills" in p and not _check_str_list(p["skills"], where + ".skills", errors):
            pass
        if ok:
            pid = p["id"]
            if pid in ids:
                errors.append("%s.id: duplicate id %r" % (where, pid))
            ids[pid] = p
            k = norm_key(pid)
            if k in keys and keys[k] != pid:
                errors.append("%s.id: %r collides with %r after case/separator normalization"
                              % (where, pid, keys[k]))
            keys[k] = pid
            for a in p.get("aliases", []) if isinstance(p.get("aliases", []), list) else [None]:
                if not (isinstance(a, str) and ID_RE.match(a)):
                    errors.append("%s.aliases: must be a list of ids" % where)
                    continue
                ak = norm_key(a)
                if ak in keys and keys[ak] != pid:
                    errors.append("%s.aliases: %r collides with %r" % (where, a, keys[ak]))
                keys[ak] = pid
    if parts and humans != 1:
        errors.append("participants: exactly one human participant is required (found %d)" % humans)
    agents = [pid for pid, p in ids.items() if p.get("role") == "agent"]
    if parts and not agents:
        errors.append("participants: at least one agent is required")
    primary = t.get("primary_bot")
    if not (isinstance(primary, str) and primary in ids and ids[primary].get("role") == "agent"):
        errors.append("primary_bot: must name an agent participant (the bot of the 1:1 thread)")

    turns = t.get("turns", [])
    if not isinstance(turns, list):
        errors.append("turns: must be a list")
        turns = []
    for i, turn in enumerate(turns):
        where = "turns[%d]" % i
        if not isinstance(turn, dict):
            errors.append("%s: must be an object" % where)
            continue
        if turn.get("turn") != i + 1:
            errors.append("%s.turn: must be %d (turns are numbered 1..N in order)" % (where, i + 1))
        sp = turn.get("speaker")
        if not (isinstance(sp, str) and sp in ids):
            errors.append("%s.speaker: must name a participant" % where)
        if not isinstance(turn.get("text"), str):
            errors.append("%s.text: must be a string" % where)

    for key in ("summary_facts", "locked_invariants", "required_invariants"):
        if key in t:
            _check_str_list(t[key], key, errors)
    locked = t.get("locked_invariants", [])
    if isinstance(locked, list):
        for inv in t.get("required_invariants", []) if isinstance(t.get("required_invariants", []), list) else []:
            if inv not in locked:
                errors.append("required_invariants: %r is not in locked_invariants" % inv)

    w = t.get("snapshot_window", DEFAULT_WINDOW)
    if not (is_int(w) and 1 <= w <= MAX_WINDOW):
        errors.append("snapshot_window: must be an integer from 1 to %d" % MAX_WINDOW)

    arb = t.get("arbitration", {})
    if not isinstance(arb, dict):
        errors.append("arbitration: must be an object")
    else:
        for key in ("cooldown_ticks", "max_turns_per_window", "fairness_window_ticks"):
            if key in arb and not (is_int(arb[key]) and arb[key] >= (0 if key == "cooldown_ticks" else 1)):
                errors.append("arbitration.%s: must be a non-negative integer" % key)
        weights = arb.get("weights", {})
        if not isinstance(weights, dict):
            errors.append("arbitration.weights: must be an object")
        else:
            for key in ("priority", "relevance", "confidence", "fairness_penalty"):
                if key in weights and not (is_number(weights[key]) and weights[key] >= 0):
                    errors.append("arbitration.weights.%s: must be a number >= 0" % key)

    # Spend uses the voice bridge's exact schema and rules.
    sp = t.get("spend")
    proxy = dict(vb.starter_session())
    proxy["spend"] = sp
    errors.extend(e for e in vb.validate_session(proxy) if e.startswith("spend"))
    return errors


def validate_events(doc, thread=None):
    """Return validation errors for a text multiplex events document."""
    errors = []
    if not isinstance(doc, dict):
        return ["events: must be a JSON object"]
    if doc.get("schema") != EVENTS_SCHEMA:
        errors.append("schema: must be %r" % EVENTS_SCHEMA)
    events = doc.get("events")
    if not isinstance(events, list):
        return errors + ["events: must be a list"]
    backends = set()
    if isinstance(thread, dict) and isinstance(thread.get("spend"), dict) \
            and isinstance(thread["spend"].get("backends"), dict):
        backends = set(thread["spend"]["backends"])
    for i, e in enumerate(events):
        where = "events[%d]" % i
        if not isinstance(e, dict):
            errors.append("%s: must be an object" % where)
            continue
        t = e.get("type")
        if t not in EVENT_TYPES:
            errors.append("%s.type: must be one of %s" % (where, ", ".join(EVENT_TYPES)))
            continue
        if "backend" in e:
            if not (isinstance(e["backend"], str) and (not backends or e["backend"] in backends)):
                errors.append("%s.backend: must name a backend in thread spend.backends" % where)
        if t == "line":
            if not isinstance(e.get("line"), str):
                errors.append("%s.line: must be a string" % where)
        elif t == "reply":
            _check_id(e.get("bot"), where + ".bot", errors)
            p = e.get("priority", 1)
            if not (is_int(p) and 0 <= p <= 10):
                errors.append("%s.priority: must be an integer from 0 to 10" % where)
            for key in ("relevance", "confidence"):
                v = e.get(key, 0.5)
                if not (is_number(v) and 0 <= v <= 1):
                    errors.append("%s.%s: must be a number from 0 to 1" % (where, key))
            if e.get("interjection_type", "answer") not in INTERJECTION_TYPES:
                errors.append("%s.interjection_type: must be one of %s" % (where, ", ".join(INTERJECTION_TYPES)))
            if not isinstance(e.get("text", ""), str):
                errors.append("%s.text: must be a string" % where)
        elif t == "check_snapshot":
            _check_id(e.get("bot"), where + ".bot", errors)
            if "snapshot" in e and not isinstance(e["snapshot"], dict):
                errors.append("%s.snapshot: must be an object" % where)
    return errors


# --------------------------------------------------------------------------
# 2. Scoped context snapshot for a mid-thread hot-join
# --------------------------------------------------------------------------

def skills_fingerprint(participant):
    return sha256_of(sorted(participant.get("skills", [])))


def build_alias_index(participants):
    index = {}
    for p in participants:
        index[norm_key(p["id"])] = p["id"]
        for a in p.get("aliases", []):
            index[norm_key(a)] = p["id"]
    return index


def derive_summary_facts(thread, turns):
    """Explicit thread facts first, then 'Fact:'/'Decision:'/... lines from the window."""
    facts = []
    for f in thread.get("summary_facts", []):
        if f not in facts:
            facts.append(f)
    for turn in turns:
        for raw in turn["text"].splitlines():
            s = raw.strip()
            if s.lower().startswith(FACT_PREFIXES) and s not in facts:
                facts.append(s)
    out = []
    for f in facts[:MAX_FACTS]:
        out.append(f if len(f) <= MAX_FACT_CHARS else f[:MAX_FACT_CHARS - 3] + "...")
    return out


def build_snapshot(thread, bot_id, role, window=None, turns=None, joined_bots=None):
    """Build a compact, deterministic, SHA-256-sealed context snapshot."""
    turns = [dict(x) for x in (thread.get("turns", []) if turns is None else turns)]
    w = window if window is not None else thread.get("snapshot_window", DEFAULT_WINDOW)
    recent = turns[-w:] if w < len(turns) else list(turns)
    if recent:
        turn_range = [recent[0]["turn"], recent[-1]["turn"]]
    else:
        turn_range = [0, 0]
    primary = thread["primary_bot"]
    primary_p = next(p for p in thread["participants"] if p["id"] == primary)
    snapshot = {
        "schema": SNAPSHOT_SCHEMA,
        "thread_id": thread["thread_id"],
        "primary_bot": primary,
        "hot_joined_bot": bot_id,
        "hot_joined_role": role,
        "joined_at_turn": len(turns),
        "thread_turns_total": len(turns),
        "window": w,
        "turn_range": turn_range,
        "recent_turns": [{"turn": x["turn"], "speaker": x["speaker"], "text": x["text"]} for x in recent],
        "summary_facts": derive_summary_facts(thread, recent),
        "locked_invariants": list(thread.get("locked_invariants", [])),
        "required_invariants": list(thread.get("required_invariants", thread.get("locked_invariants", []))),
        "participants_at_join": sorted(joined_bots) if joined_bots is not None
        else sorted(p["id"] for p in thread["participants"]),
        "primary_bot_skills_sha256": skills_fingerprint(primary_p),
        "scope": "read-only handoff; the primary bot's skills and harness are not modified",
    }
    snapshot["context_snapshot_sha256"] = sha256_of(snapshot)
    return snapshot


def verify_snapshot(snapshot, thread=None, expected_bot=None):
    """Return (ok, reason). Fails closed on tampering or missing required invariants."""
    if not isinstance(snapshot, dict):
        return False, "SNAPSHOT_NOT_AN_OBJECT"
    for key in ("schema", "thread_id", "turn_range", "summary_facts", "locked_invariants",
                "context_snapshot_sha256"):
        if key not in snapshot:
            return False, "MISSING_FIELD:%s" % key
    if snapshot.get("schema") != SNAPSHOT_SCHEMA:
        return False, "SCHEMA_MISMATCH"
    sealed = snapshot.get("context_snapshot_sha256")
    if not isinstance(sealed, str):
        return False, "MISSING_FIELD:context_snapshot_sha256"
    payload = {k: v for k, v in snapshot.items() if k != "context_snapshot_sha256"}
    if sha256_of(payload) != sealed:
        return False, "SNAPSHOT_HASH_MISMATCH"
    locked = snapshot.get("locked_invariants")
    if not isinstance(locked, list):
        return False, "LOCKED_INVARIANTS_INVALID"
    required = snapshot.get("required_invariants", [])
    if thread is not None:
        required = list(thread.get("required_invariants", thread.get("locked_invariants", [])))
        if snapshot.get("thread_id") != thread.get("thread_id"):
            return False, "THREAD_ID_MISMATCH"
    for inv in required if isinstance(required, list) else [None]:
        if inv not in locked:
            return False, "MISSING_REQUIRED_INVARIANT:%s" % inv
    if expected_bot is not None and snapshot.get("hot_joined_bot") != expected_bot:
        return False, "SNAPSHOT_BOT_MISMATCH"
    return True, "SNAPSHOT_VERIFIED"


# --------------------------------------------------------------------------
# 3. Parallel fan-out, turn arbitration, spend gate
# --------------------------------------------------------------------------

class TextMultiplexer:
    def __init__(self, thread, events_doc, allow_paid=None, max_cost=None):
        self.thread = thread
        self.events = events_doc["events"]
        self.human = next(p["id"] for p in thread["participants"] if p["role"] == "human")
        self.primary = thread["primary_bot"]
        self.registry = {}
        for p in thread["participants"]:
            self.registry[p["id"]] = {
                "id": p["id"], "role": p["role"], "display_name": p.get("display_name", p["id"]),
                "aliases": list(p.get("aliases", [])), "skills": sorted(p.get("skills", [])),
            }
        self.alias_index = build_alias_index(list(self.registry.values()))
        self.active = sorted(pid for pid, p in self.registry.items() if p["role"] == "agent")
        self.skills_before = {pid: skills_fingerprint(p) for pid, p in self.registry.items()
                              if p["role"] == "agent"}
        self.turns = [dict(x) for x in thread.get("turns", [])]
        self.history_turns = len(self.turns)
        arb = dict(DEFAULT_ARBITRATION)
        arb.update({k: v for k, v in thread.get("arbitration", {}).items() if k != "weights"})
        self.weights = dict(DEFAULT_WEIGHTS_COPY())
        self.weights.update(thread.get("arbitration", {}).get("weights", {}))
        self.cooldown = arb["cooldown_ticks"]
        self.max_turns = arb["max_turns_per_window"]
        self.fair_window = arb["fairness_window_ticks"]
        self.gate = vb.SpendGate(thread["spend"], allow_paid, max_cost)
        self.trace = []
        self.snapshots = {}        # bot -> verified snapshot handed to it
        self.roles = {}            # bot -> hot-join role
        self.pending = None        # open fan-out awaiting replies
        self.rounds = []           # arbitrated rounds
        self.first_slots = []      # (tick, bot) of rank-1 placements
        self.last_first = {}
        self.stats = {
            "lines": 0, "lines_rejected": 0, "hot_joins": 0, "hot_joins_refused": 0,
            "leaves": 0, "fan_outs": 0, "parallel_fan_outs": 0, "replies_collected": 0,
            "replies_rejected": 0, "rounds_arbitrated": 0, "fairness_deferrals": 0,
            "snapshot_checks": 0, "snapshot_checks_failed": 0, "directives_rejected": 0,
        }
        self.status = "COMPLETED"
        self.blocked = None

    # -- helpers -----------------------------------------------------------
    def log(self, tick, action, **fields):
        entry = {"seq": len(self.trace) + 1, "tick": tick, "action": action}
        entry.update(fields)
        self.trace.append(entry)

    def resolve(self, mention):
        return self.alias_index.get(norm_key(mention))

    def active_agents(self):
        return sorted(self.active)

    def append_turn(self, speaker, text):
        self.turns.append({"turn": len(self.turns) + 1, "speaker": speaker, "text": text})
        return len(self.turns)

    def spend(self, tick, label, cost):
        ok, reason = self.gate.check(cost)
        if not ok:
            self.blocked = {"tick": tick, "turn": label, "backend": self.gate.active,
                            "estimated_usd": cost, "spent_usd": self.gate.total,
                            "max_cost_usd": self.gate.max_cost,
                            "allow_paid": self.gate.allow_paid, "reason": reason}
            self.status = "BLOCKED_SPEND_GATE"
            self.log(tick, "SPEND_GATE_BLOCKED", turn=label, backend=self.gate.active,
                     estimated_usd=cost, spent_usd=self.gate.total,
                     max_cost_usd=self.gate.max_cost, allow_paid=self.gate.allow_paid,
                     reason=reason)
            return False
        self.gate.charge(cost)
        if cost > 0 or self.gate.is_paid_backend():
            self.log(tick, "SPEND_RECORDED", turn=label, backend=self.gate.active,
                     cost_usd=cost, total_usd=self.gate.total)
        return True

    # -- hot-join / leave --------------------------------------------------
    def hot_join(self, tick, mention, role):
        bot = self.resolve(mention)
        if bot is not None and self.registry[bot]["role"] == "human":
            self.stats["directives_rejected"] += 1
            self.log(tick, "DIRECTIVE_REJECTED", directive="join", mention=mention,
                     reason="TARGET_IS_HUMAN")
            return
        if bot is not None and bot in self.active:
            self.stats["directives_rejected"] += 1
            self.log(tick, "DIRECTIVE_REJECTED", directive="join", bot=bot, reason="ALREADY_IN_THREAD")
            return
        if bot is None:
            bot = mention.lower()
            if bot in self.registry:
                self.stats["directives_rejected"] += 1
                self.log(tick, "DIRECTIVE_REJECTED", directive="join", mention=mention,
                         reason="ID_COLLISION")
                return
            self.registry[bot] = {"id": bot, "role": "agent", "display_name": mention,
                                  "aliases": [mention] if mention != bot else [], "skills": []}
            self.alias_index = build_alias_index(list(self.registry.values()))
        role = role or "specialist"
        snapshot = build_snapshot(self.thread, bot, role, turns=self.turns,
                                  joined_bots=sorted(self.active_agents() + [self.human]))
        ok, reason = verify_snapshot(snapshot, self.thread, expected_bot=bot)
        if not ok:
            self.stats["hot_joins_refused"] += 1
            self.log(tick, "HOT_JOIN_REFUSED", bot=bot, reason=reason,
                     context_snapshot_sha256=snapshot["context_snapshot_sha256"])
            if self.status == "COMPLETED":
                self.status = "HOT_JOIN_REFUSED"
            return
        self.snapshots[bot] = snapshot
        self.roles[bot] = role
        self.active.append(bot)
        self.stats["hot_joins"] += 1
        self.log(tick, "HOT_JOIN_SNAPSHOT_CREATED", bot=bot, role=role,
                 turn_range=snapshot["turn_range"], facts=len(snapshot["summary_facts"]),
                 locked_invariants=len(snapshot["locked_invariants"]),
                 context_snapshot_sha256=snapshot["context_snapshot_sha256"])
        self.log(tick, "HOT_JOIN_SNAPSHOT_VERIFIED", bot=bot, result=reason,
                 context_snapshot_sha256=snapshot["context_snapshot_sha256"])
        self.log(tick, "HOT_JOINED", bot=bot, role=role, joined_at_turn=snapshot["joined_at_turn"],
                 participants=self.active_agents() + [self.human],
                 primary_bot_skills_sha256=self.skills_before.get(self.primary),
                 primary_bot_skills_modified=False)

    def leave(self, tick, mention):
        bot = self.resolve(mention)
        if bot is None or bot not in self.active:
            self.stats["directives_rejected"] += 1
            self.log(tick, "DIRECTIVE_REJECTED", directive="leave", mention=mention,
                     reason="NOT_IN_THREAD")
            return
        if bot == self.primary:
            self.stats["directives_rejected"] += 1
            self.log(tick, "DIRECTIVE_REJECTED", directive="leave", bot=bot,
                     reason="PRIMARY_BOT_STAYS_IN_1_1_THREAD")
            return
        self.active.remove(bot)
        self.stats["leaves"] += 1
        self.log(tick, "BOT_LEFT", bot=bot, participants=self.active_agents() + [self.human])

    # -- fan-out -----------------------------------------------------------
    def on_line(self, tick, e):
        if not self.flush(tick):
            return False
        self.stats["lines"] += 1
        parsed = parse_address_line(e["line"])
        if parsed["errors"]:
            self.stats["lines_rejected"] += 1
            self.log(tick, "LINE_REJECTED", line=e["line"], errors=parsed["errors"])
            return True
        self.log(tick, "LINE_PARSED", kind=parsed["kind"],
                 directives=[d["op"] + ":@" + d["mention"] for d in parsed["directives"]],
                 targets=parsed["targets"], message=parsed["message"])
        for d in parsed["directives"]:
            if d["op"] == "join":
                self.hot_join(tick, d["mention"], d.get("role"))
            else:
                self.leave(tick, d["mention"])

        message = parsed["message"]
        if not message:
            if not parsed["directives"]:
                self.stats["lines_rejected"] += 1
                self.log(tick, "LINE_REJECTED", line=e["line"], errors=["empty line"])
            return True

        if parsed["targets"]:
            recipients = []
            unknown = []
            not_in_thread = []
            for mention in parsed["targets"]:
                bot = self.resolve(mention)
                if bot is None or (bot in self.registry and self.registry[bot]["role"] == "human"):
                    unknown.append(mention)
                elif bot not in self.active:
                    not_in_thread.append(bot)
                elif bot not in recipients:
                    recipients.append(bot)
            if unknown or not_in_thread:
                self.stats["lines_rejected"] += 1
                self.log(tick, "LINE_REJECTED", line=e["line"], unknown_targets=unknown,
                         targets_not_in_thread=not_in_thread)
                return True
        else:
            # Untargeted line: goes to the primary bot, plus every hot-joined bot still present.
            recipients = self.active_agents()

        self.append_turn(self.human, e["line"])
        backend = e.get("backend")
        self.pending = {"tick": tick, "line": e["line"], "message": message,
                        "recipients": sorted(recipients), "replies": [], "backend": backend}
        self.stats["fan_outs"] += 1
        if len(recipients) > 1:
            self.stats["parallel_fan_outs"] += 1
        deliveries = []
        for bot in sorted(recipients):
            d = {"bot": bot, "speaker_tag": "human:%s" % self.human, "message": message}
            if bot in self.snapshots:
                d["context_snapshot_sha256"] = self.snapshots[bot]["context_snapshot_sha256"]
            else:
                d["context"] = "own thread history"
            deliveries.append(d)
        self.log(tick, "FAN_OUT_DISPATCHED", mode="parallel" if len(recipients) > 1 else "single",
                 recipients=sorted(recipients), deliveries=deliveries,
                 backend=backend or self.gate.active)
        return True

    def on_reply(self, tick, e):
        bot = self.resolve(e["bot"]) or e["bot"]
        if self.pending is None:
            self.stats["replies_rejected"] += 1
            self.log(tick, "REPLY_REJECTED", bot=bot, reason="NO_OPEN_FAN_OUT")
            return True
        if bot not in self.pending["recipients"]:
            self.stats["replies_rejected"] += 1
            self.log(tick, "REPLY_REJECTED", bot=bot, reason="BOT_NOT_ADDRESSED",
                     recipients=self.pending["recipients"])
            return True
        reply = {
            "bot": bot, "tick": tick, "priority": e.get("priority", 1),
            "relevance": float(e.get("relevance", 0.5)), "confidence": float(e.get("confidence", 0.5)),
            "interjection_type": e.get("interjection_type", "answer"), "text": e.get("text", ""),
        }
        self.pending["replies"].append(reply)
        self.stats["replies_collected"] += 1
        self.log(tick, "REPLY_COLLECTED", bot=bot, priority=reply["priority"],
                 relevance=reply["relevance"], confidence=reply["confidence"],
                 interjection_type=reply["interjection_type"])
        return True

    def on_check(self, tick, e):
        bot = e["bot"]
        self.stats["snapshot_checks"] += 1
        if "snapshot" in e:
            snap = e["snapshot"]
        else:
            snap = self.snapshots.get(bot)
        if snap is None:
            ok, reason = False, "NO_SNAPSHOT_FOR_BOT"
        else:
            ok, reason = verify_snapshot(snap, self.thread, expected_bot=bot)
        if not ok:
            self.stats["snapshot_checks_failed"] += 1
        self.log(tick, "SNAPSHOT_CHECK", bot=bot, verified=ok, result=reason,
                 context_snapshot_sha256=(snap or {}).get("context_snapshot_sha256")
                 if isinstance(snap, dict) else None)
        return True

    # -- arbitration -------------------------------------------------------
    def first_slots_in_window(self, bot, tick):
        return sum(1 for t, b in self.first_slots if b == bot and tick - t <= self.fair_window)

    def score(self, reply, tick):
        w = self.weights
        bot = reply["bot"]
        base = (w["priority"] * reply["priority"] + w["relevance"] * reply["relevance"]
                + w["confidence"] * reply["confidence"])
        penalty = 0.0
        reasons = []
        last = self.last_first.get(bot)
        if last is not None and tick - last < self.cooldown:
            penalty += w["fairness_penalty"]
            reasons.append("cooldown")
        recent = self.first_slots_in_window(bot, tick)
        if recent >= self.max_turns:
            penalty += w["fairness_penalty"] * (recent - self.max_turns + 1)
            reasons.append("monopoly_window")
        return round(base - penalty, 6), round(base, 6), reasons

    def flush(self, tick):
        """Close the open fan-out: charge each delivered bot turn, then order and merge replies."""
        if self.pending is None:
            return True
        fan, self.pending = self.pending, None
        saved = self.gate.active
        if fan["backend"]:
            self.gate.active = fan["backend"]
        try:
            for bot in fan["recipients"]:
                cost = self.gate.estimate(llm_turns=1)
                if not self.spend(fan["tick"], "fan_out:%s" % bot, cost):
                    return False
        finally:
            self.gate.active = saved

        # One reply per bot: keep the bot's best (priority, relevance) candidate.
        best = {}
        for r in fan["replies"]:
            cur = best.get(r["bot"])
            if cur is None or (r["priority"], r["relevance"]) > (cur["priority"], cur["relevance"]):
                best[r["bot"]] = r
        missing = sorted(b for b in fan["recipients"] if b not in best)
        if missing:
            self.log(tick, "NO_REPLY", bots=missing)
        if not best:
            return True
        ranked = []
        for bot in sorted(best):
            sc, base, reasons = self.score(best[bot], tick)
            ranked.append({"reply": best[bot], "score": sc, "base_score": base, "fairness": reasons})
        ranked.sort(key=lambda x: (-x["score"], -x["reply"]["priority"], x["reply"]["bot"]))
        ranking = [{"rank": i + 1, "bot": x["reply"]["bot"], "score": x["score"],
                    "base_score": x["base_score"], "priority": x["reply"]["priority"],
                    "relevance": x["reply"]["relevance"],
                    "interjection_type": x["reply"]["interjection_type"],
                    "fairness_adjustments": x["fairness"]} for i, x in enumerate(ranked)]
        self.stats["rounds_arbitrated"] += 1
        self.log(tick, "ARBITRATION", replies=len(fan["replies"]), simultaneous=len(ranked) >= 2,
                 ranking=ranking)
        if len(ranked) >= 2:
            top_base = sorted(ranked, key=lambda x: (-x["base_score"], -x["reply"]["priority"],
                                                    x["reply"]["bot"]))[0]
            if top_base["reply"]["bot"] != ranked[0]["reply"]["bot"]:
                self.stats["fairness_deferrals"] += 1
                self.log(tick, "FAIRNESS_DEFERRAL", deferred=top_base["reply"]["bot"],
                         favored=ranked[0]["reply"]["bot"])
        top = ranked[0]["reply"]["bot"]
        self.first_slots.append((tick, top))
        self.last_first[top] = tick
        merged = [{"rank": i + 1, "speaker_tag": "agent:%s" % x["reply"]["bot"],
                   "text": x["reply"]["text"]} for i, x in enumerate(ranked)]
        for m in merged:
            self.append_turn(m["speaker_tag"].split(":", 1)[1], m["text"])
        self.rounds.append({"tick": fan["tick"], "line": fan["line"],
                            "recipients": fan["recipients"], "order": [m["speaker_tag"] for m in merged],
                            "merged": merged})
        self.log(tick, "RESPONSES_MERGED", order=[m["speaker_tag"] for m in merged],
                 merged_sha256=sha256_of(merged))
        return True

    # -- driver ------------------------------------------------------------
    def run(self):
        self.log(0, "THREAD_OPENED", thread_id=self.thread["thread_id"], history_turns=self.history_turns,
                 participants=self.active_agents() + [self.human], primary_bot=self.primary,
                 primary_bot_skills_sha256=self.skills_before.get(self.primary))
        events = self.events
        n = len(events)
        i = 0
        while i < n:
            e = events[i]
            tick = i + 1
            t = e["type"]
            ok = True
            if t == "line":
                ok = self.on_line(tick, e)
            elif t == "reply":
                ok = self.on_reply(tick, e)
            elif t == "check_snapshot":
                ok = self.on_check(tick, e)
            if not ok:
                break
            i += 1
        else:
            self.flush(n + 1)
        self.finish()
        return self.report()

    def finish(self):
        skills_after = {pid: skills_fingerprint(p) for pid, p in self.registry.items()
                        if p["role"] == "agent" and pid in self.skills_before}
        self.skills_after = skills_after
        self.skills_unchanged = skills_after == self.skills_before
        self.log(len(self.events) + 2, "THREAD_CHECKPOINTED", status=self.status,
                 total_cost_usd=self.gate.total, participants=self.active_agents() + [self.human],
                 skills_unchanged=self.skills_unchanged)

    def report(self):
        report = {
            "schema": REPORT_SCHEMA,
            "tool": TOOL,
            "tool_version": TOOL_VERSION,
            "branding": BRANDING,
            "thread_id": self.thread["thread_id"],
            "thread_sha256": sha256_of(self.thread),
            "status": self.status,
            "history_turns": self.history_turns,
            "spend": {
                "backend": self.gate.active,
                "backend_kind": self.gate.backend().get("kind"),
                "max_cost_usd": self.gate.max_cost,
                "allow_paid": self.gate.allow_paid,
                "total_cost_usd": self.gate.total,
                "paid_cost_usd": self.gate.paid_total,
            },
            "stats": dict(self.stats),
            "hot_joins": [
                {"bot": bot, "role": self.roles[bot],
                 "context_snapshot_sha256": self.snapshots[bot]["context_snapshot_sha256"],
                 "turn_range": self.snapshots[bot]["turn_range"]}
                for bot in sorted(self.snapshots) if bot in self.roles
            ],
            "context_snapshots": {bot: self.snapshots[bot] for bot in sorted(self.snapshots)},
            "skills_fingerprints": {
                "before": {k: self.skills_before[k] for k in sorted(self.skills_before)},
                "after": {k: self.skills_after[k] for k in sorted(self.skills_after)},
                "unchanged": self.skills_unchanged,
            },
            "final_participants": sorted(self.active_agents() + [self.human]),
            "rounds": self.rounds,
            "turns": self.turns,
            "trace": self.trace,
            "events_count": len(self.events),
        }
        if self.blocked:
            report["spend_block"] = dict(self.blocked)
        report["receipt"] = make_receipt(report)
        return report


def DEFAULT_WEIGHTS_COPY():
    return dict(vb.DEFAULT_WEIGHTS)


def make_receipt(report):
    payload = {k: v for k, v in report.items() if k != "receipt"}
    return {"schema": RECEIPT_SCHEMA, "algorithm": "sha256", "sha256": sha256_of(payload)}


def verify_receipt(report):
    if not isinstance(report, dict):
        return False, "report must be a JSON object"
    rec = report.get("receipt")
    if not isinstance(rec, dict) or not isinstance(rec.get("sha256"), str):
        return False, "report has no receipt"
    if rec.get("algorithm") != "sha256" or rec.get("schema") != RECEIPT_SCHEMA:
        return False, "receipt algorithm or schema mismatch"
    expected = make_receipt(report)["sha256"]
    if rec["sha256"] != expected:
        return False, "receipt mismatch: report content does not match its SHA-256 receipt"
    return True, "receipt verified: " + expected


def verify_report_snapshots(report):
    """Re-verify every embedded context snapshot. Returns a list of problems."""
    problems = []
    snaps = report.get("context_snapshots", {})
    if not isinstance(snaps, dict):
        return ["context_snapshots must be an object"]
    for bot in sorted(snaps):
        ok, reason = verify_snapshot(snaps[bot], expected_bot=bot)
        if not ok:
            problems.append("snapshot for %s: %s" % (bot, reason))
    return problems


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

def render_trace(report):
    lines = []
    lines.append("%s: %s %s" % (BRANDING, TOOL, TOOL_VERSION))
    lines.append("Thread: %s   Status: %s   History turns: %d" % (
        report["thread_id"], report["status"], report["history_turns"]))
    sp = report["spend"]
    lines.append("Spend: backend=%s (%s) total=$%.6f paid=$%.6f ceiling=$%.6f allow_paid=%s" % (
        sp["backend"], sp["backend_kind"], sp["total_cost_usd"], sp["paid_cost_usd"],
        sp["max_cost_usd"], str(sp["allow_paid"]).lower()))
    lines.append("")
    lines.append("Multiplex trace:")
    for t in report["trace"]:
        extra = {k: v for k, v in t.items() if k not in ("seq", "tick", "action")}
        detail = " ".join("%s=%s" % (k, canonical_json(v) if isinstance(v, (list, dict, bool)) else v)
                          for k, v in sorted(extra.items()))
        lines.append("  [%03d] tick %02d  %-26s %s" % (t["seq"], t["tick"], t["action"], detail))
    lines.append("")
    sk = report["skills_fingerprints"]
    lines.append("Skills fingerprints unchanged: %s" % str(sk["unchanged"]).lower())
    st = report["stats"]
    lines.append("Stats: " + " ".join("%s=%s" % (k, st[k]) for k in sorted(st)))
    lines.append("Receipt (sha256): " + report["receipt"]["sha256"])
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def _load(path):
    try:
        return load_json(path), None
    except vb.BridgeError as exc:
        return None, str(exc)


def cmd_parse(args):
    line = args.line
    parsed = parse_address_line(line)
    resolved = []
    thread = None
    if args.thread:
        thread, err = _load(args.thread)
        if err:
            print("ERROR: %s" % err, file=sys.stderr)
            return EXIT_USAGE
        errors = validate_thread(thread)
        if errors:
            print("INVALID thread:")
            for e in errors:
                print("  - " + e)
            return EXIT_GATE
        index = build_alias_index(thread["participants"])
        for m in parsed["targets"] + [d["mention"] for d in parsed["directives"]]:
            resolved.append({"mention": m, "bot": index.get(norm_key(m))})
    parsed["resolved"] = resolved
    if args.json:
        sys.stdout.write(pretty_json(parsed))
    else:
        print("kind: %s" % parsed["kind"])
        print("directives: %s" % (", ".join(
            "%s @%s%s" % (d["op"], d["mention"], ":" + d["role"] if d.get("role") else "")
            for d in parsed["directives"]) or "-"))
        print("targets: %s" % (", ".join("@" + t for t in parsed["targets"]) or "-"))
        print("message: %s" % (parsed["message"] or "-"))
        if resolved:
            print("resolved: %s" % ", ".join("%s -> %s" % (r["mention"], r["bot"] or "new/unknown")
                                             for r in resolved))
        for e in parsed["errors"]:
            print("error: %s" % e)
    return EXIT_GATE if parsed["errors"] else EXIT_OK


def cmd_hot_join(args):
    thread, err = _load(args.thread)
    if err:
        print("ERROR: %s" % err, file=sys.stderr)
        return EXIT_USAGE
    errors = validate_thread(thread)
    if errors:
        print("INVALID thread:")
        for e in errors:
            print("  - " + e)
        return EXIT_GATE
    if args.window is not None and not (1 <= args.window <= MAX_WINDOW):
        print("ERROR: --window must be from 1 to %d" % MAX_WINDOW, file=sys.stderr)
        return EXIT_USAGE
    mention = args.bot[1:] if args.bot.startswith("@") else args.bot
    if ":" in mention:
        mention, _, role_suffix = mention.partition(":")
        if args.role == "specialist" and role_suffix:
            args.role = role_suffix
    if not ID_RE.match(mention):
        print("ERROR: --bot must be a bot name", file=sys.stderr)
        return EXIT_USAGE
    if not ID_RE.match(args.role):
        print("ERROR: --role must be 1-64 letters, digits, '_', '.', '-'", file=sys.stderr)
        return EXIT_USAGE
    index = build_alias_index(thread["participants"])
    bot = index.get(norm_key(mention))
    if bot is not None:
        p = next(x for x in thread["participants"] if x["id"] == bot)
        if p["role"] == "human":
            print("REFUSED: @%s is the human participant" % mention)
            return EXIT_GATE
        if bot == thread["primary_bot"]:
            print("REFUSED: @%s is the primary bot already in this 1:1 thread" % mention)
            return EXIT_GATE
    else:
        bot = mention.lower()
    snap = build_snapshot(thread, bot, args.role, window=args.window)
    ok, reason = verify_snapshot(snap, thread, expected_bot=bot)
    if args.output:
        write_text(args.output, pretty_json(snap))
    sys.stdout.write(pretty_json(snap))
    print("%s: %s context_snapshot_sha256=%s" % ("VERIFIED" if ok else "REFUSED", reason,
                                                 snap["context_snapshot_sha256"]), file=sys.stderr)
    return EXIT_OK if ok else EXIT_GATE


def cmd_verify_snapshot(args):
    snap, err = _load(args.snapshot)
    if err:
        print("ERROR: %s" % err, file=sys.stderr)
        return EXIT_USAGE
    thread = None
    if args.thread:
        thread, err = _load(args.thread)
        if err:
            print("ERROR: %s" % err, file=sys.stderr)
            return EXIT_USAGE
    ok, reason = verify_snapshot(snap, thread)
    print(("snapshot verified: " if ok else "snapshot refused: ") + reason)
    return EXIT_OK if ok else EXIT_GATE


def cmd_simulate(args):
    thread, err = _load(args.thread)
    if err:
        print("ERROR: %s" % err, file=sys.stderr)
        return EXIT_USAGE
    ev, err = _load(args.events)
    if err:
        print("ERROR: %s" % err, file=sys.stderr)
        return EXIT_USAGE
    errors = validate_thread(thread)
    if not errors:
        errors = validate_events(ev, thread)
    if errors:
        print("INVALID input:")
        for e in errors:
            print("  - " + e)
        return EXIT_USAGE
    if args.max_cost is not None and args.max_cost < 0:
        print("ERROR: --max-cost must be >= 0", file=sys.stderr)
        return EXIT_USAGE
    if args.backend:
        if args.backend not in thread["spend"]["backends"]:
            print("ERROR: unknown backend %r" % args.backend, file=sys.stderr)
            return EXIT_USAGE
        thread = json.loads(json.dumps(thread))
        thread["spend"]["active_backend"] = args.backend
    allow_paid = True if args.allow_paid else None
    report = TextMultiplexer(thread, ev, allow_paid=allow_paid, max_cost=args.max_cost).run()
    report["events_sha256"] = sha256_of(ev)
    report["receipt"] = make_receipt(report)
    if args.output:
        write_text(args.output, pretty_json(report))
    if args.json:
        sys.stdout.write(pretty_json(report))
    else:
        sys.stdout.write(render_trace(report))
    return EXIT_OK if report["status"] == "COMPLETED" else EXIT_GATE


def cmd_verify_receipt(args):
    report, err = _load(args.report)
    if err:
        print("ERROR: %s" % err, file=sys.stderr)
        return EXIT_USAGE
    ok, msg = verify_receipt(report)
    problems = verify_report_snapshots(report) if isinstance(report, dict) else []
    print(msg)
    for p in problems:
        print("snapshot check failed: " + p)
    return EXIT_OK if ok and not problems else EXIT_GATE


def build_parser():
    p = argparse.ArgumentParser(
        prog="text_multiplex.py",
        description="%s: Text Hot-Join Multiplexer v1.1 (deterministic offline simulator)" % BRANDING)
    p.add_argument("--version", action="version", version="%s %s" % (TOOL, TOOL_VERSION))
    sub = p.add_subparsers(dest="command")

    a = sub.add_parser("parse", help="parse one address-bar line (@bot targets, +join/-leave directives)")
    a.add_argument("line")
    a.add_argument("--thread", help="also resolve @mentions against a thread manifest")
    a.add_argument("--json", action="store_true")
    a.set_defaults(func=cmd_parse)

    h = sub.add_parser("hot-join", help="build and verify the scoped context snapshot for a hot-join")
    h.add_argument("thread")
    h.add_argument("--bot", required=True)
    h.add_argument("--role", default="specialist")
    h.add_argument("--window", type=int, default=None, help="number of recent turns to include")
    h.add_argument("--output", help="also write the snapshot to this file")
    h.set_defaults(func=cmd_hot_join)

    vs = sub.add_parser("verify-snapshot", help="verify a context snapshot (fails closed if tampered)")
    vs.add_argument("snapshot")
    vs.add_argument("--thread", help="also check thread_id and the thread's required invariants")
    vs.set_defaults(func=cmd_verify_snapshot)

    s = sub.add_parser("simulate", help="run a deterministic mid-thread hot-join text simulation")
    s.add_argument("thread")
    s.add_argument("events")
    s.add_argument("--allow-paid", action="store_true",
                   help="explicitly opt in to a hosted paid backend (still bounded by the ceiling)")
    s.add_argument("--max-cost", type=float, default=None,
                   help="override spend.max_cost_usd for this run")
    s.add_argument("--backend", help="override spend.active_backend for this run")
    s.add_argument("--json", action="store_true", help="print the JSON report instead of the trace")
    s.add_argument("--output", help="write the JSON report with its receipt to this file")
    s.set_defaults(func=cmd_simulate)

    r = sub.add_parser("verify-receipt", help="recompute a report's SHA-256 receipt and re-verify snapshots")
    r.add_argument("report")
    r.set_defaults(func=cmd_verify_receipt)
    return p


def main(argv=None):
    parser = build_parser()
    args = parser.parse_args(argv)
    if not getattr(args, "command", None):
        parser.print_help()
        return EXIT_USAGE
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
