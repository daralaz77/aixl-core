"""Word accounting: the second condition of a proof.

The graph the comparator builds is a set of slots and reads past words that have none (`the row of the orders table` / `the orders table`, `per quarter` /
`per month`, `our manager` / `your manager`, `was closed` / `is closed`). So `equal` is claimed only if, besides, the two texts read as the same words: every word has
its counterpart (itself, a listed synonym or a listed translation), clause by clause, and in one language also in the same order. This can only withhold a claim, never grant one. A difference it cannot account
for says nothing about meaning: the pair goes to whoever judges meaning."""
import re
from collections import Counter
from decimal import Decimal, InvalidOperation

from aixl.core.completeness import _NEG_COMPARATORS, _PHRASE_RX, MARKERS
from aixl.core.composed import fold_letters, unread_words
from aixl.core.lexicon_gaps import _CONCEPT
from aixl.core.normalizer import ALL_ACTION_RX, UNIT_MAP, strip_accents
from aixl.legacy02.translators import natural_to_semantic as legacy
from aixl.translators.natural_to_semantic import NUMBER_WORDS

# words that carry no claim of their own here; the direction of `to` / `from` is checked by aixl.core.surface
_EMPTY = frozenset("the a an el la los las o os as um uma uns umas un una unos unas please kindly of de del do da dos das to al ao aos than que format formato ningun ninguna nenhum nenhuma".split())

# finer than the action classes of the comparator, which join verbs that are not synonyms (close / resolve / flag / update)
_VERBS = (
    ("close", r"close[sd]?|cierra(s)?|cerrad[oa]s?|fechad[oa]s?|feche|cerrar"), ("resolve", r"resolve[sd]?|resuelve(s)?|resolver|resolva"),
    ("mark", r"mark(s|ed)?|flag(s|ged)?|marc(a|ar|as)|marque"), ("notify", r"notify|notifies|notific(a|ar|e|es|ame|que)|avis(a|ar|e|es)|alert(s|ed)?"),
    ("email", r"e?-?mail(s|ed)?"), ("export", r"export(s)?|exporta(r)?|exporte(s)?"),
    ("archive", r"archive[sd]?|archiv(a|ar|e|es)"), ("suspend", r"suspend(e|es|er)?"),
    ("mail_send", r"send[s]?|sent|envi(a|ar|e|es|en)|mand(a|ar|es|e)|remit(e|es|ir|a)"),
)
# action pairs the comparator keeps apart but a faithful translation trades freely
_SAME_ACTION = {"GENERATE": "CREATE", "RETRIEVE": "GET", "SEARCH": "FIND"}
_VERB_RX = tuple((name, re.compile(rx)) for name, rx in _VERBS)
_ACTION_RX = tuple((name, re.compile(rx.replace(r"\b", ""))) for name, rx in ALL_ACTION_RX)

_WORDS = {w: c for c, ws in (
    ("BE", "is are es son esta estan sao estao be"), ("WAS", "was were fue fueron foi foram estaba estava"), ("WILL", "will sera sera shall"),
    ("OURS", "our ours nuestro nuestra nuestros nuestras nosso nossa nossos nossas"), ("MINE", "my mine mi mis meu minha meus minhas"),
    ("YOURS", "your yours tu tus teu tua seu seus sua suas"), ("THEIRS", "their theirs his her its su sus dele dela"),
    ("IN", "in on at into en em na no_pt"), ("FROM", "from desde"), ("FOR", "for para por"), ("WITH", "with con com"),
    ("BEST", "best top mejor mejores melhor melhores"), ("ORD1", "first primer primero primera primeiro primeira"), ("ORD2", "second segundo segunda"),
    ("ORD3", "third tercer tercero tercera terceiro terceira"), ("YEAR", "year years ano anos"), ("SUMMARY", "summary resumen resumo"), ("AND", "and y e"), ("OR", "or ou u"), ("IF", "if si se"),
    ("WHEN", "when cuando quando"), ("PERCENT", "percent porciento porcento"), ("RECORDS", "rows row filas fila linhas linha records record registros registro"),
) for w in ws.split()}

