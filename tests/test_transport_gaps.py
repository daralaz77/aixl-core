"""Gaps 2, 5-10 of the 2026-12-30 transport review."""
import asyncio
from datetime import date

import pytest

import aixl
from aixl import envelope, negotiation
from aixl.api.service import compare_verified, negotiate
from aixl.refstore import RefStore

BLOCK = "\n".join(f"line number {i} of the shared configuration block" for i in range(8))


@pytest.mark.parametrize("a,b", [("Delete the logs.", "Delete the logs?"), ("Delete the file.", "Delete the files."), ("Send the report ✅.", "Send the report ❌.")])
def test_no_path_calls_these_the_same(a, b):
    assert not compare_verified(a, b)["equivalent"]
    assert envelope.verify(envelope.seal(a), b) != "MATCH"
    assert not negotiate(a, b).converged


def test_equal_lines_do_not_prove_equal_instructions():
    a, b = aixl.to_aixl("Calculate total sales per month."), aixl.to_aixl("Calculate total sales per quarter.")
    assert aixl.compare_aixl(a, b).verdict == "INCONCLUSIVE" and not aixl.compare_aixl(a, b).equivalent
    assert not aixl.negotiate_aixl(a, b).converged and aixl.negotiate_aixl(a, b, allow_lossy=True).converged
    assert aixl.translate("Calculate total sales per month.")["complete"] in (True, False)


def test_two_programs_share_references_and_notice_a_lost_message():
    tx, rx = RefStore(wire=True), RefStore(wire=True)
    for text in (BLOCK, "please reuse\n" + BLOCK, "literal ⟦=0:0-1⟧ and ⟦~= and ⟦~~", "again\n" + BLOCK):
        assert rx.receive(tx.encode(text)) == text
    tx, late = RefStore(wire=True), RefStore(wire=True)
    tx.encode(BLOCK)
    tx.encode(BLOCK.replace("shared", "private"))
    pointer = tx.encode("x\n" + BLOCK.replace("shared", "private"))
    late.receive(RefStore(wire=True).encode(BLOCK.replace("shared", "private")))
    late.receive("filler")
    with pytest.raises(ValueError):
        late.receive(pointer)


def test_the_envelope_reads_relative_days_against_the_day_it_was_sealed():
    text = "Send the report tomorrow."
    sealed = envelope.seal(text, today=date(2026, 3, 2))
    assert sealed["day"] == "2026-03-02" and envelope.verify(sealed, text, use_sealed_day=True) == "MATCH"
    assert envelope.verify(sealed, text) == "UNVERIFIED"                      # read on another day: `tomorrow` is not that date any more
    assert envelope.verify({**sealed, "day": "not a date"}, text) != "MATCH"


def test_a_mismatch_under_other_rules_proves_nothing():
    sealed = envelope.seal("Delete file #4.")
    assert envelope.verify(sealed, "Delete file #5.") == "MISMATCH"
    assert envelope.verify({**sealed, "vocab": "0" * 12}, "Delete file #5.") == "UNVERIFIED"


def test_candidates_with_spaces_survive_the_wire():
    turn = negotiation.NegotiationTurn("CLARIFY", "M2", dim="references", candidates=("@NEW YORK", '@"B"'), question="which?")
    assert negotiation.decode(turn.encode()) == turn


def test_wrong_tokens_are_rate_limited():
    from aixl.agents.guard import Guard, GuardConfig

    async def run():
        guard, codes = Guard(None, GuardConfig(token="secret", rate_per_min=3)), []

        async def send(message):
            if message["type"] == "http.response.start":
                codes.append(message["status"])
        for _ in range(6):
            await guard({"type": "http", "path": "/", "headers": [(b"authorization", b"Bearer no")], "client": ("1.1.1.1", 1)}, None, send)
        return codes
    assert asyncio.run(run()) == [401, 401, 401, 429, 429, 429]


def test_a2a_refuses_wrong_types_cleanly():
    pytest.importorskip("a2a")
    from aixl.agents.a2a_server import request_problem
    for bad in (["x"], {"a": 5.0, "b": "x"}, {"skill": "aixl_negotiate", "max_rounds": "many"}, {"skill": "aixl_negotiate", "sender_text": "a " * 20000}):
        assert request_problem(bad), bad
    assert request_problem({"a": "x", "b": "y"}) == "" and request_problem({"skill": "aixl_negotiate", "max_rounds": 3.0}) == ""
