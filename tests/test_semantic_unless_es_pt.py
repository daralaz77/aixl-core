"""0.8.2: ES / PT 'unless' written as 'salvo si' / 'excepto cuando' / 'exceto quando', and 'siempre y cuando'. Found with a person's labels and two judges
agreeing (S2 stratum of the human-labelling sample): the comparator asserted NOT_EQUIVALENT on pairs all three read as the same instruction."""
import pytest

from aixl.semantic import compare_texts


def V(a, b):
    return compare_texts(a, b).verdict


NOW_PROVEN = [("Todos los equipos reportan cada semana, salvo que haya un feriado.", "Todos los equipos reportan cada semana, excepto cuando haya un feriado."),
              ("Se debe etiquetar cada producto a menos que sea un artículo de baja rotación.", "Se debe etiquetar cada producto salvo si es un artículo de baja rotación.")]

NOT_REJECTED = [("Se permite la entrada a menores de edad siempre y cuando estén acompañados por un adulto.", "Se permite la entrada a menores de edad solo si están acompañados por un adulto."),
                ("Ningún visitante debe entrar a la sala de servidores sin escolta.", "Los visitantes no pueden entrar a la sala de servidores si no van acompañados.")]

STILL_NEVER_EQUIVALENT = [("Todos los equipos reportan cada semana, excepto cuando haya un feriado.", "Todos los equipos reportan cada semana, cuando haya un feriado."),
                          ("Etiqueta el producto salvo si es de baja rotación.", "Etiqueta el producto si es de baja rotación."),
                          ("Reporta salvo si hay un feriado.", "Reporta solo si hay un feriado."),
                          ("Entra sin escolta.", "Entra con escolta."),
                          ("Reinicia todos los servidores excepto los de prueba.", "Reinicia todos los servidores, incluidos los de prueba.")]


@pytest.mark.parametrize("a,b", NOW_PROVEN)
def test_unless_written_two_ways_is_proven(a, b):
    assert V(a, b) == "EQUIVALENT" and V(b, a) == "EQUIVALENT"


@pytest.mark.parametrize("a,b", NOT_REJECTED)
def test_a_paraphrase_is_not_asserted_to_differ(a, b):
    assert V(a, b) != "NOT_EQUIVALENT" and V(b, a) != "NOT_EQUIVALENT"


@pytest.mark.parametrize("a,b", STILL_NEVER_EQUIVALENT)
def test_real_differences_are_still_not_proven_equivalent(a, b):
    assert V(a, b) != "EQUIVALENT" and V(b, a) != "EQUIVALENT"
