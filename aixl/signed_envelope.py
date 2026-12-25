"""Authenticated semantic envelope: WHO sealed it, WHAT it means, and that neither changed — in one object.

`aixl.envelope.seal` binds a text to its semantic fingerprint but is NOT signed (SECURITY.md): anybody can forge a matching pair. Here the sealed envelope is signed with Ed25519 (the `cryptography` library, standard primitives only — no home-made
protocol, no home-made crypto). Verification answers two SEPARATE questions and never mixes them:
  1. is the object authentic (signature valid, algorithm allowed, key known, fresh, not replayed)?   -> BAD_SIGNATURE / BAD_ALGORITHM / UNKNOWN_KEY / STALE / REPLAY / STORE_FULL / MALFORMED
  2. does the text I actually hold match what was sealed?                                             -> AUTHENTIC_MATCH / AUTHENTIC_MISMATCH / AUTHENTIC_UNVERIFIED (the envelope's own three outcomes)
`AUTHENTIC_MISMATCH` means "the sender really sealed X, and what I hold is not X": drift or tampering AFTER sealing, with proof of who said X.
Signed bytes: the canonical JSON (sorted keys, no whitespace, UTF-8) of {v, envelope, alg, kid, ts, nonce}. Compatible with RFC 8785 for the value types used here (strings, integers, booleans, null, arrays, objects; no floats).
Strictness (0.8.6): base64url must be canonical (no stray characters, no extra bits), and the object may not carry keys other than v / envelope / sig and alg / kid / ts / nonce / value.
Limits, said plainly: NO key distribution (the receiver supplies the trusted public keys; `KeyRing` rotates and revokes them); `verify_signed` checks replay and freshness only when the caller passes `max_age_s` / `seen_nonces`
(`open_signed` always does); the clock is the caller's; Ed25519 alone is not post-quantum (a hybrid with ML-DSA-65 is optional); this module has had no external security review. Requires the optional dependency `cryptography`."""
import base64
import hashlib
import json
import os
import sqlite3
import threading
import time

from aixl.core.hidden import has_hidden, hidden_characters
from aixl.envelope import is_exact, seal, verify_detailed

VERSION = "AIXL-SIG-1"
ALG = "EdDSA"
ALG_HYBRID = "EdDSA+ML-DSA-65"                   # both signatures must verify: it holds as long as EITHER scheme does
_PQ_CONTEXT = b"AIXL-SIG-1"
MAX_AUDIENCE_CHARS = 256
MAX_BYTES = 1_000_000
_SIGNED_KEYS = frozenset({"v", "envelope", "sig"})
_SIG_KEYS = frozenset({"alg", "kid", "ts", "nonce", "value"})        # everything in `sig` except `value` / `pq` is signed; no other key is read or allowed
_OPTIONAL_SIG_KEYS = frozenset({"aud", "pq"})


def _crypto():
    try:
        from cryptography.exceptions import InvalidSignature
        from cryptography.hazmat.primitives import serialization
        from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
    except ImportError as e:                                                 # pragma: no cover
        raise ImportError("aixl.signed_envelope needs the optional dependency: pip install cryptography") from e
    return InvalidSignature, serialization, Ed25519PrivateKey, Ed25519PublicKey


def _mldsa():
    try:
        from cryptography.hazmat.primitives.asymmetric.mldsa import MLDSA65PrivateKey, MLDSA65PublicKey
    except ImportError as e:                                                 # pragma: no cover
        raise ImportError("hybrid signatures need a `cryptography` with ML-DSA (tested with 50.0): pip install -U cryptography") from e
    return MLDSA65PrivateKey, MLDSA65PublicKey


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
        self._floor = float("-inf")                  # anything signed before this may already have been forgotten
        self._seen: dict = {}
        self._lock = threading.Lock()

    def __len__(self):
        return len(self._seen)

    def __bool__(self):
        return True                                  # an EMPTY store is still a store: `store or default` must not swap it for another one

    def check_and_add(self, kid: str, nonce: str, ts: int, now: float) -> str:
        """"NEW" (remembered now), "REPLAY" or "FULL"."""
        with self._lock:
            if ts < self._floor:
                return "FULL"                        # the clock went back: we can no longer tell whether this was seen, so fail closed
            if len(self._seen) >= self.max_entries:
                self._seen = {k: t for k, t in self._seen.items() if now - t <= self.max_age_s}      # only entries that verify_signed would reject as STALE are dropped
                self._floor = max(self._floor, now - self.max_age_s)
            key = (kid, nonce)
            if key in self._seen:
                return "REPLAY"
            if len(self._seen) >= self.max_entries:
                return "FULL"
            self._seen[key] = ts
            return "NEW"


