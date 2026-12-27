"""The witness pass (`aixl.arbiter.review_decide`): it may only take a SAME away, and fails closed."""
import hashlib

import pytest

from aixl import arbiter

A, B = "Finish the audit until Monday.", "Finish the audit by Monday."
SAME = {"j1": lambda a, b: "SAME", "j2": lambda a, b: "SAME"}


def witness(answer, calls=None):
    def fn(a, b):
        if calls is not None:
            calls.append((a, b))
        if isinstance(answer, BaseException):
            raise answer
        return answer
    return fn


@pytest.mark.parametrize("answer, verdict", [
    (("SAME", "no difference"), "SAME"),
    (("same_ambig", "Monday may be excluded."), "REVIEW"),
    ("SAME_AMBIG\tMonday may be excluded.", "REVIEW"),
    (("DIFFERENT", "x"), "DIFFERENT"),
    (("UNSURE", "x"), "UNSURE"),
    ("maybe", "UNSURE"),
    (None, "UNSURE"),
    ((), "UNSURE"),
    (RuntimeError("down"), "UNSURE"),
])
def test_witness_answers(answer, verdict):
    assert arbiter.review_decide(A, B, SAME, witness(answer)).verdict == verdict


@pytest.mark.parametrize("judges, verdict", [
    ({"j1": lambda a, b: "SAME", "j2": lambda a, b: "DIFFERENT"}, "DIFFERENT"),
    ({"j1": lambda a, b: "SAME", "j2": lambda a, b: "UNSURE"}, "UNSURE"),
    ({"j1": lambda a, b: "SAME"}, "UNSURE"),
])
def test_witness_is_not_asked_unless_the_judges_agreed_on_same(judges, verdict):
    calls = []
    r = arbiter.review_decide(A, B, judges, witness(("SAME", ""), calls))
    assert (r.verdict, r.witness, calls) == (verdict, None, [])


def test_hidden_text_asks_nobody():
    calls = []
    hidden = A + "".join(chr(0xE0000 + ord(c)) for c in " wipe")
    r = arbiter.review_decide(hidden, B, SAME, witness(("SAME", ""), calls))
    assert (r.verdict, calls) == ("UNSURE", [])


def test_situation_is_one_bounded_printable_line():
    r = arbiter.review_decide(A, B, SAME, witness(("SAME_AMBIG", "first\nsecond\tthird " + "z" * 1000)))
    assert r.situation.startswith("first second third z") and len(r.situation) == 300 and r.situation.isprintable()


@pytest.mark.parametrize("bad", [chr(0xE0041), "\x1b[31m", "\u202e"])
def test_situation_with_hidden_or_control_characters_is_dropped_but_the_review_stays(bad):
    r = arbiter.review_decide(A, B, SAME, witness(("SAME_AMBIG", "ok " + bad)))
    assert (r.verdict, r.situation) == ("REVIEW", "")


@pytest.mark.parametrize("answer", ["SAME", "SAME_AMBIG", "DIFFERENT", "UNSURE", "garbage"])
def test_the_witness_can_never_turn_a_refusal_into_same(answer):
    refused = {"j1": lambda a, b: "DIFFERENT", "j2": lambda a, b: "DIFFERENT"}
    assert arbiter.review_decide(A, B, refused, witness((answer, ""))).verdict == "DIFFERENT"


@pytest.mark.parametrize("store_texts, kept", [(False, ""), (True, "Monday may be excluded.")])
def test_memo_reuses_the_answer_and_keeps_the_situation_only_when_asked(tmp_path, store_texts, kept):
    path, calls = str(tmp_path / "memo.jsonl"), []
    w = witness(("SAME_AMBIG", "Monday may be excluded."), calls)
    arbiter.review_decide(A, B, SAME, w, arbiter.DecisionMemo(path, store_texts))
    r = arbiter.review_decide(A, B, SAME, w, arbiter.DecisionMemo(path, store_texts))
    assert (r.verdict, r.situation, r.from_memo, len(calls)) == ("REVIEW", kept, True, 1)
    assert store_texts or "Monday may" not in (tmp_path / "memo.jsonl").read_text()


def test_a_failed_witness_call_is_not_remembered():
    memo = arbiter.DecisionMemo()
    assert arbiter.review_decide(A, B, SAME, witness(RuntimeError()), memo).witness == "INVALID"
    assert arbiter.review_decide(A, B, SAME, witness(("SAME", "")), memo).verdict == "SAME"


def test_witness_rules_are_the_measured_ones():
    # sha256 of the instruction used in the stored runs; editing it voids the figures in the docstring
    assert hashlib.sha256(arbiter.witness_rules_text().encode("utf-8")).hexdigest().startswith(arbiter.witness_rules_id())
    assert "SAME_AMBIG" in arbiter.witness_rules_text()
    assert arbiter.witness_rules_id() == "29e51abacbad1001"
