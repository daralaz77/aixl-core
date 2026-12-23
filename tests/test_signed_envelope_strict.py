"""Strict parsing of the signed envelope (0.8.6): one message, one encoding. No different byte string may verify as the same signature, and no unsigned key may ride along."""
import base64

import pytest

pytest.importorskip("cryptography")
from aixl.signed_envelope import ALG, VERSION, _b64, _canonical, _unb64, generate_keypair, key_id, public_key_from_b64, public_key_to_b64, sign_envelope, verify_signed  # noqa: E402

TEXT = "Analiza las ventas del primer trimestre de 2026."


@pytest.fixture(scope="module")
def keys():
    return generate_keypair()


def test_unb64_accepts_only_the_canonical_encoding():
    raw = bytes(range(64))
    assert _unb64(_b64(raw)) == raw
    for bad in (_b64(raw) + "=", _b64(raw) + "\n", " " + _b64(raw), _b64(raw)[:10] + "!" + _b64(raw)[10:], _b64(raw).replace("-", "+").replace("_", "/") if ("-" in _b64(raw) or "_" in _b64(raw)) else "A" + _b64(raw), "é"):
        with pytest.raises(ValueError):
            _unb64(bad)


def test_unb64_rejects_nonzero_trailing_bits():
    # 64 bytes (an Ed25519 signature) encode to 86 chars; the last char carries 4 unused bits that must be zero
    sig = _b64(bytes(64))
    assert sig.endswith("A") and len(sig) == 86
    malleated = sig[:-1] + "B"                                              # same 64 bytes for a lenient decoder
    assert base64.urlsafe_b64decode(malleated + "==") == bytes(64)
    with pytest.raises(ValueError):
        _unb64(malleated)


def test_a_malleated_signature_encoding_no_longer_verifies(keys):
    priv, pub = keys
    signed = sign_envelope(TEXT, priv)
    assert verify_signed(signed, pub, TEXT)["state"] == "AUTHENTIC_MATCH"
    value = signed["sig"]["value"]
    for variant in (value + "=", value + "==", value[:20] + "\n" + value[20:], value[:20] + "!!" + value[20:], " " + value, value[:-1] + ("B" if value[-1] == "A" else "A")):
        other = {**signed, "sig": {**signed["sig"], "value": variant}}
        assert verify_signed(other, pub, TEXT)["state"] in ("BAD_SIGNATURE", "MALFORMED"), variant


def test_unsigned_extra_keys_make_the_object_malformed(keys):
    priv, pub = keys
    signed = sign_envelope(TEXT, priv)
    assert verify_signed({**signed, "note": "unauthenticated"}, pub, TEXT)["state"] == "MALFORMED"
    assert verify_signed({**signed, "sig": {**signed["sig"], "extra": 1}}, pub, TEXT)["state"] == "MALFORMED"
    missing = {k: v for k, v in signed["sig"].items() if k != "nonce"}
    assert verify_signed({**signed, "sig": missing}, pub, TEXT)["state"] == "MALFORMED"
    assert verify_signed(signed, pub, TEXT)["state"] == "AUTHENTIC_MATCH"          # the untouched object still verifies


def test_public_key_text_must_be_canonical(keys):
    _priv, pub = keys
    text = public_key_to_b64(pub)
    assert public_key_from_b64(text) is not None
    for bad in (text + "=", text + "\n", text + "A", text[:-1]):
        with pytest.raises(ValueError):
            public_key_from_b64(bad)
