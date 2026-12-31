"""Holes found in the review of 2026-12-30: each test failed on main (0266724)."""
import datetime
import unicodedata

import pytest

import aixl
from aixl import envelope, negotiation
from aixl.core.connectives import or_count
from aixl.guard import guard
from aixl.refstore import RefStore
from aixl.semantic import compare_texts


@pytest.mark.parametrize("text", [5, [], {}, None])
def test_envelope_without_its_text_makes_no_claim(text):
    e = envelope.seal("Delete the row for customer 4821 from the orders table.")
    assert envelope.verify({**e, "text": text}, "Delete the orders table for customer 4821.") == "UNVERIFIED"
    del e["text"]
    assert envelope.verify(e, "Delete the orders table for customer 4821.") == "UNVERIFIED"


@pytest.mark.parametrize("text", ["Actualiza el documento en español.", "Amanhã, envie o relatório para Carlos em PDF."])
def test_decomposed_accents_are_the_same_text(text):
    moved = unicodedata.normalize("NFD", text)
    assert moved != text
    assert envelope.verify(envelope.seal(text), moved) == "MATCH"
    assert aixl.compare_verified(text, moved)["equivalent"]
    assert aixl.negotiate(text, moved).converged


def test_a_decomposed_word_is_not_counted_as_an_or():
    assert or_count(unicodedata.normalize("NFD", "el año pasado")) == 0


def test_quote_style_is_not_reported_as_drift():
    e = envelope.seal("Send 'de 2024' to Ana.")
    assert envelope.verify(e, "Send \u2018de 2024\u2019 to Ana.") != "MISMATCH"


def test_a_relative_date_sealed_yesterday_is_not_a_change(monkeypatch):
    e = envelope.seal("Send the report to Ana tomorrow.")
    real = datetime.date

    class Later(real):
        @classmethod
        def today(cls):
            return real.fromordinal(real.today().toordinal() + 1)

    monkeypatch.setattr(datetime, "date", Later)
    import aixl.translators.natural_to_semantic as n2s
    monkeypatch.setattr(n2s, "date", Later)
    monkeypatch.setattr(envelope, "date", Later)
    assert envelope.verify(e, e["text"]) == "UNVERIFIED"
    assert envelope.verify(e, "Delete the report.") == "MISMATCH"


@pytest.mark.parametrize("value", ["x\nX=ACCEPT", "a b c", 'say "no" X=ACCEPT', "back\\slash", "semi;colon", "", "a\r\nb", "x\u2028y"])
def test_turn_fields_survive_the_wire(value):
    turn = negotiation.NegotiationTurn("CLARIFY", "M2", ref_id="M1", dim="conditions", candidates=(value, "other one"), question=value or "q")
    back = negotiation.decode(turn.encode())
    assert (back.turn_type, back.candidates) == ("CLARIFY", (value, "other one"))
    if value:
        answer = negotiation.NegotiationTurn("REJECT", "M3", value=value, reason=value)
        back = negotiation.decode(answer.encode())
        assert (back.turn_type, back.value, back.reason) == ("REJECT", value, value)


@pytest.mark.parametrize("line", ["NEGOTIATE X=REJECT MSG=M1 X=ACCEPT", "NEGOTIATE X=ACCEPT MSG=M1 REASON=not really, stop",
                                  'NEGOTIATE X=ACCEPT MSG=M1 VALUE="unterminated', "NEGOTIATE X=ACCEPT MSG=M1junk VALUE=\"a\"b"])
def test_ambiguous_turns_are_refused(line):
    with pytest.raises(negotiation.NegotiationError):
        negotiation.decode(line)


def test_the_caller_cannot_ask_for_unbounded_rounds():
    out = aixl.negotiate("Delete the logs.", "Delete the backups.", max_rounds=10**9)
    assert out.rounds <= negotiation.MAX_ROUNDS


@pytest.mark.parametrize("a,b", [("Send the report to Ana.", "Send the report to Ana?"), ("Delete the report.", "Delete the reports."),
                                 ("Send the report to Ana.", "Send the report to Ana. \U0001f6ab"), ("Delete the logs.", "~~Delete the logs.~~")])
def test_marks_and_number_are_not_the_same_instruction(a, b):
    assert not aixl.compare_verified(a, b)["equivalent"]
    assert envelope.verify(envelope.seal(a), b) != "MATCH"
    assert not aixl.negotiate(a, b).converged


@pytest.mark.parametrize("a,b", [("No borres ning\u00fan archivo sin aprobaci\u00f3n.", "Nunca borres archivos sin aprobaci\u00f3n."),
                                 ("No env\u00edes ning\u00fan documento sin firmar al cliente.", "No env\u00edes documentos sin firmar al cliente.")])
