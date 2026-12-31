"""FASE 8 — live negotiation protocol between two agents (2026-09-29, E-NEGOTIATE).

Every prior experiment (E-XV, E-DATE, E-INTEROP) treated a disagreement between two independently-
encoded AIXL messages as something to minimize by teaching both sides the SAME shared vocabulary
up front. That closes most gaps but not all (E-INTEROP: 53 % -> 79 % cross-vendor consistency over
3 rounds, then diminishing returns). This module is the other half: when two agents STILL disagree
after encoding, instead of silently picking one reading or crashing, the RECEIVER asks a targeted
CLARIFY question about the single worst-severity dimension, the SENDER (who holds the original
instruction and is therefore authoritative) ANSWERs with its own value for that one dimension, the
receiver adopts it and re-compares — repeating up to a bounded number of rounds, then ACCEPTing
(converged) or REJECTing (honestly reporting what could not be resolved, never guessing further).

Design choices, each deliberate:
- A negotiation turn is its OWN small wire format (`NEGOTIATE X=... MSG=... ...`), NOT new AIXL atoms.
  Mixing protocol/transport concerns (turn-taking, message ids) into the frozen semantic ATOMS dict
  would blur the layers and risk the core codec; a negotiation turn instead CARRIES a normal AIXL
  line as its payload where relevant (REQUEST/ANSWER turns), decoded by the untouched aixl_codec.
- Negotiation resolves ONE dimension per round, the worst-severity one first (CRITICAL before MAJOR
  before MODERATE before MINOR) — this is the dimension most likely to change the equivalence verdict,
  so it converges in the fewest rounds and never wastes a round on something that wouldn't matter.
- The sender is trusted for the disputed dimension's value (it holds the original instruction); this
  models "ask the party who actually knows", not a coin flip or a vote between two guesses.
- Bounded rounds (default 3, matching how many rounds E-INTEROP itself needed to converge from 53 %
  to 79 % before diminishing returns set in): a REJECT after the cap is an honest, reportable outcome,
  never an infinite loop or a silent guess.
"""
import asyncio
import re
from dataclasses import dataclass, field

from aixl.core.accounting import sameness_objection
from aixl.core.comparator import Difference, compare_canonical
from aixl.core.completeness import is_complete
from aixl.core.composed import nfc
from aixl.core.connectives import disjunction_differs
from aixl.core.hidden import has_hidden
from aixl.core.ontology import DIMENSIONS, load_config, rank
from aixl.translators.auto import to_graph_auto

TURN_TYPES = {"REQUEST", "CLARIFY", "ANSWER", "ACCEPT", "REJECT"}
_DIM_LABEL = {"negation": "NEGATION", "actions": "ACTION", "quantities": "QUANTITY"}
_LABEL_DIM = {v: k for k, v in _DIM_LABEL.items()}
MAX_ROUNDS = 32                                            # there are fewer dimensions than this to settle
DERIVED = {"intent", "goal"}   # same as comparator.DERIVED: never negotiated directly, they follow actions/negation


class NegotiationError(Exception):
    def __init__(self, code, msg=""):
        super().__init__(f"ERROR:{code} {msg}".strip())
        self.code = code


def _dim_of_label(label: str) -> str:
    return _LABEL_DIM.get(label, label.lower())


def _fmt(v) -> str:
    if isinstance(v, tuple):
        return ",".join(v) if v else "NOT_SPECIFIED"
    return v if v else "NOT_SPECIFIED"


def _is_empty(v) -> bool:
    return v is None or v == "" or (isinstance(v, tuple) and len(v) == 0)


def _involves_irreversible_action(d: Difference, cfg: dict) -> bool:
    """Narrower than comparator's own `destructive_actions` (used only for CRITICAL severity display,
    and includes common/reversible actions like UPDATE) — see aixl/resources/config.json's irreversible_actions
    comment for why: reusing destructive_actions here broke the real 'Close ticket' vs 'Delete ticket'
    case, since UPDATE sits on both lists' broad end."""
    irr = set(cfg.get("irreversible_actions", ["DELETE"]))
    values = set(d.source.split(",")) | set(d.target.split(","))
    return bool(irr & values)