_TIME_PHRASES = tuple((re.compile(r"\b" + p + r"\b"), " t_" + n + " ") for n, p in (
    ("this_week", r"(?:this|esta|desta|nesta) (?:week|semana)"), ("this_month", r"(?:this|este|deste|neste) (?:month|mes)"), ("this_year", r"(?:this|este) (?:year|ano)"),
    ("last_week", r"(?:last week|semana pasada|semana passada|ultima semana)"), ("last_month", r"(?:last month|mes pasado|mes passado|ultimo mes)"),
    ("last_year", r"(?:last year|ano pasado|ano passado)"), ("next_week", r"(?:next week|proxima semana)"), ("next_month", r"(?:next month|proximo mes)"),
    ("next_year", r"(?:next year|proximo ano)"),
))
_PHRASES = tuple((re.compile(r"\b" + p + r"\b"), r) for p, r in (
    (r"(?:first quarter|primer trimestre|primeiro trimestre)", " q1 "), (r"(?:second quarter|segundo trimestre)", " q2 "),
    (r"(?:third quarter|tercer trimestre|terceiro trimestre)", " q3 "), (r"(?:fourth quarter|cuarto trimestre|quarto trimestre)", " q4 "),
    (r"quarter|trimestre", " t_quarter "), (r"turn on", " enable "), (r"turn off", " disable "), (r"look(?:ing)? (?:for|up)", " search "), (r"por favor", " "),
))
_SIMPLE = {"hoy": "TODAY", "today": "TODAY", "hoje": "TODAY", "ayer": "YESTERDAY", "yesterday": "YESTERDAY", "ontem": "YESTERDAY", "tomorrow": "TOMORROW", "amanha": "TOMORROW", "manana": "TOMORROW"}
_CLASS_OF = {w: c for c, ws in MARKERS.items() if c != "EVERY" for w in ws if " " not in w}
_CLASS_OF.update({"every": "EVERY", "each": "EVERY", "cada": "EVERY"})
_TOKEN = re.compile(r"t_month_\d+|t_[a-z_]+|q[1-4]\b|\d+(?:[.,]\d+)?|[a-z]+|[%$€£#@<>=&+*/]+")
_VERB_AHEAD = re.sub(r"\((?!\?)", "(?:", "(?:" + "|".join(rx.replace(r"\b", "") for _, rx in ALL_ACTION_RX) + r")\b")     # no capture groups: `split` would return them
# a new clause: punctuation, a sequence word, a condition, or `and` followed by a verb (two commands: their figures must not trade places)
_SPLIT = re.compile(r"[.;:!?]+(?!\d)|,(?!\d)|\b(?:and then|then|luego|depois|entonces|entao)\b|(?=\b(?:if|si|se|when|cuando|quando|unless)\b)|\b(?:and|y|e)\b(?= " + _VERB_AHEAD + ")")


def _concept(w: str) -> str:
    if w.startswith("t_month_"):
        return "month:" + w[8:]
    if w.startswith("t_m"):
        return "m:" + w[3:].upper()
    if w[0].isdigit():
        try:
            return format(Decimal(w.replace(",", ".")).normalize(), "f")
        except InvalidOperation:
            return w
    if w in _WORDS:
        return _WORDS[w]
    if w in _SIMPLE:
        return _SIMPLE[w]
    if w in _CLASS_OF:
        return "m:" + _CLASS_OF[w]
    for name, rx in _VERB_RX:
        if rx.fullmatch(w):
            return "v:" + name
    for name, rx in _ACTION_RX:
        if rx.fullmatch(w):
            if name == "CREATE" and w.startswith(("schedul", "program", "agend")):
                return "a:SCHEDULE"
            return "a:" + _SAME_ACTION.get(name, name)
    for name, rx in legacy.DATA_RX + legacy.ENTITY_RX:
        if re.fullmatch(rx.replace(r"\b", ""), w):
            return "c:" + name
    if w in NUMBER_WORDS:
        return str(NUMBER_WORDS[w])
    if w in legacy.MONTHS:
        return "month:" + str(legacy.MONTHS[w][0])
    if w in legacy.LANGS:
        return "lang:" + legacy.LANGS[w]
    if w in UNIT_MAP:
        return "u:" + UNIT_MAP[w]
    return _CONCEPT.get(w, w)


# "ticket number 77" / "número 77" / "núm. 77" say what "#77" says: a label glued to the whole figure it names. `no.` is left out on purpose (it reads as "no").
_NUMBER_LABEL = re.compile(r"\b(?:numero|number|num\.?)\s*(?:#\s*)?(?=\d+(?![\d]|[.,]\d))")


