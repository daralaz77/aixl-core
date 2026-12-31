"""0.3-R semantic comparison — FAIL-CLOSED three-state verdict.

  NOT_EQUIVALENT  only when a MODELLED slot definitively differs (deontic, quantity mode/value, time relation/value, condition,
                  exception, only-focus, ordinal, action, sequence order, or one side adds/loses content tokens).
  EQUIVALENT      only when EVERY slot is equal, no ambiguity/unrepresentable flag is open, and the ordered content items match.
  INCONCLUSIVE    everything else: an alternative reading overlaps, a lexical gap (different words, no synonym), an unresolved
                  reference, an unsupported construct. The reasons are listed in `unresolved`; nothing is guessed.
Equivalence is NEVER derived from a score or from similar wording (master prompt §2, §27)."""
import itertools
import re
from collections import Counter

from aixl.core.hidden import has_hidden
from aixl.core.surface import reading_difference
from aixl.semantic import lexicon as L
from aixl.semantic.model import Atom, Diff, Verdict
from aixl.semantic.parser import FUNCTIONAL, is_plural_form, norm_token, parse

SEVERITY = {"DEONTIC": "CRITICAL", "COND": "CRITICAL", "EXCEPT": "CRITICAL", "WITHOUT": "CRITICAL", "ACTION": "CRITICAL", "ONLY": "MAJOR", "TIME": "MAJOR",
            "QTY": "MAJOR", "ORD": "MAJOR", "QUANT": "MAJOR", "RECIPIENT": "MAJOR", "SEQUENCE": "MAJOR", "STEP": "MAJOR", "ITEMS": "MODERATE"}
SYMMETRIC_ACTIONS = {"COMPARE"}
INDEFINITE_ARTICLES = {"es": {"un", "una", "unos", "unas"}, "pt": {"um", "uma", "uns", "umas"}, "en": {"a", "an"}}
PAST_MARKERS = {"was", "were", "did", "fue", "fueron", "era", "eran", "foi", "foram", "hubo", "habia"}
FUTURE_MARKERS = {"will", "shall", "sera", "seran", "serao"}
UNIVERSAL_WORDS = {"each", "every", "all", "cada", "todo", "toda", "todos", "todas"}
SINGULAR_UNIVERSAL = {"each", "every", "cada", "todo", "toda"}
PLURAL_UNIVERSAL = {"all", "todos", "todas"}
COLLECTIVE_WORDS = {"together", "total", "combined", "altogether", "jointly", "overall", "aggregate", "sum", "juntos", "juntas", "conjunto", "conjuntamente", "soma", "somados",
                    "sumados", "combinados", "combinadas", "combinado", "entre", "between", "among", "whole", "entire", "entero", "inteiro", "completo", "except", "excepto", "exceto",
                    # order and time markers: 'review each file before uploading it' (per file) is not 'review all files before uploading them' (as a batch)
                    "before", "after", "antes", "despues", "depois", "until", "hasta", "ate", "when", "cuando", "quando", "then", "luego", "while", "mientras", "enquanto", "once", "tras"}


def _universal_pair(A, B) -> bool:
    """Both texts quantify universally with each/every/all (cada/todo/todos) and neither counts, sums or excepts: 'each' and 'all' then say the same.
    A number, a collective word ('total', 'together') or an exception keeps the old behaviour (a difference is only suspected)."""
    ua = {f for f in A.norm[:3] if f in UNIVERSAL_WORDS}                 # subject position only: 'review each file' / 'upload all files' are object quantifiers
    ub = {f for f in B.norm[:3] if f in UNIVERSAL_WORDS}
    if not ua or not ub:
        return False
    if any(s.get("QTY") for s in list(A.steps) + list(B.steps)):
        return False
    return not any(f in COLLECTIVE_WORDS or f.isdigit() for f in list(A.norm) + list(B.norm))


NEVER_WORDS = {"never", "nunca", "jamas", "jamais"}
ANY_FREE_CHOICE = {"qualquer", "quaisquer", "cualquier", "cualesquiera"}


ARTICLE_NUMBER = {**dict.fromkeys(("o", "a", "el", "la", "do", "da", "del", "this", "that", "este", "esta", "esse", "essa", "aquele", "aquela", "ese", "esa"), "sg"),
                  **dict.fromkeys(("os", "as", "los", "las", "dos", "das", "these", "those", "estes", "estas", "esses", "essas", "aqueles", "aquelas", "estos", "estas", "esos", "esas"), "pl")}


def _atom_words(v):
    if isinstance(v, str): yield v
    elif isinstance(v, (tuple, list, frozenset, set)):
        for x in v: yield from _atom_words(x)


EXTRA_EXCEPT = [("minus",), ("save",), ("besides",), ("barring",), ("not", "counting"), ("not", "including"), ("leaving", "out"), ("short", "of"), ("sin",), ("sin", "incluir"), ("fuera", "de"), ("fuera", "del"),
                ("aparte", "de"), ("aparte", "del"), ("descontando",), ("excluindo",), ("nao", "incluindo"), ("fora", "de"), ("fora", "do"), ("fora", "da"), ("excetuando",), ("sem", "contar"), ("tirando",), ("ressalvado",), ("exclusive",), ("omitindo",), ("ignorando",), ("sem", "incluir"),
                ("omitiendo",), ("dejando", "fuera"), ("quitando",), ("no", "incluyendo"), ("con", "la", "salvedad", "de"), ("with", "the", "exception", "of"), ("with", "exception", "of"), ("bar",), ("com", "excecao"), ("com", "excepcao"), ("con", "excepcion"), ("a", "excepcao"), ("a", "excecao"), ("a", "excepcion"), ("excepcion", "hecha"), ("exceptuando",), ("a", "nao", "ser"), ("a", "menos", "que"), ("fora",)]      # exception words the parser does not model: used only to compare the number of the excepted nouns and articles


def _except_at(n):
    """(index, length, modelled) of the first exception phrase in the token tuple `n`, or None. 'menos' is Spanish 'salvo' only when it is not 'al menos / lo menos / pelo menos / menos de / menos que' (the parser makes the same distinction);
    'save' and 'sin' only count in a non-initial position."""
    for i in range(len(n)):
        for mod, words in ((True, L.EXCEPT_WORDS), (False, EXTRA_EXCEPT)):
            for ph in words:
                if tuple(n[i:i + len(ph)]) == ph:
                    if ph == ("menos",) and ((i > 0 and n[i - 1] in ("al", "lo", "o", "ao", "pelo", "mas", "mais", "por", "como", "no")) or (i + 1 < len(n) and n[i + 1] in ("de", "que", "del"))): continue
                    if ph in (("save",), ("sin",)) and i == 0: continue
                    return i, len(ph), mod
    return None


