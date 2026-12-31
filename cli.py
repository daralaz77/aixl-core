#!/usr/bin/env python3
"""AIXL 0.3 CLI.   python cli.py translate "Analiza las ventas de Q1 2026"
   compare A B | diff A B | drift A B | ambiguity TEXT | contradiction A B | aixl AIXL | lab A B | demo | serve [port] | bench
   negotiate SENDER_TEXT RECEIVER_TEXT [--rounds N] | negotiate-aixl SENDER_AIXL RECEIVER_AIXL [--rounds N]
   keygen --out DIR [--name N] [--hybrid]              # make a signing key (AIXL_KEY_PASSWORD encrypts it)
   sign --key FILE --audience NAME TEXT|-              # sign an instruction for one receiver; prints the signed object
   open --trust FILE --audience NAME --nonces DB [FILE|-]   # print the instruction of a signed object (exit 3 and the reason if refused)
   mcp-serve   # real MCP server over stdio (needs the optional `mcp` dependency: pip install .[mcp])"""
import argparse
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import aixl  # noqa: E402

DEMOS = [
    ("DEMO 1 — equivalencia", "Analiza las ventas del primer trimestre de 2026.", "Examina las ventas de Q1 2026.", "EQUIVALENT"),
    ("DEMO 2 — diferencia temporal", "Analiza las ventas de Q1 2026.", "Analiza las ventas de Q2 2026.", "NOT EQUIVALENT / TIME DRIFT"),
    ("DEMO 3 — negación", "Elimina el reporte.", "No elimines el reporte.", "NOT EQUIVALENT / CRITICAL DIFFERENCE"),
    ("DEMO 4 — cantidad", "Analiza 100 registros.", "Analiza 1000 registros.", "NOT EQUIVALENT / QUANTITY DIFFERENCE"),
    ("DEMO 5 — restricción", "Confianza >= 0.90", "Confianza >= 0.70", "NOT EQUIVALENT / CONSTRAINT DIFFERENCE"),
]


def dump(x):
    print(json.dumps(x, ensure_ascii=False, indent=2))


def _signing(a):
    from aixl import keys
    from aixl.signed_envelope import SqliteNonceStore, open_signed, sign_envelope
    password = os.environ.get("AIXL_KEY_PASSWORD", "").encode() or None
    if a.cmd == "keygen":
        return dump(keys.write_keypair(a.out, a.name, hybrid=a.hybrid, password=password))
    if a.cmd == "sign":
        text = sys.stdin.read().rstrip("\n") if a.text == "-" else a.text
        priv, pq = keys.load_private(a.key, password=password)
        return dump(sign_envelope(text, priv, audience=a.audience, pq_private_key=pq))
    raw = sys.stdin.read() if a.file == "-" else open(a.file, encoding="utf-8").read()
    store = SqliteNonceStore(keys.nonce_file(a.nonces), max_age_s=a.max_age)
    try:
        out = open_signed(json.loads(raw), keys.load_trust(a.trust), audience=a.audience, nonce_store=store, max_age_s=a.max_age)
    finally:
        store.close()
    if out["state"] != "OPENED":
        print(out["state"], file=sys.stderr)
        raise SystemExit(3)
    print(out["text"])


def _negotiation_dict(out):
    return {"converged": out.converged, "rounds": out.rounds,
            "transcript": [t.encode() for t in out.transcript],
            "remaining_differences": [d.to_dict() for d in out.remaining_differences]}


def _print_negotiation(out):
    for t in out.transcript:
        print(" ", t.encode())
    print()
    print(("CONVERGED" if out.converged else "REJECTED") + f" in {out.rounds} round(s)")
    for d in out.remaining_differences:
        print(f"  unresolved: {d.field}: {d.source} -> {d.target}  [{d.severity}]")


