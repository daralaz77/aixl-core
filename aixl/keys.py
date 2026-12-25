"""Keys on disk for signed hand-offs: make them, load them, and say which ones a receiver trusts.

* A private key file holds the Ed25519 key (and, for a hybrid key, the ML-DSA-65 key) as PKCS#8 PEM blocks, readable by its owner only, encrypted if a password is given.
* A public entry is JSON: {"ed25519": "<base64url>", "mldsa65": "<base64url>"} (the second only for hybrid keys).
* A trust file is what the RECEIVER keeps: {"keys": [entry, ...]}, where an entry may add "retired_at" + "grace_s" (planned rotation) or "revoked": true (compromised).
  An unknown field is an error, not ignored: a mistyped "revoked" must not leave a stolen key trusted.

The receiver's side is configured by the environment (`open_from_env`), never by the message or the caller: whoever writes a message must not get to choose which key verifies it."""
import json
import os
import re

from aixl.signed_envelope import KeyRing, SqliteNonceStore, _b64, _crypto, _mldsa, _unb64, generate_keypair, generate_pq_keypair, key_id, open_signed, public_bytes, public_key_from_bytes

_ENTRY_FIELDS = {"ed25519", "mldsa65", "retired_at", "grace_s", "revoked", "comment"}
_PEM = re.compile(rb"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----\n?", re.S)
ENV_TRUST, ENV_AUDIENCE, ENV_NONCES, ENV_MAX_AGE = "AIXL_TRUSTED_KEYS", "AIXL_AUDIENCE", "AIXL_NONCE_DB", "AIXL_MAX_AGE_S"


def public_entry(public_key, pq_public_key=None) -> dict:
    out = {"ed25519": _b64(public_bytes(public_key))}
    if pq_public_key is not None:
        _ic, ser, _priv, _pub = _crypto()
        out["mldsa65"] = _b64(pq_public_key.public_bytes(ser.Encoding.Raw, ser.PublicFormat.Raw))
    return out


def write_keypair(directory: str, name: str = "aixl", hybrid: bool = False, password: bytes | None = None) -> dict:
    """Writes `<name>.key` (mode 0600) and `<name>.pub.json` in `directory`. Never overwrites an existing key. Returns their paths and the key id."""
    _ic, ser, _priv, _pub = _crypto()
    priv, pub = generate_keypair()
    pq_priv, pq_pub = generate_pq_keypair() if hybrid else (None, None)
    lock = ser.BestAvailableEncryption(password) if password else ser.NoEncryption()
    pem = b"".join(k.private_bytes(ser.Encoding.PEM, ser.PrivateFormat.PKCS8, lock) for k in (priv, pq_priv) if k is not None)
    os.makedirs(directory, exist_ok=True)
    key_path, pub_path = os.path.join(directory, f"{name}.key"), os.path.join(directory, f"{name}.pub.json")
    if os.path.exists(pub_path):
        raise FileExistsError(pub_path)
    with os.fdopen(os.open(key_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "wb") as fh:
        fh.write(pem)
    with open(pub_path, "x", encoding="utf-8") as fh:
        json.dump(public_entry(pub, pq_pub), fh)
    return {"private": key_path, "public": pub_path, "kid": key_id(pub, pq_pub)}


def load_private(path: str, password: bytes | None = None) -> tuple:
    """(ed25519_private, mldsa_private_or_None) from a file written by `write_keypair`."""
    _ic, ser, priv_cls, _pub = _crypto()
    with open(path, "rb") as fh:
        blocks = _PEM.findall(fh.read())
    if len(blocks) not in (1, 2):
        raise ValueError("not an AIXL private key file")
    keys = [ser.load_pem_private_key(b, password=password) for b in blocks]
    if not isinstance(keys[0], priv_cls) or (len(keys) == 2 and not isinstance(keys[1], _mldsa()[0])):
        raise ValueError("not an AIXL private key file: expected Ed25519, then optionally ML-DSA-65")
    return keys[0], keys[1] if len(keys) == 2 else None


def _no_repeated_names(pairs: list) -> dict:
    """JSON lets a name appear twice and keeps the last: `"revoked": true, "revoked": false` must be an error, not a trusted key."""
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a name appears twice in the trust file")
    return out


def nonce_file(path: str) -> str:
    """A replay memory has to outlive the call: SQLite's in-memory and URI forms would accept the same message again."""
    if not path or path == ":memory:" or path.startswith("file:"):
        raise ValueError("the nonce store must be a file on disk")
    return path


def load_trust(path: str) -> KeyRing:
    """The receiver's `KeyRing` from a trust file. Any doubt about the file raises: a partly loaded trust list could keep a revoked key alive."""
    with open(path, encoding="utf-8") as fh:
        data = json.load(fh, object_pairs_hook=_no_repeated_names)
    entries = data.get("keys") if isinstance(data, dict) else None
    if not isinstance(entries, list) or set(data) != {"keys"}:
        raise ValueError('a trust file is {"keys": [ ... ]}')
    parsed, seen = [], set()
    for e in entries:
        if not isinstance(e, dict) or "ed25519" not in e or set(e) - _ENTRY_FIELDS:
            raise ValueError(f"bad trust entry: needs ed25519, allows {sorted(_ENTRY_FIELDS)}")
        if not isinstance(e.get("revoked", False), bool) or any(f in e and (not isinstance(e[f], int) or isinstance(e[f], bool)) for f in ("retired_at", "grace_s")):
            raise ValueError("revoked must be true or false; retired_at and grace_s whole numbers of seconds")
        if "grace_s" in e and "retired_at" not in e:
            raise ValueError("grace_s needs retired_at")
        pub = public_key_from_bytes(_unb64(e["ed25519"]))
        pq = _mldsa()[1].from_public_bytes(_unb64(e["mldsa65"])) if "mldsa65" in e else None
        if key_id(pub, pq) in seen:
            raise ValueError("the same key appears twice")
        seen.add(key_id(pub, pq))
        parsed.append((e, pub, pq))
    ring = KeyRing()
    for e, pub, pq in sorted(parsed, key=lambda x: not x[0].get("revoked", False)):      # revocations first, so that nothing can re-add a revoked key
        kid = ring.add(pub, pq_public_key=pq)
        if e.get("revoked"):
            ring.revoke(kid)
        elif "retired_at" in e:
            ring.retire(kid, at=e["retired_at"], grace_s=e.get("grace_s", 0))
    return ring


def open_from_env(signed, environ=None) -> dict:
    """`open_signed` with the trust file, audience and nonce file taken from the environment (see the module docstring). The trust file is read on every call, so a
    revocation takes effect without a restart. Never raises: a missing or broken configuration answers UNAVAILABLE with no text."""
    env = os.environ if environ is None else environ
    missing = [n for n in (ENV_TRUST, ENV_AUDIENCE, ENV_NONCES) if not env.get(n)]
    if missing:
        return {"state": "UNAVAILABLE", "text": None, "kid": None, "reason": "not configured: set " + ", ".join(missing)}
    try:
        ring = load_trust(env[ENV_TRUST])
        store = SqliteNonceStore(nonce_file(env[ENV_NONCES]), max_age_s=int(env.get(ENV_MAX_AGE) or 300))
        try:
            return open_signed(signed, ring, audience=env[ENV_AUDIENCE], nonce_store=store, max_age_s=store.max_age_s)
        finally:
            store.close()
    except Exception as e:                                       # noqa: BLE001 — fail closed; the message names the kind of problem, not file contents
        return {"state": "UNAVAILABLE", "text": None, "kid": None, "reason": f"receiver configuration: {type(e).__name__}"}
