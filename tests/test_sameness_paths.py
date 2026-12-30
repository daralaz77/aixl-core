"""The integrity envelope and the negotiation claim sameness too, and read past the same words as the comparator did (2026-12-27)."""
import pytest

from aixl import envelope
from aixl.api.service import negotiate

CHANGED = [
    ("Delete the row for customer 4821 from the orders table.", "Delete the orders table for customer 4821."),
    ("Send the report to the client.", "Send the report from the client."),
    ("Send the manager's report to the supplier.", "Send the supplier's report to the manager."),
    ("Analyze sales with confidence >= 0.9.", "Analyze sales with confidence >= -0.9."),
]


@pytest.mark.parametrize("sealed,received", CHANGED)
def test_the_envelope_never_matches_a_change_its_graph_does_not_see(sealed, received):
    assert envelope.verify(envelope.seal(sealed), received) != "MATCH"
    assert envelope.verify(envelope.seal(sealed), sealed) == "MATCH"


@pytest.mark.parametrize("a,b", CHANGED)
def test_the_negotiation_never_accepts_a_change_its_graph_does_not_see(a, b):
    assert not negotiate(a, b).converged


def test_the_negotiation_still_settles_a_difference_it_asks_about():
    assert negotiate("Archive ticket #77.", "Update ticket #77.").converged


def test_a_settled_difference_does_not_cover_an_unseen_one():
    assert not negotiate("Archive the row of the orders table.", "Update the orders table.").converged