def _except_articles(o):
    """Grammatical number of EVERY article that follows the exception word, in order ('exceto os de teste' = plural, 'exceto o de teste' = singular): all of them, not only the first."""
    e = _except_at(o.norm)
    if e is None: return ()
    return tuple(ARTICLE_NUMBER[f] for f in o.norm[e[0] + e[1]:] if f in ARTICLE_NUMBER)


BUT_DEMONSTRATIVES = {"that", "those", "this", "these"}


def _but_demonstratives(o):
    """Number of a demonstrative right after 'but' ('Delete every log but that of the auditor' / '... but those of ...'): 'but' is a conjunction too, so it is not an exception phrase for the parser, but when a demonstrative follows it the set that is left out differs in number."""
    return tuple(ARTICLE_NUMBER[o.norm[i + 1]] for i in range(len(o.norm) - 1) if o.norm[i] == "but" and o.norm[i + 1] in BUT_DEMONSTRATIVES)


def _swapped_slots(A, B):
    """True when both texts have two or more clauses with the SAME actions (content stems) and the SAME slot words overall, but the slots hang on different actions."""
    a, b = A.bind, B.bind
    if len(a) < 2 or len(b) < 2: return False
    if Counter(c for c, _ in a) != Counter(c for c, _ in b): return False
    if set().union(*[s for _, s in a]) != set().union(*[s for _, s in b]): return False
    return Counter(a) != Counter(b)


def _but_noun_numbers(o):
    """Grammatical number of the three words after 'but the / but a / but those': 'Restart the servers but the test server' / '... but the test servers'. 'but' is a conjunction as much as an exception word, so this is compared only when BOTH texts have it."""
    out = []
    for i in range(len(o.norm) - 2):
        if o.norm[i] == "but" and (o.norm[i + 1] in ("the", "a", "an") or o.norm[i + 1] in BUT_DEMONSTRATIVES):
            out.append(tuple(is_plural_form(f, o.lang) for f in o.norm[i + 2:i + 5]))
    return out


_MODAL_CLASS = {**dict.fromkeys(L.MODAL_MAY, "may"), **dict.fromkeys(L.MODAL_MUST, "must"), **dict.fromkeys(L.MODAL_ADVISE, "advise"), **dict.fromkeys(("will", "would", "might", "shall"), "will")}


def _modal_substituted(A, B):
    """True when both texts have two or more clauses with the SAME actions but the modal CLASS (may / must / advise) of a clause differs ('should update daily and you must attend' / '... and you may attend'; 'podem atender e devem limpar' / '... e podem limpar'). Modals are compared by class, so 'may' and 'can' stay equal."""
    a, b = A.bind, B.bind
    if len(a) < 2 or len(b) < 2: return False
    if Counter(c for c, _ in a) != Counter(c for c, _ in b): return False
    cls = lambda slots: frozenset(_MODAL_CLASS[w] for w in slots if w in _MODAL_CLASS)      # noqa: E731
    return Counter((c, cls(s)) for c, s in a) != Counter((c, cls(s)) for c, s in b)


def dropped_features(o) -> Counter:
    """Ledger of features the parser folds away when it lemmatises: indefinite articles, past/future markers, plural inflection of content words.
    EQUIVALENT is allowed only if the two ledgers are equal (a count that differs means a feature exists on one side only)."""
    items = {v for s in o.steps for t, v in s.items if t in ("TOK", "NAME")}
    exc_words = {w for s in o.steps for a in s.atoms if a.type in ("EXCEPT", "WITHOUT") for w in _atom_words(a.value)}
    items |= exc_words                                                                                         # the excepted / excluded words live in the atom, not in the items: 'exceto o teste' vs 'exceto os testes'
    c = Counter()
    e_ = _except_at(o.norm)
    exc_start = e_[0] + e_[1] - 1 if e_ else None        # last token of the exception phrase: the region starts after the whole phrase
    exc_modelled = bool(e_ and e_[2])                    # the parser built an EXCEPT atom: only its words are the excepted set; otherwise every noun after the phrase is
    exc_k = 0
    for i, f in enumerate(o.norm):
        if exc_start is not None and i > exc_start and (norm_token(f, o.lang) in (exc_words if exc_modelled else items)) and f not in INDEFINITE_ARTICLES[o.lang] | PAST_MARKERS | FUTURE_MARKERS:
            exc_k += 1                                   # the excepted set: its nouns are compared one by one and in order, never pooled with the main noun
            c[f"except{exc_k}:{'pl' if is_plural_form(f, o.lang) else 'sg'}"] += 1
            continue
        if f in INDEFINITE_ARTICLES[o.lang]: c["indefinite"] += 1
        elif f in PAST_MARKERS: c["past"] += 1
        elif f in FUTURE_MARKERS: c["future"] += 1
        elif is_plural_form(f, o.lang) and norm_token(f, o.lang) in items: c["plural"] += 1
        elif re.fullmatch(r"\d+(?:[.,]\d+)+", f): c["numeral:" + f] += 1       # '2.1' and '2.10' parse to the same float, but as a version / identifier they are two things (blind25)
        elif f in NEVER_WORDS: c["never"] += 1                                  # 'never share' vs 'do not share': 'never' may add a temporal strength (blind28 S013, UNDECIDABLE)
        elif f in ANY_FREE_CHOICE: c["any_word"] += 1                           # 'qualquer / cualquier' under a negation: 'any whatsoever' or 'just any' (blind28 S040, UNDECIDABLE)
    return c
# Closed list of difference types allowed to yield NOT_EQUIVALENT (step indexes removed). Chosen from the precision per type measured on
# blind19-22 (development evidence): the types left out ('items' = loose tokens, 'cond' / 'cond.kind' = sufficient vs necessary and
# added conditions, 'except') produced most wrong NOT_EQUIVALENT; anything new defaults to INCONCLUSIVE.
DEFINITE_PATHS = {"step.deontic", "step.qty", "step.qty.mode", "step.qty.value", "step.qty.unit", "step.time", "step.action", "step.only",
                  "step.ref", "step.ref.gender", "step.quant", "step.recipient", "items.antonym", "items.reference", "sequence",     # 'without' left the list in 0.8.2: 0 right / 3 wrong on 1844 stored pairs ('sin escolta' / 'si no van acompanados')
                  "steps", "cond.polarity"}
KNOWN_UNITS = set(L.UNITS.values()) | {"business_days"}


class _Acc:
    def __init__(self): self.diffs, self.unres, self.warn = [], [], []

    def diff(self, path, typ, a, b, kind=None):
        self.diffs.append(Diff(path, typ, a, b, SEVERITY.get(kind or path.split(".")[-1].split("[")[0].upper(), "MAJOR")))

    def un(self, reason): self.unres.append(reason)


