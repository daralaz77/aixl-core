"""The envelope fingerprint must not be collidable by a person who chooses the text (finding F1, 2026-12-23).

ENV-1/ENV-2 kept 8 hex characters (32 bits) of SHA-256: two texts with DIFFERENT meaning and the same fingerprint turn up after ~2**16 texts. The pairs below were found by a birthday
search over "Delete N files." (260 000 texts, ~3 minutes on a laptop) against 0.8.4; they are fixed data, so these tests need no search. ENV-3 keeps 128 bits.
"""
import copy

import pytest

from aixl.envelope import ENV_VERSION, FP_HEX, fp_bits, seal, verify, verify_detailed

# (text A, text B, 8-hex fingerprint they share under ENV-1/2): different numbers of files, same 32-bit fingerprint
COLLISIONS = [
    ("Delete 31072 files.", "Delete 95337 files.", "a845c932"),
    ("Delete 52836 files.", "Delete 99471 files.", "9692edea"),
    ("Delete 16536 files.", "Delete 129512 files.", "cfea1a3a"),
    ("Delete 217124 files.", "Delete 248877 files.", "b621dedc"),
]


def _legacy(text, v="AIXL-ENV-2"):
    e = seal(text)
    return {**e, "v": v, "fp": e["fp"][:8]}                 # the 128-bit hash truncated = exactly what ENV-1/2 stored


def _legacy_without_text(text):
    e = _legacy(text)
    del e["text"]                                           # a legacy envelope that does not carry the sealed text cannot be upgraded: it stays at 32 bits
    return e


@pytest.mark.parametrize("a,b,fp8", COLLISIONS)
def test_the_collision_pairs_really_collide_in_the_legacy_fingerprint(a, b, fp8):
    assert _legacy(a)["fp"] == _legacy(b)["fp"] == fp8
    assert verify(_legacy_without_text(a), b) == "MATCH"     # the weakness that remains: a legacy envelope WITHOUT its text is checked at 32 bits (documented, E-FP-32BIT)
    assert verify_detailed(_legacy_without_text(a), b) == ("MATCH", 32)


@pytest.mark.parametrize("a,b,fp8", COLLISIONS)
def test_a_legacy_envelope_that_carries_its_text_is_checked_at_128_bits(a, b, fp8):
    for v in ("AIXL-ENV-2", "AIXL-ENV-1"):
        assert verify_detailed(_legacy(a, v), b) == ("MISMATCH", 128)       # the old 32-bit collision no longer gives MATCH
        assert verify_detailed(_legacy(a, v), a) == ("MATCH", 128)


def test_an_inconsistent_legacy_envelope_falls_back_to_the_32_bit_comparison():
    e = _legacy("Delete 5 files.")
    e["fp"] = _legacy("Delete 6 files.")["fp"]               # the stored fingerprint is not the prefix of the fingerprint of the stored text: the sender's own claim, taken at face value
    assert verify_detailed(e, "Delete 6 files.") == ("MATCH", 32)
    assert verify(e, "Delete 5 files.") == "MISMATCH"


@pytest.mark.parametrize("a,b,fp8", COLLISIONS)
def test_env3_tells_the_colliding_pairs_apart(a, b, fp8):
    ea, eb = seal(a), seal(b)
    assert ea["fp"][:8] == eb["fp"][:8] == fp8 and ea["fp"] != eb["fp"]
    assert verify(ea, b) == "MISMATCH" and verify(eb, a) == "MISMATCH"
    assert verify(ea, a) == "MATCH"


@pytest.mark.parametrize("a,b,fp8", COLLISIONS)
def test_allow_legacy_false_refuses_a_32_bit_envelope(a, b, fp8):
    assert verify(_legacy(a), b, allow_legacy=False) == "UNVERIFIED"
    assert verify(_legacy(a), a, allow_legacy=False) == "UNVERIFIED"          # no claim at all, not even for the identical text
    assert verify(_legacy_without_text(a), b, allow_legacy=False) == "UNVERIFIED"
    assert verify(seal(a), a, allow_legacy=False) == "MATCH"


def test_new_envelopes_are_env3_with_128_bit_fingerprint():
    e = seal("Delete 5 files.")
    assert e["v"] == ENV_VERSION == "AIXL-ENV-3" and len(e["fp"]) == FP_HEX[ENV_VERSION] == 32 and fp_bits(e) == 128
    assert fp_bits(_legacy("Delete 5 files.")) == 32


def test_a_fingerprint_with_the_wrong_length_for_its_version_is_not_trusted():
    e = seal("Delete 5 files.")
    assert verify({**e, "fp": e["fp"][:8]}, "Delete 5 files.") == "UNVERIFIED"          # ENV-3 truncated to 32 bits: downgrade attempt
    assert verify({**e, "v": "AIXL-ENV-2"}, "Delete 5 files.") == "UNVERIFIED"          # ENV-2 carrying 128 bits: format error
    assert verify({**e, "fp": e["fp"].upper()}, "Delete 5 files.") == "UNVERIFIED"
    assert verify({**e, "fp": 12345678}, "Delete 5 files.") == "UNVERIFIED"
    assert fp_bits({**e, "fp": "zz" * 16}) is None


def test_hostile_field_types_never_raise_and_never_claim():
    e = seal("Delete 5 files.")
    for v in (["AIXL-ENV-3"], {}, 3, None, b"AIXL-ENV-3"):
        assert fp_bits({**e, "v": v}) is None
        assert verify({**e, "v": v}, "Delete 5 files.") == "UNVERIFIED"
    for flag in ("false", "true", [0], 1, 0, None, "yes"):                      # only the boolean True makes an envelope verifiable
        assert verify({**e, "verifiable": flag}, "Delete 5 files.") == "UNVERIFIED"
    assert verify_detailed({**e, "fp": e["fp"][:8]}, "Delete 5 files.") == ("UNVERIFIED", None)


def test_untouched_envelope_is_not_mutated_by_verify():
    e = seal("Delete 5 files.")
    snapshot = copy.deepcopy(e)
    verify(e, "Delete 6 files.")
    assert e == snapshot


def test_unverifiable_text_still_makes_no_claim():
    e = seal("cuando entro a cartelera en la cinematch no se despliega menu")
    assert e["verifiable"] is False and fp_bits(e) == 128 and verify(e, "otra cosa") == "UNVERIFIED"
