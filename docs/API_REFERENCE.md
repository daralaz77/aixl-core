# API reference

There are four surfaces: the **Python API** (primary), the **MCP server**, the **A2A agent**, and the **Semantic Lab** web app. The REST API of
master prompt §32 (`POST /encode`, `/decode`, …) is **not implemented**; use the Python API or wrap it.

## 1. Python API — `import aixl` (`aixl/api/service.py`)
| Function | Returns | Notes |
|---|---|---|
| `to_semantic(text)` | `SemanticGraph` | text → graph |
| `to_aixl(text)` | `str` | text → AIXL line |
| `from_aixl(line)` | `SemanticGraph` | raises `AixlError` (`INVALID_AIXL`, `VERSION_MISMATCH`) |
| `translate(text)` | `dict` | `input, semantic (canonical), graph, aixl, ambiguity, warnings` |
| `compare(a, b, config=None)` | `ComparisonResult` | `.verdict .equivalent .similarity .drift_level .differences .critical_changes .warnings .to_dict()`; `.verdict` is `INCONCLUSIVE` only with `config["inconclusive"]` on |
| `compare_aixl(a, b, config=None)` | `ComparisonResult` | same, on two AIXL lines |
| `semantic_diff(a, b)` | `str` | human-readable `SEMANTIC DIFF` |
| `detect_drift(source, target)` | `DriftReport` | `.level .critical .differences`; `critical` ⇔ `CRITICAL_DRIFT` |
| `detect_ambiguity(text)` | `AmbiguityResult` | `.ambiguous .fields .reason .findings .notes` |
| `detect_contradiction(a, b)` | `ContradictionResult` | `.contradiction .alerts[type, detail]` |
| `negotiate(sender_text, receiver_text, max_rounds=3, today=None)` | `NegotiationOutcome` | `.converged .rounds .transcript .remaining_differences`; different texts converge only if both are completely covered by the closed vocabulary; hidden characters are refused |
| `negotiate_aixl(aixl_sender, aixl_receiver, …)` | `NegotiationOutcome` | same, on two AIXL lines (the coverage condition does not apply: a line has no free text) |
| `compare_verified(a, b, config=None)` | `dict` | `compare` that never says EQUIVALENT without proof: adds `complete`, `verified`; `verdict` can be `INCONCLUSIVE` or `UNVERIFIED` (input too large) |
| `relay_check(source, relay, open_audience=False, plural_audience=False, verbatim=False)` | `dict` | `ok`, `violations`: did a critical slot change in a near-verbatim relay; `verbatim=True` also reports any changed word or sign |
| `semantic_fingerprint(text, config=None, today=None)` | `str` (16 hex) | pass `today` for cross-day reproducibility |
| `semantic_fingerprint_aixl(line, …)` | `str` | |
| `explain(text)` | `dict` | `wants, objects, constraints, conditions, modality, ambiguous` (groundwork only; no enforcement) |

Example (the `to_dict()` of a one-field difference):
`compare("Analiza las ventas de Q1 2026.", "Analiza las ventas de Q2 2026.").to_dict()` →
`{"equivalent": false, "drift_level": "MAJOR_DRIFT", "differences": [{"field": "TIME", "source": "Q1-2026", "target": "Q2-2026", "kind": "changed", "severity": "MAJOR"}], …}`.
Pass `today=datetime.date(...)` wherever relative time matters and you need reproducible results.

## 2. MCP server (`python -m aixl.mcp_server`, or `python cli.py mcp-serve`; needs `pip install .[mcp]`)
Official `mcp` SDK, stdio JSON-RPC. Tools (thin wrappers over the Python API, no new semantics):
`aixl_translate(text)` → `{aixl, semantic, ambiguous}` · `aixl_compare(a, b)` → `compare_verified` · `aixl_compare_semantic(a, b, strict=False)` ·
`aixl_relay_check(source, relay, verbatim=False)` · `aixl_handoff_check(text, required, declared=None)` · `aixl_verify_signed(signed, public_key, received_text, …)` ·
`aixl_open_signed(signed)` (§5) · `aixl_negotiate(sender_text, receiver_text, max_rounds=3)` → `{converged, rounds, transcript, remaining_differences}` ·
`aixl_negotiate_autonomous(...)` → spawns a separate sender-agent process and negotiates over real MCP stdio ·
`aixl_hybrid_prepare(a, b)` / `aixl_hybrid_decide(a, b, judge_verdicts, strict=False, veto="all")` ([HYBRID_MCP.md](HYBRID_MCP.md)).
Confirmed with real Claude Desktop, ChatGPT/Codex and Antigravity clients (BENCHMARK.md §12).

## 3. A2A agent (`python -m aixl.agents.a2a_server 8766`; needs `pip install .[a2a]`)
Official `a2a-sdk`, JSON-RPC over HTTP, agent card `aixl-core`. Skills: `aixl_compare` (immediate reply), `aixl_negotiate` (a multi-turn Task that
pauses in `INPUT_REQUIRED` and asks a human when the dispute involves an irreversible action; the answer must be one of the offered candidates) and
`aixl_open_signed` (§5; advertised only when `AIXL_TRUSTED_KEYS` is set; the data part is `{"skill": "aixl_open_signed", "signed_json": "<the signed object as a string>"}`). Streaming is off.

## 4. Semantic Lab web app (`python cli.py serve [port]`, default 8765, 127.0.0.1)
Stdlib HTTP server for demos only: `GET /` (UI) and `POST /api/compare` with `{"a": "...", "b": "..."}` (each ≤ 2000 chars; longer is a 400, never truncated). Not a production API.

## 5. Signed hand-offs (`pip install .[signing]`)
The receiver takes the instruction from the signed object, never from the prose around it.