class SqliteNonceStore(NonceStore):
    """`NonceStore` that survives a restart and is shared by every process using the same file (standard library `sqlite3`). Each check is one locked transaction, so two processes
    cannot both accept the same message. Any database error answers FULL (verification fails closed). All users of one file must use the same `max_age_s`: a shorter one would
    forget entries that a longer one still accepts, so a different value is refused. The file must be writable only by the verifier: whoever can delete it can replay."""

    def __init__(self, path: str, max_age_s: int = 300, max_entries: int = 100_000):
        super().__init__(max_age_s, max_entries)
        self._db = sqlite3.connect(path, timeout=10, isolation_level=None, check_same_thread=False)
        self._db.execute("CREATE TABLE IF NOT EXISTS seen (kid TEXT, nonce TEXT, ts INTEGER, PRIMARY KEY (kid, nonce))")
        self._db.execute("CREATE TABLE IF NOT EXISTS meta (name TEXT PRIMARY KEY, value REAL)")
        self._db.execute("INSERT OR IGNORE INTO meta VALUES ('max_age_s', ?)", (max_age_s,))
        stored = self._db.execute("SELECT value FROM meta WHERE name = 'max_age_s'").fetchone()[0]
        if stored != max_age_s:
            self._db.close()
            raise ValueError(f"this nonce file was created with max_age_s={int(stored)}, not {max_age_s}")

    def __len__(self):
        return self._db.execute("SELECT COUNT(*) FROM seen").fetchone()[0]

    def close(self):
        self._db.close()

    def check_and_add(self, kid: str, nonce: str, ts: int, now: float) -> str:
        with self._lock:
            try:
                self._db.execute("BEGIN IMMEDIATE")
                try:
                    verdict = self._check_in_transaction(kid, nonce, ts, now)
                    self._db.execute("COMMIT")
                    return verdict
                finally:
                    if self._db.in_transaction:            # any failure: undo, so one error does not leave the store locked forever
                        self._db.execute("ROLLBACK")
            except sqlite3.Error:
                return "FULL"

    def _check_in_transaction(self, kid: str, nonce: str, ts: int, now: float) -> str:
        floor = self._db.execute("SELECT value FROM meta WHERE name = 'floor'").fetchone()
        if floor is not None and ts < floor[0]:
            return "FULL"
        if self._db.execute("SELECT 1 FROM seen WHERE kid = ? AND nonce = ?", (kid, nonce)).fetchone():
            return "REPLAY"
        if len(self) >= self.max_entries:
            self._db.execute("DELETE FROM seen WHERE ts < ?", (now - self.max_age_s,))
            self._db.execute("INSERT OR REPLACE INTO meta VALUES ('floor', ?)", (max(floor[0] if floor else now - self.max_age_s, now - self.max_age_s),))
            if len(self) >= self.max_entries:
                return "FULL"
        self._db.execute("INSERT INTO seen VALUES (?, ?, ?)", (kid, nonce, ts))
        return "NEW"


class KeyRing:
    """The keys a verifier trusts, with rotation and revocation. Pass it to `verify_signed` / `open_signed` in place of a single public key. In memory: build it at start-up from your
    own trusted source (how the public keys reach you is outside this module).
    * `add` — trust a key, alone or as a hybrid pair. One Ed25519 key cannot be trusted in two forms: the plain entry would let an attacker skip the post-quantum half.
    * `retire` — planned rotation: signatures dated up to `at` are still accepted, but only until `at + grace_s` (a stolen retired key can write any date, so the window is closed by the clock).
    * `revoke` — the key is compromised: nothing signed with it is accepted, whatever date it claims, and it cannot be added again."""

    def __init__(self):
        self._keys: dict = {}
        self._revoked: set = set()                   # key ids and raw Ed25519 keys
        self._lock = threading.Lock()

    def add(self, public_key, *, pq_public_key=None) -> str:
        kid, raw = key_id(public_key, pq_public_key), public_bytes(public_key)
        with self._lock:
            if kid in self._revoked or raw in self._revoked:
                raise ValueError("this key was revoked")
            if any(e["raw"] == raw and k != kid for k, e in self._keys.items()):
                raise ValueError("this Ed25519 key is already trusted in another form; a second entry would allow a downgrade")
            self._keys[kid] = {"public": public_key, "pq": pq_public_key, "raw": raw, "retired_at": None, "grace_s": 0}
        return kid

    def retire(self, kid: str, *, at: int, grace_s: int = 0) -> None:
        with self._lock:
            self._keys[kid].update(retired_at=at, grace_s=grace_s)

    def revoke(self, kid: str) -> None:
        with self._lock:
            entry = self._keys.pop(kid, None)
            self._revoked.add(kid)
            if entry:
                self._revoked.add(entry["raw"])

    def lookup(self, kid: str, ts: int, now: float) -> tuple:
        """("", entry) if the key may be used for a signature dated `ts`, else (refusal state, None)."""
        with self._lock:
            if kid in self._revoked:
                return "REVOKED_KEY", None
            entry = self._keys.get(kid)
            if entry is None:
                return "UNKNOWN_KEY", None
            if entry["retired_at"] is not None and (ts > entry["retired_at"] or now > entry["retired_at"] + entry["grace_s"]):
                return "RETIRED_KEY", None
            return "", entry


