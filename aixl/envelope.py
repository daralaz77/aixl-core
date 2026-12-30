"""Option E (V1 audit): integrity envelope = NATURAL text + short semantic fingerprint. The receiver re-derives the fingerprint from the text it
actually holds (or from its own paraphrase/interpretation) and compares. Three honest outcomes:
  MATCH       both sides complete and fingerprints equal
  MISMATCH    both complete and fingerprints differ  (meaning drift detected)
  UNVERIFIED  at least one side is outside what the translator fully encodes (completeness fails) -> NO claim either way
Nothing here compresses; it only detects."""
from aixl.core.accounting import sameness_objection
from aixl.core.completeness import is_complete
from aixl.core.connectives import or_count
from aixl.core.fingerprint import fingerprint_graph
from aixl.core.graph_memo import one_analysis_per_text
from aixl.core.hidden import has_hidden
from aixl.translators.natural_to_semantic import to_graph


def _fp(text, length=32):
    from aixl.core.limits import InputTooLarge
    try:
        g = to_graph(text)
    except InputTooLarge:
        return None, False                                  # too large to analyse: no claim either way
    complete = is_complete(text, g)
    return fingerprint_graph(g, length=length), complete


ENV_VERSION = "AIXL-ENV-3"
SUPPORTED_VERSIONS = frozenset({"AIXL-ENV-1", "AIXL-ENV-2", "AIXL-ENV-3"})
LEGACY_VERSIONS = frozenset({"AIXL-ENV-1", "AIXL-ENV-2"})
# Fingerprint length in hex characters per version. ENV-1/2 kept only 8 (32 bits): a birthday search finds two texts with DIFFERENT meaning and the SAME
# fingerprint after ~2**16 texts (minutes on a laptop; `verify(seal("Delete 31072 files."), "Delete 95337 files.")` was MATCH), so against anyone who can choose the text
# the old fingerprint is a checksum, not an integrity proof. ENV-3 keeps 32 hex characters (128 bits of SHA-256): birthday work 2**64, second preimage 2**128.
FP_HEX = {"AIXL-ENV-1": 8, "AIXL-ENV-2": 8, "AIXL-ENV-3": 32}
# ENV-2 (2026-10-13) = ENV-1 + the connective witness `or` (count of or/o/ou/u tokens). ENV-1 envelopes are still accepted: the witness is recomputed from
# their `text`. Unknown versions and malformed envelopes get UNVERIFIED (no claim), never an exception. The envelope is NOT signed: it states what the
# sender sealed; authenticating the sender is the transport's job (A2A token, ADR-018). ENV-3 (2026-12-23) = ENV-2 with a 128-bit fingerprint instead of 32 bits (see FP_HEX).


@one_analysis_per_text
def seal(text: str) -> dict:
    fp, complete = _fp(text, FP_HEX[ENV_VERSION])
    complete = complete and not has_hidden(text)             # nobody can approve what they cannot see
    return {"text": text, "fp": fp if complete else None, "verifiable": complete, "v": ENV_VERSION, "or": or_count(text)}


def _version(envelope):
    v = envelope.get("v") if isinstance(envelope, dict) else None
    return v if isinstance(v, str) and v in SUPPORTED_VERSIONS else None        # a list or dict as `v` must not raise (unhashable in a frozenset)


def fp_bits(envelope) -> int | None:
    """Bits of fingerprint the envelope STORES (32 for ENV-1/2, 128 for ENV-3); None if the version is unknown or the fingerprint does not have the length its version demands.
    A legacy envelope that carries its `text` is checked at 128 bits anyway (see `verify_detailed`); this function only describes what is stored."""
    v = _version(envelope)
    if v is None:
        return None
    fp = envelope.get("fp")
    n = FP_HEX[v]
    if fp is None:
        return 4 * n
    return 4 * n if isinstance(fp, str) and len(fp) == n and all(c in "0123456789abcdef" for c in fp) else None


