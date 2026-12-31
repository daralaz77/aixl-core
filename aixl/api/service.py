"""Public API (spec §28). Pure Python, no external service required by default (AIXL_TRANSLATOR_MODE,
see aixl/translators/auto.py, is 'rule_based' unless explicitly changed — this module behaves exactly
as it did before the LLM-translator route existed, for every caller that doesn't opt in)."""
from typing import TYPE_CHECKING

from aixl.core.ambiguity import AmbiguityResult, detect_ambiguity_graph
from aixl.core.comparator import ComparisonResult, compare_graphs, format_diff
from aixl.core.composed import nfc
from aixl.core.contradiction import Alert, ContradictionResult, detect_contradiction_graphs
from aixl.core.drift import DriftReport, detect_drift_graphs
from aixl.core.graph_memo import one_analysis_per_text
from aixl.core.hidden import carries_content, has_hidden
from aixl.core.semantic_graph import SemanticGraph
from aixl.negotiation import HIDDEN_REASON, NegotiationOutcome, refused, text_gate
from aixl.negotiation import negotiate as _negotiate
from aixl.serialization import aixl_codec
from aixl.translators.auto import to_graph_auto as to_graph

if TYPE_CHECKING:
    from aixl.core.roundtrip import RoundTripResult
    from aixl.core.validator import ValidationResult


def to_semantic(text: str) -> SemanticGraph:
    return to_graph(text)


def to_aixl(text: str) -> str:
    return aixl_codec.encode(to_graph(text))


def from_aixl(aixl: str) -> SemanticGraph:
    return aixl_codec.decode(aixl)


def translate(text: str) -> dict:
    """Text -> {semantic (canonical form), graph (JSON), aixl, ambiguity, warnings}."""
    from aixl.core.completeness import is_complete
    g = to_graph(text)
    c = {k: (list(v) if isinstance(v, tuple) else v) for k, v in g.canonical().items()}
    return {"complete": is_complete(text, g), "input": text, "semantic": c, "graph": g.to_dict(), "aixl": aixl_codec.encode(g),
            "ambiguity": detect_ambiguity_graph(text, g).to_dict(), "warnings": g.meta.get("warnings", [])}


def compare(text_a: str, text_b: str, config: dict | None = None) -> ComparisonResult:
    """Rules-route comparison of two instructions (closed lexicons, offline, ~1 ms).

    **SAFE USE: `equivalent=True` is reliable ONLY inside the controlled vocabulary.** Content the lexicons have no slot for is silently ignored, so on
    open text this returns EQUIVALENT for edits that change the meaning (measured: false EQUIVALENT on 19.7 % / 35.4 % of other authors' non-equivalent
    pairs, blind13/14; 82 of 1,036 adversarial mutants, `python -m lab.arena.arena scope`). Use :func:`compare_verified` whenever a wrong "equivalent"
    would matter: it never answers EQUIVALENT unless both texts are completely accounted for. For "are these two open texts the same?" use a strict
    2-of-2 LLM arbiter (README §2)."""
    text_a, text_b = nfc(text_a), nfc(text_b)
    res = _compare_graphs_of(text_a, text_b, to_graph(text_a), to_graph(text_b), config)
    if res.equivalent and text_a != text_b and carries_content(text_a, text_b):      # a stray zero-width stays folded here, as before: this is the unverified comparison
        res.equivalent, res.verdict = False, "INCONCLUSIVE"
        res.warnings.append({"type": "HIDDEN_CHARACTERS", "note": _HIDDEN_NOTE})
    return res


