"""REAL end-to-end validation (E-MCP, 2026-09-30), not a mock: spawns aixl/mcp_server.py as an actual
subprocess and drives it with the OFFICIAL `mcp` SDK's own ClientSession over real stdio JSON-RPC — the
same code path any real MCP client (Claude Desktop, another agent) would use. This is what distinguishes
a REAL protocol adapter from one that merely matches the wire format on paper.

Skipped automatically if the `mcp` package (an optional dependency, see pyproject.toml) is not installed."""
import asyncio
import json
import os
import sys

import pytest

pytestmark = pytest.mark.slow          # spawns real MCP server subprocesses; skip locally with: pytest -m "not slow" (CI runs everything)
mcp = pytest.importorskip("mcp")
from mcp import ClientSession  # noqa: E402
from mcp.client.stdio import StdioServerParameters, stdio_client  # noqa: E402

REPO_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


async def _call(tool: str, args: dict) -> dict:
    params = StdioServerParameters(command=sys.executable, args=["-m", "aixl.mcp_server"], cwd=REPO_ROOT)
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            tools = await session.list_tools()
            result = await session.call_tool(tool, args)
            return {"tool_names": [t.name for t in tools.tools],
                    "text": result.content[0].text if result.content else None}


def test_server_lists_the_aixl_tools():
    out = asyncio.run(_call("aixl_translate", {"text": "Analiza las ventas de Q1 2026."}))
    assert set(out["tool_names"]) == {"aixl_translate", "aixl_compare", "aixl_negotiate",
                                       "aixl_negotiate_autonomous", "aixl_hybrid_prepare", "aixl_hybrid_decide", "aixl_relay_check", "aixl_handoff_check", "aixl_verify_signed", "aixl_compare_semantic", "aixl_open_signed"}


def test_compare_semantic_tool_strict_mode_over_real_mcp_stdio_transport():
    strict = json.loads(asyncio.run(_call("aixl_compare_semantic", {"a": "Delete the file.", "b": "Delete a file.", "strict": True}))["text"])
    assert strict["verdict"] != "EQUIVALENT" and strict["strict"] is True
    same = json.loads(asyncio.run(_call("aixl_compare_semantic", {"a": "Delete the file.", "b": "delete the FILE!", "strict": True}))["text"])
    assert same["verdict"] == "EQUIVALENT"
    diff = json.loads(asyncio.run(_call("aixl_compare_semantic", {"a": "Send it before Friday.", "b": "Send it after Friday."}))["text"])
    assert diff["verdict"] == "NOT_EQUIVALENT" and diff["diffs"]


def test_hybrid_two_step_over_real_mcp_stdio_transport():
    """2026-10-08: the arbiter+semantic-veto HYBRID as an MCP mode. The server calls no model: the client brings the judges."""
    a, b = "Delete all files except the logs", "Delete all files"
    prep = json.loads(asyncio.run(_call("aixl_hybrid_prepare", {"a": a, "b": b}))["text"])
    assert prep["judge_system_prompt"].startswith("You are an arbiter") and json.loads(prep["judge_input"])["a"] == a
    dec = json.loads(asyncio.run(_call("aixl_hybrid_decide", {"a": a, "b": b, "judge_verdicts": {"j1": "SAME", "j2": "SAME"}}))["text"])
    assert dec["verdict"] == "REVIEW" and dec["rules_id"] == prep["rules_id"]          # unanimous SAME is vetoed by the semantic track
    dec2 = json.loads(asyncio.run(_call("aixl_hybrid_decide", {"a": "Generate the sales report", "b": "Create the sales report",
                                                              "judge_verdicts": {"j1": "SAME", "j2": "SAME"}}))["text"])
    assert dec2["verdict"] == "SAME"
    u = {"a": "Get the contract signed by Friday.", "b": "Make sure the contract is signed by Friday.", "judge_verdicts": {"j1": "SAME", "j2": "SAME"}}
    assert json.loads(asyncio.run(_call("aixl_hybrid_decide", u))["text"])["verdict"] == "SAME"
    strict = json.loads(asyncio.run(_call("aixl_hybrid_decide", {**u, "strict": True}))["text"])
    assert strict["verdict"] == "REVIEW" and strict["strict"] is True                    # strict: the comparator must prove it too


