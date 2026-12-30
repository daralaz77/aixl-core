"""Inside one operation a text is analysed once; every caller gets its own copy and nothing is kept afterwards."""
from aixl.core import graph_memo
from aixl.translators import natural_to_semantic as n2s

TEXT = "Send the report to the client."


def test_one_analysis_per_operation_and_private_copies(monkeypatch):
    calls = []
    real = n2s._build_graph
    monkeypatch.setattr(n2s, "_build_graph", lambda t, d: calls.append(t) or real(t, d))

    @graph_memo.one_analysis_per_text
    def twice():
        a = n2s.to_graph(TEXT)
        expected = a.canonical()
        a.nodes.clear()
        assert n2s.to_graph(TEXT).canonical() == expected

    twice()
    assert calls == [TEXT]
    twice()
    assert calls == [TEXT, TEXT]                      # nothing survives the operation
    assert graph_memo._MEMO.get() is None