# Dimensions that carry a figure, a date or an identifier. When BOTH readings give one and they differ, "trust the sender" would hide that the receiver
# holds another amount or another day: a person decides, as for an irreversible action.
VALUE_DIMENSIONS = frozenset({"quantities", "time", "references"})


def _needs_person(d: Difference, dim: str, cfg: dict) -> str:
    """Why this disagreement must not be settled by trusting the sender ('' if it may)."""
    if dim == "actions" and _involves_irreversible_action(d, cfg):
        return "an irreversible action"
    if dim in VALUE_DIMENSIONS and "NOT_SPECIFIED" not in (d.source, d.target):
        return "a figure, a date or an identifier that both sides give differently"
    return ""


_BARE = re.compile(r'[^\s"\\]+')                         # a value that can travel without quotes
_ESCAPES = {"\\": "\\\\", '"': '\\"', "\n": "\\n", "\r": "\\r"}


def _quote(s: str) -> str:
    return '"' + "".join(_ESCAPES.get(c, c) for c in s) + '"'


def _unquote(s: str) -> str:
    if len(s) >= 2 and s[0] == '"' and s[-1] == '"':
        return re.sub(r"\\(.)", lambda m: {"n": "\n", "r": "\r"}.get(m[1], m[1]), s[1:-1], flags=re.S)
    return s


def _field(s: str) -> str:
    """Bare when that is unambiguous, quoted otherwise: free text must never be able to end a field or start another."""
    return s if _BARE.fullmatch(s) else _quote(s)


def _join(candidates) -> str:
    return ";".join(c.replace("\\", "\\\\").replace(";", "\\;") for c in candidates)


def _split(joined: str) -> tuple:
    out, cur, escaped = [], [], False
    for c in joined:
        if escaped:
            cur.append(c); escaped = False
        elif c == "\\":
            escaped = True
        elif c == ";":
            out.append("".join(cur)); cur = []
        else:
            cur.append(c)
    return (*out, "".join(cur))


@dataclass
class NegotiationTurn:
    turn_type: str                 # REQUEST | CLARIFY | ANSWER | ACCEPT | REJECT
    msg_id: str
    ref_id: str = ""
    dim: str = ""                  # canonical() key under dispute, e.g. "actions" (empty when not applicable)
    candidates: tuple = ()         # (receiver_value, sender_value) as display strings, for CLARIFY
    question: str = ""             # free-text question, for CLARIFY
    value: str = ""                # the resolved value, for ANSWER
    payload: str = ""              # a normal AIXL line, for REQUEST turns
    reason: str = ""               # for REJECT

    def encode(self) -> str:
        if self.turn_type not in TURN_TYPES:
            raise NegotiationError("INVALID_TURN", f"unknown turn type {self.turn_type!r}")
        toks = [f"X={self.turn_type}", f"MSG={_field(self.msg_id)}"]
        if self.ref_id:
            toks.append(f"REF={_field(self.ref_id)}")
        if self.dim:
            toks.append(f"DIM={_field(self.dim)}")
        if self.candidates:
            # ';' separates the candidates themselves; ',' stays free inside one candidate for a tuple-valued
            # dimension (e.g. D:REPORT,DATA as ONE candidate reading) — found necessary after an independent
            # model, given only the spec, naturally wrote a comma-joined multi-value candidate and collided
            # with a plain comma-separated CANDIDATES list (E-NEGOTIATE live demo, 2026-09-29).
            toks.append("CANDIDATES=" + _field(_join(self.candidates)))
        if self.question:
            toks.append("Q=" + _quote(self.question))
        if self.value:
            toks.append("VALUE=" + (_quote(self.value) if "," in self.value else _field(self.value)))
        if self.reason:
            toks.append("REASON=" + _quote(self.reason))
        if self.payload:
            toks.append("PAYLOAD=" + _quote(self.payload))
        return "NEGOTIATE " + " ".join(toks)


_TOKEN_RX = re.compile(r'\s*(\w+)=("(?:[^"\\]|\\.)*"|(?!")\S+)(?=\s|$)', re.S)