def generate_pq_keypair():
    """(private_key, public_key) ML-DSA-65 objects of the `cryptography` library, for hybrid signatures."""
    priv = _mldsa()[0].generate()
    return priv, priv.public_key()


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


def key_id(public_key, pq_public_key=None) -> str:
    if pq_public_key is None:
        return _b64(hashlib.sha256(public_bytes(public_key)).digest())[:22]
    _ic, ser, _priv, _pub = _crypto()
    pq_raw = pq_public_key.public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw)
    return _b64(hashlib.sha256(b"AIXL-HYBRID\0" + public_bytes(public_key) + pq_raw).digest())[:22]


def _audience_ok(audience) -> bool:
    return isinstance(audience, str) and 0 < len(audience) <= MAX_AUDIENCE_CHARS


def sign_envelope(text: str, private_key, *, now: int | None = None, nonce: str | None = None, audience: str | None = None, pq_private_key=None) -> dict:
    """Seal `text` (aixl.envelope.seal) and sign the result. Returns a JSON-serialisable dict.
    `audience`: who this message is for (an agent name, a queue...). It is signed; without it the same signed message is good for every verifier that trusts the key.
    `pq_private_key`: an ML-DSA-65 key; both signatures are then required (hybrid, post-quantum)."""
    if audience is not None and not _audience_ok(audience):
        raise ValueError(f"audience must be a non-empty string of at most {MAX_AUDIENCE_CHARS} characters")
    env = seal(text)
    pub = private_key.public_key()
    alg = ALG if pq_private_key is None else ALG_HYBRID
    kid = key_id(pub, None if pq_private_key is None else pq_private_key.public_key())
    body = {"v": VERSION, "envelope": env, "alg": alg, "kid": kid, "ts": int(time.time() if now is None else now), "nonce": nonce or _b64(os.urandom(16))}
    if audience is not None:
        body["aud"] = audience
    payload = _canonical(body)
    sig = {k: body[k] for k in ("alg", "kid", "ts", "nonce", "aud") if k in body}
    sig["value"] = _b64(private_key.sign(payload))
    if pq_private_key is not None:
        sig["pq"] = _b64(pq_private_key.sign(payload, context=_PQ_CONTEXT))
    return {"v": VERSION, "envelope": env, "sig": sig}