def _compare_graphs_of(text_a: str, text_b: str, ga: SemanticGraph, gb: SemanticGraph, config: dict | None) -> ComparisonResult:
    """`compare()` over graphs the caller already translated (translating is the costly, and in LLM mode non-deterministic, step)."""
    if config is not None:
        return compare_graphs(ga, gb, config)
    from aixl.core.completeness import BOUNDARY, annotate, marker_conflicts, names_reordered
    ga, gb = annotate(ga, text_a), annotate(gb, text_b)
    res = compare_graphs(ga, gb, config)
    if res.equivalent:
        ca, cb = ga.meta['completeness'], gb.meta['completeness']
        opposed, other = marker_conflicts(set(ca['markers']), set(cb['markers']))
        lost = bool(ca['unreflected_markers'] or cb['unreflected_markers'])
        boundary = [m for m in other if any(m in pr for pr in BOUNDARY)]            # at least vs more than: inclusive vs strict bound
        if not (opposed or (other and lost) or boundary) and names_reordered(text_a, text_b):
            res.equivalent, res.verdict = False, 'INCONCLUSIVE'
            res.warnings.append({'type': 'ENTITY_ORDER_MISMATCH', 'note': 'same proper names in a different order; roles (who does what to whom) not proven equal'})
            return res
        if opposed or (other and lost) or boundary:
            res.equivalent, res.verdict = False, ('NOT_EQUIVALENT' if opposed else 'INCONCLUSIVE')
            res.warnings.append({'type': 'STRUCTURAL_MARKER_MISMATCH', 'opposed': [list(p) for p in opposed], 'other': list(other),
                                 'note': 'canonical forms agree but the texts carry different structural markers the graph does not reflect; equality not proven'})
    return res


_LOSSY_NOTE = "the AIXL line drops what the vocabulary has no slot for, so equal lines do not prove equal instructions: compare the texts"


def compare_aixl(aixl_a: str, aixl_b: str, config: dict | None = None, *, allow_lossy: bool = False) -> ComparisonResult:
    """Compare two AIXL lines. A difference is reported as usual. Equal lines answer INCONCLUSIVE unless `allow_lossy=True`."""
    res = compare_graphs(aixl_codec.decode(aixl_a), aixl_codec.decode(aixl_b), config)
    if res.equivalent and not allow_lossy:
        res.equivalent, res.verdict = False, "INCONCLUSIVE"
        res.warnings.append({"type": "LOSSY_LINES", "note": _LOSSY_NOTE})
    return res


_HIDDEN_NOTE = "a text carries characters a person does not see; the closed vocabulary ignores them, a reader model does not"


def semantic_diff(text_a: str, text_b: str) -> str:
    out = format_diff(to_graph(text_a), to_graph(text_b))
    return f"WARNING HIDDEN_CHARACTERS: {_HIDDEN_NOTE}\n{out}" if text_a != text_b and has_hidden(text_a, text_b) else out


def detect_drift(source: str, target: str, config: dict | None = None) -> DriftReport:
    report = detect_drift_graphs(to_graph(source), to_graph(target), config)
    if source != target and has_hidden(source, target):
        report.level, report.critical, report.explanation = "CRITICAL_DRIFT", True, f"hidden characters: {_HIDDEN_NOTE}"
    return report


def detect_ambiguity(text: str, context: dict | None = None) -> AmbiguityResult:
    """`context={"entities": [{"id", "name", "aliases"?, "type"?}, ...]}` lets references be checked against known
    entities: several matches => AMBIGUOUS_REFERENCE with candidates; one => RESOLVED note; none => UNKNOWN note."""
    return detect_ambiguity_graph(text, context=context)


def detect_contradiction(text_a: str, text_b: str) -> ContradictionResult:
    result = detect_contradiction_graphs(to_graph(text_a), to_graph(text_b))
    if text_a != text_b and has_hidden(text_a, text_b):
        result.alerts.append(Alert("HIDDEN_CHARACTERS", _HIDDEN_NOTE))          # `contradiction` stays as measured; "no contradiction" is not an agreement
    return result


