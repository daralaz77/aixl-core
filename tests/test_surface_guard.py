"""Holes found by mutating provably-equal sentences (2026-12-27): direction of a preposition, sign of a number, letter case of a literal."""
import pytest

from aixl.api.service import compare_verified
from aixl.core.surface import surface_difference

CHANGED = [
    ("Send the report to the client.", "Send the report from the client."),
    ("Send the file to the server.", "Send the file from the server."),
    ("Delete the row from the orders table.", "Delete the row to the orders table."),
    ("Envía el informe al cliente.", "Envía el informe del cliente."),
    ("Avisa al gerente.", "Avisa del gerente."),
    ("Send the report from the client.", "Envía el informe al cliente."),
    ("Analyze sales with confidence >= 0.9.", "Analyze sales with confidence >= -0.9."),
    ("Delete the report 'sales_q1'.", "Delete the report 'SALES_q1'."),
]


@pytest.mark.parametrize("a,b", CHANGED)
def test_a_changed_direction_sign_or_case_is_never_proven_equal(a, b):
    for x, y in ((a, b), (b, a)):
        d = compare_verified(x, y)
        assert d["verdict"] != "EQUIVALENT" and not d["equivalent"], d


@pytest.mark.parametrize("a,b", [
    ("Send the report to the client.", "Envía el informe al cliente."),
    ("Exclude audio from the result.", "Excluye el audio del resultado."),
    ("Analyze sales with confidence >= -0.9.", "Analyze sales with confidence >= -0.90."),
    ("Delete the report 'sales_q1'.", "Delete the report 'sales_q1'."),
    ("Analyze 2026-03.", "Analyze 2026-03."),
])
def test_the_guard_stays_quiet_when_nothing_changed(a, b):
    assert surface_difference(a, b) == ""