def clauses(text: str) -> list:
    """The text as a list of clauses, each a list of concepts."""
    # PT `só` (only) loses its accent below and would read as the English `so`
    s = strip_accents(re.sub(r"\b[Ss][Óó]\b", " somente ", fold_letters(str(text)))).lower().replace("\u00a0", " ").replace("\u2019", "'").replace("n't", " not").replace("'", " ")
    s = _NUMBER_LABEL.sub(" # ", s)
    for rx, cls in _NEG_COMPARATORS:
        s = rx.sub(" m_" + cls.lower() + " ", s)
    s = re.sub(r"\b((?:19|20)\d\d)-(0[1-9]|1[0-2])(?:-(\d\d))?\b", lambda m: f" {m[1]} t_month_{int(m[2])} {int(m[3]) if m[3] else ''} ", s)
    s = re.sub(r"(?<=[a-z]) s\b", " ", s)                              # English possessive
    for rx, repl in _PHRASES + _TIME_PHRASES:
        s = rx.sub(repl, s)
    for rx, cls in _PHRASE_RX:
        s = rx.sub(" m_" + cls.lower() + " ", s)
    s = re.sub(r"\bm_([a-z_]+)", r"t_m\1", s)
    out = []
    for part in _SPLIT.split(s):
        cs = [_concept(w) for w in _TOKEN.findall(part) if w not in _EMPTY]
        # `in` / `for` change between faithful translations; they count only in front of a figure (`in 3 days` / `for 3 days`)
        cs = [c for i, c in enumerate(cs) if c not in ("IN", "FOR") or (i + 1 < len(cs) and cs[i + 1][0].isdigit())]
        for i in range(len(cs) - 2, -1, -1):                              # `only` / `not` are tied to the word they govern
            if cs[i] in ("m:ONLY", "m:NEG"):
                cs[i:i + 2] = [cs[i] + "+" + cs[i + 1]]
        # `from` before a period says nothing (`sales from Q3`); before anything else it names a source
        cs = [c for i, c in enumerate(cs) if c != "FROM" or not (i + 1 < len(cs) and (cs[i + 1][0].isdigit() or cs[i + 1].startswith(("q", "month:", "t_")) and cs[i + 1] != "que"))]
        if cs:
            out.append(cs)
    # a piece with no verb (`Today, ...`) belongs to the command beside it
    merged, loose = [], []
    for cs in out:
        if any(c.startswith(("a:", "v:", "m:NEG+a:", "m:NEG+v:", "m:ONLY+a:")) or c == "IF" for c in cs):
            merged.append(loose + cs)
            loose = []
        elif merged:
            merged[-1] = merged[-1] + cs
        else:
            loose += cs
    return merged + ([loose] if loose else [])


_MOVABLE = ("TODAY", "TOMORROW", "YESTERDAY", "t_")


def _same_language(a: str, b: str) -> bool:
    """Most of the words of the shorter text are in the other one: a rewording or an edit, not a translation."""
    wa, wb = (set(re.findall(r"[a-z]+", strip_accents(str(t)).lower())) for t in (a, b))
    return bool(wa and wb) and len(wa & wb) >= 0.6 * min(len(wa), len(wb))


def _shape(clause: list, ordered: bool):
    if not ordered:
        return frozenset(Counter(clause).items())
    # in one language the order of the words says who does what to whom; only a time adverb moves freely
    return (tuple(c for c in clause if not c.startswith(_MOVABLE)), tuple(sorted(c for c in clause if c.startswith(_MOVABLE))))


# graph dimension -> which concepts speak for it. A dimension not listed here settles no word.
_DIMENSION = {"intent": ("a:", "v:"), "actions": ("a:", "v:"), "entities": ("c:",), "data": ("c:",), "negation": ("m:NEG",),
              "time": ("TODAY", "TOMORROW", "YESTERDAY", "t_", "month:")}


def _speaks_for(concept: str, settled) -> bool:
    if "quantities" in settled and concept[0].isdigit():
        return True
    return any(concept.startswith(p) for d in settled for p in _DIMENSION.get(d, ()))


def unaccounted_difference(a: str, b: str, settled=frozenset()) -> str:
    """Why the two texts do not read as the same words, or "" when every word has its counterpart. `settled`: graph dimensions in which the two readings
    openly differ and that a negotiation asks about; their words need no counterpart, every other word still does."""
    if unread_words(a) != unread_words(b):
        return "accounting: the words in letters the vocabulary cannot read differ"
    ca, cb = ([c for c in ([x for x in cl if not _speaks_for(x, settled)] for cl in clauses(t)) if c] for t in (a, b))
    ordered = _same_language(a, b)
    ka, kb = (Counter(_shape(c, ordered) for c in x) for x in (ca, cb))
    if ka == kb:
        return ""
    wa, wb = Counter(x for c in ca for x in c), Counter(x for c in cb for x in c)
    only = sorted((wa - wb) + (wb - wa))
    return "accounting: " + (f"no counterpart for {only[:6]}" if only else "the same words are arranged differently")


def sameness_objection(a: str, b: str, settled=frozenset()) -> str:
    """Why two texts whose graphs are equal must still not be called the same ("" = no objection): both guards of a proof, for every path that claims sameness."""
    from aixl.core.composed import nfc
    from aixl.core.surface import surface_difference
    a, b = nfc(a), nfc(b)
    return surface_difference(a, b) or unaccounted_difference(a, b, settled)