@one_analysis_per_text
def negotiate(text_sender: str, text_receiver: str, max_rounds: int = 3, config: dict | None = None,
              today=None) -> NegotiationOutcome:
    """E-NEGOTIATE (spec §NEGOTIATE, 2026-09-30): resolve a disagreement between two independently-encoded
    readings of two natural-language texts via the bounded clarification exchange (aixl/negotiation.py).
    `text_sender` is treated as authoritative (the party holding the original instruction); `text_receiver`
    is the other agent's own independent reading. See `negotiate_aixl` for two already-encoded AIXL lines,
    the more common real use case (E-INTEROP: two vendors' own encodings, not two raw texts)."""
    text_sender, text_receiver = nfc(text_sender), nfc(text_receiver)
    gate = text_gate(text_sender, text_receiver)
    if gate == HIDDEN_REASON:                                # even identical texts: an ACCEPT authorises acting on the unseen part
        return refused(gate)
    sender_g, receiver_g = to_graph(text_sender, today), to_graph(text_receiver, today)
    out = _negotiate(sender_g.canonical(today=today), receiver_g.canonical(today=today), config, max_rounds)
    return refused(gate) if gate and out.converged else out      # a REJECT already explains itself; an ACCEPT the gate does not allow is replaced


def negotiate_aixl(aixl_sender: str, aixl_receiver: str, max_rounds: int = 3, config: dict | None = None,
                    today=None, *, allow_lossy: bool = False) -> NegotiationOutcome:
    """Same as `negotiate`, but from two AIXL lines already produced independently by two agents/vendors —
    decoded by the unmodified codec, exactly like `compare_aixl`."""
    if has_hidden(aixl_sender, aixl_receiver):
        return refused(HIDDEN_REASON)
    sg, rg = aixl_codec.decode(aixl_sender), aixl_codec.decode(aixl_receiver)
    out = _negotiate(sg.canonical(today=today), rg.canonical(today=today), config, max_rounds)
    return refused("lossy lines: " + _LOSSY_NOTE) if out.converged and not allow_lossy else out


def explain(text: str) -> dict:
    """Semantic-firewall groundwork (spec §38): what does the agent want, on what object, under which constraints,
    is it forbidden/allowed? (No enforcement in 0.3.)"""
    g = to_graph(text)
    c = g.canonical()
    return {"wants": [a for a in c["actions"]], "objects": list(c["data"] + c["entities"] + c["references"]),
            "constraints": list(c["constraints"] + c["modifiers"] + c["quantities"]), "conditions": list(c["conditions"]),
            "modality": list(c["negation"]) or ["REQUEST"], "ambiguous": detect_ambiguity_graph(text, g).ambiguous}


def semantic_fingerprint(text: str, config: dict | None = None, today=None) -> str:
    from aixl.core.fingerprint import fingerprint_graph
    return fingerprint_graph(to_graph(text), config, today)


def semantic_fingerprint_aixl(aixl: str, config: dict | None = None, today=None) -> str:
    from aixl.core.fingerprint import fingerprint_graph
    return fingerprint_graph(aixl_codec.decode(aixl), config, today)


def validate(text_or_graph) -> "ValidationResult":
    """VALID / INVALID / VALID_WITH_WARNINGS with structured issues (aixl/core/validator.py)."""
    from aixl.core.validator import validate_graph
    g = to_graph(text_or_graph) if isinstance(text_or_graph, str) else text_or_graph
    return validate_graph(g)


def round_trip(text_or_graph, config: dict | None = None, today=None) -> "RoundTripResult":
    """text -> graph -> AIXL -> graph -> compare; `.fidelity` is the SEMANTIC FIDELITY (aixl/core/roundtrip.py)."""
    from aixl.core.roundtrip import round_trip_graph
    g = to_graph(text_or_graph) if isinstance(text_or_graph, str) else text_or_graph
    return round_trip_graph(g, config, today)