def _cmp(a: Atom | None, b: Atom | None):
    """EQ | DIFF | UNRES | MISSING for two atoms of the same type."""
    if a is None and b is None: return "EQ"
    if a is None or b is None: return "MISSING"
    if a.value == b.value and a.candidates == b.candidates: return "EQ"
    if a.alternatives & b.alternatives: return "UNRES"
    return "DIFF"


def _qty_cmp(a, b, acc, p):
    va, vb = sorted(a, key=lambda x: x.span), sorted(b, key=lambda x: x.span)
    if not va and not vb: return
    if len(va) == len(vb) > 1 and Counter(x.value for x in va) == Counter(x.value for x in vb) and [x.value for x in va] != [x.value for x in vb]:
        acc.un("same quantities in a different order: roles may be swapped"); return
    if len(va) != len(vb):
        acc.diff(p, "LOSS" if len(va) > len(vb) else "ADDITION", [x.value for x in va], [x.value for x in vb], "QTY"); return
    for x, y in zip(va, vb):
        (m1, v1, u1), (m2, v2, u2) = x.value, y.value
        if x.value == y.value: continue
        if u1 == u2 and isinstance(v1, int) and isinstance(v2, int) and ((m1, m2, v1 - v2) in {("at_least", "greater_than", 1), ("greater_than", "at_least", -1), ("at_most", "less_than", -1), ("less_than", "at_most", 1)}):
            acc.un("at-least-n and more-than-(n-1) (or at-most-n and fewer-than-(n+1)) are the same only for whole counts"); continue
        if v1 == v2 and u1 == u2 and {m1, m2} == {"exact", "exact_implicit"}:
            acc.un("quantity exactness is implicit on one side (bare number vs 'exactly')"); continue
        if u1 != u2 and (u1 in KNOWN_UNITS and u2 in KNOWN_UNITS):
            acc.diff(p + ".unit", "SUBSTITUTION", u1, u2, "QTY"); continue
        if u1 != u2 and not (u1 in KNOWN_UNITS and u2 in KNOWN_UNITS): acc.un(f"quantity unit differs lexically ({u1} / {u2})");
        if v1 != v2 or m1 != m2 and not {m1, m2} == {"exact", "exact_implicit"}:
            acc.diff(p + ".mode" if m1 != m2 else p + ".value", "DISTORTION", x.value, y.value, "QTY")


def _is_span(x): return x.value[0] not in ("recurring", "at_phase") and isinstance(x.value[1], tuple) and len(x.value[1]) == 2 and x.value[1][0] != "bag"


def _time_cmp(a, b, acc, p):
    if not a and not b: return
    if (any(_is_span(x) for x in a) and b and not any(_is_span(y) for y in b)) or (any(_is_span(y) for y in b) and a and not any(_is_span(x) for x in a)):
        acc.un("relative span (in N days) vs calendar time: the reference date is unknown"); return
    if len(a) != len(b):
        acc.diff(p, "LOSS" if len(a) > len(b) else "ADDITION", [x.value for x in a], [x.value for x in b], "TIME"); return
    rest_b = list(b)
    for x in a:
        m = next((y for y in rest_b if y.value == x.value and y.candidates == x.candidates), None)
        if m is not None: rest_b.remove(m); continue
        # best partner: same relation first, else first remaining
        y = next((y for y in rest_b if y.value[0] == x.value[0]), rest_b[0])
        rest_b.remove(y)
        r = _cmp(x, y)
        vx, vy = x.value[1], y.value[1]
        opaque = (vx != vy) and (any(isinstance(v, tuple) and v and v[0] == "bag" for v in (vx, vy)) or "soon" in (vx, vy))
        if r == "UNRES" or opaque:
            acc.un(f"time reading not provable ({x.value} vs {y.value})")
        else:
            acc.diff(p, "DISTORTION", x.value, y.value, "TIME")


def _cond_cmp(a, b, acc):
    ca, cb = (a[0].value if a else None), (b[0].value if b else None)
    if ca is None and cb is None: return
    if ca is None or cb is None:
        acc.diff("cond", "LOSS" if cb is None else "ADDITION", ca, cb, "COND"); return
    (k1, n1, g1), (k2, n2, g2) = ca, cb
    if k1 != k2: acc.diff("cond.kind", "DISTORTION", k1, k2, "COND"); return
    if g1 == g2:
        if n1 != n2: acc.diff("cond.polarity", "DISTORTION", n1, n2, "COND")
        return
    only_conn = Counter(g1) - Counter(g2), Counter(g2) - Counter(g1)
    if all(set(c) <= {"AND", "OR"} for c in only_conn) and (only_conn[0] or only_conn[1]):
        acc.diff("cond.connective", "DISTORTION", g1, g2, "COND"); return
    acc.un(f"condition wording differs ({g1} / {g2})")


def _set_slot(a, b, acc, name, typ):
    ca, cb = (a[0].value if a else None), (b[0].value if b else None)
    if ca is None and cb is None: return
    if ca is None or cb is None: acc.diff(name.lower(), "LOSS" if cb is None else "ADDITION", ca, cb, typ); return
    if ca != cb: acc.un(f"{name.lower()} wording differs ({ca} / {cb})")