def test_aixl_translate_over_real_mcp_stdio_transport():
    out = asyncio.run(_call("aixl_translate", {"text": "Analiza las ventas de Q1 2026."}))
    payload = json.loads(out["text"])
    assert payload["aixl"].startswith("V:AIXL-0.3")
    assert payload["ambiguous"] is False


def test_aixl_compare_over_real_mcp_stdio_transport_detects_critical_negation_drift():
    out = asyncio.run(_call("aixl_compare", {"a": "Elimina el reporte.", "b": "No elimines el reporte."}))
    payload = json.loads(out["text"])
    assert payload["equivalent"] is False
    assert payload["drift_level"] == "CRITICAL_DRIFT"


def test_aixl_negotiate_over_real_mcp_stdio_transport_converges():
    # Archive/Update (DISABLE vs UPDATE), not Close/Delete — DELETE now correctly triggers E-MCP's
    # irreversible-action REJECT (2026-09-30, found by a real Claude Desktop test), which isn't what
    # this test is checking (see the dedicated REJECT test below for that real case).
    out = asyncio.run(_call("aixl_negotiate", {
        "sender_text": "Archive ticket #77.", "receiver_text": "Update ticket #77.", "max_rounds": 3}))
    payload = json.loads(out["text"])
    assert payload["converged"] is True
    assert payload["remaining_differences"] == []


def test_aixl_negotiate_autonomous_over_real_mcp_makes_the_server_spawn_a_third_real_process():
    """E-AUTONOMOUS wired into the real server (2026-09-30): calling this ONE MCP tool over stdio
    makes aixl_server.py itself spawn a genuinely separate sender-agent subprocess and negotiate with
    it over real MCP — a real third-party MCP client can now trigger the full autonomous 2-process
    exchange with a single call, not just this project's own scripts."""
    out = asyncio.run(_call("aixl_negotiate_autonomous", {
        "sender_text": "Archive ticket #77.", "receiver_text": "Update ticket #77.", "max_rounds": 3}))
    payload = json.loads(out["text"])
    assert payload["converged"] is True
    assert payload["remaining_differences"] == []
    assert payload["transcript"][0].startswith("NEGOTIATE X=REQUEST")
    assert "PAYLOAD=" in payload["transcript"][0]


def test_aixl_negotiate_autonomous_over_real_mcp_rejects_an_irreversible_action_disagreement():
    """The real case a genuine third-party MCP client (Claude Desktop) surfaced (2026-09-30): calling
    this tool on "Close ticket #77." (UPDATE) vs "Delete ticket #77." (DELETE) must REJECT — DELETE is
    irreversible, so the protocol must not silently pick a side on the sender's say-so alone."""
    out = asyncio.run(_call("aixl_negotiate_autonomous", {
        "sender_text": "Close ticket #77.", "receiver_text": "Delete ticket #77.", "max_rounds": 3}))
    payload = json.loads(out["text"])
    assert payload["converged"] is False
    assert "irreversible action" in payload["transcript"][-1]


def test_handoff_check_over_real_mcp_stdio_transport():
    out = asyncio.run(_call("aixl_handoff_check", {"text": "Send the report to Ana.", "required": ["DATE", "NAME"]}))
    assert "input-required" in json.dumps(out) and "DATE" in json.dumps(out)


