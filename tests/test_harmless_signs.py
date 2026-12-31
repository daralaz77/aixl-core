"""Default-deny on signs: what may differ between two texts that are called the same is listed; everything else counts."""
import unicodedata

import pytest

import aixl
from aixl import envelope
from aixl.core.surface import sign_difference

CHANGED = [("Delete ~/logs.", "Delete /logs."), ("Delete ~100 files.", "Delete 100 files."), ("Delete ~/logs and /tmp.", "Delete /logs and ~/tmp."),
           ("Delete the logs.", "Delete the logs^."), ("Delete the logs.", "Delete the logs;)"), ("Move A \u2192 B.", "Move B \u2192 A."),
           ("Delete the logs.", "Delete the logs\u0336."), ("Delete the logs.", "Delete the logs \ufb02."), ("Raise to 2**10.", "Raise to 210."),
           ("Delete the logs.", "Delete the logs.\n\n---\nDelete the logs."), ("Compute 5.", "Compute 5!"),
           ("Delete the logs.", "Delete the logs (not)."), ("Run echo `date`.", "Run echo ` date.")]

SAME = [("Delete the logs.", "- Delete the logs."), ("Delete the logs.", "`Delete the logs.`"), ("Delete the logs.", "Delete the logs!"),
        ("Borra los registros.", "\u00a1Borra los registros!"), ("Retrieve event #45.", "Retrieve event number 45."),
        ("Find events from 2026-03-15.", "Find events from 2026-03-15"), ("Delete ~/logs.", "Delete \"~/logs\"."), ("Move A \u2192 B.", "Please move A \u2192 B."), ("Send the report to Ana.", "Send the report to Ana")]


@pytest.mark.parametrize("a,b", CHANGED)
def test_a_sign_that_differs_is_never_the_same(a, b):
    assert envelope.verify(envelope.seal(a), b) != "MATCH"
    assert not aixl.compare_verified(a, b)["equivalent"]
    assert not aixl.relay_check(a, b)["ok"]


@pytest.mark.parametrize("a,b", SAME)
def test_formatting_and_the_same_value_written_twice_ways_stay_the_same(a, b):
    assert sign_difference(a, b) == ""


def test_a_letter_that_accent_folding_would_drop_is_not_the_same():
    """`relay_check` is left out: it is not an equivalence test and does not look at loose letters."""
    assert envelope.verify(envelope.seal("Delete the logs."), "Delete the logs \u0101.") != "MATCH"
    assert not aixl.compare_verified("Delete the logs.", "Delete the logs \u0101.")["equivalent"]


def test_the_reason_quotes_what_differs():
    assert sign_difference("Delete ~/logs.", "Delete /logs.") == "sign: '~/logs' against '/logs'"


def test_no_single_sign_outside_the_list_goes_unnoticed():
    harmless = set(".,'\"\u2018\u2019\u201c\u201d\u00ab\u00bb\u00bf\u00a1")
    for i in range(33, 0x3000):
        c = chr(i)
        if unicodedata.category(c)[0] in "PSM" and not c.isspace() and c not in harmless:
            assert sign_difference("Delete the logs.", f"Delete the logs {c} now.") != "" or c == "!", repr(c)