def _items_cmp(ia, ib, acc, act_a, soft=False, other_slots=(frozenset(), frozenset()), person_ref=(False, False), plain=False, act_b=None):
    """soft=True when a pronoun or a generic (light) verb may be standing in for content: a content difference is then only INCONCLUSIVE."""
    ia = [it for it in ia if it[0] != "ORD"]; ib = [it for it in ib if it[0] != "ORD"]
    if ia == ib: return
    ma, mb = Counter(ia), Counter(ib)
    if ma == mb:
        def groups(seq):
            gs, cur = [], []
            for it in seq:
                if it == ("TOK", "AND"): gs.append(tuple(cur)); cur = []
                else: cur.append(it)
            gs.append(tuple(cur)); return sorted(gs)
        if any(it == ("TOK", "AND") for it in ia) and groups(ia) == groups(ib): return
        acc.un("same words in a different order: roles may be swapped"); return
    ea, eb = ma - mb, mb - ma
    sa = [x for x in ea if x[0] == "NAME" or (x[0] == "TOK" and x[1].startswith("N:"))]
    sb = [x for x in eb if x[0] == "NAME" or (x[0] == "TOK" and x[1].startswith("N:"))]
    if sa and sb and not soft:
        acc.diff("items.reference", "SUBSTITUTION", sorted(sa), sorted(sb), "ORD"); return
    if soft and (ea or eb):
        acc.un("a pronoun or a light verb may stand in for the differing content"); return
    sets_a, sets_b = set(ia), set(ib)
    def is_new(x, other, slots):          # a repetition of something already said, or said in another slot, is ellipsis, not addition
        return x[1] not in FUNCTIONAL and x != ("TOK", "AND") and x not in other and x[1] not in slots
    PREPS = {"TO", "IN", "FOR", "WITH", "ON", "OF", "FROM", "AT", "BY"}
    KNOWN = set(L.SYNONYMS.values())
    def anchored(extra, ctx_items):        # does the extra material clearly ADD information (vs. a paraphrase marker / filler / adjective)?
        content = [x for x in extra if x[1] not in FUNCTIONAL and x != ("TOK", "AND")]
        return any(x[0] == "NAME" or x[1] in KNOWN or str(x[1]).startswith("N:") for x in content) or (any(x[1] in PREPS for x in extra) and bool(content))
    if (ea or eb) and any(x[0] == "TOK" and x[1] in L.MODAL_ADJ for x in (*ea, *eb)) and not (ea and eb):
        acc.un("a modal adjective (obligatory / necessary / possible ...) is present only on one side: obligation or permission may be expressed there without being modelled"); return
    if not ea and eb and person_ref[0] and ("TOK", "OF") in eb:
        acc.un("a possessive ('su') on one side may stand for the 'of X' phrase on the other"); return
    if ea and not eb and person_ref[1] and ("TOK", "OF") in ea:
        acc.un("a possessive ('su') on one side may stand for the 'of X' phrase on the other"); return
    if (not ea) != (not eb) and any(x[0] == "TOK" and x[1] in L.COORD_MARKERS for x in (*ea, *eb)):
        acc.un("a coordination marker (either / neither / both) is present only on one side: it fixes the grouping, it is not an added item"); return
    if (not ea) != (not eb) and any(x[0] == "TOK" and str(x[1]).lower() == str(a).lower() for a in (act_a, act_b) if a for x in (*ea, *eb)):
        acc.un("the action word reappears as a noun on the other side ('archive' vs 'move to the archive'): not an added item"); return
    if (not ea) != (not eb) and any(x[0] == "TOK" and x[1] in L.TIME_CONJ for x in (*ea, *eb)):
        acc.un("a temporal conjunction (once / when / after ...) heads the extra words: the same time relation may be written as a time clause on the other side"); return
    if not ea and eb:
        content = [x for x in eb if is_new(x, sets_a, other_slots[0])]
        if content and anchored(list(eb), ib): acc.diff("items", "ADDITION", None, sorted(content), "ITEMS")
        elif content: acc.un(f"extra words {sorted(content)} may be a paraphrase marker, not new information")
        else: acc.un("only function words / repeated words differ (ellipsis or distribution)")
        return
    if ea and not eb:
        content = [x for x in ea if is_new(x, sets_b, other_slots[1])]
        if content and anchored(list(ea), ia): acc.diff("items", "LOSS", sorted(content), None, "ITEMS")
        elif content: acc.un(f"words {sorted(content)} missing on one side may be a paraphrase marker, not lost information")
        else: acc.un("only function words / repeated words differ (ellipsis or distribution)")
        return
    if plain and len(ea) == len(eb) == 1 and all(x[0] == "TOK" for x in (*ea, *eb)) and frozenset((next(iter(ea))[1], next(iter(eb))[1])) in L.ANTONYMS:
        acc.diff("items.antonym", "DISTORTION", sorted(ea), sorted(eb), "ACTION"); return       # one known antonym swap, everything else identical, no polarity in play
    acc.un(f"content words differ with no known synonym ({sorted(ea)} / {sorted(eb)})")


def _time_words(st):
    """Words inside the 'bag' of a TIME atom ('after the final client leaves'): they are content too, but live outside st.items."""
    out = set()
    for t in st.get("TIME"):
        v = t.value[1] if isinstance(t.value, tuple) and len(t.value) > 1 else None
        if isinstance(v, tuple) and v and v[0] == "bag": out |= {w for w in v[1:] if isinstance(w, str)}
    return out


def _content(st, with_ord=True):
    return {(f"ORD:{k}" if t == "ORD" else k) for t, k in st.items if t in ("TOK", "NAME") + (("ORD",) if with_ord else ()) and k not in FUNCTIONAL and k != "AND" and k not in L.MODAL_NECESSITY}      # 'necessary / obligatory' state the deontic atom ('no es necesario' is NOT_REQUIRED), not content; 'possible' is NOT here: it is unmodelled


def _slot_tokens(st):
    out = {a.value[2] for a in st.get("QTY") if a.value[2]}
    for t in st.get("TIME"):                       # a recurrence / phase already says its unit and period words
        v = t.value[1]
        if t.value[0] == "recurring" and isinstance(v, tuple): out.add("U:" + v[1])
        if t.value[0] == "at_phase": out |= {x for x in v[2:]}
    for c in st.get("COND"): out |= set(c.value[2])
    for e in st.get("EXCEPT") + st.get("WITHOUT"): out |= set(e.value)
    return out


def _reliable_filter(x, y, acc):
    """A definitive difference is only trusted when the two texts are otherwise explained by each other.
    * presence mismatch (one side has the slot, the other lacks it): the side that lacks it must say nothing the other does not say,
      otherwise its extra words may be expressing the same slot with a construction the parser does not model.
    * value conflict (both have the slot): neither side may carry unexplained content words.
    Ordinals are the slot itself when the difference is on a reference, so they are not counted as unexplained words there."""
    def unexplained(with_ord):
        gx, gy = getattr(x, 'global_content', set()), getattr(y, 'global_content', set())
        return (_content(x, with_ord) - _content(y, with_ord) - _slot_tokens(y) - gy, _content(y, with_ord) - _content(x, with_ord) - _slot_tokens(x) - gx)
    keep, _shown = [], set()
    paths = [d.path for d in acc.diffs]
    contraposition = any(p.endswith("deontic") for p in paths) and any(p.startswith("cond") for p in paths)
    gx_all, gy_all = getattr(x, "global_content", set()), getattr(y, "global_content", set())
    for d in acc.diffs:
        if d.path in ("items", "items.antonym"): keep.append(d); continue      # the antonym rule already requires an otherwise identical, polarity-free pair
        if contraposition and (d.path.endswith("deontic") or d.path.startswith("cond")):
            acc.unres.append(f"{d.path}: polarity changed together with a condition: the same rule may be written by contraposition"); continue
        if getattr(acc, "cross", False) and d.path.endswith("deontic"):
            acc.unres.append(f"{d.path}: the set restriction is written differently, which also changes polarity ('only X' vs 'nobody except X')"); continue
        ord_ = not d.path.endswith(".ref")
        strip = (lambda S: S) if ord_ else (lambda S: {k for k in S if not str(k).startswith("ORD:")})
        ua, ub = unexplained(with_ord=ord_)
        if not ord_:        # an ordinal's antecedent is mentioned elsewhere in the same text ('la primera' = the flour), so repetition does not explain it
            ua = _content(x, False) - _content(y, False) - _slot_tokens(y); ub = _content(y, False) - _content(x, False) - _slot_tokens(x)
        ga = strip(gx_all) - strip(gy_all) - _slot_tokens(y)        # words A says anywhere that B never says
        gb = strip(gy_all) - strip(gx_all) - _slot_tokens(x)
        if d.type == "LOSS": ok = not ub and not gb         # original (A) had it, B lacks it: B must say nothing unexplained anywhere
        elif d.type == "ADDITION": ok = not ua and not ga  # B has it, A lacks it
        else: ok = not ua and not ub
        if ok: keep.append(d)
        else: acc.unres.append(f"{d.path} differs but the other text has unexplained words ({sorted(ua | ub)}): possibly the same idea in another construction")
    acc.diffs = keep


