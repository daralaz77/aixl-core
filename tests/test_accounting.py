"""The second condition of a proof (2026-12-27): every word of each text needs its counterpart in the other."""
import pytest

from aixl.api.service import compare_verified
from aixl.core.accounting import unaccounted_difference

CHANGED = [
    ("Delete the row for customer 4821 from the orders table.", "Delete the orders table for customer 4821."),
    ("Borra la fila del cliente Ruiz en la tabla de pedidos.", "Borra la tabla de pedidos del cliente Ruiz."),
    ("Generate a table of sales per quarter for 2025.", "Generate a table of sales per month for 2025."),
    ("Please send your report to our manager.", "Please send your report to your manager."),
    ("The ticket was closed.", "The ticket is closed."),
    ("Notify the client within 24 hours and resolve the ticket within 72 hours.", "Notify the client within 72 hours and resolve the ticket within 24 hours."),
    ("Send the manager's report to the supplier.", "Send the supplier's report to the manager."),
    ("Borra el respaldo del servidor.", "Borra el servidor del respaldo."),
]


@pytest.mark.parametrize("a,b", CHANGED)
def test_a_word_without_a_counterpart_is_never_proven_equal(a, b):
    for x, y in ((a, b), (b, a)):
        d = compare_verified(x, y)
        assert d["verdict"] != "EQUIVALENT" and not d["equivalent"], d


@pytest.mark.parametrize("a,b", [
    ("Send the report to Ana.", "Envía el informe a Ana."),
    ("Delete the report if the document exists.", "If the document exists, delete the report."),
    ("Update the product data today.", "Today, modify the product data."),
])
def test_the_same_words_said_another_way_are_accounted_for(a, b):
    assert unaccounted_difference(a, b) == ""


def test_an_impossible_date_is_compared_not_crashed():
    assert compare_verified("Send the report of 2026-15-03.", "Send the report of 2026-15-04.")["verdict"] != "EQUIVALENT"
