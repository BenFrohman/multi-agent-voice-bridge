#!/usr/bin/env python3
"""GBS Playbook 10 // Sven: Multi-Agent Voice Conference Bridge.

A deterministic, stdlib-only reference model of a conference layer where one
human and N AI agents share a single live session:

  * ConferenceRoom   - one shared room; agents join and leave mid-call (no 1:1 transfers)
  * CueBus           - broadcasts every turn to all joined agents with speaker tags,
                       logical ticks, and a rolling shared transcript; collects
                       simultaneous lightweight cue intents
  * FloorController  - deterministic turn-taking: human hard barge-in, priority +
                       relevance + fairness arbitration of simultaneous cues,
                       optional brief tagged overlap, and a $0.00-default spend gate

No audio, network, or paid API is touched. Time is a logical tick (event
sequence number), so reports and SHA-256 receipts are reproducible byte for byte.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import re
import sys

TOOL = "multi-agent-voice-bridge"
TOOL_VERSION = "1.0.0"
BRANDING = "GBS Playbook 10 // Sven"
SESSION_SCHEMA = "gbs.voice-bridge.session.v1"
EVENTS_SCHEMA = "gbs.voice-bridge.events.v1"
REPORT_SCHEMA = "gbs.voice-bridge.report.v1"
RECEIPT_SCHEMA = "gbs.voice-bridge.receipt.v1"

ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")
INTERJECTION_TYPES = ("answer", "fact_check", "creative_note", "blocker")
CUE_INTENTS = ("raise_hand",)
BACKEND_KINDS = ("local_open_weight", "hosted_paid")
COST_KEYS = ("stt_usd_per_audio_second", "tts_usd_per_audio_second", "llm_usd_per_turn")
EVENT_TYPES = ("utterance", "cue", "join", "leave", "agent_done", "list_participants")

EXIT_OK = 0
EXIT_GATE = 1     # invalid manifest, blocked spend gate, or receipt mismatch
EXIT_USAGE = 2


class BridgeError(Exception):
    """A user-facing input error."""


# --------------------------------------------------------------------------
# Canonical JSON, hashing, IO
# --------------------------------------------------------------------------

def canonical_json(obj):
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True)


def pretty_json(obj):
    return json.dumps(obj, sort_keys=True, indent=2, ensure_ascii=True) + "\n"


def sha256_of(obj):
    return hashlib.sha256(canonical_json(obj).encode("ascii")).hexdigest()


def load_json(path):
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return json.load(fh)
    except OSError as exc:
        raise BridgeError("cannot read %s: %s" % (os.path.basename(path), exc.strerror))
    except ValueError as exc:
        raise BridgeError("%s is not valid JSON: %s" % (os.path.basename(path), exc))


def write_text(path, text):
    with open(path, "w", encoding="utf-8") as fh:
        fh.write(text)


def is_number(x):
    return isinstance(x, (int, float)) and not isinstance(x, bool) and math.isfinite(x)


def is_int(x):
    return isinstance(x, int) and not isinstance(x, bool)


def usd(x):
    return round(float(x) + 0.0, 6)


# --------------------------------------------------------------------------
# Validation
# --------------------------------------------------------------------------

def _check_id(value, where, errors):
    if not (isinstance(value, str) and ID_RE.match(value)):
        errors.append("%s: must be an id of 1-64 letters, digits, '_', '.', '-'" % where)
        return False
    return True


def _check_participant(p, where, errors):
    if not isinstance(p, dict):
        errors.append("%s: participant must be an object" % where)
        return
    _check_id(p.get("id"), where + ".id", errors)
    if p.get("role") not in ("human", "agent"):
        errors.append("%s.role: must be 'human' or 'agent'" % where)
    if "display_name" in p and not isinstance(p["display_name"], str):
        errors.append("%s.display_name: must be a string" % where)


def validate_session(s):
    """Return a list of validation errors for a session manifest (empty = valid)."""
    errors = []
    if not isinstance(s, dict):
        return ["session: must be a JSON object"]
    if s.get("schema") != SESSION_SCHEMA:
        errors.append("schema: must be %r" % SESSION_SCHEMA)
    _check_id(s.get("session_id"), "session_id", errors)

    parts = s.get("participants")
    if not isinstance(parts, list) or not parts:
        errors.append("participants: must be a non-empty list")
        parts = []
    seen = set()
    humans = 0
    for i, p in enumerate(parts):
        _check_participant(p, "participants[%d]" % i, errors)
        if isinstance(p, dict):
            pid = p.get("id")
            if isinstance(pid, str):
                if pid in seen:
                    errors.append("participants[%d].id: duplicate id %r" % (i, pid))
                seen.add(pid)
            if p.get("role") == "human":
                humans += 1
    if parts and humans != 1:
        errors.append("participants: exactly one human participant is required (found %d)" % humans)

    fc = s.get("floor_control")
    if not isinstance(fc, dict):
        errors.append("floor_control: must be an object")
        fc = {}
    if not isinstance(fc.get("human_hard_barge_in", True), bool):
        errors.append("floor_control.human_hard_barge_in: must be a boolean")
    if fc.get("human_hard_barge_in", True) is False:
        errors.append("floor_control.human_hard_barge_in: must be true (hard barge-in is mandatory)")
    if not isinstance(fc.get("allow_brief_overlap", False), bool):
        errors.append("floor_control.allow_brief_overlap: must be a boolean")
    m = fc.get("max_simultaneous_speakers", 1)
    if not (is_int(m) and 1 <= m <= 4):
        errors.append("floor_control.max_simultaneous_speakers: must be an integer from 1 to 4")
    for key, default, lo in (("cooldown_ticks", 6, 0), ("max_turns_per_window", 2, 1),
                             ("fairness_window_ticks", 12, 1), ("brief_overlap_max_ms", 1500, 1)):
        v = fc.get(key, default)
        if not (is_int(v) and v >= lo):
            errors.append("floor_control.%s: must be an integer >= %d" % (key, lo))
    w = fc.get("weights", {})
    if not isinstance(w, dict):
        errors.append("floor_control.weights: must be an object")
    else:
        for key in ("priority", "relevance", "confidence", "fairness_penalty"):
            if key in w and not (is_number(w[key]) and w[key] >= 0):
                errors.append("floor_control.weights.%s: must be a number >= 0" % key)

    sp = s.get("spend")
    if not isinstance(sp, dict):
        errors.append("spend: must be an object")
        sp = {}
    mc = sp.get("max_cost_usd", 0.0)
    if not (is_number(mc) and mc >= 0):
        errors.append("spend.max_cost_usd: must be a number >= 0")
    if not isinstance(sp.get("allow_paid", False), bool):
        errors.append("spend.allow_paid: must be a boolean")
    backends = sp.get("backends")
    if not isinstance(backends, dict) or not backends:
        errors.append("spend.backends: must be a non-empty object")
        backends = {}
    for name in sorted(backends):
        b = backends[name]
        where = "spend.backends.%s" % name
        if not _check_id(name, "spend.backends key", errors):
            continue
        if not isinstance(b, dict):
            errors.append("%s: must be an object" % where)
            continue
        if b.get("kind") not in BACKEND_KINDS:
            errors.append("%s.kind: must be one of %s" % (where, ", ".join(BACKEND_KINDS)))
        for key in COST_KEYS:
            v = b.get(key, 0.0)
            if not (is_number(v) and v >= 0):
                errors.append("%s.%s: must be a number >= 0" % (where, key))
        if b.get("kind") == "local_open_weight":
            for key in COST_KEYS:
                v = b.get(key, 0.0)
                if is_number(v) and v > 0:
                    errors.append("%s.%s: local_open_weight backends must cost 0" % (where, key))
    ab = sp.get("active_backend")
    if not (isinstance(ab, str) and ab in backends):
        errors.append("spend.active_backend: must name a backend in spend.backends")

    tw = s.get("transcript_window", 8)
    if not (is_int(tw) and tw >= 1):
        errors.append("transcript_window: must be an integer >= 1")
    return errors


def validate_events(doc, session=None):
    """Return a list of validation errors for an events document (empty = valid)."""
    errors = []
    if not isinstance(doc, dict):
        return ["events: must be a JSON object"]
    if doc.get("schema") != EVENTS_SCHEMA:
        errors.append("schema: must be %r" % EVENTS_SCHEMA)
    events = doc.get("events")
    if not isinstance(events, list):
        return errors + ["events: must be a list"]
    known = set()
    if isinstance(session, dict) and isinstance(session.get("participants"), list):
        known = {p.get("id") for p in session["participants"] if isinstance(p, dict)}
    backends = set()
    if isinstance(session, dict) and isinstance(session.get("spend"), dict) \
            and isinstance(session["spend"].get("backends"), dict):
        backends = set(session["spend"]["backends"])
    for i, e in enumerate(events):
        where = "events[%d]" % i
        if not isinstance(e, dict):
            errors.append("%s: must be an object" % where)
            continue
        t = e.get("type")
        if t not in EVENT_TYPES:
            errors.append("%s.type: must be one of %s" % (where, ", ".join(EVENT_TYPES)))
            continue
        if t == "utterance":
            _check_id(e.get("speaker"), where + ".speaker", errors)
            if not isinstance(e.get("text"), str):
                errors.append("%s.text: must be a string" % where)
            d = e.get("duration_ms", 2000)
            if not (is_int(d) and d > 0):
                errors.append("%s.duration_ms: must be a positive integer" % where)
        elif t == "cue":
            _check_id(e.get("agent"), where + ".agent", errors)
            if e.get("intent", "raise_hand") not in CUE_INTENTS:
                errors.append("%s.intent: must be one of %s" % (where, ", ".join(CUE_INTENTS)))
            p = e.get("priority", 1)
            if not (is_int(p) and 0 <= p <= 10):
                errors.append("%s.priority: must be an integer from 0 to 10" % where)
            for key, default in (("relevance", 0.5), ("confidence", 0.5)):
                v = e.get(key, default)
                if not (is_number(v) and 0 <= v <= 1):
                    errors.append("%s.%s: must be a number from 0 to 1" % (where, key))
            if e.get("interjection_type", "answer") not in INTERJECTION_TYPES:
                errors.append("%s.interjection_type: must be one of %s" % (where, ", ".join(INTERJECTION_TYPES)))
            ms = e.get("estimated_ms", 3000)
            if not (is_int(ms) and ms > 0):
                errors.append("%s.estimated_ms: must be a positive integer" % where)
            if "text" in e and not isinstance(e["text"], str):
                errors.append("%s.text: must be a string" % where)
            if "in_reply_to_tick" in e and not (is_int(e["in_reply_to_tick"]) and e["in_reply_to_tick"] >= 1):
                errors.append("%s.in_reply_to_tick: must be a positive integer" % where)
        elif t == "join":
            _check_participant(e.get("participant"), where + ".participant", errors)
            if isinstance(e.get("participant"), dict) and e["participant"].get("role") != "agent":
                errors.append("%s.participant.role: only agents can join mid-call" % where)
        elif t in ("leave", "agent_done"):
            key = "participant" if t == "leave" else "agent"
            _check_id(e.get(key), where + "." + key, errors)
    return errors


# --------------------------------------------------------------------------
# Shared conference room
# --------------------------------------------------------------------------

class ConferenceRoom:
    """One shared session holding the human plus N dynamically joined agents."""

    def __init__(self, session_id, participants):
        self.session_id = session_id
        self.participants = {}
        self.order = []
        for p in participants:
            self.join(p)

    def join(self, participant):
        pid = participant["id"]
        if pid in self.participants:
            raise BridgeError("participant %r is already in the room" % pid)
        entry = {"id": pid, "role": participant["role"],
                 "display_name": participant.get("display_name", pid)}
        self.participants[pid] = entry
        self.order.append(pid)
        return entry

    def leave(self, pid):
        if pid not in self.participants:
            raise BridgeError("participant %r is not in the room" % pid)
        del self.participants[pid]
        self.order.remove(pid)

    def role(self, pid):
        p = self.participants.get(pid)
        return p["role"] if p else None

    def agents(self):
        return sorted(pid for pid, p in self.participants.items() if p["role"] == "agent")

    def humans(self):
        return sorted(pid for pid, p in self.participants.items() if p["role"] == "human")

    def list_participants(self):
        return [dict(self.participants[pid]) for pid in sorted(self.participants)]


# --------------------------------------------------------------------------
# Simultaneous cue bus
# --------------------------------------------------------------------------

class CueBus:
    """Broadcasts every turn to all joined agents and collects cue intents."""

    def __init__(self, window):
        self.window = window
        self.transcript = []   # full shared transcript
        self.pending = []      # cue intents awaiting arbitration
        self.broadcasts = []   # delivery log

    def broadcast(self, tick, speaker, role, text, recipients, kind):
        entry = {"tick": tick, "speaker": speaker, "speaker_tag": "%s:%s" % (role, speaker),
                 "kind": kind, "text": text}
        self.transcript.append(entry)
        delivery = {
            "tick": tick,
            "speaker_tag": entry["speaker_tag"],
            "delivered_to": sorted(recipients),
            "context": [dict(x) for x in self.transcript[-self.window:]],
        }
        self.broadcasts.append(delivery)
        return delivery

    def raise_cue(self, cue):
        self.pending.append(cue)

    def drain_cues(self):
        batch, self.pending = self.pending, []
        return batch


# --------------------------------------------------------------------------
# Floor controller, barge-in arbiter, spend gate
# --------------------------------------------------------------------------

DEFAULT_WEIGHTS = {"priority": 1.0, "relevance": 2.0, "confidence": 1.0, "fairness_penalty": 3.0}


class SpendGate:
    """Tracks estimated voice cost per turn; fails closed on unapproved paid spend."""

    def __init__(self, spend, allow_paid=None, max_cost=None):
        self.backends = spend["backends"]
        self.active = spend["active_backend"]
        self.max_cost = usd(spend.get("max_cost_usd", 0.0) if max_cost is None else max_cost)
        self.allow_paid = bool(spend.get("allow_paid", False) if allow_paid is None else allow_paid)
        self.total = 0.0
        self.paid_total = 0.0

    def backend(self):
        return self.backends[self.active]

    def estimate(self, stt_ms=0, tts_ms=0, llm_turns=0):
        b = self.backend()
        cost = (stt_ms / 1000.0) * b.get("stt_usd_per_audio_second", 0.0)
        cost += (tts_ms / 1000.0) * b.get("tts_usd_per_audio_second", 0.0)
        cost += llm_turns * b.get("llm_usd_per_turn", 0.0)
        return usd(cost)

    def is_paid_backend(self):
        return self.backend().get("kind") == "hosted_paid"

    def check(self, cost):
        """Return (allowed, reason)."""
        projected = usd(self.total + cost)
        if self.is_paid_backend() and not self.allow_paid:
            return False, "PAID_BACKEND_NOT_ALLOWED"
        if projected > self.max_cost + 1e-9:
            return False, "CEILING_EXCEEDED"
        return True, "WITHIN_GATE"

    def charge(self, cost):
        self.total = usd(self.total + cost)
        if self.is_paid_backend():
            self.paid_total = usd(self.paid_total + cost)


class FloorController:
    def __init__(self, session, events_doc, allow_paid=None, max_cost=None):
        self.session = session
        self.events = events_doc["events"]
        fc = session.get("floor_control", {})
        self.barge_in = fc.get("human_hard_barge_in", True)
        self.allow_overlap = fc.get("allow_brief_overlap", False)
        self.max_speakers = fc.get("max_simultaneous_speakers", 1)
        self.cooldown = fc.get("cooldown_ticks", 6)
        self.max_turns = fc.get("max_turns_per_window", 2)
        self.fair_window = fc.get("fairness_window_ticks", 12)
        self.overlap_max_ms = fc.get("brief_overlap_max_ms", 1500)
        self.weights = dict(DEFAULT_WEIGHTS)
        self.weights.update(fc.get("weights", {}))
        self.room = ConferenceRoom(session["session_id"], session["participants"])
        self.bus = CueBus(session.get("transcript_window", 8))
        self.gate = SpendGate(session["spend"], allow_paid, max_cost)
        self.trace = []
        self.speaking = {}        # agent -> {"tick": start tick, "cue": cue}
        self.queue = []           # arbitrated cues waiting for the floor
        self.grants = []          # (tick, agent) of every floor grant
        self.last_grant = {}      # agent -> tick
        self.stats = {
            "human_barge_ins": 0, "agent_turns_granted": 0, "agent_turns_interrupted": 0,
            "simultaneous_cue_batches": 0, "overlaps_allowed": 0, "cues_rejected": 0,
            "joins": 0, "leaves": 0, "fairness_deferrals": 0,
        }
        self.status = "COMPLETED"
        self.blocked = None

    # -- trace helpers -----------------------------------------------------
    def log(self, tick, action, **fields):
        entry = {"seq": len(self.trace) + 1, "tick": tick, "action": action}
        entry.update(fields)
        self.trace.append(entry)

    # -- spend -------------------------------------------------------------
    def spend(self, tick, label, cost):
        ok, reason = self.gate.check(cost)
        if not ok:
            self.stats_block = {"tick": tick, "turn": label, "backend": self.gate.active,
                                "estimated_usd": cost, "spent_usd": self.gate.total,
                                "max_cost_usd": self.gate.max_cost,
                                "allow_paid": self.gate.allow_paid, "reason": reason}
            self.blocked = self.stats_block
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

    # -- arbitration -------------------------------------------------------
    def turns_in_window(self, agent, tick):
        return sum(1 for t, a in self.grants if a == agent and tick - t <= self.fair_window)

    def score(self, cue, tick):
        w = self.weights
        agent = cue["agent"]
        base = (w["priority"] * cue["priority"] + w["relevance"] * cue["relevance"]
                + w["confidence"] * cue["confidence"])
        penalty = 0.0
        reasons = []
        last = self.last_grant.get(agent)
        if last is not None and tick - last < self.cooldown:
            penalty += w["fairness_penalty"]
            reasons.append("cooldown")
        recent = self.turns_in_window(agent, tick)
        if recent >= self.max_turns:
            penalty += w["fairness_penalty"] * (recent - self.max_turns + 1)
            reasons.append("monopoly_window")
        return round(base - penalty, 6), round(base, 6), reasons

    def arbitrate(self, tick):
        batch = self.bus.drain_cues()
        if not batch:
            return
        # One cue per agent per batch: keep the agent's best-priority cue.
        best = {}
        for cue in batch:
            cur = best.get(cue["agent"])
            if cur is None or (cue["priority"], cue["relevance"]) > (cur["priority"], cur["relevance"]):
                best[cue["agent"]] = cue
        ranked = []
        for agent in sorted(best):
            cue = best[agent]
            sc, base, reasons = self.score(cue, tick)
            ranked.append({"cue": cue, "score": sc, "base_score": base, "fairness": reasons})
        ranked.sort(key=lambda r: (-r["score"], -r["cue"]["priority"], r["cue"]["agent"]))
        if len(ranked) >= 2:
            self.stats["simultaneous_cue_batches"] += 1
        ranking = [{"rank": i + 1, "agent": r["cue"]["agent"], "score": r["score"],
                    "base_score": r["base_score"], "priority": r["cue"]["priority"],
                    "interjection_type": r["cue"]["interjection_type"],
                    "fairness_adjustments": r["fairness"]} for i, r in enumerate(ranked)]
        self.log(tick, "ARBITRATION", cues=len(batch), simultaneous=len(ranked) >= 2, ranking=ranking)
        if len(ranked) >= 2:
            top_base = sorted(ranked, key=lambda r: (-r["base_score"], -r["cue"]["priority"],
                                                    r["cue"]["agent"]))[0]
            if top_base["cue"]["agent"] != ranked[0]["cue"]["agent"]:
                self.stats["fairness_deferrals"] += 1
                self.log(tick, "FAIRNESS_DEFERRAL", deferred=top_base["cue"]["agent"],
                         favored=ranked[0]["cue"]["agent"])

        speaking_now = sorted(self.speaking)
        if speaking_now:
            # Floor busy: brief tagged overlap only when enabled and within the speaker cap.
            for r in ranked:
                cue = r["cue"]
                if (self.allow_overlap and cue["estimated_ms"] <= self.overlap_max_ms
                        and len(self.speaking) < self.max_speakers
                        and cue["agent"] not in self.speaking):
                    self.grant(tick, cue, overlap_with=speaking_now)
                else:
                    self.queue.append(cue)
                    self.log(tick, "QUEUED", agent=cue["agent"], reason="FLOOR_BUSY",
                             speaking=sorted(self.speaking))
            return

        self.queue.extend(r["cue"] for r in ranked)
        self.promote(tick)

    def promote(self, tick):
        if self.speaking or not self.queue:
            return
        # Re-rank the queue at promotion time so fairness reflects the latest grants.
        rescored = []
        for cue in self.queue:
            sc, _, _ = self.score(cue, tick)
            rescored.append((sc, cue))
        rescored.sort(key=lambda x: (-x[0], -x[1]["priority"], x[1]["agent"]))
        self.queue = [c for _, c in rescored]
        first = self.queue.pop(0)
        self.grant(tick, first)
        rest = []
        for cue in self.queue:
            if (self.allow_overlap and cue["estimated_ms"] <= self.overlap_max_ms
                    and len(self.speaking) < self.max_speakers):
                self.grant(tick, cue, overlap_with=[first["agent"]])
            else:
                rest.append(cue)
        self.queue = rest
        for cue in rest:
            self.log(tick, "QUEUED", agent=cue["agent"], reason="WAITING_FOR_TURN")

    def grant(self, tick, cue, overlap_with=None):
        agent = cue["agent"]
        cost = self.gate.estimate(tts_ms=cue["estimated_ms"], llm_turns=1)
        if not self.spend(tick, "agent_turn:%s" % agent, cost):
            return False
        self.speaking[agent] = {"tick": tick, "cue": cue}
        self.grants.append((tick, agent))
        self.last_grant[agent] = tick
        self.stats["agent_turns_granted"] += 1
        if overlap_with:
            self.stats["overlaps_allowed"] += 1
            self.log(tick, "BRIEF_OVERLAP_GRANTED", agent=agent, overlap_with=sorted(overlap_with),
                     interjection_type=cue["interjection_type"], estimated_ms=cue["estimated_ms"])
        else:
            self.log(tick, "FLOOR_GRANTED", agent=agent, interjection_type=cue["interjection_type"],
                     estimated_ms=cue["estimated_ms"])
        text = cue.get("text", "")
        recipients = [a for a in self.room.agents() if a != agent]
        self.bus.broadcast(tick, agent, "agent", text, recipients, "agent_turn")
        self.log(tick, "CUE_BROADCAST", speaker_tag="agent:%s" % agent,
                 delivered_to=sorted(recipients))
        return True

    # -- event handlers ----------------------------------------------------
    def on_utterance(self, tick, e):
        speaker = e["speaker"]
        role = self.room.role(speaker)
        if role is None:
            self.log(tick, "EVENT_REJECTED", reason="UNKNOWN_SPEAKER", speaker=speaker)
            return True
        duration = e.get("duration_ms", 2000)
        if role == "human":
            cost = self.gate.estimate(stt_ms=duration)
            if not self.spend(tick, "human_utterance:%s" % speaker, cost):
                return False
            if self.speaking and self.barge_in:
                for agent in sorted(self.speaking):
                    started = self.speaking[agent]["tick"]
                    self.stats["agent_turns_interrupted"] += 1
                    self.log(tick, "INTERRUPTED_BY_HUMAN", agent=agent, started_tick=started,
                             human=speaker)
                self.speaking = {}
                self.stats["human_barge_ins"] += 1
            if self.queue or self.bus.pending:
                stale = sorted({c["agent"] for c in self.queue} | {c["agent"] for c in self.bus.pending})
                self.log(tick, "CUES_SUPERSEDED", agents=stale, reason="NEW_HUMAN_UTTERANCE")
                self.queue = []
                self.bus.pending = []
            self.log(tick, "FLOOR_YIELDED_TO_HUMAN", human=speaker)
            recipients = self.room.agents()
            self.bus.broadcast(tick, speaker, "human", e["text"], recipients, "human_utterance")
            self.log(tick, "CUE_BROADCAST", speaker_tag="human:%s" % speaker,
                     delivered_to=sorted(recipients),
                     context_turns=len(self.bus.transcript[-self.bus.window:]))
            return True
        # An agent speaking without a granted floor is rejected; turns go through cues.
        self.log(tick, "EVENT_REJECTED", reason="AGENT_UTTERANCE_WITHOUT_FLOOR", speaker=speaker)
        return True

    def on_cue(self, tick, e):
        agent = e["agent"]
        if self.room.role(agent) != "agent":
            self.stats["cues_rejected"] += 1
            self.log(tick, "CUE_REJECTED", agent=agent,
                     reason="NOT_A_JOINED_AGENT")
            return
        cue = {
            "agent": agent, "tick": tick, "intent": e.get("intent", "raise_hand"),
            "priority": e.get("priority", 1), "relevance": float(e.get("relevance", 0.5)),
            "confidence": float(e.get("confidence", 0.5)),
            "interjection_type": e.get("interjection_type", "answer"),
            "estimated_ms": e.get("estimated_ms", 3000), "text": e.get("text", ""),
        }
        if "in_reply_to_tick" in e:
            cue["in_reply_to_tick"] = e["in_reply_to_tick"]
        self.bus.raise_cue(cue)
        self.log(tick, "CUE_RAISED", agent=agent, intent=cue["intent"], priority=cue["priority"],
                 relevance=cue["relevance"], confidence=cue["confidence"],
                 interjection_type=cue["interjection_type"], estimated_ms=cue["estimated_ms"])

    def on_join(self, tick, e):
        p = e["participant"]
        try:
            self.room.join(p)
        except BridgeError:
            self.log(tick, "EVENT_REJECTED", reason="ALREADY_JOINED", participant=p["id"])
            return
        self.stats["joins"] += 1
        self.log(tick, "PARTICIPANT_JOINED", participant=p["id"], role="agent",
                 participants=sorted(self.room.participants))

    def on_leave(self, tick, e):
        pid = e["participant"]
        if pid not in self.room.participants:
            self.log(tick, "EVENT_REJECTED", reason="NOT_IN_ROOM", participant=pid)
            return
        if self.room.role(pid) == "human":
            self.log(tick, "EVENT_REJECTED", reason="HUMAN_CANNOT_LEAVE_SESSION", participant=pid)
            return
        self.room.leave(pid)
        self.stats["leaves"] += 1
        if pid in self.speaking:
            del self.speaking[pid]
            self.log(tick, "TURN_ENDED", agent=pid, reason="LEFT_ROOM")
        self.queue = [c for c in self.queue if c["agent"] != pid]
        self.bus.pending = [c for c in self.bus.pending if c["agent"] != pid]
        self.log(tick, "PARTICIPANT_LEFT", participant=pid,
                 participants=sorted(self.room.participants))
        self.promote(tick)

    def on_done(self, tick, e):
        agent = e["agent"]
        if agent not in self.speaking:
            self.log(tick, "EVENT_REJECTED", reason="AGENT_NOT_SPEAKING", agent=agent)
            return True
        info = self.speaking.pop(agent)
        self.log(tick, "TURN_COMPLETED", agent=agent, started_tick=info["tick"])
        if not self.speaking:
            self.promote(tick)
        return self.status != "BLOCKED_SPEND_GATE"

    # -- driver ------------------------------------------------------------
    def run(self):
        self.log(0, "ROOM_OPENED", session_id=self.room.session_id,
                 participants=sorted(self.room.participants),
                 backend=self.gate.active, max_cost_usd=self.gate.max_cost,
                 allow_paid=self.gate.allow_paid)
        n = len(self.events)
        for i, e in enumerate(self.events):
            tick = i + 1
            t = e["type"]
            if t != "cue" and self.bus.pending:
                self.arbitrate(tick)
                if self.status == "BLOCKED_SPEND_GATE":
                    break
            ok = True
            if t == "utterance":
                ok = self.on_utterance(tick, e)
            elif t == "cue":
                self.on_cue(tick, e)
            elif t == "join":
                self.on_join(tick, e)
            elif t == "leave":
                self.on_leave(tick, e)
            elif t == "agent_done":
                ok = self.on_done(tick, e)
            elif t == "list_participants":
                self.log(tick, "PARTICIPANTS_LISTED", participants=self.room.list_participants())
            if not ok:
                break
            if i == n - 1 and self.bus.pending:
                self.arbitrate(tick)
        else:
            end_tick = n + 1
            if self.status != "BLOCKED_SPEND_GATE":
                for agent in sorted(self.speaking):
                    self.log(end_tick, "TURN_COMPLETED", agent=agent,
                             started_tick=self.speaking[agent]["tick"], reason="SESSION_END")
                self.speaking = {}
                if self.queue:
                    self.log(end_tick, "QUEUE_REMAINING", agents=[c["agent"] for c in self.queue])
        self.log(len(self.events) + 2, "SESSION_CLOSED", status=self.status,
                 total_cost_usd=self.gate.total)
        return self.report()

    def report(self):
        report = {
            "schema": REPORT_SCHEMA,
            "tool": TOOL,
            "tool_version": TOOL_VERSION,
            "branding": BRANDING,
            "session_id": self.session["session_id"],
            "session_sha256": sha256_of(self.session),
            "status": self.status,
            "spend": {
                "backend": self.gate.active,
                "backend_kind": self.gate.backend().get("kind"),
                "max_cost_usd": self.gate.max_cost,
                "allow_paid": self.gate.allow_paid,
                "total_cost_usd": self.gate.total,
                "paid_cost_usd": self.gate.paid_total,
            },
            "stats": dict(self.stats),
            "final_participants": self.room.list_participants(),
            "transcript": [dict(x) for x in self.bus.transcript],
            "trace": self.trace,
        }
        report["events_count"] = len(self.events)
        if self.blocked:
            report["spend_block"] = dict(self.blocked)
        report["receipt"] = make_receipt(report)
        return report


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


# --------------------------------------------------------------------------
# Starter manifest
# --------------------------------------------------------------------------

def starter_session():
    return {
        "schema": SESSION_SCHEMA,
        "branding": BRANDING,
        "session_id": "conference-starter",
        "participants": [
            {"id": "benjamin", "display_name": "Benjamin", "role": "human"},
            {"id": "sven", "display_name": "Sven", "role": "agent"},
            {"id": "agenti_cinema", "display_name": "AgenTi_Cinema", "role": "agent"},
        ],
        "floor_control": {
            "human_hard_barge_in": True,
            "allow_brief_overlap": False,
            "max_simultaneous_speakers": 2,
            "cooldown_ticks": 6,
            "max_turns_per_window": 2,
            "fairness_window_ticks": 12,
            "brief_overlap_max_ms": 1500,
            "weights": dict(DEFAULT_WEIGHTS),
        },
        "spend": {
            "max_cost_usd": 0.0,
            "allow_paid": False,
            "active_backend": "local_open_weight",
            "backends": {
                "local_open_weight": {
                    "kind": "local_open_weight",
                    "stt_usd_per_audio_second": 0.0,
                    "tts_usd_per_audio_second": 0.0,
                    "llm_usd_per_turn": 0.0,
                },
                "hosted_voice_api": {
                    "kind": "hosted_paid",
                    "stt_usd_per_audio_second": 0.0001,
                    "tts_usd_per_audio_second": 0.0003,
                    "llm_usd_per_turn": 0.002,
                },
            },
        },
        "transcript_window": 8,
    }


# --------------------------------------------------------------------------
# Rendering
# --------------------------------------------------------------------------

def render_trace(report):
    lines = []
    lines.append("%s: %s" % (BRANDING, TOOL))
    lines.append("Session: %s   Status: %s" % (report["session_id"], report["status"]))
    sp = report["spend"]
    lines.append("Spend: backend=%s (%s) total=$%.6f paid=$%.6f ceiling=$%.6f allow_paid=%s" % (
        sp["backend"], sp["backend_kind"], sp["total_cost_usd"], sp["paid_cost_usd"],
        sp["max_cost_usd"], str(sp["allow_paid"]).lower()))
    lines.append("")
    lines.append("Floor-control trace:")
    for t in report["trace"]:
        extra = {k: v for k, v in t.items() if k not in ("seq", "tick", "action")}
        detail = " ".join("%s=%s" % (k, canonical_json(v) if isinstance(v, (list, dict, bool)) else v)
                          for k, v in sorted(extra.items()))
        lines.append("  [%03d] tick %02d  %-24s %s" % (t["seq"], t["tick"], t["action"], detail))
    lines.append("")
    st = report["stats"]
    lines.append("Stats: " + " ".join("%s=%s" % (k, st[k]) for k in sorted(st)))
    lines.append("Receipt (sha256): " + report["receipt"]["sha256"])
    return "\n".join(lines) + "\n"


# --------------------------------------------------------------------------
# CLI
# --------------------------------------------------------------------------

def cmd_init(args):
    if os.path.exists(args.session) and not args.force:
        print("refusing to overwrite %s (use --force)" % args.session, file=sys.stderr)
        return EXIT_USAGE
    write_text(args.session, pretty_json(starter_session()))
    print("wrote starter conference session: %s" % args.session)
    return EXIT_OK


def cmd_validate(args):
    try:
        s = load_json(args.session)
    except BridgeError as exc:
        print("INVALID: %s" % exc)
        return EXIT_GATE
    errors = validate_session(s)
    if args.events:
        try:
            ev = load_json(args.events)
        except BridgeError as exc:
            errors.append(str(exc))
        else:
            errors.extend(validate_events(ev, s if not errors else None))
    if errors:
        print("INVALID: %s" % os.path.basename(args.session))
        for e in errors:
            print("  - " + e)
        return EXIT_GATE
    room = ConferenceRoom(s["session_id"], s["participants"])
    print("VALID: %s" % os.path.basename(args.session))
    print("  participants: " + ", ".join("%s (%s)" % (p["id"], p["role"]) for p in room.list_participants()))
    sp = s["spend"]
    print("  spend: active_backend=%s max_cost_usd=%.6f allow_paid=%s" % (
        sp["active_backend"], float(sp.get("max_cost_usd", 0.0)), str(sp.get("allow_paid", False)).lower()))
    return EXIT_OK


def cmd_simulate(args):
    try:
        s = load_json(args.session)
        ev = load_json(args.events)
    except BridgeError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return EXIT_USAGE
    errors = validate_session(s)
    if not errors:
        errors = validate_events(ev, s)
    if errors:
        print("INVALID input:")
        for e in errors:
            print("  - " + e)
        return EXIT_USAGE
    if args.max_cost is not None and args.max_cost < 0:
        print("ERROR: --max-cost must be >= 0", file=sys.stderr)
        return EXIT_USAGE
    if args.backend:
        if args.backend not in s["spend"]["backends"]:
            print("ERROR: unknown backend %r" % args.backend, file=sys.stderr)
            return EXIT_USAGE
        s = json.loads(json.dumps(s))
        s["spend"]["active_backend"] = args.backend
    allow_paid = True if args.allow_paid else None
    report = FloorController(s, ev, allow_paid=allow_paid, max_cost=args.max_cost).run()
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
    try:
        report = load_json(args.report)
    except BridgeError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return EXIT_USAGE
    ok, msg = verify_receipt(report)
    print(msg)
    return EXIT_OK if ok else EXIT_GATE


def cmd_list_participants(args):
    try:
        s = load_json(args.session)
    except BridgeError as exc:
        print("ERROR: %s" % exc, file=sys.stderr)
        return EXIT_USAGE
    errors = validate_session(s)
    if errors:
        print("INVALID: " + "; ".join(errors))
        return EXIT_GATE
    room = ConferenceRoom(s["session_id"], s["participants"])
    if args.json:
        sys.stdout.write(pretty_json(room.list_participants()))
    else:
        for p in room.list_participants():
            print("%-24s %-6s %s" % (p["id"], p["role"], p["display_name"]))
    return EXIT_OK


def build_parser():
    p = argparse.ArgumentParser(prog="voice_bridge.py",
                                description="%s: Multi-Agent Voice Conference Bridge "
                                            "(deterministic offline simulator)" % BRANDING)
    p.add_argument("--version", action="version", version="%s %s" % (TOOL, TOOL_VERSION))
    sub = p.add_subparsers(dest="command")

    i = sub.add_parser("init", help="write a starter multi-agent conference session manifest")
    i.add_argument("session")
    i.add_argument("--force", action="store_true", help="overwrite an existing file")
    i.set_defaults(func=cmd_init)

    v = sub.add_parser("validate", help="validate room config, participants, floor rules, spend ceiling")
    v.add_argument("session")
    v.add_argument("--events", help="also validate an events file against the session")
    v.set_defaults(func=cmd_validate)

    s = sub.add_parser("simulate", help="run a deterministic multi-agent call simulation")
    s.add_argument("session")
    s.add_argument("events")
    s.add_argument("--allow-paid", action="store_true",
                   help="explicitly opt in to a hosted paid voice backend (still bounded by the ceiling)")
    s.add_argument("--max-cost", type=float, default=None,
                   help="override spend.max_cost_usd for this run")
    s.add_argument("--backend", help="override spend.active_backend for this run")
    s.add_argument("--json", action="store_true", help="print the JSON report instead of the trace")
    s.add_argument("--output", help="write the JSON report with its receipt to this file")
    s.set_defaults(func=cmd_simulate)

    r = sub.add_parser("verify-receipt", help="recompute and check a JSON report's SHA-256 receipt")
    r.add_argument("report")
    r.set_defaults(func=cmd_verify_receipt)

    lp = sub.add_parser("list-participants", help="list participants in a session manifest")
    lp.add_argument("session")
    lp.add_argument("--json", action="store_true")
    lp.set_defaults(func=cmd_list_participants)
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