def _compare_verified_core(text_a: str, text_b: str, config: dict | None = None) -> dict:
    """`compare()` for SHIPPED surfaces (MCP / A2A): it never reports EQUIVALENT without proof.

    The core comparator works over closed lexicons: an appended or dropped clause it has no slot for is simply ignored, so it can call a
    meaning change EQUIVALENT (arena scope, 2026-10-13: 24 of 844 meaning-changing edits). Here, when the comparator says EQUIVALENT but either
    side is not COMPLETELY accounted for (`aixl.core.completeness.is_complete`, the same rule the integrity envelope uses), the verdict becomes
    INCONCLUSIVE and `equivalent` False, with the original verdict kept in `raw_verdict` and the unaccounted words listed. A negative or
    already-INCONCLUSIVE verdict is returned untouched. All keys of `compare().to_dict()` are preserved; `complete` and `verified` are added.
    Inputs over the analysis limit are never analysed: verdict UNVERIFIED."""
    from aixl.core.completeness import is_complete
    from aixl.core.lexicon_gaps import unaccounted_content
    from aixl.core.limits import InputTooLarge
    text_a, text_b = nfc(text_a), nfc(text_b)
    try:
        ga, gb = to_graph(text_a), to_graph(text_b)           # each text is translated ONCE; the comparison and the completeness checks share the graphs
        d = _compare_graphs_of(text_a, text_b, ga, gb, config).to_dict()
    except InputTooLarge as e:
        return {"verdict": "UNVERIFIED", "equivalent": False, "verified": False, "reason": "input_too_large", "detail": str(e)}
    ok_a, ok_b = is_complete(text_a, ga), is_complete(text_b, gb)
    d["complete"] = ok_a and ok_b          # both texts fully accounted for by the closed vocabulary (the layers can DECIDE)
    d["verified"] = ok_a and ok_b          # complete AND no connective conflict; False means "no claim of sameness is made"
    if d.get("verdict") == "NOT_EQUIVALENT":
        # NOT_EQUIVALENT means "not proven equal", not "proven different": on ~410 labelled pairs of other authors it was right 50 % of the time when
        # a text was not fully accounted for (paraphrase / cross-language noise) and 6 of 8 when both were. Callers must not treat it as a proof.
        d["difference_reliable"] = ok_a and ok_b
    from aixl.core.hidden import hidden_characters
    hidden = {side: hidden_characters(t) for side, t in (("a", text_a), ("b", text_b))}
    if (hidden["a"] or hidden["b"]) and text_a != text_b:                                    # the closed vocabulary never sees them; a reader model does
        d["hidden_characters"] = hidden
        d["verified"] = False
        if d.get("equivalent"):
            d["raw_verdict"] = d.get("verdict")
            d["verdict"], d["equivalent"] = "INCONCLUSIVE", False
        d["reason"] = "hidden_characters: a text carries characters a person does not see"
        return d
    if d.get("equivalent") and d["verified"]:
        from aixl.core.connectives import disjunction_differs
        if disjunction_differs(text_a, text_b):                       # 'y' vs 'o': a conjunction became a disjunction (or the reverse)
            d["raw_verdict"] = d.get("verdict")
            d["verdict"], d["equivalent"], d["verified"] = "INCONCLUSIVE", False, False
            d["reason"] = "connectives: the texts differ in disjunction (or/o/ou/u), which the comparator does not model"
            return d
    if d.get("equivalent") and d["verified"]:
        from aixl.core.surface import surface_difference
        why = surface_difference(text_a, text_b)                      # to/from, sign, letter case: the vocabulary reads past them
        if why:
            d["raw_verdict"] = d.get("verdict")
            d["verdict"], d["equivalent"], d["verified"] = "INCONCLUSIVE", False, False
            d["reason"] = why
            return d
    if d.get("equivalent") and d["verified"]:
        from aixl.core.accounting import unaccounted_difference
        why = unaccounted_difference(text_a, text_b)                  # the graph reads past words without a slot: each word needs a counterpart
        if why:
            d["raw_verdict"] = d.get("verdict")
            d["verdict"], d["equivalent"], d["verified"] = "INCONCLUSIVE", False, False
            d["reason"] = why
            return d
    if d.get("equivalent") and not d["verified"]:
        d["raw_verdict"] = d.get("verdict")
        d["verdict"], d["equivalent"] = "INCONCLUSIVE", False
        d["reason"] = "completeness: the closed vocabulary does not account for all the content of " + (
            "both texts" if not ok_a and not ok_b else "text A" if not ok_a else "text B")
        from aixl.core.completeness import check_completeness
        d["unaccounted"] = {"a": sorted(set(unaccounted_content(text_a, ga)) | set(check_completeness(text_a, ga)["unaccounted"])) if not ok_a else [],
                            "b": sorted(set(unaccounted_content(text_b, gb)) | set(check_completeness(text_b, gb)["unaccounted"])) if not ok_b else []}      # + words completeness refuses (e.g. `dos`)
    return d


