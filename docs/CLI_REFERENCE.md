# CLI reference

Run from the repo root: `python cli.py <command> …` (use the project venv: `.venv/bin/python cli.py …`). Add `--json` to a command that supports it for machine output.
The prompt's conceptual `aixl encode|decode|compare|validate|drift` map to the commands below (`encode`, `decode`, `validate` and `fingerprint` were added 2026-10-02).

| Command | Args | Does | Exit |
|---|---|---|---|
| `encode` | `"text"` | prints only the AIXL line | 0 |
| `translate` | `"text"` | AIXL line + canonical form + ambiguity flag (`--json`: full dict) | 0 |
| `decode` | `"AIXL line"` | prints the canonical form of an AIXL line (alias of `aixl`) | 0; raises on invalid |
| `validate` | `"AIXL line"` | `VALID` or `INVALID <code>: <detail>` | 0 valid · **1 invalid** |
| `fingerprint` | `"text"` | 16-hex semantic fingerprint (relative times use today's date) | 0 |
| `compare` | `"a" "b"` | equivalence, similarity, drift level, differences (`--json`) | 0 |
| `diff` | `"a" "b"` | human `SEMANTIC DIFF` | 0 |
| `drift` | `"a" "b"` | drift level + `CRITICAL_SEMANTIC_DRIFT` flag + differences (`--json`) | 0 |
| `ambiguity` | `"text"` | ambiguity result as JSON | 0 |
| `contradiction` | `"a" "b"` | contradiction result as JSON | 0 |
| `semantic` | `"a" "b" [--strict] [--json]` | rule-based verdict EQUIVALENT / NOT_EQUIVALENT / INCONCLUSIVE (offline); `--strict`: EQUIVALENT only for the same token sequence, for irreversible actions; also MCP tool `aixl_compare_semantic` | 0 only for EQUIVALENT · **3** otherwise |
| `negotiate` | `"sender" "receiver" [--rounds N] [--json]` | bounded clarification exchange on two texts; two DIFFERENT texts can only converge if the closed vocabulary covers both completely (0.9.0), so free prose is rejected | 0 |
| `negotiate-aixl` | `"line" "line" [--rounds N] [--json]` | same, on two AIXL lines | 0 |
| `guard` | `reclamaya\|robot_school\|cinematch "a" "b" [--no-aixl] [--json]` | internal PASS / REVIEW check ([GUARD.md](GUARD.md)) | 0 PASS · **3** REVIEW |
| `atoms-extract` | `"text"` | atom graph as JSON (rule extractor, controlled domain; `unrepresented` lists what it could not place) | 0 |
| `atoms-wire` | `"text"` | the same graph as a wire message | 0 |
| `atoms-receive` | `message or file` | validates a wire message | 0 accepted · **1** rejected |
| `atoms-diff` | `"a" "b"` | changes between two atom graphs, plus a flag for hidden characters | 0 |
| `keygen` | `--out DIR [--name N] [--hybrid]` | new signing key: `N.key` (private, mode 0600) and `N.pub.json`; never overwrites; `--hybrid` adds ML-DSA-65 | 0 |
| `sign` | `--key FILE --audience NAME TEXT\|-` | prints the signed object for one receiver; `-` reads the text from stdin | 0 |
| `open` | `--trust FILE --audience NAME --nonces DB [--max-age S] [FILE\|-]` | prints the instruction of a signed object, once (default max age 300 s) | 0 · **3** refused (state on stderr) |
| `lab` | `"a" "b"` | rich CLI view of a comparison | 0 |
| `demo` | – | six demos with expected vs actual | 0 |
| `bench` | – | the 200-case dev benchmark summary (DEMO material) | 0 |
| `serve` | `[port]` | Semantic Lab web app (default 8765) | runs until stopped |
| `mcp-serve` | – | MCP server over stdio (needs `[mcp]` extra) | runs until stopped |

`keygen`, `sign` and `open` need the signing extra (`pip install .[signing]`). If `AIXL_KEY_PASSWORD` is set, `keygen` encrypts the private key with it and `sign` uses it to read the key.
The trust file the receiver keeps is `{"keys": [ <contents of N.pub.json>, ... ]}`; a walk-through is in the [README](../README.md) under "Signed hand-offs".

Examples
```bash
python cli.py encode "Envía el informe a Ana en PDF"
python cli.py validate "V:AIXL-0.3 A:SEND E:REPORT"     # VALID
python cli.py compare "Send the report." "Do not send the report."
python cli.py drift "Do not send the report externally." "Send the report externally."
```
Benchmarks are modules, not subcommands: `python -m benchmarks.sil5x100_eval`, `python -m benchmarks.sil_security_eval`, `python -m benchmarks.blind_eval --round N`.