def _sealed_or(envelope: dict):
    if isinstance(envelope.get("or"), int) and not isinstance(envelope.get("or"), bool):
        return envelope["or"]
    t = envelope.get("text")
    return or_count(t) if isinstance(t, str) else None            # ENV-1 envelopes: derive it from the sealed text


def is_exact(envelope, received_text) -> bool | None:
    """Is the received text, character for character, the text the envelope carries? None if the envelope has no `text`. `verify` answers about MEANING (the canonicalizer maps
    full-width digits, invisible bidi controls, case and many paraphrases to the same meaning): MATCH with `is_exact` False says the meaning graph is the same but the characters are not,
    so a person looking at the text may see something else than what was sealed. Check it before an irreversible action."""
    sealed = envelope.get("text") if isinstance(envelope, dict) else None
    return received_text == sealed if isinstance(sealed, str) and isinstance(received_text, str) else None


@one_analysis_per_text
def verify_detailed(envelope: dict, received_text: str, *, allow_legacy: bool = True) -> tuple:
    """(state, bits): `state` as `verify`; `bits` = strength of the comparison that produced MATCH or MISMATCH (128, or 32), None when no claim was made.
    A legacy ENV-1/2 envelope that still carries its sealed `text` is upgraded: the 128-bit fingerprint is recomputed from that text, its first 8 characters must equal the stored `fp`
    (otherwise the envelope is inconsistent and the old 32-bit comparison applies), and the received text is compared at 128 bits. Only a legacy envelope WITHOUT its text stays at 32 bits."""
    v = _version(envelope)
    if v is None or not isinstance(received_text, str):
        return "UNVERIFIED", None
    if not allow_legacy and v in LEGACY_VERSIONS:
        return "UNVERIFIED", None
    if envelope.get("verifiable") is not True:
        return "UNVERIFIED", None
    if has_hidden(received_text, envelope.get("text") or ""):
        return "UNVERIFIED", None                                 # hidden characters on either side: the meaning graph does not see them, so no claim
    if not envelope.get("fp") or fp_bits(envelope) is None:
        return "UNVERIFIED", None                                 # no fingerprint, or one whose length does not fit its version: downgrade or garbage, no claim
    bits, sealed_fp, length = 4 * FP_HEX[v], envelope["fp"], FP_HEX[v]
    if v in LEGACY_VERSIONS and isinstance(envelope.get("text"), str):
        full, full_complete = _fp(envelope["text"], FP_HEX[ENV_VERSION])
        if full_complete and full and full[:length] == sealed_fp:
            bits, sealed_fp, length = 4 * FP_HEX[ENV_VERSION], full, FP_HEX[ENV_VERSION]
    fp, complete = _fp(received_text, length)
    if not complete:
        return "UNVERIFIED", None
    sealed_or = _sealed_or(envelope)
    if sealed_or is None:
        return "UNVERIFIED", None                                 # cannot establish the connective witness: no claim
    if sealed_or != or_count(received_text):                      # AND<->OR flips are invisible to the fingerprint (y/o are function words)
        return "MISMATCH", bits
    if fp != sealed_fp:
        return "MISMATCH", bits                                   # different fingerprints DO prove a difference, at any length
    if bits < 4 * FP_HEX[ENV_VERSION]:
        return "UNVERIFIED", None                                 # equal 32-bit fingerprints prove nothing: collisions are minutes of work (LIMITATIONS.md E-FP-32BIT)
    sealed_text = envelope.get("text")
    if isinstance(sealed_text, str) and sealed_text != received_text and sameness_objection(sealed_text, received_text):
        return "UNVERIFIED", None                                 # equal graphs, but the words differ in a way the graph does not see: no claim
    return "MATCH", bits


def verify(envelope: dict, received_text: str, *, allow_legacy: bool = True) -> str:
    """`allow_legacy=False` refuses ENV-1/ENV-2 envelopes (32-bit fingerprint, collidable by an adversary) with UNVERIFIED: use it whenever the sender or the text may be hostile."""
    return verify_detailed(envelope, received_text, allow_legacy=allow_legacy)[0]
