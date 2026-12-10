"""0.8.3: clock times with a part of the day, 'o mais tardar', and compound number words in ES / PT. Each was a wrong NOT_EQUIVALENT on stored pairs."""
import pytest

from aixl.semantic import compare_texts


def V(a, b):
    return compare_texts(a, b).verdict


SAME_THING = [("A reunião começa às 14h.", "A reunião começa às 2 da tarde."),
              ("Cierra la caja a las 22:00.", "Cierra la caja a las 10 de la noche."),
              ("Envía el informe a las 9:00.", "Envía el informe a las 9 de la mañana."),
              ("Pague a fatura até o dia 10.", "Pague a fatura, o mais tardar, no dia 10."),
              ("Mude a data para o dia 25.", "Mude a data para o dia vinte e cinco."),
              ("Reserva 32 sillas.", "Reserva treinta y dos sillas.")]

DIFFERENT_THING = [("A reunião começa às 2h.", "A reunião começa às 2 da tarde."),
                   ("Cierra la caja a las 10 de la mañana.", "Cierra la caja a las 10 de la noche."),
                   ("Pague a fatura a partir do dia 10.", "Pague a fatura, o mais tardar, no dia 10."),
                   ("Mude a data para o dia 20.", "Mude a data para o dia vinte e cinco."),
                   ("Reserva 30 sillas y 2 mesas.", "Reserva treinta y dos sillas.")]


@pytest.mark.parametrize("a,b", SAME_THING)
def test_the_same_time_or_number_written_two_ways_is_not_asserted_to_differ(a, b):
    assert V(a, b) != "NOT_EQUIVALENT" and V(b, a) != "NOT_EQUIVALENT"


@pytest.mark.parametrize("a,b", DIFFERENT_THING)
def test_a_different_time_or_number_is_never_equivalent(a, b):
    assert V(a, b) != "EQUIVALENT" and V(b, a) != "EQUIVALENT"