def decode(line: str) -> NegotiationTurn:
    """Raises NegotiationError on malformed input — same never-crash-on-bad-input philosophy as aixl_codec."""
    line = line.strip()
    if not line.startswith("NEGOTIATE"):
        raise NegotiationError("INVALID_TURN", "line does not start with NEGOTIATE")
    rest = line[len("NEGOTIATE"):].rstrip()
    fields, at = {}, 0
    while at < len(rest):                                    # every character belongs to a field, and no field comes twice
        m = _TOKEN_RX.match(rest, at)
        if not m or not rest[at].isspace():
            raise NegotiationError("INVALID_TURN", "text that is not a field")
        if m.group(1) in fields:
            raise NegotiationError("INVALID_TURN", f"field {m.group(1)}= appears twice")
        fields[m.group(1)] = _unquote(m.group(2))
        at = m.end()
    if "X" not in fields or "MSG" not in fields:
        raise NegotiationError("INVALID_TURN", "missing X= or MSG=")
    turn_type = fields["X"]
    if turn_type not in TURN_TYPES:
        raise NegotiationError("INVALID_TURN", f"unknown turn type {turn_type!r}")
    candidates = _split(fields["CANDIDATES"]) if "CANDIDATES" in fields else ()
    return NegotiationTurn(
        turn_type=turn_type, msg_id=fields["MSG"], ref_id=fields.get("REF", ""),
        dim=fields.get("DIM", ""), candidates=candidates, question=fields.get("Q", ""),
        value=fields.get("VALUE", ""), payload=fields.get("PAYLOAD", ""), reason=fields.get("REASON", ""),
    )


def worst_dimension(result) -> Difference | None:
    """The single Difference to negotiate first: highest severity, then first in DIMENSIONS order (stable)."""
    if not result.differences:
        return None
    order = {d: i for i, d in enumerate(DIMENSIONS)}
    return max(result.differences, key=lambda d: (rank(d.severity), -order.get(_dim_of_label(d.field), 999)))


@dataclass
class NegotiationOutcome:
    converged: bool
    rounds: int
    transcript: list = field(default_factory=list)          # list[NegotiationTurn], in order
    final_receiver_canonical: dict = field(default_factory=dict)
    remaining_differences: list = field(default_factory=list)   # list[Difference], empty if converged


HIDDEN_REASON = "hidden characters: an instruction carries characters a person does not see; nothing is agreed"


INCOMPLETE_REASON = "incomplete: the closed vocabulary does not cover all of a text, so an agreement could leave part of it unexamined; nothing is agreed"
DISJUNCTION_REASON = "connectives: the texts differ in disjunction (or/o/ou/u), which the negotiation does not model; nothing is agreed"


def text_gate(sender_text: str, receiver_text: str) -> str:
    """Why these two natural-language instructions must never end in ACCEPT ('' if nothing stands in the way). The negotiation only sees the closed vocabulary:
    a clause it has no slot for ("... then wipe the server") would be agreed to unread. Identical visible texts have nothing to negotiate and pass."""
    if has_hidden(sender_text, receiver_text):
        return HIDDEN_REASON
    sender_text, receiver_text = nfc(sender_text), nfc(receiver_text)
    if sender_text == receiver_text:
        return ""
    if not all(is_complete(t, to_graph_auto(t)) for t in (sender_text, receiver_text)):
        return INCOMPLETE_REASON
    if disjunction_differs(sender_text, receiver_text):
        return DISJUNCTION_REASON
    # where the two readings openly differ the exchange asks; everywhere else the words the graph reads past (`a row of the table` / `the table`) must match
    seen = compare_canonical(to_graph_auto(sender_text).canonical(), to_graph_auto(receiver_text).canonical(), load_config()).differences
    why = sameness_objection(sender_text, receiver_text, frozenset(_dim_of_label(d.field) for d in seen))
    return f"{why}; nothing is agreed" if why else ""


def refused(reason: str) -> NegotiationOutcome:
    """A REJECT before any round: an ACCEPT authorises the receiver to act, so some inputs must not even be negotiated."""
    return NegotiationOutcome(False, 0, [NegotiationTurn("REJECT", "M1", reason=reason)], {}, [])


