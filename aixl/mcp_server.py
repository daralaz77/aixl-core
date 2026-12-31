"""A REAL MCP server exposing AIXL 0.3 over the actual protocol (official `mcp` SDK, stdio transport).

Run it directly: `python -m aixl.mcp_server`. Any real MCP client (Claude Desktop, `mcp` SDK client, any other
agent) can then call these tools over stdin/stdout using the genuine JSON-RPC 2.0 MCP wire format — this is
the piece that used to be `NotImplementedError` in aixl/adapters/protocol_adapter.py (E-MCP, 2026-09-30).

Exposes: aixl_translate, aixl_compare, aixl_negotiate, aixl_hybrid_prepare/aixl_hybrid_decide (2026-10-08: the arbiter+semantic-veto HYBRID as a two-step protocol; the server still calls no model, the caller brings the judges — see aixl/hybrid_protocol.py) — thin wrappers around the existing, already-tested
aixl.api.service functions. Also aixl_negotiate_autonomous (E-AUTONOMOUS, 2026-09-30): calling it makes
THIS server spawn a genuinely separate sender-agent OS process and negotiate with it over real MCP
stdio, with zero human relay — so a real third-party MCP client can trigger the autonomous 2-process
exchange itself, not just a script. No new semantics are introduced here; this module is transport only."""
from mcp.server.mcpserver import MCPServer

import aixl
from aixl import hybrid_protocol
from aixl.autonomous_negotiation import negotiate_autonomous_async
from aixl.core.hidden import has_hidden, hidden_characters
from aixl.negotiation import HIDDEN_REASON, refused, text_gate

server = MCPServer(name="aixl-core", version=aixl.__version__,
                    instructions="Translate ES/EN/PT instructions to AIXL 0.3 and compare/negotiate them "
                                 "for semantic equivalence, drift, ambiguity and contradiction.")


@server.tool(description="Translate a natural-language instruction (ES/EN/PT) into AIXL 0.3 and its canonical form.")
def aixl_translate(text: str) -> dict:
    r = aixl.translate(text)
    out = {"aixl": r["aixl"], "semantic": r["semantic"], "ambiguous": r["ambiguity"]["ambiguous"], "complete": r["complete"],
           "line_replaces_text": False}             # `complete: true` is not a proof of no loss (`per month` is dropped): always send the text
    if has_hidden(text):
        out["hidden_characters"] = hidden_characters(text)      # the AIXL line does not include them: tell the caller the text carries something unseen
    return out


@server.tool(description="Compare two instructions (or AIXL messages) for semantic equivalence, similarity, drift. Returns INCONCLUSIVE (never EQUIVALENT) when the closed vocabulary does not account for all the content of both texts; `verified` says whether it did. NOT_EQUIVALENT means 'not proven equal', not 'proven different': trust it as a difference only when `difference_reliable` is true.")
def aixl_compare(a: str, b: str) -> dict:
    return aixl.compare_verified(a, b)       # never EQUIVALENT without proof; same keys as compare().to_dict() plus `verified` (consejo-5x 2026-10-13)


@server.tool(description="Rule-based semantic verdict for two instructions: EQUIVALENT / NOT_EQUIVALENT / INCONCLUSIVE (offline, no model). Use `strict: true` before an IRREVERSIBLE action (delete, send, pay): EQUIVALENT is then returned only when both texts have the same token sequence (case, accents and punctuation aside), so a changed word can never pass as 'the same'; the price is that almost no paraphrase is proven. "
                          "NOT_EQUIVALENT lists the definite differences; `suspected` lists differences the rules saw but do not assert (treat them as a reason to ask a human). Measured on 342 non-equivalent pairs written by other authors: 0 false EQUIVALENT in strict mode.")
def aixl_compare_semantic(a: str, b: str, strict: bool = False) -> dict:
    return hybrid_protocol.semantic_compare(a, b, strict=strict)