def _step_cmp(x, y, acc, k):
    outer, acc = acc, _Acc()
    a_act, b_act = x.one("ACTION"), y.one("ACTION")
    try:
        _step_cmp_inner(x, y, acc, k, a_act, b_act)
        _reliable_filter(x, y, acc)
    finally:
        weak = _cmp(a_act, b_act) in ("MISSING", "UNRES") or (_cmp(a_act, b_act) == "DIFF" and any(a.value in L.GENERIC_ACTIONS for a in (a_act, b_act)))
        if weak and acc.diffs:          # parse of the action is unreliable on one side: slot differences may be artefacts
            acc.unres.append("slot differences suppressed: action not recognized / generic on one side")
            acc.diffs = []
        outer.diffs += acc.diffs; outer.unres += acc.unres; outer.warn += acc.warn


def _step_cmp_inner(x, y, acc, k, a_act, b_act):
    r = _cmp(a_act, b_act)
    if r == "DIFF":
        if a_act.value in L.GENERIC_ACTIONS or b_act.value in L.GENERIC_ACTIONS: acc.un(f"generic action ({a_act.value} / {b_act.value})")
        else: acc.diff(f"step[{k}].action", "SUBSTITUTION", a_act.value, b_act.value, "ACTION")
    elif r == "MISSING": acc.un("action not recognized on one side (verb kept as content word)")
    elif r == "UNRES": acc.un("action readings overlap")
    r = _cmp(x.one("DEONTIC"), y.one("DEONTIC"))
    if r == "DIFF": acc.diff(f"step[{k}].deontic", "DISTORTION", x.one("DEONTIC").value, y.one("DEONTIC").value, "DEONTIC")
    elif r == "UNRES": acc.un(f"deontic strength not provable ({x.one('DEONTIC').value} / {y.one('DEONTIC').value})")
    if bool(x.get("QTY")) != bool(y.get("QTY")) and (x.get("QUANT") or y.get("QUANT")):
        acc.un("a number on one side vs a vague quantifier ('several', 'all') on the other")
    else:
        _qty_cmp(x.get("QTY"), y.get("QTY"), acc, f"step[{k}].qty")
    # quantifier word
    qa, qb = x.get("QUANT"), y.get("QUANT")
    if bool(qa) != bool(qb): acc.un("quantifier explicit on one side only")
    else:
        for u, v in zip(sorted(qa, key=lambda a: str(a.value)), sorted(qb, key=lambda a: str(a.value))):
            rr = _cmp(u, v)
            if rr == "DIFF": acc.diff(f"step[{k}].quant", "DISTORTION", u.value, v.value, "QUANT")
            elif rr == "UNRES": acc.un(f"quantifier reading not provable ({u.value} / {v.value})")
    _time_cmp(x.get("TIME"), y.get("TIME"), acc, f"step[{k}].time")
    _cond_cmp(x.get("COND"), y.get("COND"), acc)
    ra_t = {t for t in ("EXCEPT", "ONLY", "WITHOUT") if x.get(t)}; rb_t = {t for t in ("EXCEPT", "ONLY", "WITHOUT") if y.get(t)}
    rel = lambda st: any(it in (("TOK", "NEG"), ("TOK", "que"), ("TOK", "that"), ("TOK", "which"), ("TOK", "who")) for it in st.items)
    cross = bool(ra_t and rb_t and ra_t != rb_t) or bool((ra_t and not rb_t and rel(y)) or (rb_t and not ra_t and rel(x)))
    acc.cross = cross
    if cross: acc.un(f"set restriction expressed differently ({sorted(ra_t)} / {sorted(rb_t)}); not proven to select the same set")
    else:
        _set_slot(x.get("EXCEPT"), y.get("EXCEPT"), acc, "EXCEPT", "EXCEPT")
        _set_slot(x.get("WITHOUT"), y.get("WITHOUT"), acc, "WITHOUT", "WITHOUT")
    oa, ob = (x.get("ONLY"), y.get("ONLY")) if not cross else ([], [])
    if bool(oa) != bool(ob): acc.diff(f"step[{k}].only", "LOSS" if not ob else "ADDITION", oa[0].value if oa else None, ob[0].value if ob else None, "ONLY")
    elif oa and oa[0].value != ob[0].value: acc.un(f"'only' focus differs ({oa[0].value} / {ob[0].value})")
    ra, rb = x.get("RECIPIENT"), y.get("RECIPIENT")
    if bool(ra) != bool(rb): acc.diff(f"step[{k}].recipient", "LOSS" if not rb else "ADDITION", ra[0].value if ra else None, rb[0].value if rb else None, "RECIPIENT")
    # ordinals: positional
    ords_a = [a for a in sorted(x.get("ORD"), key=lambda a: a.span)]
    ords_b = [a for a in sorted(y.get("ORD"), key=lambda a: a.span)]
    if len(ords_a) != len(ords_b) and (({a.value for a in ords_a} | {c for a in ords_a for c in a.candidates}) & {a.value for a in ords_b}
                                       or ({a.value for a in ords_b} | {c for a in ords_b for c in a.candidates}) & {a.value for a in ords_a}):
        acc.un("ordinal readings overlap but are expressed with a different number of references")
    elif len(ords_a) == len(ords_b) > 1 and a_act and b_act and a_act.value == b_act.value in SYMMETRIC_ACTIONS and Counter(a.value for a in ords_a) == Counter(a.value for a in ords_b):
        acc.un("argument order of a symmetric action (may or may not carry direction)")
    elif len(ords_a) != len(ords_b) and any(w in L.ORD_LIKE for s in (x, y) for w in ({v for t, v in s.items if t == "TOK"} | set(getattr(s, "global_content", set())) | _time_words(s))):
        acc.un("an ordinal-like word ('final') is present: it may express the same reference as 'last', or not ('the final report')")
    elif len(ords_a) != len(ords_b): acc.diff(f"step[{k}].ref", "LOSS" if len(ords_a) > len(ords_b) else "ADDITION", [a.value for a in ords_a], [a.value for a in ords_b], "ORD")
    else:
        for u, v in zip(ords_a, ords_b):
            rr = _cmp(u, v)
            if rr == "DIFF": acc.diff(f"step[{k}].ref", "SUBSTITUTION", u.value, v.value, "ORD")
            elif rr == "UNRES": acc.un(f"ordinal reading not provable ({u.value} / {v.value})")
    # unresolved / ambiguous references
    ga = {a.value[-1] for a in x.get("REF") if a.value.startswith("person:")} - {"x"}
    gb = {a.value[-1] for a in y.get("REF") if a.value.startswith("person:")} - {"x"}
    if ga and gb and ga != gb: acc.diff(f"step[{k}].ref.gender", "SUBSTITUTION", sorted(ga), sorted(gb), "RECIPIENT")     # he vs she point at different people
    for who, st in (("A", x), ("B", y)):
        for a in st.get("REF"):
            if a.ambiguous: acc.un(f"unresolved reference in {who} ({a.value})")
    for who, st in (("A", x), ("B", y)):
        for a in st.atoms:
            if a.provenance in ("INFERRED", "DEFAULTED") and not a.ambiguous: acc.warn.append(f"{who}.{a.type}={a.value} is {a.provenance.lower()}, not stated")
    amb_ref = any(a.ambiguous and a.value in ("do", "io") for st in (x, y) for a in st.get("REF"))   # object pronouns can stand in for content; possessives cannot
    generic = any(a is not None and a.value in L.GENERIC_ACTIONS for a in (a_act, b_act))
    def slot_tokens(st):
        out = {a.value[2] for a in st.get("QTY") if a.value[2]}
        for c in st.get("COND"): out |= set(c.value[2])
        for e in st.get("EXCEPT") + st.get("WITHOUT"): out |= set(e.value)
        return frozenset(out)
    gx, gy = getattr(x, "global_content", set()), getattr(y, "global_content", set())     # words said anywhere else in the same text are repetitions
    def plain_step(s):      # no polarity machinery in play: plain deontic DO, no negation token, no condition / exception / only-focus
        d = s.one("DEONTIC")
        return d is not None and d.value == "DO" and not (s.get("COND") or s.get("EXCEPT") or s.get("WITHOUT") or s.get("ONLY")) and ("TOK", "NEG") not in s.items
    _items_cmp(x.items, y.items, acc, a_act.value if a_act else None, soft=amb_ref or generic or cross, other_slots=(slot_tokens(x) | gx, slot_tokens(y) | gy),
               plain=plain_step(x) and plain_step(y), act_b=b_act.value if b_act else None,
               person_ref=(bool([a for a in x.get('REF') if a.value.startswith('person')]), bool([a for a in y.get('REF') if a.value.startswith('person')])))