| Function | Returns | Notes |
|---|---|---|
| `aixl.keys.write_keypair(directory, name="aixl", hybrid=False, password=None)` | `{private, public, kid}` | private key file mode 0600, never overwritten |
| `aixl.keys.load_private(path, password=None)` | `(ed25519, ml_dsa_or_None)` | |
| `aixl.signed_envelope.sign_envelope(text, private_key, audience=None, pq_private_key=None)` | `dict` | the signed object; pass `audience`, `open_signed` requires it |
| `aixl.keys.load_trust(path)` | `KeyRing` | raises on any doubt about the file (unknown field, repeated name, repeated key) |
| `aixl.signed_envelope.open_signed(signed, ring, *, audience, nonce_store, max_age_s=300)` | `{state, text, kid}` | `text` is set only when `state` is `OPENED`; use `SqliteNonceStore(path)` so replays stay refused after a restart |
| `aixl.keys.open_from_env(signed)` | `{state, text, kid}` | what the MCP tool and A2A skill call; reads `AIXL_TRUSTED_KEYS`, `AIXL_AUDIENCE`, `AIXL_NONCE_DB`, `AIXL_MAX_AGE_S`; never raises (`UNAVAILABLE`) |

Which key verifies a message comes from the receiver's configuration, never from the message or the caller. There is no key distribution: how the receiver gets the public entry is up to you.

## Errors and stability
`AixlError(code)` is the only protocol exception. Result shapes are stable within a MINOR version ([VERSIONING_POLICY.md](VERSIONING_POLICY.md)); the
`warnings` key of `ComparisonResult.to_dict()` appears only when non-empty.

## validate / round_trip (added 2026-10-02)
- `validate(text_or_graph) -> ValidationResult{status: VALID|INVALID|VALID_WITH_WARNINGS, issues[{code, severity, where, message}]}`. Codes: INVALID_SCHEMA UNKNOWN_TYPE INVALID_RELATION MISSING_REQUIRED_FIELD CONTRADICTION INVALID_TIME INVALID_QUANTITY SEMANTIC_LOSS. Errors => INVALID; warnings (e.g. unrecognised noun, no action) => VALID_WITH_WARNINGS.
- `round_trip(text_or_graph) -> RoundTripResult{preserved, fidelity, aixl, differences, error}`. Fidelity = mean per-dimension agreement after text->graph->AIXL->graph; it measures encoding loss only, not extraction accuracy.
- Node `provenance`: EXPLICIT (stated), INFERRED (derived INTENT/GOAL), MODEL_DERIVED (LLM/local route, via `mark_model_derived`). RESOLVED and EXTERNAL_CONTEXT are valid values but nothing produces them yet.

## Module-level functions not exported by `import aixl` (2026-10-02/03)
* `aixl.core.completeness.check_completeness(text, graph)` → `{complete, unaccounted, unreflected_markers, markers}`; `annotate(graph, text)` stores it in `graph.meta["completeness"]` so `compare_graphs(..., {"inconclusive": True})` can use it; `extract_markers(text)`, `marker_conflicts(a, b)`.
* `aixl.core.lexicon_gaps.unaccounted_content(text, graph)` and `residue_key(clauses)`.
* **`aixl.arbiter` (0.5.0, ADR-018)** — the audit layer around a full-text arbiter; it imports no provider and never calls a model:
  * `rules_text()` / `rules_id()` — the versioned arbiter rules (`aixl/resources/arbiter_rules_v1.txt`); the id is the sha256 of the bytes.
  * `consensus({judge: verdict})` → `{verdict, ok, invalid}`: SAME needs ≥ 2 valid judges, all SAME; any DIFFERENT blocks "same"; anything else is UNSURE.
  * `parse_judge_lines(text, expected_ids)` → `{verdicts, missing, invalid, unexpected}` (a dropped line in 410 judgments was observed).
  * `DecisionMemo(path, store_texts=False)` with `get(key)` / `put(record)`: append-only JSONL; texts stored as sha256 unless asked.
  * `decide(a, b, judges, memo=None, retries=1)` → `Decision{verdict, ok, per_judge, key, from_memo, obfuscation, retries}`: judges are caller-supplied callables; a stored decision (same RAW texts, rules id, judge names) is reused without calling them; invalid or failing answers are retried, then count as invalid (never a verdict); `sanitize_input` findings are recorded, not decided on.
  * `review_decide(a, b, judges, witness, memo=None, retries=1)` → `Reviewed{verdict, arbiter, witness, situation, from_memo}` (opt-in): `decide()`, then ONE more call only when it said SAME. `witness(a, b)` runs with `witness_rules_text()` and returns `(verdict, situation)`. `SAME_AMBIG` → `REVIEW`, with the case that would separate the two texts, to put to the sender as a question. It can only take a SAME away. `situation` is model output about untrusted text: show it as data. Experimental, NOT CONFIRMED on new pairs: see LIMITATIONS.md E-WITNESS. A REVIEW that is accepted without being resolved gains nothing.
  * `witness_rules_text()` / `witness_rules_id()` — `aixl/resources/witness_rules_v1.txt`.
* Not part of the library: the funnel and repeatability experiments are harnesses in `benchmarks/` (`blind11_eval`, `funnel_eval`, `repeatability_eval`, `arbiter_eval`, `adversarial_eval`); the core never calls an LLM unless `AIXL_TRANSLATOR_MODE` is `llm`/`auto`/`local`.
**Which call answers "do these two open-text instructions mean the same?"** None of the functions above, on their own: see the recommendation in [EVIDENCE.md](EVIDENCE.md) §1 (full-text arbiter, 2-of-2).