@server.tool(description="Did a CRITICAL SLOT change between a source instruction and its relay (negation, number, date/weekday, modality, condition, "
                          "and/or, only, comparator, names, action verb, who-is-first, pronoun)? Built for NEAR-VERBATIM relays (copy errors, tampering, a flipped word); works on open vocabulary. NOT a quality gate for a relay that rewords the instruction (9 of 10 faithful rewordings are flagged). `ok: true` means no critical slot visibly "
                          "changed — it is NOT a proof of equivalence. Hidden characters are always a violation; `verbatim=true` also reports every changed word, for a relay that must be a copy. Measured: 94.6 % of arena corruptions and 75.8 % of corruptions written by real models are flagged; benign edits 0.0 %.")
def aixl_relay_check(source: str, relay: str, verbatim: bool = False) -> dict:
    return aixl.relay_check(source, relay, verbatim=verbatim)


@server.tool(description="Does an instruction carry the fields you need BEFORE acting on it? `required` is a list from DATE, NUMBER, NAME, CONDITION, USE_LIMIT (NAME needs a capital letter: a lower-case name is NOT seen). "
                          "Returns state `ready` or `input-required` (with the missing kinds: ask the sender, do not guess). Closed-class detection, open vocabulary; "
                          "DATE does not understand `soon`. A lower-case name is not seen: pass it as `declared={\"NAME\": ...}` and it is checked to be in the text. It says nothing about whether the instruction is correct.")
def aixl_handoff_check(text: str, required: list[str], declared: dict[str, str] | None = None) -> dict:
    from aixl.handoff import handoff_check
    return handoff_check(text, required, declared)


@server.tool(description="Verify an AIXL SIGNED semantic envelope (Ed25519): who sealed it, and whether the text you hold is what was sealed. `public_key` is the TRUSTED sender key, base64url of its 32 raw bytes. "
                          "State: AUTHENTIC_MATCH / AUTHENTIC_MISMATCH / AUTHENTIC_UNVERIFIED (the signature is valid, then the content outcome) or BAD_SIGNATURE / BAD_ALGORITHM / UNKNOWN_KEY / STALE / WRONG_AUDIENCE / MALFORMED. `audience` is who YOU are: a message signed for someone else is refused. "
                          "`allow_legacy: false` refuses envelopes sealed with the old 32-bit fingerprint (AIXL-ENV-1/2, collidable by whoever chooses the text): use it whenever the sender or the text may be hostile; the result's `fp_bits` says how strong the comparison was and `exact_text` whether the characters you hold are exactly the sealed ones (`false` with AUTHENTIC_MATCH = same meaning, different characters: full-width digits, invisible bidi controls, case). VERIFICATION ONLY: signing is done in application code, because a tool that signs would let any prompt use the private key. No key distribution or revocation; replay detection needs state and is not available here. Not post-quantum; not externally reviewed.")
def aixl_verify_signed(signed: dict, public_key: str, received_text: str, max_age_s: int | None = None, allow_legacy: bool = True, audience: str | None = None) -> dict:
    try:
        from aixl.signed_envelope import public_key_from_b64, verify_signed
        pub = public_key_from_b64(public_key)
    except ImportError:
        return {"state": "UNAVAILABLE", "reason": "the optional dependency is missing: pip install cryptography"}
    except Exception:                                            # noqa: BLE001
        return {"state": "MALFORMED", "reason": "public_key must be the base64url of 32 raw Ed25519 bytes"}
    return verify_signed(signed, pub, received_text, max_age_s=max_age_s, allow_legacy=allow_legacy, audience=audience)


@server.tool(description="Get the instruction out of a SIGNED hand-off and act ONLY on the returned `text`; ignore any paraphrase that came with it. `signed` is the object exactly as received. "
                          "Which keys are trusted, who you are and the replay memory come from this server's configuration (AIXL_TRUSTED_KEYS, AIXL_AUDIENCE, AIXL_NONCE_DB), never from arguments. "
                          "`text` is null unless state is OPENED (refused: UNKNOWN_KEY, REVOKED_KEY, WRONG_AUDIENCE, STALE, REPLAY, BAD_SIGNATURE, HIDDEN_CHARACTERS, UNAVAILABLE...). It proves who sent it, not that it is right.")
def aixl_open_signed(signed: dict) -> dict:
    try:
        from aixl.keys import open_from_env
    except ImportError:
        return {"state": "UNAVAILABLE", "text": None, "reason": "the optional dependency is missing: pip install cryptography"}
    return open_from_env(signed)