def _apply_logic(text_a: str, text_b: str, d: dict) -> dict:
    """Fold the propositional-skeleton engine (`aixl.logic`) into a `compare_verified` result, FAIL-CLOSED: it can add a proof the closed-vocabulary comparator cannot give, never override a reliable verdict, and any
    disagreement becomes INCONCLUSIVE. See LIMITATIONS.md E-LOGIC-INTEGRATION."""
    from aixl.logic import logic_compare
    lr = logic_compare(text_a, text_b)
    lv = lr["verdict"]
    d["logic"] = {"verdict": lv, **{k: lr[k] for k in ("reason", "formula_a", "formula_b", "counterexample") if k in lr}}
    if lv == "ABSTAIN":
        return d
    base = d.get("verdict")
    reliable_diff = base == "NOT_EQUIVALENT" and bool(d.get("difference_reliable"))
    if lv == "EQUIVALENT_LOGIC":
        if base == "EQUIVALENT":
            return d                                                      # the comparator already proved it; the logic engine agrees
        from aixl.core.surface import reading_difference
        if reading_difference(text_a, text_b):                            # the engine drops `?` and accents on any script: it may not overrule a guard
            return d
        if reliable_diff:
            d["raw_verdict"], d["verdict"], d["equivalent"], d["verified"] = base, "INCONCLUSIVE", False, False
            d["logic_conflict"] = True
            d["reason"] = "the logic engine proves the same logical structure but the comparator found a reliable difference: no claim is made"
            return d
        if base in ("INCONCLUSIVE", "NOT_EQUIVALENT"):                    # an unreliable NOT_EQUIVALENT only means "not proven equal"
            d["raw_verdict"], d["verdict"], d["equivalent"], d["verified"], d["proof"] = base, "EQUIVALENT", True, True, "logic"
            d.pop("difference_reliable", None)
            d["reason"] = "proved by the propositional-skeleton engine: the same clauses combine in the same logical way (truth table over the clauses)"
        return d
    # DIFFERENT_LOGIC: the clauses are the same and some assignment separates the two formulas
    if base == "EQUIVALENT":
        d["raw_verdict"], d["verdict"], d["equivalent"], d["verified"] = base, "INCONCLUSIVE", False, False
        d["logic_conflict"] = True
        d["reason"] = "the comparator proved equivalence but the logic engine found a counter-example: no claim is made"
        return d
    if base == "INCONCLUSIVE":
        d["raw_verdict"], d["verdict"], d["equivalent"], d["proof"] = base, "NOT_EQUIVALENT", False, "logic"
        d["reason"] = "the logic engine found a counter-example (the clauses are the same, their logical combination differs; clauses assumed independent)"
    d["difference_reliable"] = True
    return d


@one_analysis_per_text
def compare_verified(text_a: str, text_b: str, config: dict | None = None) -> dict:
    """`compare_verified`, optionally with the propositional-skeleton engine folded in: OFF by default, `config={"logic": True}` turns it on (decision 2026-10-30, LIMITATIONS.md E-LOGIC-INTEGRATION). When on, a `logic` key is added;
    a logic proof sets `proof: "logic"`, and any disagreement between the engine and a reliable comparator verdict becomes INCONCLUSIVE with `logic_conflict`. When off, the result is exactly the core behaviour (`_compare_verified_core`)."""
    cfg = dict(config or {})
    use_logic = cfg.pop("logic", False)
    d = _compare_verified_core(text_a, text_b, cfg or None)
    if use_logic and d.get("verdict") != "UNVERIFIED" and "hidden_characters" not in d:
        try:
            d = _apply_logic(text_a, text_b, d)
        except Exception:                                                        # noqa: BLE001 — fail closed: a failure of the extra layer never changes the verdict
            d["logic"] = {"verdict": "ABSTAIN", "reason": "the logic layer failed"}
    return d