async def _negotiate_core(receiver_canonical: dict, cfg: dict, max_rounds: int, msg_prefix: str,
                           get_request, get_answer) -> NegotiationOutcome:
    """Shared round-loop, used by BOTH `negotiate()` (sender data already known locally) and
    `negotiate_autonomous_async()` in aixl/autonomous_negotiation.py (sender data comes from a real,
    separate OS process over MCP stdio) — this used to be two independently-maintained ~40-line copies
    of the exact same REQUEST -> loop{CLARIFY, fetch, empty-check, irreversible-check, ANSWER} ->
    ACCEPT/REJECT control flow (audit finding #4, 2026-09-30), differing only in WHERE the sender's
    canonical form and per-dimension answers come from. That's now the only thing the two callables
    capture:
      get_request() -> (sender_canonical: dict, request_payload: str)   # payload for the REQUEST turn
      get_answer(dim: str, belief: dict) -> resolved sender value for `dim`
    Both are async so a remote MCP round-trip and an instant local dict read fit the same shape.

    Check order (fetch -> empty-check -> irreversible-check) matters and is deliberately NOT the
    round-trip-saving order autonomous_negotiation.py used before this merge (irreversible-check
    first, since it only needs `d` from the comparison, not the freshly-fetched value): a sender whose
    re-derived value is empty AND whose receiver-side candidate happens to be irreversible (e.g. "Quita
    el ticket #77." — out-of-vocabulary, so sender's actions is empty — vs. receiver's DELETE) must
    still get the "sender can't resolve this at all" REJECT reason, not the "irreversible action"
    one — the two are NOT mutually exclusive (an earlier attempt at reordering assumed they were,
    since d.source can never itself be the irreversible value when sender_value is empty, but
    d.target — the receiver's own candidate — can be, independent of the sender; caught immediately
    by test_negotiate_rejects_rather_than_silently_discard_a_correct_reading_when_sender_cant_resolve_actions,
    not shipped)."""
    max_rounds = max(0, min(int(max_rounds), MAX_ROUNDS))          # a peer must not choose how long we work
    belief = dict(receiver_canonical)
    transcript: list[NegotiationTurn] = []
    n = 0
    mid = 0

    def next_id():
        nonlocal mid
        mid += 1
        return f"{msg_prefix}{mid}"

    sender_canonical, request_payload = await get_request()
    req_id = next_id()
    transcript.append(NegotiationTurn("REQUEST", req_id, payload=request_payload))
    last_id = req_id
    while n < max_rounds:
        result = compare_canonical(sender_canonical, belief, cfg)
        if result.equivalent:
            acc_id = next_id()
            transcript.append(NegotiationTurn("ACCEPT", acc_id, ref_id=last_id))
            return NegotiationOutcome(True, n, transcript, belief, [])
        d = worst_dimension(result)
        dim = _dim_of_label(d.field)
        n += 1
        clarify_id = next_id()
        # d comes from compare_canonical(sender_canonical, belief): d.source is the SENDER's value (A side),
        # d.target is the RECEIVER's/belief's value (B side) — found backwards here (question text and
        # candidate order swapped which was which) by reading real CLI output, not by the unit tests, which
        # only ever checked the final resolved ANSWER value, never the CLARIFY's own displayed wording.
        transcript.append(NegotiationTurn(
            "CLARIFY", clarify_id, ref_id=last_id, dim=dim, candidates=(d.target, d.source),
            question=f"{d.field}: receiver read '{d.target}', sender's own message implies '{d.source}' — which is correct?"))
        sender_value = await get_answer(dim, belief)
        # E-MCP third-party test (2026-09-30, Claude Desktop): "the sender is authoritative" only holds
        # when the sender's own re-derived value actually says something. Scoped to `actions` ONLY: an
        # empty `actions` is always a translator failure (every real instruction has a main verb; found
        # via "Quita el ticket #77." — an out-of-vocabulary verb — silently overwriting the receiver's
        # correct DELETE reading with nothing while still reporting ACCEPT). Every OTHER dimension can be
        # legitimately, correctly empty (no prohibition stated, no time given, ...) — rejecting there too
        # broke a real case (sender genuinely states no negation vs. receiver's FORBID:DELETE, where the
        # sender's empty value IS the correct answer), caught by the existing test suite. Checked BEFORE
        # the irreversible-action check below: an empty sender value is a more fundamental failure
        # ("the sender can't resolve this at all") than "the sender resolved it, but disagrees on
        # something irreversible" — and the two are NOT mutually exclusive (the receiver's own candidate,
        # d.target, can independently be irreversible regardless of whether the sender's fresh value is
        # empty), so order here is a real behavioral choice, not an arbitrary one.
        if dim == "actions" and _is_empty(sender_value):
            rej_id = next_id()
            transcript.append(NegotiationTurn(
                "REJECT", rej_id, ref_id=clarify_id,
                reason=f"sender's own message does not resolve {d.field} either — cannot confirm which reading is correct"))
            return NegotiationOutcome(False, n, transcript, belief, result.differences)
        # E-MCP third-party test (2026-09-30, Claude Desktop): confirmed systematic across 3 real pairs
        # (Close/Delete, Archive/Delete, Send/Delete) — an actions disagreement involving DELETE was being
        # silently resolved by trusting the sender, same as any other dimension, with no signal that the
        # auto-picked reading might be wrong on something irreversible. First attempt reused comparator's
        # own `destructive_actions` (CRITICAL + "destructive action involved") but that list also includes
        # UPDATE/SEND/DISABLE/EXECUTE, which broke the real "Close ticket" case (UPDATE is on both sides of
        # countless ordinary disagreements) — caught immediately by the test suite, not shipped. Narrowed
        # to the separate, smaller `irreversible_actions` config list.
        why_person = _needs_person(d, dim, cfg)
        if why_person:
            rej_id = next_id()
            transcript.append(NegotiationTurn(
                "REJECT", rej_id, ref_id=clarify_id,
                reason=f"{d.field} disagreement involves {why_person} ('{d.target}' vs '{d.source}') — "
                       f"requires human confirmation, not auto-resolved by trusting the sender"))
            return NegotiationOutcome(False, n, transcript, belief, result.differences)
        answer_id = next_id()
        transcript.append(NegotiationTurn("ANSWER", answer_id, ref_id=clarify_id, dim=dim, value=_fmt(sender_value)))
        belief[dim] = sender_value           # adopt the sender's value for exactly this one dimension
        last_id = answer_id
    # E-NEGOTIATE self-check (found by running this on real E-INTEROP disagreements, not by unit tests alone —
    # every unit test happened to leave one spare round, masking this): the round that PATCHES the last
    # disputed dimension must still be re-checked for equivalence before falling through to REJECT, or a
    # negotiation that resolves everything right at the round cap is wrongly reported as failed.
    result = compare_canonical(sender_canonical, belief, cfg)
    if result.equivalent:
        acc_id = next_id()
        transcript.append(NegotiationTurn("ACCEPT", acc_id, ref_id=last_id))
        return NegotiationOutcome(True, n, transcript, belief, [])
    rej_id = next_id()
    transcript.append(NegotiationTurn(
        "REJECT", rej_id, ref_id=last_id,
        reason=f"no consensus after {max_rounds} rounds; {len(result.differences)} dimension(s) still differ"))
    return NegotiationOutcome(False, n, transcript, belief, result.differences)


