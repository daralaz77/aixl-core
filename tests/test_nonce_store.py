"""NonceStore (0.8.7): replay memory per key, bounded, forgetting only what is already STALE; and `exact_text`: same meaning is not the same characters."""
import threading

import pytest

pytest.importorskip("cryptography")
from aixl.envelope import is_exact, seal  # noqa: E402
from aixl.signed_envelope import NonceStore, generate_keypair, sign_envelope, verify_signed  # noqa: E402

TEXT = "Analiza las ventas del primer trimestre de 2026."


def test_replay_is_detected_and_a_fresh_message_is_not():
    priv, pub = generate_keypair()
    store = NonceStore(max_age_s=60)
    a = sign_envelope(TEXT, priv, now=1000)
    assert verify_signed(a, pub, TEXT, seen_nonces=store, now=1010)["state"] == "AUTHENTIC_MATCH"
    assert verify_signed(a, pub, TEXT, seen_nonces=store, now=1011)["state"] == "REPLAY"
    assert verify_signed(sign_envelope(TEXT, priv, now=1012), pub, TEXT, seen_nonces=store, now=1013)["state"] == "AUTHENTIC_MATCH"


def test_the_nonce_of_one_key_cannot_burn_the_message_of_another():
    p1, k1 = generate_keypair()
    p2, k2 = generate_keypair()
    store = NonceStore(max_age_s=60)
    assert verify_signed(sign_envelope(TEXT, p2, now=1000, nonce="same"), k2, TEXT, seen_nonces=store, now=1000)["state"] == "AUTHENTIC_MATCH"
    assert verify_signed(sign_envelope(TEXT, p1, now=1000, nonce="same"), k1, TEXT, seen_nonces=store, now=1001)["state"] == "AUTHENTIC_MATCH"        # with a plain set this was REPLAY
    plain = set()
    assert verify_signed(sign_envelope(TEXT, p2, now=1000, nonce="same"), k2, TEXT, seen_nonces=plain, now=1000)["state"] == "AUTHENTIC_MATCH"
    assert verify_signed(sign_envelope(TEXT, p1, now=1000, nonce="same"), k1, TEXT, seen_nonces=plain, now=1001)["state"] == "REPLAY"                # the documented weakness of a plain set


def test_freshness_window_cannot_exceed_what_the_store_remembers():
    priv, pub = generate_keypair()
    store = NonceStore(max_age_s=60)
    a = sign_envelope(TEXT, priv, now=1000)
    assert verify_signed(a, pub, TEXT, seen_nonces=store, max_age_s=10_000, now=1000)["state"] == "AUTHENTIC_MATCH"
    assert verify_signed(a, pub, TEXT, seen_nonces=store, max_age_s=10_000, now=1100)["state"] == "STALE"        # 100 s old: older than the 60 s the store keeps, never a silent replay
    assert verify_signed(sign_envelope(TEXT, priv, now=1000), pub, TEXT, seen_nonces=store, now=1100)["state"] == "STALE"        # no max_age_s given: the store's own applies


def test_bounded_store_forgets_only_stale_entries_and_otherwise_refuses():
    priv, pub = generate_keypair()
    store = NonceStore(max_age_s=60, max_entries=3)
    first = [sign_envelope(TEXT, priv, now=1000, nonce=f"n{i}") for i in range(3)]
    for m in first:
        assert verify_signed(m, pub, TEXT, seen_nonces=store, now=1000)["state"] == "AUTHENTIC_MATCH"
    assert len(store) == 3
    overflow = sign_envelope(TEXT, priv, now=1000, nonce="n3")
    assert verify_signed(overflow, pub, TEXT, seen_nonces=store, now=1000)["state"] == "STORE_FULL"                # full of live entries: fail closed
    assert verify_signed(first[0], pub, TEXT, seen_nonces=store, now=1000)["state"] == "REPLAY"                    # and nothing was forgotten
    later = sign_envelope(TEXT, priv, now=1100, nonce="n9")
    assert verify_signed(later, pub, TEXT, seen_nonces=store, now=1100)["state"] == "AUTHENTIC_MATCH"             # the first three are now stale: dropped to make room
    assert len(store) == 1
    assert verify_signed(first[0], pub, TEXT, seen_nonces=store, now=1100)["state"] == "STALE"                     # and what was forgotten cannot come back


def test_invalid_parameters_and_thread_safety():
    for bad in ({"max_age_s": 0}, {"max_age_s": -1}, {"max_age_s": True}, {"max_entries": 0}, {"max_age_s": 1.5}):
        with pytest.raises(ValueError):
            NonceStore(**bad)
    priv, pub = generate_keypair()
    store, results = NonceStore(max_age_s=60), []
    m = sign_envelope(TEXT, priv, now=1000)

    def run():
        results.append(verify_signed(m, pub, TEXT, seen_nonces=store, now=1000)["state"])
    threads = [threading.Thread(target=run) for _ in range(16)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert results.count("AUTHENTIC_MATCH") == 1 and results.count("REPLAY") == 15


@pytest.mark.parametrize("variant,exact", [(TEXT, True), (TEXT.replace("2026", "２０２６"), False), (TEXT + "\u2066\u2067", False), (TEXT.upper(), False)])
def test_exact_text_tells_same_meaning_from_same_characters(variant, exact):
    priv, pub = generate_keypair()
    out = verify_signed(sign_envelope(TEXT, priv), pub, variant)
    assert out["exact_text"] is exact
    assert is_exact(seal(TEXT), variant) is exact
    if not exact:
        assert out["state"] in ("AUTHENTIC_MATCH", "AUTHENTIC_MISMATCH", "AUTHENTIC_UNVERIFIED")      # UNVERIFIED: hidden characters are never certified


def test_exact_text_is_none_without_a_comparison_or_without_text():
    priv, pub = generate_keypair()
    signed = sign_envelope(TEXT, priv)
    assert verify_signed(signed, pub, TEXT, now=0, max_age_s=1)["exact_text"] is None                 # STALE: nothing compared
    assert is_exact({"fp": "x"}, TEXT) is None and is_exact("not a dict", TEXT) is None and is_exact(seal(TEXT), 5) is None
