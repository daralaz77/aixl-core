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


def test_a_number_label_reads_as_the_hash_sign():
    from aixl.api.service import compare_verified
    for a, b in [("Close ticket #31.", "Cierra el ticket número 31."), ("Delete file #6.", "Borra el archivo número 6."),
                 ("Close ticket #31.", "Close ticket number 31."), ("Cierra el ticket núm. 31.", "Cierra el ticket #31.")]:
        assert compare_verified(a, b)["equivalent"], (a, b)
    for a, b in [("Close ticket #31.", "Cierra el ticket número 32."), ("Close ticket #31.", "Cierra el ticket 31."),
                 ("Delete the number of files.", "Delete the # of 3 files.")]:
        assert not compare_verified(a, b)["equivalent"], (a, b)


def test_a_number_label_followed_by_many_spaces_is_linear():
    import time

    from aixl.core.accounting import clauses
    start = time.perf_counter()
    clauses("number" + " " * 40_000 + "x")          # two adjacent `\s*` were quadratic here (CodeQL py/polynomial-redos)
    assert time.perf_counter() - start < 2
    assert clauses("number # 31") == clauses("#31")
