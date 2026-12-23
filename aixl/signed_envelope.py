"""Authenticated semantic envelope: WHO sealed it, WHAT it means, and that neither changed — in one object.

`aixl.envelope.seal` binds a text to its semantic fingerprint but is NOT signed (SECURITY.md): anybody can forge a matching pair. Here the sealed envelope is signed with Ed25519 (the `cryptography` library, standard primitives only — no home-made
protocol, no home-made crypto). Verification answers two SEPARATE questions and never mixes them:
  1. is the object authentic (signature valid, algorithm allowed, key known, fresh, not replayed)?   -> BAD_SIGNATURE / BAD_ALGORITHM / UNKNOWN_KEY / STALE / REPLAY / STORE_FULL / MALFORMED
  2. does the text I actually hold match what was sealed?                                             -> AUTHENTIC_MATCH / AUTHENTIC_MISMATCH / AUTHENTIC_UNVERIFIED (the envelope's own three outcomes)
`AUTHENTIC_MISMATCH` means "the sender really sealed X, and what I hold is not X": drift or tampering AFTER sealing, with proof of who said X.
Signed bytes: the canonical JSON (sorted keys, no whitespace, UTF-8) of {v, envelope, alg, kid, ts, nonce}. Compatible with RFC 8785 for the value types used here (strings, integers, booleans, null, arrays, objects; no floats).
Strictness (0.8.6): base64url must be canonical (no stray characters, no extra bits), and the object may not carry keys other than v / envelope / sig and alg / kid / ts / nonce / value.
Limits, said plainly: NO key distribution, revocation or rotation (the caller supplies the trusted public key); replay and freshness are checked only when the caller passes `max_age_s` / `seen_nonces`; the clock is the caller's; Ed25519 is not
post-quantum (a hybrid ML-DSA signature is a design note, waiting for the project's own PQC code to be independently reviewed); this module has had no external security review. Requires the optional dependency `cryptography`."""
import base64
import hashlib
import json
import os
import threading
import time

from aixl.envelope import is_exact, seal, verify_detailed

VERSION = "AIXL-SIG-1"
ALG = "EdDSA"
MAX_BYTES = 1_000_000
_SIGNED_KEYS = frozenset({"v", "envelope", "sig"})
_SIG_KEYS = frozenset({"alg", "kid", "ts", "nonce", "value"})        # everything in `sig` except `value` is signed; no other key is read or allowed


def _crypto():
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
    except ImportError as e:                                                 # pragma: no cover
        raise ImportError("aixl.signed_envelope needs the optional dependency: pip install cryptography") from e
    return InvalidSignature, serialization, Ed25519PrivateKey, Ed25519PublicKey


def _b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode("ascii")


def _unb64(s: str) -> bytes:
    """Strict base64url without padding: exactly the text `_b64` produces. The stdlib decoder silently drops characters outside the alphabet (spaces, newlines, `!`) and ignores
    the unused trailing bits, so several different strings decoded to the same bytes (a malleable signature encoding): anything that does not re-encode to itself is refused."""
    if not isinstance(s, str) or not s.isascii():
        raise ValueError("not base64url")
    raw = base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))
    if _b64(raw) != s:
        raise ValueError("not canonical base64url")
    return raw


def _canonical(obj) -> bytes:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")


class NonceStore:
    """Replay memory for `verify_signed(seen_nonces=...)`: per key, bounded, and forgetting only what is already STALE.
    A plain `set` grows forever, mixes the nonces of different keys (a second trusted signer could choose a nonce that makes the first one's message look replayed) and cannot be pruned
    safely. Here an entry is `(kid, nonce)`, it is dropped only once the signature is older than `max_age_s` (it would be rejected as STALE anyway), and when `max_entries` unexpired
    entries are held the store refuses new ones (state STORE_FULL, fail closed) instead of forgetting something that could still be replayed. The store's `max_age_s` also caps the freshness window
    `verify_signed` applies, so nothing can be replayed after it was forgotten. Thread-safe; in memory only (a restart forgets everything: persist it yourself if replays across restarts matter)."""

    def __init__(self, max_age_s: int = 300, max_entries: int = 100_000):
        if not (isinstance(max_age_s, int) and not isinstance(max_age_s, bool) and max_age_s > 0 and isinstance(max_entries, int) and not isinstance(max_entries, bool) and max_entries > 0):
            raise ValueError("max_age_s and max_entries must be positive integers")
        self.max_age_s, self.max_entries = max_age_s, max_entries
        self._seen: dict = {}
        self._lock = threading.Lock()

    def __len__(self):
        return len(self._seen)

    def check_and_add(self, kid: str, nonce: str, ts: int, now: float) -> str:
        """"NEW" (remembered now), "REPLAY" or "FULL"."""
        with self._lock:
            if len(self._seen) >= self.max_entries:
                self._seen = {k: t for k, t in self._seen.items() if now - t <= self.max_age_s}      # only entries that verify_signed would reject as STALE are dropped
            key = (kid, nonce)
            if key in self._seen:
                return "REPLAY"
            if len(self._seen) >= self.max_entries:
                return "FULL"
            self._seen[key] = ts
            return "NEW"


def generate_keypair():
    """(private_key, public_key) objects of the `cryptography` library."""
    _ic, _ser, priv_cls, _pub = _crypto()
    priv = priv_cls.generate()
    return priv, priv.public_key()


def public_key_from_bytes(raw: bytes):
    _ic, _ser, _priv, pub_cls = _crypto()
    return pub_cls.from_public_bytes(raw)


def public_bytes(public_key) -> bytes:
    _ic, ser, _priv, _pub = _crypto()
    return public_key.public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw)