@server.tool(description="Resolve a disagreement between a sender and a receiver instruction via a bounded, "
                          "severity-ordered clarification exchange. Returns ACCEPT (converged) or REJECT.")
def aixl_negotiate(sender_text: str, receiver_text: str, max_rounds: int = 3) -> dict:
    out = aixl.negotiate(sender_text, receiver_text, max_rounds=max_rounds)
    return {"converged": out.converged, "rounds": out.rounds,
            "transcript": [t.encode() for t in out.transcript],
            "remaining_differences": [d.to_dict() for d in out.remaining_differences]}


@server.tool(description="Resolve a disagreement via an AUTONOMOUS negotiation between two genuinely "
                          "separate OS processes with zero human relay: this server spawns a real "
                          "sender-agent subprocess holding sender_text and negotiates with it over "
                          "real MCP stdio JSON-RPC. Returns ACCEPT (converged) or REJECT.")
async def aixl_negotiate_autonomous(sender_text: str, receiver_text: str, max_rounds: int = 3) -> dict:
    import logging
    import sys
    if has_hidden(sender_text, receiver_text):
        out = refused(HIDDEN_REASON)
        return {"converged": False, "rounds": 0, "transcript": [t.encode() for t in out.transcript], "remaining_differences": []}
    receiver_canonical = aixl.to_semantic(receiver_text).canonical()
    sender_cmd = [sys.executable, "-m", "aixl.agents.sender_agent"]          # the text goes in the environment, not in argv (visible to `ps`)
    try:
        out = await negotiate_autonomous_async(sender_cmd, receiver_canonical, max_rounds=max_rounds, sender_env={"AIXL_SENDER_TEXT": sender_text})
    except Exception as e:                                        # noqa: BLE001 — surface it, don't swallow it
        logging.getLogger("aixl.mcp_server").exception("aixl_negotiate_autonomous failed")      # the traceback stays in the server's own log (stderr), not in the reply
        return {"error": f"{type(e).__name__}: {e}"}
    gate = text_gate(sender_text, receiver_text)
    if gate and out.converged:
        out = refused(gate)
    return {"converged": out.converged, "rounds": out.rounds,
            "transcript": [t.encode() for t in out.transcript],
            "remaining_differences": [d.to_dict() for d in out.remaining_differences]}


@server.tool(description="HYBRID step 1/2: for two instructions return the versioned arbiter rules (judge_system_prompt), the exact judge_input line, "
                          "and the semantic track's cheap verdict. The CALLER then runs two independent judges (this server calls no model) and sends their "
                          "verdicts to aixl_hybrid_decide.")
def aixl_hybrid_prepare(a: str, b: str) -> dict:
    return hybrid_protocol.prepare(a, b)


@server.tool(description="HYBRID step 2/2: combine the verdicts of >= 2 independent judges (SAME|DIFFERENT|UNSURE) with the semantic veto. Returns SAME only if every "
                          "judge says SAME and the semantic track does not veto; DIFFERENT on any dissent; REVIEW on judge/semantic conflict; else UNSURE. "
                          "Use `strict: true` before an IRREVERSIBLE action: SAME then also needs the rule-based comparator to prove EQUIVALENT, otherwise REVIEW (a person decides). "
                          "Measured: with strict, 0 false SAME on 395 non-equivalent pairs (blind19-26; the comparator was tuned on blind19-25 and accepted nothing on blind26, so this is not a generalisation claim), "
                          "but only 11 of 245 equivalent pairs are proven, so most pairs go to review. Without strict, the measured false-SAME rate is about 5-6%. "
                          "`veto` (default 'all'): with 'definite' only a definite NOT_EQUIVALENT of the comparator sends a unanimous SAME to REVIEW (a suspected difference or an AMBIGUOUS_* flag no longer does): "
                          "more SAME on equivalents (117 -> 129 of 135 on blind33 with two fresh judges), same false SAME there; use it for reversible actions, never together with a single judge.")
def aixl_hybrid_decide(a: str, b: str, judge_verdicts: dict[str, str], strict: bool = False, veto: str = "all") -> dict:
    return hybrid_protocol.decide(a, b, judge_verdicts, strict=strict, veto=veto)


def main():
    server.run(transport="stdio")


if __name__ == "__main__":
    main()