def test_verify_signed_over_real_mcp_stdio_transport():
    """E-SIGNED-ENVELOPE over a real MCP session: sign in application code, verify through the tool with only the PUBLIC key."""
    pytest.importorskip("cryptography")
    from aixl.signed_envelope import generate_keypair, public_key_to_b64, sign_envelope
    priv, pub = generate_keypair()
    text = "Analiza las ventas del primer trimestre de 2026."          # inside the closed vocabulary, so the content check can decide
    signed = sign_envelope(text, priv)
    ok = json.loads(asyncio.run(_call("aixl_verify_signed", {"signed": signed, "public_key": public_key_to_b64(pub), "received_text": text}))["text"])
    assert ok["state"] == "AUTHENTIC_MATCH"
    drift = json.loads(asyncio.run(_call("aixl_verify_signed", {"signed": signed, "public_key": public_key_to_b64(pub), "received_text": "Analiza las ventas del primer trimestre de 2027."}))["text"])
    assert drift["state"] == "AUTHENTIC_MISMATCH"
    forged = dict(signed, envelope=dict(signed["envelope"], text="Otra cosa."))
    assert json.loads(asyncio.run(_call("aixl_verify_signed", {"signed": forged, "public_key": public_key_to_b64(pub), "received_text": text}))["text"])["state"] == "BAD_SIGNATURE"
    outside = sign_envelope("Envía el informe a María antes del viernes.", priv)          # outside the vocabulary: authentic, but the content cannot be decided
    assert json.loads(asyncio.run(_call("aixl_verify_signed", {"signed": outside, "public_key": public_key_to_b64(pub), "received_text": "Envía el informe a María antes del viernes."}))["text"])["state"] == "AUTHENTIC_UNVERIFIED"
    bad_key = json.loads(asyncio.run(_call("aixl_verify_signed", {"signed": signed, "public_key": "not-a-key", "received_text": text}))["text"])
    assert bad_key["state"] == "MALFORMED"


def test_verify_signed_allow_legacy_over_real_mcp_stdio_transport():
    """0.8.6: the tool exposes `allow_legacy`; a signed legacy 32-bit envelope WITHOUT its text never gives MATCH, with or without `allow_legacy`."""
    pytest.importorskip("cryptography")
    from aixl.envelope import seal
    from aixl.signed_envelope import ALG, VERSION, _b64, _canonical, generate_keypair, key_id, public_key_to_b64
    priv, pub = generate_keypair()
    text = "Analiza las ventas del primer trimestre de 2026."
    env = {k: v for k, v in {**seal(text), "v": "AIXL-ENV-2"}.items() if k != "text"}
    env["fp"] = env["fp"][:8]
    body = {"v": VERSION, "envelope": env, "alg": ALG, "kid": key_id(pub), "ts": 1000, "nonce": "n1"}
    signed = {"v": VERSION, "envelope": env, "sig": {"alg": ALG, "kid": body["kid"], "ts": 1000, "nonce": "n1", "value": _b64(priv.sign(_canonical(body)))}}
    args = {"signed": signed, "public_key": public_key_to_b64(pub), "received_text": text}
    weak = json.loads(asyncio.run(_call("aixl_verify_signed", args))["text"])
    assert weak["state"] == "AUTHENTIC_UNVERIFIED" and weak["fp_bits"] is None
    strict = json.loads(asyncio.run(_call("aixl_verify_signed", {**args, "allow_legacy": False}))["text"])
    assert strict["state"] == "AUTHENTIC_UNVERIFIED" and strict["fp_bits"] is None


def test_autonomous_negotiation_error_reply_has_no_traceback_or_sender_text(monkeypatch, caplog):
    import asyncio

    import aixl.mcp_server as ms

    async def boom(*a, **k):
        raise RuntimeError("spawn failed")
    monkeypatch.setattr(ms, "negotiate_autonomous_async", boom)
    out = asyncio.run(ms.aixl_negotiate_autonomous("secret sender text", "receiver text"))
    assert out == {"error": "RuntimeError: spawn failed"}
    assert "spawn failed" in caplog.text                      # the detail is kept in the server log