def public_key_to_b64(public_key) -> str:
    """The trusted public key as base64url of its 32 raw bytes: the form an MCP client passes to `aixl_verify_signed`."""
    return _b64(public_bytes(public_key))


def public_key_from_b64(text: str):
    raw = _unb64(text)
    if len(raw) != 32:
        raise ValueError("an Ed25519 public key is 32 bytes")
    return public_key_from_bytes(raw)


def key_id(public_key) -> str:
    return _b64(hashlib.sha256(public_bytes(public_key)).digest())[:22]


def sign_envelope(text: str, private_key, *, now: int | None = None, nonce: str | None = None) -> dict:
    """Seal `text` (aixl.envelope.seal) and sign the result. Returns a JSON-serialisable dict."""
    env = seal(text)
    pub = private_key.public_key()
    body = {"v": VERSION, "envelope": env, "alg": ALG, "kid": key_id(pub), "ts": int(time.time() if now is None else now), "nonce": nonce or _b64(os.urandom(16))}
    sig = private_key.sign(_canonical(body))
    return {"v": VERSION, "envelope": env, "sig": {"alg": ALG, "kid": body["kid"], "ts": body["ts"], "nonce": body["nonce"], "value": _b64(sig)}}


def verify_signed(signed, public_key, received_text, *, max_age_s: int | None = None, now: int | None = None, seen_nonces: set | None = None, allow_legacy: bool = True) -> dict:
    """Never raises. Returns {"state", "kid", "envelope_state", "fp_bits", "exact_text"}: see the module docstring for the states. `seen_nonces` turns on replay detection: a `NonceStore` (recommended: per key, bounded, forgets only what is STALE, state STORE_FULL when it cannot remember more) or a plain mutable set (unbounded, not per key), updated on success.
    `exact_text` (only when a comparison was made): True if the received text is character for character the sealed text, False if it differs although the meaning graph matched (full-width digits, invisible bidi controls, case...), None if the envelope carries no text.
    `fp_bits` is the strength of the comparison that produced MATCH or MISMATCH (128; 32 only for a legacy ENV-1/2 envelope without its text), and None whenever no comparison was made (any state other than AUTHENTIC_MATCH / AUTHENTIC_MISMATCH).
    `allow_legacy=False` turns a legacy ENV-1/2 envelope into AUTHENTIC_UNVERIFIED: the signature still proves who sealed it, but a 32-bit fingerprint cannot prove that the text you hold is the one sealed against an adversary who chooses the text."""
    out = {"state": "MALFORMED", "kid": None, "envelope_state": None, "fp_bits": None, "exact_text": None}
    try:
        invalid_sig, _ser, _priv, _pub = _crypto()
        if not isinstance(signed, dict) or signed.get("v") != VERSION or not isinstance(signed.get("envelope"), dict) or not isinstance(signed.get("sig"), dict) or not isinstance(received_text, str):
            return out
        sig = signed["sig"]
        if set(signed) != _SIGNED_KEYS or set(sig) != _SIG_KEYS:
            return out                                                           # a key outside the signed body would travel unauthenticated (and make the same message look different): refused
        if not all(isinstance(sig.get(k), str) for k in ("alg", "kid", "nonce", "value")) or not isinstance(sig.get("ts"), int) or isinstance(sig.get("ts"), bool):
            return out
        out["kid"] = sig["kid"]
        if sig["alg"] != ALG:
            out["state"] = "BAD_ALGORITHM"                                      # `none`, HS256, anything else: never accepted
            return out
        if sig["kid"] != key_id(public_key):
            out["state"] = "UNKNOWN_KEY"
            return out
        body = {"v": VERSION, "envelope": signed["envelope"], "alg": sig["alg"], "kid": sig["kid"], "ts": sig["ts"], "nonce": sig["nonce"]}
        payload = _canonical(body)
        if len(payload) > MAX_BYTES:
            return out
        try:
            public_key.verify(_unb64(sig["value"]), payload)
        except (invalid_sig, ValueError):
            out["state"] = "BAD_SIGNATURE"
            return out
        clock = time.time() if now is None else now
        if isinstance(seen_nonces, NonceStore):
            max_age_s = seen_nonces.max_age_s if max_age_s is None else min(max_age_s, seen_nonces.max_age_s)          # never accept a message the store has already forgotten
        if max_age_s is not None and abs(clock - sig["ts"]) > max_age_s:
            out["state"] = "STALE"
            return out
        if isinstance(seen_nonces, NonceStore):
            verdict = seen_nonces.check_and_add(sig["kid"], sig["nonce"], sig["ts"], clock)
            if verdict != "NEW":
                out["state"] = "REPLAY" if verdict == "REPLAY" else "STORE_FULL"
                return out
        elif seen_nonces is not None:
            if sig["nonce"] in seen_nonces:
                out["state"] = "REPLAY"
                return out
            seen_nonces.add(sig["nonce"])
        out["envelope_state"], out["fp_bits"] = verify_detailed(signed["envelope"], received_text, allow_legacy=allow_legacy)         # MATCH / MISMATCH / UNVERIFIED
        out["state"] = "AUTHENTIC_" + out["envelope_state"]
        if out["fp_bits"] is not None:
            out["exact_text"] = is_exact(signed["envelope"], received_text)          # same meaning is not the same characters: see aixl.envelope.is_exact
        return out
    except ImportError:
        raise
    except Exception:                                                            # noqa: BLE001 — fail closed: an object we cannot read is never authentic
        return {"state": "MALFORMED", "kid": out.get("kid"), "envelope_state": None, "fp_bits": None}