def verify_signed(signed, public_key, received_text, *, max_age_s: int | None = None, now: int | None = None, seen_nonces: set | None = None, allow_legacy: bool = True,
                  audience: str | None = None, pq_public_key=None) -> dict:
    """Never raises. Returns {"state", "kid", "envelope_state", "fp_bits", "exact_text"}: see the module docstring for the states. `seen_nonces` turns on replay detection: a `NonceStore` (recommended: per key, bounded, forgets only what is STALE, state STORE_FULL when it cannot remember more) or a plain mutable set (unbounded, not per key), updated on success.
    `public_key` is one trusted key (with `pq_public_key` for a hybrid pair) or a `KeyRing` (rotation, revocation: states REVOKED_KEY / RETIRED_KEY).
    `audience`: who YOU are. A message signed for someone else, a message with no audience when you expect one, and a message with an audience when you name none are all WRONG_AUDIENCE (and do not use up the nonce).
    `exact_text` (on every authentic result): True if the received text is character for character the sealed text, False if it differs although the meaning graph matched (full-width digits, invisible bidi controls, case...), None if the envelope carries no text.
    `fp_bits` is the strength of the comparison that produced MATCH or MISMATCH (128; 32 only for a legacy ENV-1/2 envelope without its text), and None whenever no comparison was made (any state other than AUTHENTIC_MATCH / AUTHENTIC_MISMATCH).
    `allow_legacy=False` turns a legacy ENV-1/2 envelope into AUTHENTIC_UNVERIFIED: the signature still proves who sealed it, but a 32-bit fingerprint cannot prove that the text you hold is the one sealed against an adversary who chooses the text."""
    out = {"state": "MALFORMED", "kid": None, "envelope_state": None, "fp_bits": None, "exact_text": None}
    try:
        invalid_sig, _ser, _priv, _pub = _crypto()
        if not isinstance(signed, dict) or signed.get("v") != VERSION or not isinstance(signed.get("envelope"), dict) or not isinstance(signed.get("sig"), dict) or not isinstance(received_text, str):
            return out
        sig = signed["sig"]
        if set(signed) != _SIGNED_KEYS or not (_SIG_KEYS <= set(sig) <= _SIG_KEYS | _OPTIONAL_SIG_KEYS):
            return out                                                           # a key outside the signed body would travel unauthenticated (and make the same message look different): refused
        if not all(isinstance(sig[k], str) for k in set(sig) - {"ts"}) or not isinstance(sig.get("ts"), int) or isinstance(sig.get("ts"), bool):
            return out
        hybrid = "pq" in sig
        if sig["alg"] != (ALG_HYBRID if hybrid else ALG):
            out["state"] = "BAD_ALGORITHM"                                      # `none`, HS256, anything else: never accepted
            return out
        clock = time.time() if now is None else now
        if isinstance(public_key, KeyRing):
            refusal, entry = public_key.lookup(sig["kid"], sig["ts"], clock)
            if refusal:
                out["state"] = refusal
                if refusal != "UNKNOWN_KEY":
                    out["kid"] = sig["kid"]                                      # one of the receiver's own key ids; an unknown one is the peer's free text
                return out
            public_key, pq_public_key = entry["public"], entry["pq"]
        elif sig["kid"] != key_id(public_key, pq_public_key):
            out["state"] = "UNKNOWN_KEY"
            return out
        out["kid"] = sig["kid"]                                             # from here on it is the id of a key the receiver trusts
        if hybrid != (pq_public_key is not None):
            out["state"] = "BAD_ALGORITHM"                                      # a hybrid key never accepts a single signature (no stripping)
            return out
        body = {"v": VERSION, "envelope": signed["envelope"], "alg": sig["alg"], "kid": sig["kid"], "ts": sig["ts"], "nonce": sig["nonce"]}
        if "aud" in sig:
            body["aud"] = sig["aud"]
        payload = _canonical(body)
        if len(payload) > MAX_BYTES:
            return out
        try:
            public_key.verify(_unb64(sig["value"]), payload)
            if hybrid:
                pq_public_key.verify(_unb64(sig["pq"]), payload, context=_PQ_CONTEXT)
        except (invalid_sig, ValueError):
            out["state"] = "BAD_SIGNATURE"
            return out
        if isinstance(seen_nonces, NonceStore):
            max_age_s = seen_nonces.max_age_s if max_age_s is None else min(max_age_s, seen_nonces.max_age_s)          # never accept a message the store has already forgotten
        if max_age_s is not None and abs(clock - sig["ts"]) > max_age_s:
            out["state"] = "STALE"
            return out
        if sig.get("aud") != audience:
            out["state"] = "WRONG_AUDIENCE"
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
        out["exact_text"] = is_exact(signed["envelope"], received_text)              # a proof on its own, whatever the vocabulary: the signature covers the text
        return out
    except ImportError:
        raise
    except Exception:                                                            # noqa: BLE001 — fail closed: an object we cannot read is never authentic
        return {"state": "MALFORMED", "kid": out.get("kid"), "envelope_state": None, "fp_bits": None, "exact_text": None}


def open_signed(signed, trusted, *, audience: str, nonce_store: NonceStore, max_age_s: int = 300, now: int | None = None, pq_public_key=None) -> dict:
    """The receiving end of a hand-off: get the instruction FROM the signed object, never from the prose that came with it. Whatever an intermediate agent rewrote, summarised or
    invented around it is irrelevant, and the text does not have to be inside any vocabulary. Every protection is on: audience, freshness, replay, hidden characters.
    Returns {"state", "text", "kid"}; `text` is not None only when state is OPENED. The signed object must travel as data: if a model retypes it, the signature breaks (refused)."""
    out = {"state": "MALFORMED", "text": None, "kid": None}
    if not _audience_ok(audience) or not isinstance(nonce_store, NonceStore):
        raise ValueError("open_signed needs your audience name and a NonceStore / SqliteNonceStore")
    envelope = signed.get("envelope") if isinstance(signed, dict) else None
    text = envelope.get("text") if isinstance(envelope, dict) else None
    checked = verify_signed(signed, trusted, text if isinstance(text, str) else "", max_age_s=max_age_s, now=now, seen_nonces=nonce_store, audience=audience, pq_public_key=pq_public_key)
    out["kid"] = checked["kid"]
    if not checked["state"].startswith("AUTHENTIC_"):
        out["state"] = checked["state"]
    elif not isinstance(text, str):
        out["state"] = "NO_TEXT"
    elif has_hidden(text):
        out.update(state="HIDDEN_CHARACTERS", hidden_characters=hidden_characters(text))       # the signer's own approver could not have seen them
    else:
        out.update(state="OPENED", text=text)
    return out