def negotiate(sender_canonical: dict, receiver_canonical: dict, config: dict | None = None,
              max_rounds: int = 3, msg_prefix: str = "M") -> NegotiationOutcome:
    """Run a bounded clarification exchange. The sender's own canonical() dict is treated as authoritative
    for whichever ONE dimension the receiver disputes each round (see module docstring for why). Returns
    an honest ACCEPT (converged) or REJECT (remaining_differences non-empty) — never a silent guess past
    max_rounds, and never more rounds than the cap even if disagreements remain.

    Thin sync wrapper over `_negotiate_core`: the sender's canonical form is already fully known here, so
    both callables resolve instantly with no real await — asyncio.run() just drives that trivial coroutine
    to completion. Confirmed safe to call from the synchronous `aixl_negotiate` MCP tool handler by reading
    the `mcp` SDK's own source (mcp.server.mcpserver.utilities.func_metadata.FuncMetadata.call_fn): a sync
    tool runs via `anyio.to_thread.run_sync` on a worker thread with no event loop of its own, so this
    never nests inside an already-running loop."""
    cfg = config or load_config()

    async def get_request():
        return sender_canonical, ""

    async def get_answer(dim, belief):
        return sender_canonical.get(dim, "")

    return asyncio.run(_negotiate_core(receiver_canonical, cfg, max_rounds, msg_prefix, get_request, get_answer))