def main(argv=None):
    ap = argparse.ArgumentParser(prog="aixl", description=__doc__)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name, n in (("translate", 1), ("ambiguity", 1), ("aixl", 1), ("encode", 1), ("decode", 1), ("validate", 1), ("fingerprint", 1), ("compare", 2), ("diff", 2), ("drift", 2), ("contradiction", 2), ("lab", 2)):
        p = sub.add_parser(name)
        p.add_argument("a"); n == 2 and p.add_argument("b"); p.add_argument("--json", action="store_true")
    p = sub.add_parser("semantic")   # rule-based verdict; --strict = EQUIVALENT only for the same token sequence (exit 0 EQUIVALENT / 3 anything else)
    p.add_argument("a"); p.add_argument("b"); p.add_argument("--strict", action="store_true"); p.add_argument("--json", action="store_true")
    p = sub.add_parser("guard")      # internal guard: PASS / REVIEW (exit 0 / 3)
    p.add_argument("profile", choices=["reclamaya", "robot_school", "cinematch"]); p.add_argument("a"); p.add_argument("b")
    p.add_argument("--no-aixl", action="store_true"); p.add_argument("--json", action="store_true")
    sub.add_parser("demo"); sub.add_parser("bench"); sub.add_parser("mcp-serve")
    for name in ("negotiate", "negotiate-aixl"):
        p = sub.add_parser(name)
        p.add_argument("a"); p.add_argument("b"); p.add_argument("--rounds", type=int, default=3)
        p.add_argument("--json", action="store_true")
        if name == "negotiate-aixl": p.add_argument("--allow-lossy", action="store_true")   # accept that equal lines do not prove equal instructions
    for name, n in (("atoms-extract", 1), ("atoms-wire", 1), ("atoms-receive", 1), ("atoms-diff", 2)):   # AIXL 0.4 atom layer (aixl.atoms)
        p = sub.add_parser(name); p.add_argument("a"); n == 2 and p.add_argument("b")
    p = sub.add_parser("keygen"); p.add_argument("--out", required=True); p.add_argument("--name", default="aixl"); p.add_argument("--hybrid", action="store_true")
    p = sub.add_parser("sign"); p.add_argument("--key", required=True); p.add_argument("--audience", required=True); p.add_argument("text", help="the instruction, or - to read it from stdin (keeps it out of `ps`)")
    p = sub.add_parser("open"); p.add_argument("--trust", required=True); p.add_argument("--audience", required=True); p.add_argument("--nonces", required=True)
    p.add_argument("file", nargs="?", default="-"); p.add_argument("--max-age", type=int, default=300)
    sv = sub.add_parser("serve"); sv.add_argument("port", nargs="?", type=int, default=8765)
    a = ap.parse_args(argv)
    if a.cmd in ("keygen", "sign", "open"):
        return _signing(a)
    if a.cmd.startswith("atoms-"):
        from aixl.atoms.extract import extract
        from aixl.atoms.firewall import Profile, receive
        from aixl.atoms.firewall import diff as adiff
        from aixl.atoms.wire import encode
        from aixl.core.hidden import has_hidden
        if a.cmd == "atoms-extract":                       # rule extractor: controlled domain only; unrepresented lists what it could NOT place
            g = extract(a.a); return dump(dict(g.to_dict(), fingerprint=g.fingerprint(), complete=g.complete))
        if a.cmd == "atoms-wire": return print(encode(extract(a.a)), end="")
        if a.cmd == "atoms-diff":
            changes = adiff(extract(a.a), extract(a.b))
            if a.a != a.b and has_hidden(a.a, a.b):
                changes.append({"change": "HIDDEN_CHARACTERS", "detail": "a text carries characters a person does not see"})
            return dump(changes)
        msg = open(a.a).read() if os.path.exists(a.a) else a.a.replace("\\n", "\n")   # atoms-receive: validate a wire message (file path or string)
        v = receive(msg, Profile("cli", accept_extensions=True))
        dump(dict(accepted=v.accepted, reasons=v.reasons, unsupported=v.unsupported))
        raise SystemExit(0 if v.accepted else 1)
    if a.cmd == "translate":
        t = aixl.translate(a.a)
        return dump(t) if a.json else (print("AIXL:", t["aixl"]), dump({"semantic": t["semantic"], "ambiguity": t["ambiguity"]["ambiguous"]}))
    if a.cmd == "encode":                                   # §33: natural language -> AIXL line only
        return print(aixl.to_aixl(a.a))
    if a.cmd == "fingerprint":
        return print(aixl.semantic_fingerprint(a.a))
    if a.cmd == "validate":                                 # §33: protocol validation of one AIXL line; exit 1 when invalid
        from aixl.serialization.aixl_codec import AixlError
        try:
            aixl.from_aixl(a.a)
        except AixlError as e:
            print(f"INVALID {e.code}: {e}")
            raise SystemExit(1) from e
        return print("VALID")
    if a.cmd in ("aixl", "decode"):
        g = aixl.from_aixl(a.a); dump({k: (list(v) if isinstance(v, tuple) else v) for k, v in g.canonical().items()}); return
    if a.cmd == "guard":
        from aixl.guard import guard
        r = guard(a.a, a.b, a.profile, use_aixl=not a.no_aixl)
        print(json.dumps({"decision": r.decision, "reasons": r.reasons, "aixl_verdict": r.aixl_verdict}, ensure_ascii=False))
        raise SystemExit(0 if r.passed else 3)
    if a.cmd == "semantic":
        from aixl.semantic import compare_texts
        v = compare_texts(a.a, a.b, strict=a.strict)
        if a.json: dump({**v.to_dict(), "strict": a.strict})
        else:
            print(f"{v.verdict}{'  (strict)' if a.strict else ''}")
            for d in v.diffs: print(f"  difference: {d.path}: {d.original} -> {d.new}  [{d.severity}]")
            for d in v.suspected: print(f"  suspected (not asserted): {d.path}: {d.original} -> {d.new}")
            for u in v.unresolved: print(f"  unresolved: {u}")
        raise SystemExit(0 if v.verdict == "EQUIVALENT" else 3)
    if a.cmd == "compare":
        r = aixl.compare(a.a, a.b)
        if a.json: return dump(r.to_dict())
        print(f"equivalent: {str(r.equivalent).lower()}   similarity: {r.similarity:.2f}   drift: {r.drift_level}")
        for d in r.differences: print(f"  {d.field}: {d.source} -> {d.target}  [{d.severity}]")
        if r.equivalent:
            v = aixl.compare_verified(a.a, a.b)
            if not v["equivalent"]:
                print(f"  NOTE: rules-route 'equivalent' is NOT proven here ({v.get('reason', 'unverified')}). `aixl.compare_verified` says {v['verdict']}.", file=sys.stderr)
            else:
                print("  note: proven by the completeness check (both texts fully accounted for).", file=sys.stderr)
        return
    if a.cmd == "diff": return print(aixl.semantic_diff(a.a, a.b))
    if a.cmd == "drift":
        r = aixl.detect_drift(a.a, a.b); return dump(r.to_dict()) if a.json else (print(r.level, "CRITICAL_SEMANTIC_DRIFT" if r.critical else ""), [print(f"  {d.field}: {d.source} -> {d.target} [{d.severity}]") for d in r.differences])
    if a.cmd == "ambiguity": return dump(aixl.detect_ambiguity(a.a).to_dict())
    if a.cmd == "contradiction": return dump(aixl.detect_contradiction(a.a, a.b).to_dict())
    if a.cmd == "negotiate":
        out = aixl.negotiate(a.a, a.b, max_rounds=a.rounds)
        return dump(_negotiation_dict(out)) if a.json else _print_negotiation(out)
    if a.cmd == "negotiate-aixl":
        out = aixl.negotiate_aixl(a.a, a.b, max_rounds=a.rounds, allow_lossy=a.allow_lossy)
        return dump(_negotiation_dict(out)) if a.json else _print_negotiation(out)
    if a.cmd == "lab":
        from lab.render import lab_view; return print(lab_view(a.a, a.b))
    if a.cmd == "demo":
        for title, x, y, expect in DEMOS:
            r = aixl.compare(x, y)
            print(f"\n{title}\n  A: {x}\n  B: {y}\n  expected: {expect}\n  got:      {'EQUIVALENT' if r.equivalent else 'NOT EQUIVALENT'} / {r.drift_level} / fields={[d.field for d in r.differences]}")
        t = "Analiza los datos recientes."; amb = aixl.detect_ambiguity(t)
        print(f"\nDEMO 6 — ambigüedad\n  {t}\n  expected: AMBIGUOUS\n  got:      {'AMBIGUOUS' if amb.ambiguous else 'NOT AMBIGUOUS'} ({amb.reason}, fields={amb.fields})")
        return
    if a.cmd == "serve":
        from http.server import HTTPServer

        from lab.server import H
        print(f"AIXL Semantic Lab on http://localhost:{a.port}", flush=True); HTTPServer(("127.0.0.1", a.port), H).serve_forever()
    if a.cmd == "bench":
        from benchmarks import equivalence; s, *_ = equivalence.run(); return dump(s)
    if a.cmd == "mcp-serve":
        from aixl.mcp_server import main as mcp_main; return mcp_main()


if __name__ == "__main__":
    main()