def compare(A, B) -> Verdict:
    """The verdict of the slots, with EQUIVALENT withheld when the texts differ in something the parser's tokenizer never saw."""
    v = _compare_objects(A, B)
    if v.verdict == "EQUIVALENT" and A.text != B.text:
        why = reading_difference(A.text, B.text)
        if why:
            return Verdict("INCONCLUSIVE", [], [why], list(v.warnings), list(v.flags), list(v.suspected))
    return v


def _compare_objects(A, B) -> Verdict:
    acc = _Acc()
    if A.norm == B.norm and A.norm and A.neg_punct == B.neg_punct and A.neg_clause == B.neg_clause:
        return Verdict("EQUIVALENT", warnings=["identical message: any ambiguity is shared, not resolved"])
    sa, sb = A.steps, B.steps
    for obj in (A, B):
        allc = set().union(*[_content(s) for s in obj.steps]) if obj.steps else set()
        for s in obj.steps: s.global_content = allc
    if len(sa) == len(sb):
        probe = [_Acc() for _ in sa]
        for k, (x, y) in enumerate(zip(sa, sb)): _step_cmp(x, y, probe[k], k)
        direct_clean = all(not p.diffs and not p.unres for p in probe)
        if direct_clean or len(sa) == 1:
            for p in probe: acc.diffs += p.diffs; acc.unres += p.unres; acc.warn += p.warn
            if len(sa) > 1 and direct_clean:
                for k in range(1, len(sa)):
                    ea, eb = sa[k].order, sb[k].order
                    if ea != eb: acc.un(f"step {k}: the order is stated explicitly in one text only ({ea} / {eb}); a bare 'and' does not prove the same requirement")
        else:
            perm_ok = None
            for perm in itertools.permutations(range(len(sb))):
                if all((lambda t: not t.diffs and all(u.startswith(("unresolved reference", "a possessive")) for u in t.unres))(_probe(sa[i], sb[j])) for i, j in enumerate(perm)):
                    perm_ok = perm; break
            if perm_ok is not None and perm_ok != tuple(range(len(sb))):
                explicit = any(s.order == "explicit" for s in sa[1:] + sb[1:])
                if explicit: acc.diff("sequence", "DISTORTION", [s.idx for s in sa], list(perm_ok), "SEQUENCE")
                else: acc.un("same steps in a different order, with no explicit ordering word (and/then) on either side")
            else:
                for p in probe: acc.diffs += p.diffs; acc.unres += p.unres; acc.warn += p.warn
    else:
        small, big, lose = (sa, sb, False) if len(sa) < len(sb) else (sb, sa, True)
        matched = [any((lambda t: not t.diffs and not t.unres)(_probe(s, t)) for t in big) for s in small]
        glob = lambda o: set().union(*[_content(s) for s in o.steps]) if o.steps else set()
        lacking_unexplained = (glob(B) - glob(A)) if lose else (glob(A) - glob(B))        # the shorter text must say nothing the longer one does not
        if matched and all(matched) and not lacking_unexplained: acc.diff("steps", "LOSS" if lose else "ADDITION", len(sa), len(sb), "STEP")
        elif matched and all(matched): acc.un(f"one text has an extra step, but the other says things the first never says ({sorted(lacking_unexplained)[:4]}): possibly the same idea in another construction")
        else: acc.un(f"different number of steps ({len(sa)} / {len(sb)}) that do not align")
    for who, o in (("A", A), ("B", B)):
        for code, detail in o.flags:
            if code.startswith("UNREPRESENTABLE") or code.startswith("AMBIGUOUS") or code == "SANITIZER":
                acc.un(f"{who}: {code} ({detail})")
    if _except_articles(A) != _except_articles(B):
        acc.un("the articles after the exception word differ in number ('exceto os de teste' / 'exceto o de teste'): the excepted set may differ")
    if _modal_substituted(A, B):
        acc.un("the same actions appear in both texts but the modal (may / must / should) of one of them differs: a change of obligation, not a paraphrase")
    if _swapped_slots(A, B):
        acc.un("the same actions appear in both texts but a day, hour, number, bound or modal is bound to a different action in each ('back up on Monday and migrate on Tuesday' / the swap)")
    ea, eb = _except_at(A.norm), _except_at(B.norm)
    _conj_before = lambda o, e: sum(f in ("and", "y", "e", "or", "o", "ou", "then", "luego", "depois", "entao") for f in o.norm[:e[0]])      # noqa: E731
    if ea is not None and eb is not None and (ea[0] == 0) != (eb[0] == 0) and _conj_before(A if ea[0] else B, ea if ea[0] else eb) >= 1 and max(len(A.bind), len(B.bind)) >= 2:
        acc.un("an exception phrase opens one text and closes the other, and there are several actions: it may cover all of them or only the last")
    na, nb = _but_noun_numbers(A), _but_noun_numbers(B)
    if na and nb and na != nb:
        acc.un("the words after 'but the' differ in number ('but the test servers' / 'but the test server'): the set that is left out may differ")
    if _but_demonstratives(A) != _but_demonstratives(B):
        acc.un("a demonstrative after 'but' differs in number ('but that of the auditor' / 'but those of the auditor'): the set left out may differ")
    if A.neg_punct != B.neg_punct:
        acc.un("punctuation or a dash right after a negation word differs between the texts ('No, fewer than five' is an answer, 'No fewer than five' is a bound)")
    if (A.has_break or B.has_break) and A.neg_clause != B.neg_clause:
        acc.un("a negation word sits in a different clause (after ':', ';', 'but', 'while', 'so', 'or' ...) in each text: its scope may cover a different clause")
    td = [d for d in acc.diffs if d.path.startswith("step[") and d.path.endswith(".time")]
    moved = [d for d in td for e in td if d is not e and d.path != e.path and d.original == e.new and d.new == e.original and (not d.original or not d.new)]
    if moved:                                                    # the same time modifier hangs on step i in one text and on step j in the other
        acc.diffs = [d for d in acc.diffs if not any(d is m for m in moved)]
        acc.un("a time modifier is attached to a different step in each text: it may scope over one step or over both")
    if any(d.path == "cond.kind" for d in acc.diffs) and any(d.path.endswith(".only") for d in acc.diffs):      # 'solo puedes ... si' vs '... únicamente si': the focus word may BE the necessary condition
        acc.diffs = [d for d in acc.diffs if d.path != "cond.kind" and not d.path.endswith(".only")]
        acc.un("an 'only' focus on the verb in one text and a necessary condition in the other may state the same restriction")
    _um = lambda o: {v for s in o.steps for t, v in s.items if t == "TOK" and v in L.MODAL_ADJ and v not in L.MODAL_NECESSITY}
    unmodelled_modal = _um(A) ^ _um(B)          # only when the word is on ONE side: 'possible' vs 'not possible' share it and stay a clean polarity difference
    if unmodelled_modal and acc.diffs and not all(d.path == "items.antonym" for d in acc.diffs):                        # 'possible / impossible / optional' change what a definite difference means: nothing is asserted
        acc.diffs = []; acc.un(f"an unmodelled modal adjective is present ({sorted(unmodelled_modal)}): definite differences are suppressed")
    _causal = lambda d: d.path == "items" and any(v in L.CAUSAL_WORDS for t, v in (list(d.original or []) + list(d.new or [])) if t == "TOK")
    if any(_causal(d) for d in acc.diffs):                      # because / porque vs since / after / como: causation is not modelled, so an added 'because' is no definite difference
        acc.diffs = [d for d in acc.diffs if not _causal(d)]; acc.un("a causal connective (because/porque) appears on one side only: causation vs sequence is not modelled")
    def _deadline_pair(q, t):         # 'in less than N units' (qty) vs 'within the next N units' (time): one deadline written two ways
        if not (q.path.endswith(".qty") and t.path.endswith(".time") and q.path.rsplit(".", 1)[0] == t.path.rsplit(".", 1)[0]): return False
        for rel in (q.original or []) + (q.new or []):
            if isinstance(rel, tuple) and len(rel) == 3 and rel[0] == "less_than":
                for w in (t.original or []) + (t.new or []):
                    if isinstance(w, tuple) and len(w) == 2 and w[0] == "within" and isinstance(w[1], tuple) and f"N:{rel[1]}" in w[1] and f"U:{rel[2]}" in w[1]: return True
        return False
    _dl = [(q, t) for q in acc.diffs for t in acc.diffs if q is not t and _deadline_pair(q, t)]
    if _dl:
        drop = {id(x) for pr in _dl for x in pr}
        acc.diffs = [d for d in acc.diffs if id(d) not in drop]; acc.un("'less than N units' and 'within the next N units' state one deadline in two forms")
    flags_all = {c for o in (A, B) for c, _ in o.flags}
    if any(c.startswith("UNREPRESENTABLE") for c in flags_all) and acc.diffs:       # an unmodelled construct makes slot diffs unreliable
        acc.unres.append("slot differences suppressed: an unrepresentable construct is present"); acc.diffs = []
    if "AMBIGUOUS_MODIFIER_SCOPE" in flags_all:
        keep = [d for d in acc.diffs if not d.path.startswith("items") and "qty" not in d.path]
        if len(keep) != len(acc.diffs): acc.unres.append("differences suppressed: the scope of a trailing modifier over a coordination is ambiguous")
        acc.diffs = keep
    if "AMBIGUOUS_MIDNIGHT" in flags_all:
        keep = [d for d in acc.diffs if "time" not in d.path]
        if len(keep) != len(acc.diffs): acc.unres.append("time differences suppressed: 'midnight of <day>' is ambiguous")
        acc.diffs = keep
    if "AMBIGUOUS_NEGATED_TEMPORAL" in flags_all:
        def rel_only(d):        # same operand, different relation among until/before/after: exactly the reading the flag declares ambiguous (not-until = after?)
            o, n = d.original, d.new
            return "time" in d.path and isinstance(o, tuple) and isinstance(n, tuple) and len(o) == 2 == len(n) and o[1] == n[1] and {o[0], n[0]} <= {"until", "after", "before"}
        keep = [d for d in acc.diffs if "deontic" not in d.path and not rel_only(d)]
        if len(keep) != len(acc.diffs): acc.unres.append("deontic/relation differences suppressed: negation over 'until' is ambiguous (not-until = after?)")
        acc.diffs = keep
    if "AMBIGUOUS_COND_SCOPE" in flags_all:
        keep = [d for d in acc.diffs if not d.path.startswith("cond")]
        if len(keep) != len(acc.diffs): acc.unres.append("condition differences suppressed: the condition's scope is ambiguous")
        acc.diffs = keep
    if A.lang != B.lang:                                                               # false friends: same spelling, different language
        closed = set(L.SYNONYMS.values()) | {"AND", "NEG", "DEM"} | set(v for d in L.PREP_MAP.values() for v in d.values())
        shared = {k for st in A.steps for t, k in st.items if t == "TOK" and k not in closed and not k.startswith(("N:", "Q:"))} & \
                 {k for st in B.steps for t, k in st.items if t == "TOK" and k not in closed and not k.startswith(("N:", "Q:"))}
        if shared: acc.un(f"cross-language: identical spelling is not verified to mean the same ({sorted(shared)})")
    universal = _universal_pair(A, B)                                                 # 'every / each / cada / todo X must' = 'all Xs must' when nothing is counted or summed (blind30)
    if universal:
        acc.diffs = [d for d in acc.diffs if not (d.path.endswith(".quant") and {d.original, d.new} == {"each", "all"})]
    if not acc.diffs:                                                                 # dropped-feature ledger (blind23/24): what lemmatising throws away can still change the meaning
        la, lb = dropped_features(A), dropped_features(B)
        if universal:                                                                 # 'every employee' vs 'all employees': exactly ONE plural, carried by the quantified subject, is not a difference
            sa = {f for f in A.norm[:3] if f in UNIVERSAL_WORDS}
            sb = {f for f in B.norm[:3] if f in UNIVERSAL_WORDS}
            if sa <= SINGULAR_UNIVERSAL and sb <= PLURAL_UNIVERSAL:
                lb["plural"] = max(0, lb["plural"] - 1)
            elif sb <= SINGULAR_UNIVERSAL and sa <= PLURAL_UNIVERSAL:
                la["plural"] = max(0, la["plural"] - 1)
        if la != lb:
            gone = sorted(k for k in set(la) | set(lb) if la[k] != lb[k])
            acc.un(f"the parser drops features that differ between the texts ({gone}): indefinite article, past/future marker, plural: a specific vs unspecified referent, event vs state, one vs many are not modelled")
    def _range_pair(d):               # 'between 3 and 5' (a range) vs 'from 3 to 5' (two exact numbers): whether the ends are included is not said
        if not d.path.endswith(".qty"): return False
        rg = [r for r in (d.original or []) + (d.new or []) if isinstance(r, tuple) and len(r) == 3 and r[0] == "range"]
        ex = {r[1] for r in (d.original or []) + (d.new or []) if isinstance(r, tuple) and len(r) == 3 and r[0] == "exact_implicit"}
        return bool(rg) and {rg[0][1][0], rg[0][1][1]} <= ex
    _rp = [d for d in acc.diffs if _range_pair(d)]
    if _rp:
        acc.diffs = [d for d in acc.diffs if not any(d is x for x in _rp)]; acc.un("a range ('between N and M') and two exact numbers ('from N to M'): whether the ends are included is not stated")
    def _fraction_in_words(d):        # '1 in 10' / 'one in ten' (two exact numbers) vs '10%' (one): a fraction written two ways, not a different quantity
        if not d.path.endswith(".qty"): return False
        ex = lambda xs: sorted(r[1] for r in (xs or []) if isinstance(r, tuple) and len(r) == 3 and r[0] == "exact_implicit")
        a, b = ex(d.original), ex(d.new)
        return bool(a) and bool(b) and len(a) != len(b) and (set(a) <= set(b) or set(b) <= set(a))
    def _non_temporal_relation(d):    # 'before tax' / 'excluding tax': 'before' on a bag with no day, clock, number or unit is not a time relation
        if not d.path.endswith(".time"): return False
        vals = [v for v in (d.original or []) + (d.new or []) if isinstance(v, tuple) and len(v) == 2 and v[0] in ("before", "after", "until") and isinstance(v[1], tuple) and v[1][:1] == ("bag",)]
        return bool(vals) and all(not any(re.fullmatch(r"(N:.*|U:.*|T\d{4}|jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec|mon|tue|wed|thu|fri|sat|sun)", k) or k in L.DAYS or k in L.RELDAYS for k in v[1][1:]) for v in vals)
    soft = [d for d in acc.diffs if re.sub(r"\[\d+\]", "", d.path) not in DEFINITE_PATHS or (d.path.endswith(".quant") and {d.original, d.new} in ({"any", "all"}, {"each", "all"}, {"each", "any"}))
            or _fraction_in_words(d) or _non_temporal_relation(d)]      # any vs all: 'cualquier X debe' is often universal
    if soft:                                                                           # closed list: only slot types measured as reliable may assert a difference; the rest is INCONCLUSIVE
        acc.diffs = [d for d in acc.diffs if not any(d is s for s in soft)]
        acc.un(f"a difference of an unreliable type ({sorted({d.path for d in soft})}) is not asserted: it may be a paraphrase, an added detail or a disputed construction")
    codes = sorted(flags_all)
    if acc.diffs: return Verdict("NOT_EQUIVALENT", acc.diffs, list(dict.fromkeys(acc.unres)), list(dict.fromkeys(acc.warn)), codes, soft)
    if acc.unres: return Verdict("INCONCLUSIVE", [], list(dict.fromkeys(acc.unres)), list(dict.fromkeys(acc.warn)), codes, soft)
    return Verdict("EQUIVALENT", [], [], list(dict.fromkeys(acc.warn)), codes)


def _probe(x, y):
    t = _Acc(); _step_cmp(x, y, t, 0); return t


def compare_texts(a: str, b: str, strict: bool = False) -> Verdict:
    """Compare two texts. `strict=True` is the no-silent-failure mode for irreversible actions (DELETE, SEND, payments): EQUIVALENT only when the two
    texts have the SAME token sequence (case, accents and punctuation aside); any other pair that the rules would call EQUIVALENT becomes INCONCLUSIVE.
    NOT_EQUIVALENT is untouched. By construction it has no false-EQUIVALENT for texts that differ in a word, at the price of almost no proven equivalences."""
    pa, pb = parse(a), parse(b)
    v = compare(pa, pb)
    if v.verdict == "EQUIVALENT" and a != b and has_hidden(a, b):
        return Verdict("INCONCLUSIVE", [], ["hidden characters: a text carries characters a person does not see"], list(v.warnings), list(v.flags), list(v.suspected))
    if strict and v.verdict == "EQUIVALENT" and pa.norm != pb.norm:
        return Verdict("INCONCLUSIVE", [], ["strict mode: EQUIVALENT is reserved for texts with the same token sequence; the rules alone proved these equal"],
                       list(v.warnings), list(v.flags), list(v.suspected))
    return v