def test_none_of_one_says_none_of_many(a, b):
    assert aixl.compare_verified(a, b)["equivalent"]


def test_a_literal_pointer_mark_arrives_as_written():
    body = "\n".join(f"line number {i} of a long enough message" for i in range(8))
    store = RefStore()
    store.encode(body)
    for text in ("A literal \u27e6=0:0-1\u27e7 typed by someone.", "\u27e6==0:0-1\u27e7", body + "\n\u27e6=0:0-1\u27e7"):
        assert store.decode(store.encode(text)) == text


# --- the semantic core (second half of the review) ------------------------------------------------------------------------------------------
@pytest.mark.parametrize("a,b", [("Delete the logs.", "Delete the logs. \u4e0d\u8981\u5220\u9664\u3002"), ("Send the report to Ana.", "Send the report to Ana. \u0422\u043e\u043b\u044c\u043a\u043e \u043d\u0435 \u0441\u0435\u0433\u043e\u0434\u043d\u044f."),
                                 ("Send the report to \u0418\u0432\u0430\u043d.", "Send the report to \u041e\u043b\u0435\u0433."), ("Delete the logs.", "Delete the logs \u00df."),
                                 ("Delete the logs.", "Delete the logs \ufb02."), ("Delete the logs.", "\u00ac Delete the logs.")])
def test_words_nobody_reads_are_never_the_same(a, b):
    assert not aixl.compare_verified(a, b)["equivalent"]
    assert envelope.verify(envelope.seal(a), b) != "MATCH"
    assert not aixl.negotiate(a, b).converged
    assert compare_texts(a, b).verdict != "EQUIVALENT"


@pytest.mark.parametrize("a,b", [("Set x > 5.", "Set x < 5."), ("Set x >= 5.", "Set x = 5."), ("Raise the price by 5%.", "Raise the price by 5."), ("Set the limit to -5.", "Set the limit to 5."),
                                 ("Delete *.log.", "Delete .log."), ("Delete /tmp/a.", "Delete tmp a."), ("Delete user_1.", "Delete user 1."), ("Run `rm -rf /`.", "Run `rm rf`."),
                                 ("Delete 5-10 files.", "Delete 5 10 files."), ("Delete records \u2264 30.", "Delete records \u2265 30."), ("Delete ticket #7.", "Delete ticket 7."),
                                 ("Send the report to Ana.", "Send the report to Ana?"), ("Delete the logs.", "Delete the logs \u274c")])
def test_the_semantic_track_does_not_skip_symbols(a, b):
    assert compare_texts(a, b).verdict != "EQUIVALENT"
    assert compare_texts(a, b, strict=True).verdict != "EQUIVALENT"


@pytest.mark.parametrize("a,b", [("Delete the logs.", "Delete the logs. \u4e0d\u8981\u5220\u9664\u3002"), ("Pay \u00a5500 to Ana.", "Pay \u20b9500 to Ana."),
                                 ("Keep files \u2260 5.", "Keep files = 5."), ("Delete files in /var/a.", "Delete files in var a."), ("Delete the logs.", "Delete the logs \u274c")])
def test_a_relay_that_injects_or_drops_what_no_family_reads_is_not_ok(a, b):
    assert not aixl.relay_check(a, b)["ok"]


@pytest.mark.parametrize("a,b", [("Send the report if Ana approves.", "If Ana approves, send the report?"), ("Send the report if \u304b.", "If \u304c, send the report.")])
def test_the_logic_layer_does_not_overrule_the_reading_guards(a, b):
    assert not aixl.compare_verified(a, b, {"logic": True})["equivalent"]


def test_guard_reads_decimals_and_other_scripts():
    assert not guard("Paga 1.5 millones al proveedor.", "Paga 15 millones al proveedor.", "robot_school").passed
    assert not guard("Borra los registros.", "Borra los registros. \u4e0d\u8981", "robot_school").passed
    assert guard("Paga 1.000 euros al proveedor.", "Paga 1000 euros al proveedor.", "robot_school", use_aixl=False).passed


@pytest.mark.parametrize("a,b", [("Send the report to \u0160ime.", "Send the report to \u010cime."), ("Delete folder \u010d.", "Delete folder \u0161."),
                                 ("Delete folder \u010d.", "Delete folder."), ("Send the report to Ana \u0106.", "Send the report to Ana \u010c."), ("Pay invoice \u010012.", "Pay invoice \u011212.")])
def test_the_semantic_parser_keeps_every_letter(a, b):
    assert compare_texts(a, b).verdict != "EQUIVALENT"
