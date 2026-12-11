"""0.3-R parser for the controlled domain. Rule-based, ES/EN/PT, and FAIL-CLOSED by construction:
every content token that is not turned into a typed atom is kept as an ordered `item`, so nothing is silently dropped
(the failure mode of the 0.3 frame: no slot -> meaning disappears). Constructs the parser cannot represent raise flags."""
import re
import unicodedata

from aixl.core.normalizer import sanitize_input
from aixl.semantic import lexicon as L
from aixl.semantic.model import Atom, SemanticObject, Step

PUNCT = {",", ";", ":", ".", "!", "?", "(", ")", "¿", "¡"}
_TOKEN_RX = re.compile(r"T\d{4}|ORD\d+|[A-Za-zÀ-ÿñÑ]+(?:[-'][A-Za-zÀ-ÿñÑ]+)*|\d+(?:[.,]\d+)*|[,;:.!?¿¡()]")
CONTRACTIONS = [(r"\bcan['’]?t\b", "can not"), (r"\bcannot\b", "can not"), (r"\bwon['’]t\b", "will not"), (r"\bdon['’]t\b", "do not"), (r"\bdoesn['’]t\b", "does not"),
                (r"\bdidn['’]t\b", "did not"), (r"\bisn['’]t\b", "is not"), (r"\baren['’]t\b", "are not"), (r"\bshouldn['’]t\b", "should not"), (r"\bmustn['’]t\b", "must not"),
                (r"\bwouldn['’]t\b", "would not"), (r"\bhasn['’]t\b", "has not"), (r"\bhaven['’]t\b", "have not"), (r"\bjohn['’]s\b", "john 's")]


def fold(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)).lower()


class Tok:
    __slots__ = ("raw", "f", "initial")

    def __init__(self, raw, initial):
        self.raw, self.f, self.initial = raw, fold(raw), initial

    def __repr__(self):
        return self.f


def _clock_to_token(m):
    h = int(m.group(1)); mi = int(m.group(2) or 0); ap = (m.group(3) or "").replace(".", "").lower()
    if ap == "pm" and h < 12: h += 12
    if ap == "am" and h == 12: h = 0
    return f" T{h:02d}{mi:02d} "


_DAYPART_RX = re.compile(r"\b(?:(?:a\s+las|a\s+la|\u00e0s|\u00e0)\s+|(?P<kp>(?:hasta|desde|para|at\u00e9|antes\s+de|despu[e\u00e9]s\s+de|depois|antes|ap\u00f3s)\s+)(?:las|as|\u00e0s|das)\s+)(\d{1,2})(?::(\d\d))?\s+(da\s+manh\u00e3|de\s+la\s+ma\u00f1ana|da\s+tarde|de\s+la\s+tarde|da\s+noite|de\s+la\s+noche)\b", re.I)      # only after a time preposition: 'os 3 da noite' (the three of the night shift) is not a time


def _daypart_to_token(m):
    """Hour 1-11 plus a part of the day -> 24-hour token; 12 is left as written ('12 da noite' is midnight, '12 da tarde' is noon)."""
    h = int(m.group(2))
    if not 1 <= h <= 11:
        return m.group(0)
    if not m.group(4).lower().endswith(("manh\u00e3", "ma\u00f1ana")):
        h += 12
    return f" {m.group('kp') or ''}T{h:02d}{m.group(3) or '00'} "


def tokenize(text: str) -> list:
    s = text
    for rx, rep in CONTRACTIONS:
        s = re.sub(rx, rep, s, flags=re.I)
    s = re.sub(r"[$]\s?(\d[\d.,]*)", r"\1 usd", s)
    s = re.sub(r"€\s?(\d[\d.,]*)", r"\1 eur", s)
    s = re.sub(r"(?<!\d)(\d+)\s?[ºª°]", r" ORD\1 ", s)      # no start inside a digit run (quadratic otherwise)
    s = re.sub(r"\b(\d{1,2})(?::(\d\d))?\s*(a\.?\s?m\.?|p\.?\s?m\.?)(?![a-z])", lambda m: _clock_to_token(re.match(r"(\d+)(?::(\d+))?\s*(.*)", m.group(0).replace(" ", ""))), s, flags=re.I)
    s = _DAYPART_RX.sub(_daypart_to_token, s)                 # 'às 2 da tarde' / 'a las 9 de la noche' = 24-hour clock
    s = re.sub(r"\b(\d{1,2}):(\d\d)\b", lambda m: f" T{int(m.group(1)):02d}{m.group(2)} ", s)
    s = re.sub(r"\b(?:a\s+las\s+|às\s+|as\s+|a\s+la\s+)?(\d{1,2})\s?(?:h|hs|hrs)\b(?!\w)", lambda m: f" T{int(m.group(1)):02d}00 ", s)
    toks, initial = [], True
    for m in _TOKEN_RX.finditer(s):
        raw = m.group(0)
        toks.append(Tok(raw, initial))
        initial = raw in (".", ";", "!", "?", ":")
    return toks


# Fixed deadline phrasings written several ways (2026-11-11, from blind28: 0 of 5 equivalent deadline pairs were proven). Folded-token patterns, applied after `norm`.
_DEADLINE_PHRASES = [(("no", "later", "than"), ("by",)), (("not", "later", "than"), ("by",)),         # 'no later than Friday' = 'by Friday' (inclusive)
                     (("no", "despues", "del"), ("hasta", "el")), (("no", "despues", "de"), ("hasta",)),   # 'no después del viernes' = 'hasta el viernes'
                     (("no", "depois", "do"), ("ate", "o")), (("no", "depois", "de"), ("ate",)),            # 'não depois do dia 5' = 'até o dia 5'
                     (("no", "maximo", "ate"), ("ate",)), (("no", "maximo", "hasta"), ("hasta",)),
                     ((",", "o", "mais", "tardar", ",", "no"), ("ate", "o")), ((",", "o", "mais", "tardar", ",", "na"), ("ate", "a")),
                     (("o", "mais", "tardar", "no"), ("ate", "o")), (("o", "mais", "tardar", "na"), ("ate", "a"))]           # 'no máximo até o dia 5' = 'até o dia 5'


def _canon_deadlines(toks):
    out, i = [], 0
    while i < len(toks):
        for pat, rep in _DEADLINE_PHRASES:
            if tuple(t.f for t in toks[i:i + len(pat)]) == pat:
                out.extend(Tok(r, k == 0 and toks[i].initial) for k, r in enumerate(rep))
                i += len(pat)
                break
        else:
            out.append(toks[i])
            i += 1
    fs = [t.f for t in out]                              # 'by <deadline> at the latest' = 'by <deadline>' (only when a 'by' opens the same clause: a bare 'at the latest' stays content)
    k = 0
    while k + 2 < len(fs):
        if fs[k:k + 3] == ["at", "the", "latest"]:
            j = k - 1
            while j >= 0 and fs[j] not in PUNCT and fs[j] != "by":
                j -= 1
            if j >= 0 and fs[j] == "by" and j < k - 1:
                del out[k:k + 3]
                del fs[k:k + 3]
                continue
        k += 1
    return out


# A time or frequency adjunct fronted before a comma ('After the backup finishes, delete the logs', 'Mañana, envía el acta', 'Toda sexta-feira, X') says the same as the
# same adjunct at the end; the parser split the fronted form into two steps and could never prove the pair equal (blind28: 3 of 7 word-order pairs).
_FREQ_LEAD = {"every", "each", "cada", "toda", "todo", "todos", "todas"}
_DAY_ADVERBS = {"tomorrow", "today", "yesterday", "manana", "hoy", "ayer", "amanha", "hoje", "ontem"}
_TIME_NOUNS = {"day", "week", "month", "year", "hour", "minute", "morning", "evening", "night", "quarter", "weekday", "monday", "tuesday", "wednesday", "thursday", "friday",
               "saturday", "sunday", "dia", "semana", "mes", "ano", "hora", "minuto", "tarde", "noche", "noite", "trimestre", "lunes", "martes", "miercoles", "jueves", "viernes",
               "sabado", "domingo", "segunda", "terca", "quarta", "quinta", "sexta", "segunda-feira", "terca-feira", "quarta-feira", "quinta-feira", "sexta-feira", "manha",
               "dias", "semanas", "meses", "anos", "horas", "minutos", "mondays", "fridays"}
_CLAUSE_START = {"the", "a", "an", "this", "that", "my", "your", "our", "their", "all", "it", "we", "you", "they", "i", "he", "she"}


# ---- closed-shape rewrites (blind33): written after the audit-5 list of equivalent pairs the comparator could not prove, each one a fixed shape with a guard ----
_REL_PRON_SWAP = {"which", "who", "whom"}
_REL_PREV_DENY = {"ask", "tell", "know", "decide", "see", "check", "verify", "say", "show", "determine", "find", "learn", "explain", "list", "report", "note", "confirm", "wonder", "about", "of", "in", "on", "at", "to", "for", "with", "by", "from",
                  "whether", "and", "or", "but", "then", "ni", "not", "no", "what", "how", "why", "when", "where", "that", "than", "as", "like", "per", "into", "onto", "over", "under", "through", "between", "among", "within", "without"}
_HAVE_TO = {("have", "to"): "must", ("has", "to"): "must", ("tienes", "que"): "debes", ("tiene", "que"): "debe", ("tienen", "que"): "deben", ("tem", "que"): "deve", ("tens", "que"): "deves", ("tenho", "que"): "devo", ("temos", "que"): "devemos", ("hay", "que"): "debe"}
_NEG_BEFORE = {"not", "no", "never", "nunca", "nao", "dont", "doesnt", "nor", "ni", "nem", "jamas", "will", "would", "shall", "had", "to", "might", "may", "could", "can", "should", "must", "se", "habra", "tendras", "tera", "tendra"}
_POST_BOUND = {("or", "more"): "at_least", ("or", "higher"): "at_least", ("or", "above"): "at_least", ("or", "fewer"): "at_most", ("or", "less"): "at_most", ("or", "lower"): "at_most",
               ("o", "mas"): "at_least", ("o", "menos"): "at_most", ("ou", "mais"): "at_least", ("ou", "menos"): "at_most", ("at", "most"): "at_most", ("at", "least"): "at_least",
               ("como", "maximo"): "at_most", ("como", "minimo"): "at_least", ("no", "maximo"): "at_most", ("no", "minimo"): "at_least"}
_PRE_BOUND = {"at_least": ("at", "least"), "at_most": ("at", "most")}
_PRE_BOUND_LANG = {("o", "mas"): ("al", "menos"), ("o", "menos"): ("como", "maximo"), ("ou", "mais"): ("pelo", "menos"), ("ou", "menos"): ("no", "maximo"), ("como", "maximo"): ("como", "maximo"), ("como", "minimo"): ("como", "minimo"),
                   ("no", "maximo"): ("no", "maximo"), ("no", "minimo"): ("no", "minimo")}


_UNLESS_ES_PT = {("salvo", "si"), ("salvo", "cuando"), ("excepto", "si"), ("excepto", "cuando"), ("salvo", "se"), ("salvo", "quando"), ("exceto", "quando")}


_TENS_ES_PT = {"veinte": 20, "vinte": 20, "treinta": 30, "trinta": 30, "cuarenta": 40, "quarenta": 40, "cincuenta": 50, "cinquenta": 50,
               "sesenta": 60, "sessenta": 60, "setenta": 70, "ochenta": 80, "oitenta": 80, "noventa": 90}


def _is_number(f):
    return f.isdigit() or f in L.NUM_WORDS


def _canon_shapes(toks):
    """'files which are not encrypted' = 'files that are not encrypted' (a relative word swapped, only when an auxiliary follows and a noun precedes); 'have to / tienes que / tem que' = must (never after a negation or another modal: 'do not have to' is not 'must not');
    '5 or more / ten or fewer / three at most' = 'at least 5 / at most ten' (the number must stand right before); 'a minimum of' = 'at least'; ', but <clause>' = '; <clause>'."""
    out, i, n = [], 0, len(toks)
    fs = [t.f for t in toks]
    while i < n:
        f = fs[i]
        prev = fs[i - 1] if i else ""
        nxt = fs[i + 1] if i + 1 < n else ""
        if f in _REL_PRON_SWAP and i > 0 and prev not in PUNCT and prev not in _REL_PREV_DENY and not L.verb_action(prev) and nxt in REL_AUX:
            out.append(Tok("that", toks[i].initial)); i += 1; continue
        if (f, nxt) in _HAVE_TO and not (set(fs[max(0, i - 3):i]) & _NEG_BEFORE):
            out.append(Tok(_HAVE_TO[(f, nxt)], toks[i].initial)); i += 2; continue
        if i > 0 and _is_number(prev) and (f, nxt) in _POST_BOUND and prev == fs[i - 1]:
            kind = _POST_BOUND[(f, nxt)]
            if fs[i - 2:i - 1] in (["at"], ["than"], ["of"], ["exactly"], ["least"], ["most"], ["to"], ["entre"], ["between"], ["and"], ["y"], ["e"]) or (fs[i - 2:i - 1] and fs[i - 2] in ("least", "most", "menos", "minimo", "maximo")):
                out.append(toks[i]); i += 1; continue
            num = out.pop()
            pre = _PRE_BOUND_LANG.get((f, nxt)) or _PRE_BOUND[kind]
            out.extend(Tok(w, False) for w in pre); out.append(num); i += 2; continue
        if (f, nxt, fs[i + 2] if i + 2 < n else "") in (("a", "minimum", "of"), ("a", "maximum", "of")):
            out.extend(Tok(w, k == 0 and toks[i].initial) for k, w in enumerate(("at", "least") if nxt == "minimum" else ("at", "most"))); i += 3; continue
        if f in _TENS_ES_PT and nxt in ("y", "e") and prev not in ("entre", "between") and i + 2 < n and 1 <= (L.NUM_WORDS.get(fs[i + 2]) or 0) <= 9:
            out.append(Tok(str(_TENS_ES_PT[f] + L.NUM_WORDS[fs[i + 2]]), toks[i].initial)); i += 3; continue      # 'vinte e cinco' / 'treinta y dos' = 25 / 32
        if (f, nxt) in _UNLESS_ES_PT and i > 0:
            out.extend(Tok(w, False) for w in ("a", "menos", "que")); i += 2; continue      # 'salvo si' / 'excepto cuando' / 'exceto quando' = 'a menos que'
        if f == "siempre" and nxt == "y" and i + 2 < n and fs[i + 2] == "cuando":
            out.extend(Tok(w, k == 0 and toks[i].initial) for k, w in enumerate(("siempre", "que"))); i += 3; continue      # 'siempre y cuando' = 'siempre que' (a condition, not a time)
        if f == "except" and nxt in ("when", "if") and i > 0:
            out.append(Tok("unless", False)); i += 2; continue                # 'X, except when Y' = 'X unless Y'
        if f == "," and nxt == "but" and i + 2 < n and (fs[i + 2] in (REL_AUX | L.SUBJ_PRON | {"never", "also", "please", "always", "not", "no", "nunca", "tambien", "tambem", "nao"}) or L.verb_action(fs[i + 2])):
            out.append(Tok(";", False)); i += 2; continue
        out.append(toks[i]); i += 1
    return out


def _rotate_front_adjunct(toks):
    fs = [t.f for t in toks]
    commas = [i for i, f in enumerate(fs) if f == ","]
    if len(commas) != 1 or any(f in (".", ";", "!", "?") for f in fs[:-1]):
        return toks
    c = commas[0]
    if c < 1 or c > 8 or len(fs) - c - 1 < 2:
        return toks
    lead = fs[:c]
    freq = lead[0] in _FREQ_LEAD and len(lead) <= 4 and any(f in _TIME_NOUNS for f in lead[1:])
    day = len(lead) == 1 and lead[0] in _DAY_ADVERBS
    clause = (lead[0] in ("after", "before", "once") and len(lead) >= 3 and (lead[1] in _CLAUSE_START or lead[1][:1].isdigit() or lead[1].startswith("t") and lead[1][1:].isdigit())
              or tuple(lead[:3]) in (("despues", "de", "que"), ("antes", "de", "que"), ("depois", "que"), ("depois", "de"), ("apos", "o")) and len(lead) >= 4 and lead[1:3] != ("de", "que") or tuple(lead[:3]) in (("despues", "de", "que"), ("antes", "de", "que")) and len(lead) >= 4)
    if not (freq or day or clause):
        return toks
    end = [toks[-1]] if fs[-1] in (".", "!", "?") else []
    main = toks[c + 1:len(toks) - len(end)]
    if len(main) < 2:
        return toks
    return main + toks[:c] + end


def detect_lang(toks) -> str:
    fs = [t.f for t in toks]
    score = {k: sum(f in v for f in fs) for k, v in L.LANG_HINTS.items()}
    if any(f in ("daqui", "voce", "relatorio", "nao", "feitos", "ao", "uma", "sexta", "obrigado") for f in fs): score["pt"] += 3
    if any(f in ("del", "esta", "para") for f in fs) and "nao" not in fs: score["es"] += 1
    return max(score, key=lambda k: (score[k], k == "es"))


def _num(tok: str):
    if len(tok) > 40: return None          # not a meaningful number; also int() raises ValueError past 4300 digits (a crash on '9' * 16384)
    if re.fullmatch(r"\d{1,3}(?:[.,]\d{3})+", tok): return int(re.sub(r"[.,]", "", tok))
    if re.fullmatch(r"\d+[.,]\d+", tok): return float(tok.replace(",", "."))
    if tok.isdigit(): return int(tok)
    return L.NUM_WORDS.get(tok)


def is_plural_form(f: str, lang: str) -> bool:
    """True when the surface form looks plural (the plural-stripping conditions of norm_token). Surface forms that are SYNONYMS / UNITS keys count too: 'informes' and 'pages' are plural even though the lexicon lists them (property test finding)."""
    if f in L.QUANTIFIERS or _num(f) is not None or L.PREP_MAP.get(lang, {}).get(f): return False
    return bool(len(f) > 4 and f.endswith("es") and f[-3] in "lrnzds" and not f.endswith("ses") or f.endswith("ones") or (len(f) > 3 and f.endswith("s") and not f.endswith("ss")))


def norm_token(f: str, lang: str):
    """Normalized key of a content token for equality: quantifier/number/synonym/preposition classes, plural stripped."""
    if f in L.QUANTIFIERS: return "Q:" + L.QUANTIFIERS[f]
    if f in L.UNITS and L.UNITS[f] in ("weeks", "days", "hours", "minutes", "months", "years"): return "U:" + L.UNITS[f]
    n = _num(f)
    if n is not None: return f"N:{n}"
    if f in L.SYNONYMS: return L.SYNONYMS[f]
    p = L.PREP_MAP.get(lang, {}).get(f)
    if p: return p
    if len(f) > 4 and f.endswith("es") and f[-3] in "lrnzds" and not f.endswith("ses") or f.endswith("ones"):
        g = f[:-2]
        return L.SYNONYMS.get(g, g)
    if len(f) > 3 and f.endswith("s") and not f.endswith("ss"):
        g = f[:-1]
        return L.SYNONYMS.get(g, g)
    return f


FUNCTIONAL = {"DEM", "TO", "FOR", "IN", "OF", "WITH", "BY", "ON", "FROM", "AT", "que", "that", "which", "who", "como", "as", "like", "and", "y", "e", "o", "u", "or", "of", "le", "les", "'s"}


class Ctx:
    def __init__(self, toks, lang):
        self.lang, self.flags, self.names, self.roles = lang, [], set(), set()
        self.arts = L.ARTICLES[lang] | (L.ARTICLES["es"] if lang == "pt" else set())
        for t in toks:
            if not t.initial and t.raw[:1].isupper() and t.raw.isalpha() and not t.raw.isupper() and t.f not in L.DAYS and t.f not in L.RELDAYS and t.f not in ("friday", "monday"):
                self.names.add(t.f)
            if t.f in L.ROLES: self.roles.add(t.f)


def _is_verb(t: Tok, ctx, head=False) -> bool:
    if t.f in L.NOUN_ONLY or t.f in ctx.arts: return False
    if t.f in L.MODAL_MAY | L.MODAL_MUST | L.NEG_TOKENS: return False
    return L.verb_action(t.f) is not None


def _verb_after_conj(t, ctx) -> bool:
    return ctx.lang == "en" and t.f in L.EN_IMPERATIVE_NOUNS and L.verb_action(t.f) is not None


def _skip_pre(toks, i, ctx):
    """Index of the first token of a clause that is a verb, skipping fillers / negation / modal markers; None if the clause is not verbal."""
    j = i
    while j < len(toks) and (toks[j].f in L.NEG_TOKENS or toks[j].f in L.FILLER_WORDS or toks[j].f in L.MODAL_MAY | L.MODAL_MUST | L.FIRST_ADVERBS
                              or toks[j].f in L.SEQ_ADVERBS or toks[j].f in ("por", "favor", "also")):
        j += 1
    return j if j < len(toks) and (_is_verb(toks[j], ctx, True) or (j > i and _verb_after_conj(toks[j], ctx)) or (j == i and i > 0 and _verb_after_conj(toks[j], ctx))) else None


def _split_steps(toks, ctx):
    """Main clause tokens -> [(step tokens, order)] using before/after+infinitive, sequence adverbs and 'and'+verb. order = relation to previous step."""
    toks = [t for k, t in enumerate(toks) if not (t.f in L.ONLY_WORDS and k + 1 < len(toks) and (toks[k + 1].f in L.SEQ_ADVERBS or toks[k + 1].f in ("antes", "despues", "depois", "before", "after")))]
    n = len(toks)
    # 1) before/after + infinitive  =>  ordered pair
    for i in range(n):
        for key, rel in (("antes de", "before"), ("despues de", "after"), ("depois de", "after"), ("before", "before"), ("after", "after"), ("tras", "after"), ("prior to", "before")):
            kt = tuple(key.split())
            if tuple(t.f for t in toks[i:i + len(kt)]) == kt and i + len(kt) < n:
                nxt = toks[i + len(kt)]
                if L.verb_action(nxt.f) and (re.search(r"(?:ar|er|ir|or|ing|arse|erse|irse|lo|la|los|las|se|me)$", nxt.f)) and nxt.f not in L.NOUN_ONLY:
                    lead = all(t.f in L.FILLER_WORDS or t.f in L.FIRST_ADVERBS for t in toks[:i])
                    j = i + len(kt)
                    if lead:
                        k = next((x for x in range(j, n) if toks[x].f == ","), n)
                        sub, main = toks[j:k], toks[k + 1:]
                    else:
                        main, sub = toks[:i], toks[j:]
                        while main and main[-1].f in (",", "y", "and", "e"): main = main[:-1]
                    if not main or not sub: continue
                    a, b = (main, sub) if rel == "before" else (sub, main)
                    out = _split_steps(a, ctx)
                    tail = _split_steps(b, ctx)
                    if tail: tail[0] = (tail[0][0], "explicit")
                    return out + tail
    # 2) sequence adverbs / and+verb / comma+verb
    steps, cur, order, i = [], [], None, 0
    first_adverb = False
    while i < n:
        f = toks[i].f
        if f in L.FIRST_ADVERBS and i + 1 < n and _skip_pre(toks, i + 1, ctx) is not None and not cur:
            first_adverb = True; i += 1; continue
        if f in L.SEQ_ADVERBS and not cur and not (i + 1 < n and toks[i + 1].f in ("de", "del", "que", "do")):
            order = "explicit"; i += 1
            if i < n and toks[i].f == ",": i += 1
            continue
        if f in L.SEQ_ADVERBS and not (i + 1 < n and toks[i + 1].f in ("de", "del", "que", "do")) and cur:
            steps.append((cur, order)); cur, order = [], "explicit"; i += 1; continue
        if f in L.CONJ_AND | {","} and cur and i + 1 < n:
            j = i + 1
            if toks[j].f == "," : j += 1
            seq = False
            while j < n and toks[j].f in L.SEQ_ADVERBS: j += 1; seq = True
            if j < n and toks[j].f in L.FIRST_ADVERBS: j += 1
            if _skip_pre(toks, j, ctx) is not None and (f != "," or True):
                steps.append((cur, order)); cur, order = [], "explicit" if seq else "implicit"; i = j; continue
        cur.append(toks[i]); i += 1
    if cur: steps.append((cur, order))
    if first_adverb and steps:  # 'primero ... luego ...' makes the order explicit for the second step too
        steps = [(s, o if o is None else "explicit") for s, o in steps]
    return steps


_TAG_AUX = {"is", "are", "am", "was", "were", "do", "does", "did", "have", "has", "had", "can", "could", "will", "would", "shall", "should", "may", "might", "must"}
_TAG_PRON = {"i", "you", "he", "she", "it", "we", "they", "there"}


def _strip_tag_question(toks):
    """English tag question ', isn't it?' / ', did they?': a closing ', <aux> [not] <pronoun> ?'. Its auxiliary carries its own 'not', which the clause
    parser would count as negation of the MAIN clause (so 'X, aren't you?' and 'not X, are you?' both parsed DONT and were proven EQUIVALENT).
    The tag is removed before parsing and reported as an ambiguity: a tag asks for confirmation, so it is never silently dropped. Returns (toks, found)."""
    out, found, i, n = [], False, 0, len(toks)
    while i < n:
        end = _tag_end(toks, i) if toks[i].f == "," and i > 0 else None
        if end is not None: found = True; i = end; continue
        out.append(toks[i]); i += 1
    return out, found


# Spanish / Portuguese confirmation tags (accent-folded). The '?' must follow at once, so ', no más de 5' or ', nao e possivel' are never touched.
_TAG_PHRASES_ES_PT = [("no", "es", "asi"), ("no", "es", "cierto"), ("no", "es", "verdad"), ("no", "es", "cierto"), ("nao", "e", "verdade"), ("nao", "e"),
                      ("verdad",), ("cierto",), ("si",), ("eh",), ("no",), ("nao",), ("ne",), ("certo",), ("verdade",)]


def _tag_end(toks, i):
    """Index just after a tag question that starts at the comma toks[i], else None."""
    n, j = len(toks), i + 1
    if j < n and toks[j].f in _TAG_AUX:                                    # English: ', <aux> [not] <pronoun>'
        k = j + 1
        if k < n and toks[k].f == "not": k += 1
        if k < n and toks[k].f in _TAG_PRON and (k + 1 == n or toks[k + 1].f in ("?", ".", "!")): return k + 1
    if j < n and toks[j].f == "¿": j += 1                                  # Spanish / Portuguese
    for ph in _TAG_PHRASES_ES_PT:
        if tuple(t.f for t in toks[j:j + len(ph)]) == ph and j + len(ph) < n and toks[j + len(ph)].f == "?": return j + len(ph)
    return None


HARD_BREAK_PUNCT = {":", ";"}
HARD_BREAK_WORDS = {"but", "however", "although", "whereas", "while", "so", "yet", "or", "thus", "therefore", "and", "pero", "sino", "aunque", "mientras", "mas", "porem", "embora", "contudo", "todavia", "enquanto", "ou", "portanto", "y", "e",
                    "otherwise", "because", "hence", "instead", "moreover", "pues", "porque", "pois", "senao", "alem", "entanto", "ademas", "ademais", "contrario", "asi"}
ANSWER_NEG = L.NEG_TOKENS | {"nope", "none", "negative", "nenhum", "nenhuma", "ninguem", "ninguno", "ninguna", "ningun", "nah", "nay", "nein", "non", "jamais", "tampoco", "hardly", "nowhere", "cannot", "nobody", "nadie", "tampouco", "negativo", "yes", "yeah", "yep", "yup", "sim"}      # words that can be a bare answer: punctuation after them is meaning
ANSWER_PHRASES = ["no one", "no way", "not really", "not at all", "by no means", "not yet", "no longer", "not any longer", "de ninguna manera", "en absoluto", "para nada", "ni hablar", "em hipotese alguma", "nunca mais", "no-one"]
PROHIBITION_WORDS = {"prohibido", "prohibida", "prohibe", "prohibidos", "proibido", "proibida", "proibe", "vedado", "vedada", "forbidden", "prohibited", "cannot"}      # a prohibition is a negation for the clause layout
CLAUSE_OPENERS = {"whether", "who", "whom", "whose", "which", "that", "where", "quien", "quienes", "quem", "cuyo", "cuya", "cujo", "cuja", "donde", "onde", "que", "cual", "cuales", "qual", "quais"}     # words that open a relative clause: a negation after one is not the negation of the main clause
LEAD_ADJUNCT = {"apart", "except", "excepto", "exceto", "besides", "barring", "minus", "aparte", "fora", "fuera", "unless", "if", "when", "whenever", "once", "after", "before", "until", "in", "on", "at", "by", "for", "from", "during", "per", "as", "with", "without", "under", "upon", "within", "to", "since", "of", "across", "over", "outside", "inside",
                "si", "cuando", "en", "por", "para", "antes", "despues", "hasta", "desde", "durante", "al", "tras", "salvo", "a", "se", "quando", "em", "depois", "ate", "apos", "sob", "com", "sem", "ao", "conforme", "segundo", "sempre", "siempre", "segun", "ante"}      # a text that opens with one of these has a front adjunct closed by the first comma
REL_AUX = {"is", "are", "was", "were", "be", "been", "being", "have", "has", "had", "do", "does", "did", "dont", "doesnt", "didnt", "will", "would", "can", "could", "may", "might", "shall", "should", "must", "es", "son", "esta", "estan", "fue", "ha", "han", "he", "hemos", "sao", "foi", "foram", "tem", "tinha", "tiene", "tienen", "estao", "estava", "ser", "sea", "sean", "seja", "sejam", "haya", "hayan", "puede", "pueden", "pode", "podem"}
PAREN_ADVERBS = {"however", "therefore", "ever", "please", "again", "also", "honestly", "really", "obviously", "though", "anyway", "still", "nevertheless", "nonetheless", "indeed", "frankly", "naturally"}      # 'Do not, however, delete': a parenthetical, not an answer
NEG_QUANTIFIERS = {"ningun", "ninguna", "ninguno", "ningunos", "ningunas", "nenhum", "nenhuma", "nenhuns", "nenhumas", "none"}      # negative quantifiers: a negation for the clause layout
MODAL_WORDS = L.MODAL_MAY | L.MODAL_MUST | L.MODAL_ADVISE | {"will", "would", "might"}
AUX_BEFORE_NOT = {"do", "does", "did"}
_ANS_ALT = sorted(map(re.escape, ANSWER_PHRASES), key=len, reverse=True) + sorted(map(re.escape, ANSWER_NEG), key=len, reverse=True)
_ANS_RX = re.compile(r"(?<![^\W_])(?<![^\W_]['\u2019])(?:" + "|".join(_ANS_ALT) + r"|\w*n['\u2019]t)(?![^\W_])")
_WORD_RX = re.compile(r"[\w']+")
_QTY_WORDS = {"fewer", "less", "more", "least", "most", "than", "menos", "mas", "mais", "maximo", "minimo"}


def _fold(s: str) -> str:
    return "".join(c for c in unicodedata.normalize("NFD", s.lower()) if unicodedata.category(c) != "Mn")


def _negation_layout(toks, clean):
    """(clause index of every negation word, (ordinal, mark) for every negation / answer word followed by a mark, has a hard break).
    The parser gives a whole step ONE polarity wherever 'never' stands and drops punctuation, dashes and symbols from the token identity; compare() uses this to refuse pairs such as
    'Never save, but delete' / 'Save, but never delete', 'Never email the client and notify the manager' / 'Email the client and never notify the manager' and 'Keep logs? No, fewer than five' / 'No fewer than five'.
    A mark is the first non-alphanumeric character after the word (skipping closing quotes / brackets / asterisks) or a line break."""
    fs = [t.f for t in toks]
    clause, nc, breaks = 0, [], False
    lead_comma = next((k for k, f in enumerate(fs) if f == ","), None)
    lead_comma = lead_comma if lead_comma is not None and (fs[0] in LEAD_ADJUNCT or lead_comma <= 1) else None      # 'If the disk is full, do not write' / 'Please, never delete': the first comma closes an adjunct, it is not a clause break
    in_rel, rel_at = False, -1                                        # inside a relative clause that no connector has closed yet
    for i, f in enumerate(fs):
        nxt = fs[i + 1] if i + 1 < len(fs) else ""
        if in_rel and f in MODAL_WORDS:
            clause += 1; breaks = True; in_rel = False                  # 'the host that is patched MUST not ...': the modal is the main verb, the relative clause is over
        is_word_break = f in HARD_BREAK_WORDS and not (f == "mas" and nxt in ("de", "que", "del"))
        if f == ",":
            if i == lead_comma or i == 0 or not nxt or nxt in HARD_BREAK_WORDS or nxt in CLAUSE_OPENERS or nxt in ("nor", "ni", "nem") or nxt in (",", ".", ";", ":"): continue      # a comma before a connector / relative word is counted once, by that word
            clause += 1; breaks = True; continue                      # comma splice: 'The file is not saved, the copy must be deleted' / 'Do not format, mount the share'
        if f in CLAUSE_OPENERS and not (f in ("que", "that") and i > 0 and fs[i - 1] in ("more", "less", "mas", "menos", "mais", "so", "such", "tal", "mesmo", "same")):
            clause += 1; breaks = True; in_rel = True; rel_at = i; continue       # relative clause: 'the host that is not patched' / 'os clientes que nao pagaram'
        if f in HARD_BREAK_PUNCT or is_word_break:
            clause += 1; breaks = True; in_rel = False; continue
        if f in L.NEG_TOKENS or f in PROHIBITION_WORDS or f in NEG_QUANTIFIERS:
            if in_rel:
                k = i - 1
                if k > rel_at and fs[k] in REL_AUX: k -= 1
                if k > rel_at and fs[k] in L.SUBJ_PRON: k -= 1
                if nxt in MODAL_WORDS:
                    clause += 1; in_rel = False                         # 'os equipos que tienen cifrado NO deben': a negation right before the modal belongs to the main verb
                elif k != rel_at:
                    nc.append(clause + 0.5); in_rel = False; continue   # 'students who cheat NEVER pass': only a negation right after the relative word (plus an auxiliary / a subject pronoun) is inside the relative clause; the other one is the main clause's
            nc.append(clause)
    folded = _fold(clean)
    marks = []
    for k, m in enumerate(_ANS_RX.finditer(folded)):
        rest = folded[m.end():].lstrip("\"'*_])\u201d\u2019`>").lstrip(" \t")          # closing quotes / brackets / emphasis marks belong to the answer word, not to the mark
        if not rest or not (rest[0] == "\n" or not (rest[0].isalnum() or rest[0].isspace())): continue
        mark, w = rest[0], m.group(0)
        mark_end = len(folded) - len(rest) + 1                                 # index just after the mark
        if mark == ",":
            tail = folded[mark_end:]
            nxt = _WORD_RX.search(tail)
            aux = w.endswith("n't") and w[:-3] in ("do", "does", "did") or (w == "not" and (_WORD_RX.findall(folded[:m.start()]) or [""])[-1] in AUX_BEFORE_NOT)
            if nxt and not L.verb_action(nxt.group(0)):
                if aux and nxt.group(0) in PAREN_ADVERBS: continue                                              # 'Do not, however, delete' is parenthetical; 'Don\'t, delete the file' (a verb follows) is an answer
                c2 = tail.find(",")
                inter = _WORD_RX.findall(tail[:c2]) if 0 <= c2 <= 40 else None
                if inter and len(inter) <= 5 and not any(x.isdigit() or x in _QTY_WORDS or L.verb_action(x) for x in inter): continue      # 'Never, under any circumstances, delete': an interjection closed by a second comma
        if mark == "," and (_WORD_RX.search(folded[mark_end:]) or [None])[0] in (HARD_BREAK_WORDS - {"mas", "alem", "contrario", "asi"}): continue      # 'Yes, but not now' = 'Yes but not now': a comma before a connector is only convention
        if not re.search(r"\w", folded[mark_end:]): continue          # a closing mark at the very end ('No.' / 'No!' / 'No?') changes nothing
        marks.append((k, "mark"))                                          # that there IS a mark is meaning ('No, fewer than five' / 'No fewer than five'); which mark it is ('No: x' / 'No, x') is not
    return tuple(nc), tuple(marks), breaks


SLOT_WORDS = (set(L.DAYS) | set(L.DAYS_PT_FEIRA) | set(L.NUM_WORDS) | set(L.UNITS) | set(L.RECUR_UNITS) | L.MODAL_MAY | L.MODAL_MUST | L.MODAL_ADVISE
              | {"today", "tomorrow", "yesterday", "tonight", "hoy", "manana", "ayer", "hoje", "amanha", "ontem", "noon", "midnight", "mediodia", "medianoche", "meio-dia",
                 "least", "most", "more", "fewer", "up", "over", "under", "below", "above", "between", "maximum", "minimum", "max", "min", "less", "than", "menos", "mais", "minimo", "maximo", "exactly", "exatamente", "exactamente", "al", "pelo", "ao",
                 "before", "after", "within", "until", "till", "by", "antes", "despues", "hasta", "dentro", "depois", "ate", "apos", "every", "each", "cada", "daily", "weekly", "monthly", "hourly", "diario", "semanal", "mensal",
                 "will", "would", "might", "shall", "should", "must", "may", "can", "could", "need", "debe", "deben", "deve", "devem", "puede", "pueden", "pode", "podem", "debera", "devera", "deberia", "deveria", "podria", "poderia"})
FUNC_WORDS = ({w for v in L.ARTICLES.values() for w in v} | L.SUBJ_PRON | {"the", "a", "an", "of", "to", "in", "on", "at", "and", "or", "for", "with", "from", "into", "de", "del", "en", "por", "para", "con", "na", "em", "se", "su", "sus", "seu", "sua", "your", "tu", "voce", "usted", "ustedes", "vos", "that", "this", "these", "those", "its", "their", "his", "her", "my", "our",
               "e", "y", "o", "u", "ou", "ni", "nem", "nor", "so", "do", "does", "did", "dont", "doesnt", "is", "are", "be", "was", "were", "been", "have", "has", "had", "it", "them", "him", "us", "me", "ya", "ja", "already", "also", "then", "pelos", "pelas", "pelo", "pela", "al"})
_CLOCK_RX = re.compile(r"^t\d{4}$")


def _binding_layout(toks):
    """Per clause: (frozenset of content stems, frozenset of slot words). A clause that has content but no break words / commas / ';' ':' '.' of its own is one unit; a clause with no content (the 'and Tuesday' of 'on Monday and Tuesday') joins the previous one.
    compare() uses it to refuse a swap: the SAME actions in both texts but a day, hour, number, bound or modal bound to a different one ('back up on Monday and migrate on Tuesday' / the swap)."""
    fs = [t.f for t in toks]
    segs, cur_c, cur_s = [], set(), set()

    def close():
        nonlocal cur_c, cur_s
        if cur_c:
            segs.append((frozenset(cur_c), frozenset(cur_s)))
        elif cur_s and segs:
            segs[-1] = (segs[-1][0], segs[-1][1] | frozenset(cur_s))
        cur_c, cur_s = set(), set()
    lead = next((k for k, f in enumerate(fs) if f == ","), None)
    lead = lead if lead is not None and (fs[0] in LEAD_ADJUNCT or lead <= 1) else None
    for i, f in enumerate(fs):
        nxt = fs[i + 1] if i + 1 < len(fs) else ""
        if f in (".", "!", "?", ";", ":") or (f == "," and i != lead and not (nxt in L.NEG_TOKENS and nxt in ("nor", "ni", "nem"))) or (f in HARD_BREAK_WORDS and not (f == "mas" and nxt in ("de", "que", "del"))):
            close(); continue
        if f in PUNCT or f in L.NEG_TOKENS or f in PROHIBITION_WORDS or f in FUNC_WORDS:
            continue
        if f in SLOT_WORDS or f.isdigit() or _CLOCK_RX.match(f) or f in L.DAYS_PT_FEIRA:
            cur_s.add(f)
        else:
            cur_c.add(f[:5])
    close()
    return tuple(segs)


def parse(text: str, today=None) -> SemanticObject:
    clean, findings = sanitize_input(text)
    toks = tokenize(clean)
    _toks0 = list(toks)
    _toks_l = tokenize(re.sub(r"\s*\n\s*|\s[-\u2013\u2014]+\s", " ; ", clean))      # for the clause layouts a line break or a spaced dash is a break
    norm = tuple(t.f for k, t in enumerate(toks) if t.f not in PUNCT or (t.f == "," and k + 1 < len(toks) and toks[k + 1].f in L.REL_PRON))      # a comma before who/que is meaning, so it stays in the identity check
    toks = _rotate_front_adjunct(_canon_shapes(_canon_deadlines(toks)))     # after `norm`: the strict-mode identity check still sees the words as written
    toks, has_tag = _strip_tag_question(toks)
    lang = detect_lang(toks)
    ctx = Ctx(toks, lang)
    flags = [("SANITIZER", f) for f in findings]
    if re.search(r"(?<![\d.,])\d{1,3}[.,]\d{3}(?!\d|[.,]\d)", clean):
        flags.append(("AMBIGUOUS_NUMBER_SEPARATOR", "'4.200' / '4,200': thousands separator or decimal point depends on the locale"))
    _fs = [t.f for t in toks]
    if any(tuple(_fs[i:i + len(p)]) == p for p in L.WHENEVER for i in range(len(_fs))):
        flags.append(("UNREPRESENTABLE_WHENEVER", "'whenever / siempre que / sempre que': a general rule over every occurrence, not the same as a plain 'if'"))
    if any(_fs[i] == "," and _fs[i + 1] in L.REL_PRON for i in range(len(_fs) - 1)):
        flags.append(("AMBIGUOUS_RELATIVE_COMMA", "a comma before who/which/que: restrictive vs non-restrictive relative clause changes who is meant"))
    _clause_start = lambda i: i == 0 or _fs[i - 1] in (",", ";", ".", "que", "that", "porque", "because")        # subject position only: 'send it to no one' stays a plain object
    if any(_clause_start(i) and (_fs[i] in L.NEG_QUANT_SUBJ or _fs[i:i + 2] == ["no", "one"]) for i in range(len(_fs))):
        flags.append(("UNREPRESENTABLE_NEGATIVE_QUANTIFIER", "'nobody / nadie / ninguém': a negative subject, not a prohibition; its deontic polarity is not modelled"))
    if any(_fs[i] in (L.ONLY_WORDS | {"so"}) and _fs[i + 1] in L.ONLY_TIME_NEXT and i > 0 and _fs[i - 1] not in (",", ";", ".") for i in range(len(_fs) - 1)):
        flags.append(("UNREPRESENTABLE_ONLY_TIME", "'only after / só depois de': may state the same order as 'then' or a necessary condition"))
    _sent_start = lambda i: i == 0 or _fs[i - 1] in (",", ";", ".", "?", "!")
    if any(_sent_start(i) and ((_fs[i] in ("had", "were") and _fs[i + 1] in L.SUBJ_PRON) or _fs[i:i + 2] == ["de", "haber"]) for i in range(len(_fs) - 1)):
        flags.append(("UNREPRESENTABLE_INVERTED_CONDITIONAL", "'Had we ... / Were they ... / de haber ...': an inverted 'if' clause; the condition is not modelled"))
    _num_near = lambda i: any(f.isdigit() or f in L.NUM_WORDS or f in L.RECUR_UNITS or f in L.UNITS for f in _fs[i + 1:i + 5])
    if any((_fs[i] == "inside" or (_fs[i] == "dentro" and _fs[i + 1] in ("de", "do", "da", "del"))) and not _num_near(i) for i in range(len(_fs) - 1)):
        flags.append(("UNREPRESENTABLE_LOCATIVE", "'inside / dentro de' + a place: a location relation that is not modelled (a time span 'dentro de dos horas' is)"))
    if has_tag: flags.append(("AMBIGUOUS_TAG_QUESTION", "tag question: the tag asks for confirmation and its polarity is not modelled; the main clause is compared alone"))
    # sentences
    sents, cur = [], []
    for t in toks:
        if t.f in (";", ".", "!", "?") : 
            if cur: sents.append(cur); cur = []
        else: cur.append(t)
    if cur: sents.append(cur)
    steps = []
    for si, sent in enumerate(sents):
        steps += _parse_sentence(sent, ctx, len(steps))
        if si + 1 < len(sents) and _find_cond(sent, ctx) and _find_cond(sent, ctx)["start"] == 0 and not _find_cond(sents[si + 1], ctx):
            ctx.flags.append(("AMBIGUOUS_COND_SCOPE", "does the leading condition also cover the next ';' clause?"))
    # pronouns that need earlier steps
    _resolve_refs(steps, ctx)
    if len({a.type for a in ctx.flags}) if False else False: pass
    flags += ctx.flags
    for k, s in enumerate(steps):
        s.idx = k
        s.atoms = [Atom(a.type, a.value, a.span, a.provenance, k, a.confidence, a.candidates) for a in s.atoms]
    if not steps:
        flags.append(("UNREPRESENTABLE_EMPTY", "no content"))
    return SemanticObject(text, lang, steps, flags, norm, *_negation_layout(_toks0, clean), _binding_layout(_toks_l))


# ------------------------------------------------------------------------------------------------------------------ conditions
def _find_cond(toks, ctx):
    """Return (kind, neg, start, end_of_marker, clause_end, bounded_by_comma) for the first conditional marker, else None."""
    n = len(toks)
    fs = [t.f for t in toks]
    for i in range(n):
        for phrases, kind, neg in ((L.COND_NEC, "nec", False), (L.COND_UNLESS, "suff", True), (L.COND_SUFF, "suff", False)):
            for ph in sorted(phrases, key=len, reverse=True):
                if tuple(fs[i:i + len(ph)]) == ph:
                    if ph == ("se",) and lang_not_pt(ctx) and not (i + 1 < n and fs[i + 1] in ("o", "a", "os", "as", "um", "uma", "nao", "ele", "ela", "voce", "houver", "for", "estiver") and i == 0): continue
                    if ph == ("once",) and True: continue
                    if ph in (("cuando",), ("when",), ("quando",), ("whenever",)) and False: continue
                    if ph == ("if",) or ph == ("si",):
                        pass
                    j = i + len(ph)
                    k = next((x for x in range(j, n) if fs[x] == ","), None)
                    return dict(kind=kind, neg=neg, start=i, mstart=j, end=(k if k is not None else n), bounded=k is not None, phrase=ph)
    return None


def lang_not_pt(ctx): return ctx.lang != "pt"


def _cond_bag(toks, ctx, neg):
    bag, n_neg, conj = [], 0, set()
    for t in toks:
        if t.f in L.NEG_TOKENS and t.f not in ("nadie", "nada", "nobody", "nothing"): n_neg += 1; continue
        if t.f in ctx.arts or t.f in L.COPULA[ctx.lang] or t.f in L.COPULA["en"] or t.f in L.FILLER_WORDS or t.f in PUNCT or t.f in ("se",): continue
        if t.f in L.CONJ_AND: conj.add("and"); bag.append("AND"); continue
        if t.f in L.CONJ_OR: conj.add("or"); bag.append("OR"); continue
        bag.append(norm_token(t.f, ctx.lang))
    if len(conj) == 2: ctx.flags.append(("AMBIGUOUS_GROUPING", "and/or mixed inside one condition"))
    return (neg ^ (n_neg % 2 == 1)), tuple(sorted(bag)), bool(conj)


def _parse_sentence(sent, ctx, base):
    toks = list(sent)
    cond = _find_cond(toks, ctx)
    cond_atom, _before_tokens, _after_tokens, _mode = None, toks, [], None
    if cond:
        ctoks = toks[cond["mstart"]:cond["end"]]
        if not ctoks:
            ctx.flags.append(("UNREPRESENTABLE_ELSE", "bare 'if not' / empty condition")); ctoks = []
        elif ctoks[0].f == "no" and len(ctoks) == 1:
            ctx.flags.append(("UNREPRESENTABLE_ELSE", "else-branch"))
        neg, bag, _ = _cond_bag(ctoks, ctx, cond["neg"])
        cond_atom = Atom("COND", (cond["kind"], neg, bag))
        pre, post = toks[:cond["start"]], toks[cond["end"] + 1:] if cond["bounded"] else []
        if cond["start"] == 0:
            main_scope, _rest = post, []          # leading condition: guards everything after the comma
            groups = [(main_scope, True)]
        elif cond["bounded"] and post:
            groups = [(pre, False), (post, True)]  # '... y, si X, haz Y': guards only what follows
        else:
            while pre and pre[-1].f == ",": pre = pre[:-1]
            groups = [(pre, True)]
            if len(_split_steps(pre, ctx)) > 1 and not cond["bounded"]:
                ctx.flags.append(("AMBIGUOUS_COND_SCOPE", "trailing condition after several actions"))
    else:
        groups = [(toks, False)]
    steps = []
    for gtoks, guarded in groups:
        while gtoks and gtoks[0].f == ",": gtoks = gtoks[1:]
        while gtoks and gtoks[-1].f == ",": gtoks = gtoks[:-1]
        if not gtoks: continue
        for stoks, order in _split_steps(gtoks, ctx):
            s = _parse_step(stoks, ctx)
            s.order = order if steps or order else None
            if guarded and cond_atom:
                ca = cond_atom
                only_act = [a for a in s.atoms if a.type == "ONLY" and a.value == "ACTION"]
                if only_act and ca.value[0] == "suff":          # 'only deploy when X' == 'deploy only when X'
                    ca = Atom("COND", ("nec",) + ca.value[1:]); s.atoms = [a for a in s.atoms if a not in only_act]
                s.atoms.append(ca)
            steps.append(s)
    # relation to the previous sentence's last step: plain juxtaposition = implicit order
    if steps and base > 0 and steps[0].order is None: steps[0].order = "implicit"
    return steps


# ------------------------------------------------------------------------------------------------------------------ step
def _parse_step(toks, ctx) -> Step:
    st = Step(0)
    A, items = st.atoms, st.items
    lang, n, i = ctx.lang, len(toks), 0
    neg = 0; deontic = "DO"; avoid = False
    not_true = litotes = not_required = False
    qty_acc = []          # (mode, value, unit, prov)
    quant = []
    action_set = False
    flags_here = []
    fs = [t.f for t in toks]

    def at(i, phrase): return tuple(fs[i:i + len(phrase)]) == phrase

    def read_number(j):
        """Parse a number (digits / words / 'N dozen' / 'a couple') at j -> (value, next_j, ambiguous)"""
        if j >= n: return None
        if tuple(fs[j:j + 2]) in L.PAIR_WORDS: return (2, j + 2, True)
        if fs[j] in L.MULTIPLIERS and fs[j] not in ("hundred", "thousand"): return (L.MULTIPLIERS[fs[j]], j + 1, False)
        v = _num(fs[j])
        if v is None: return None
        j += 1
        if j < n and fs[j] in L.MULTIPLIERS: v = v * L.MULTIPLIERS[fs[j]]; j += 1
        return (v, j, False)

    def read_unit(j):
        if j + 1 < n and (fs[j], fs[j + 1]) in L.BIZ: return "business_days", j + 2
        if j < n and fs[j] in L.UNITS: return L.UNITS[fs[j]], j + 1
        if j < n and fs[j] in ("de", "of") and j + 1 < n and fs[j + 1] in L.UNITS: return L.UNITS[fs[j + 1]], j + 2
        if j + 1 < n and fs[j] in ("de", "of") and fs[j + 1] not in PUNCT and fs[j + 1] not in ctx.arts and not _is_verb(toks[j + 1], ctx) and fs[j + 1] not in L.DAYS | L.RELDAYS.keys():
            return norm_token(fs[j + 1], lang), j + 2
        return None, j

    def time_value(j):
        """Value of a time expression at j -> (value, next_j, kind) or None"""
        while j < n and (fs[j] in ctx.arts or fs[j] in ("proximo", "proxima", "next") and False): j += 1
        if j >= n: return None
        nxt_flag = fs[j] in L.NEXT_WORDS
        jj = j + 1 if nxt_flag else j
        if jj < n and (fs[jj] in L.DAYS or fs[jj] in L.DAYS_PT_FEIRA):
            d = L.DAYS.get(fs[jj]) or L.DAYS_PT_FEIRA[fs[jj]]
            if jj + 1 < n and fs[jj + 1] in ("feira",): jj += 1
            return (("next:" if nxt_flag else "") + d, jj + 1, "day")
        if fs[j] == "pasado" and j + 1 < n and fs[j + 1] == "manana": return ("day_after_tomorrow", j + 2, "rel")
        if fs[j] in L.RELDAYS and not (fs[j] == "manana" and j > 0 and fs[j - 1] in ("la", "de", "por")):
            return (L.RELDAYS[fs[j]], j + 1, "rel")
        if re.fullmatch(r"T\d{4}", toks[j].raw): return (toks[j].raw, j + 1, "clock")
        if j + 1 < n and fs[j] in ("dia", "day", "dia") and _num(fs[j + 1]) is not None: return (f"d{_num(fs[j + 1])}", j + 2, "date")
        if fs[j] in ("las", "la") and j + 1 < n and _num(fs[j + 1]) is not None and _num(fs[j + 1]) <= 24 and j + 2 < n and fs[j + 2] not in L.UNITS:
            return (f"T{int(_num(fs[j + 1])):02d}00", j + 2, "clock")
        r = read_number(j)
        if r:
            u, k = read_unit(r[1])
            if u: return ((r[0], u), k, "span")
        return None

    def opaque_until(j, stop_conj=True):
        out = []
        while j < n and fs[j] not in PUNCT and not (stop_conj and fs[j] in L.CONJ and out):
            if fs[j] not in ctx.arts and fs[j] not in L.COPULA[lang] and fs[j] not in L.COPULA["en"]:
                out.append(norm_token(fs[j], lang))
            j += 1
        return tuple(out), j

    prov_default = "DEFAULTED"
    prev_modalish = False
    while i < n:
        was_modalish, prev_modalish = prev_modalish, False
        f, raw = fs[i], toks[i].raw
        if f in PUNCT: i += 1; continue
        # --- litotes / double negation / not-required
        hit = next((p for p in L.LITOTES if at(i, p)), None)
        if hit:
            litotes = True
            if hit[0] in ("nunca", "never", "jamas"): A.append(Atom("TIME", ("recurring", "always"), (i, i + len(hit))))      # 'never fail to X' = 'always X'
            i += len(hit); continue
        hit = next((p for p in L.NOT_REQUIRED if at(i, p)), None)
        if hit: not_required = True; i += len(hit); continue
        hit = next((p for p in L.NOT_TRUE if at(i, p)), None)
        if hit and not not_true: not_true = True; i += len(hit); continue
        # --- quantity phrases (must precede negation: 'no more than')
        mm = next(((p, m) for p, m in L.QTY_PHRASES if at(i, p)), None)
        if mm:
            p, mode = mm
            r = read_number(i + len(p))
            if r:
                v, j, amb = r
                u, j2 = read_unit(j)
                if u is None and j2 < n and fs[j2] not in PUNCT and fs[j2] not in L.CONJ and fs[j2] not in ctx.arts and fs[j2] not in L.DAYS and fs[j2] not in L.RELDAYS and not _is_verb(toks[j2], ctx):
                    u = norm_token(fs[j2], lang); j2 += 1
                qty_acc.append((mode, v, u, "EXPLICIT"))
                if amb: flags_here.append(("AMBIGUOUS_QUANTITY", "'un par' / 'a couple'"))
                i = j2; continue
            if mode in ("approx",) and p in (("unos",), ("unas",)): items.append(("TOK", norm_token(f, lang))); i += 1; continue
        # 'hasta N' as a quantity ceiling (vs 'hasta el viernes' as time)
        if f in ("hasta", "ate", "until", "up") and i + 1 < n:
            r = read_number(i + 1 + (1 if f == "up" and fs[i + 1] == "to" else 0))
            if r and not (f in ("hasta", "ate") and time_value(i + 1) and time_value(i + 1)[2] in ("clock", "date", "day")):
                v, j, amb = r; u, j2 = read_unit(j)
                if u in ("hours", "minutes", "days", "weeks", "months", "years") and False: pass
                else:
                    if u is None and j2 < n and fs[j2] not in PUNCT and fs[j2] not in L.CONJ and not _is_verb(toks[j2], ctx):
                        u = norm_token(fs[j2], lang); j2 += 1
                    qty_acc.append(("at_most", v, u, "EXPLICIT")); i = j2; continue
        if f == "entre" or f == "between":
            r = read_number(i + 1)
            if r:
                v1, j, _ = r
                if j < n and fs[j] in ("y", "and", "e"):
                    r2 = read_number(j + 1)
                    if r2:
                        v2, k, _ = r2; u, k2 = read_unit(k)
                        if u is None and k2 < n and fs[k2] not in PUNCT and fs[k2] not in L.CONJ and not _is_verb(toks[k2], ctx): u = norm_token(fs[k2], lang); k2 += 1
                        qty_acc.append(("range", (v1, v2), u, "EXPLICIT")); i = k2; continue
        if (f == "sin" and fs[i:i + 2] == ["sin", "falta"]) or fs[i:i + 2] in (["without", "fail"], ["sem", "falta"]): i += 2; continue
        if f in L.FRACTION_WORDS or fs[i:i + 2] == ["cuarto", "de"]:
            ctx.flags.append(("UNREPRESENTABLE_FRACTION", "fraction word (half / quarter): quantity form not modelled")); i += 1; continue
        ph = next(((p, k) for p, k in L.PHASE_PHRASES if at(i, p)), None)
        if ph:
            p, kind = ph; bag, k2 = opaque_until(i + len(p), stop_conj=False)
            A.append(Atom("TIME", ("at_phase", ("bag", kind) + bag), (i, k2), "EXPLICIT", 0, 0.6)); i = k2; continue
        # --- time relations
        tr = next(((p, rel) for p, rel in L.TIME_REL if at(i, p)), None)
        if tr and not (tr[1] == "within" and tr[0] == ("in",) and not (i + 1 < n and read_number(i + 1))) and not (tr[0] == ("by",) and not time_value(i + 1)):
            p, rel = tr
            j = i + len(p)
            tv = time_value(j)
            if tv:
                val, k, kind = tv
                cands = frozenset({"until"}) if rel == "before" and p[0] in ("antes", "before") else frozenset({"before"}) if rel == "until" and p[0] in ("hasta", "ate", "until", "till") else frozenset()
                alt = frozenset((rel2, val) for rel2 in cands) | (frozenset({(rel, val[5:])}) if isinstance(val, str) and val.startswith("next:") else frozenset())
                A.append(Atom("TIME", (rel, val), (i, k), "EXPLICIT", 0, 1.0, alt))
                i = k; continue
            bag, k = opaque_until(j)
            if bag and p not in (("from",), ("by",), ("in",)):
                cands = frozenset()
                A.append(Atom("TIME", (rel, ("bag",) + bag), (i, k), "EXPLICIT", 0, 0.6))
                i = k; continue
        # --- recurrence: 'cada N unit', 'every day', 'todos los lunes', 'cada semestre', 'de forma semestral', 'weekly'
        if f in ("cada", "every", "each", "todos", "todas") and i + 1 < n:
            j = i + 1
            if fs[j] in ("los", "las", "os", "as", "the"): j += 1
            rn = read_number(j) if j < n else None
            if rn and rn[1] < n and fs[rn[1]] in L.UNITS and L.UNITS[fs[rn[1]]] in ("weeks", "days", "hours", "minutes", "months", "years"):
                A.append(Atom("TIME", ("recurring", (rn[0], L.UNITS[fs[rn[1]]])), (i, rn[1] + 1))); i = rn[1] + 1; continue
            if j < n and fs[j] in L.SPECIAL_PERIODS:
                A.append(Atom("TIME", ("recurring", L.SPECIAL_PERIODS[fs[j]]), (i, j + 1))); i = j + 1; continue
            if j < n and fs[j] in L.DAYS:
                A.append(Atom("TIME", ("recurring", L.DAYS[fs[j]]), (i, j + 1))); i = j + 1; continue
            if j < n and (fs[j] in L.RECUR_KEY or fs[j] in L.UNITS):
                key = (1, "night") if fs[j] in L.RECUR_KEY else (1, L.UNITS[fs[j]])
                alt = frozenset({("recurring", (1, "days"))}) if key == (1, "night") else frozenset({("recurring", (1, "night"))}) if key == (1, "days") else frozenset()
                A.append(Atom("TIME", ("recurring", key), (i, j + 1), "EXPLICIT", 0, 1.0, alt)); i = j + 1; continue
        if f in L.RECUR_WORDS:
            key = L.RECUR_WORDS[f]
            alt = frozenset({("recurring", (1, "days"))}) if key == (1, "night") else frozenset({("recurring", (1, "night"))}) if key == (1, "days") else frozenset()
            A.append(Atom("TIME", ("recurring", key), (i, i + 1), "EXPLICIT", 0, 1.0, alt)); i += 1; continue
        if f in L.RECUR_ADJ and i > 0 and fs[i - 1] in L.RECUR_CUE | {"de", "con"} and any(w in L.RECUR_CUE for w in fs[max(0, i - 3):i]):
            alt = frozenset({("recurring", L.RECUR_ADJ_CANDS[f])}) if f in L.RECUR_ADJ_CANDS else frozenset()
            # the cue words ('de forma') were already pushed to items: take them back, they are part of this construction
            while items and items[-1] in (("TOK", "OF"), ("TOK", "forma"), ("TOK", "manera"), ("TOK", "periodicidad"), ("TOK", "frecuencia"), ("TOK", "WITH")): items.pop()
            A.append(Atom("TIME", ("recurring", L.RECUR_ADJ[f]), (i, i + 1), "EXPLICIT", 0, 1.0, alt)); i += 1; continue
        if f in ("pronto", "soon", "asap"): A.append(Atom("TIME", ("vague", "soon"), (i, i + 1))); i += 1; continue
        # --- pure time words without a relation: 'el viernes', 'hoy', clock
        tv = time_value(i) if (f in L.DAYS or f in L.RELDAYS or f in L.NEXT_WORDS or re.fullmatch(r"T\d{4}", raw)) else None
        if tv:
            val, k, kind = tv
            rel = "at"
            A.append(Atom("TIME", (rel, val), (i, k), "EXPLICIT", 0, 1.0, frozenset({(rel, val[5:])}) if isinstance(val, str) and val.startswith("next:") else frozenset())); i = k; continue
        if f in ctx.arts and i + 1 < n and (fs[i + 1] in L.DAYS or fs[i + 1] in L.NEXT_WORDS):
            i += 1; continue
        # --- exceptions / without / only
        ex = next((p for p in L.EXCEPT_WORDS if at(i, p)), None)
        if ex == ("menos",) and i > 0 and fs[i - 1] in ("al", "lo", "o", "ao", "pelo", "mas", "mais"):
            ex = None      # 'al menos' / 'por lo menos' / 'más o menos' are the 'at least' comparator, not an exception ('menos' = except)
        if ex:
            j = i + len(ex); k = j; bag = []
            while k < n and fs[k] not in PUNCT and not (bag and (fs[k] in L.MODAL_MUST | L.MODAL_MAY or (_is_verb(toks[k], ctx) and fs[k] not in L.NOUN_ONLY))):
                if fs[k] not in ctx.arts and fs[k] not in L.COPULA[lang] and fs[k] not in L.COPULA["en"]: bag.append(norm_token(fs[k], lang))
                k += 1
            A.append(Atom("EXCEPT", tuple(sorted(bag)), (i, k))); i = k; continue
        if f in L.EXEMPT_WORDS and items:
            taken = [items.pop()]
            if items and items[-1] == ("TOK", "WITH"): items.pop()
            A.append(Atom("EXCEPT", tuple(sorted(t[1] for t in taken)), (i, i + 1))); i += 1; continue
        if f in L.WITHOUT_WORDS and i + 1 < n:
            bag, k = opaque_until(i + 1, stop_conj=False)
            A.append(Atom("WITHOUT", tuple(sorted(bag)), (i, k))); i = k; continue
        if f in L.ONLY_WORDS or (f == "so" and lang == "pt"):
            j = i + 1
            while j < n and (fs[j] in ctx.arts or fs[j] in L.PREPS_ALL or fs[j] in ("a", "al", "se")): j += 1
            focus = norm_token(fs[j], lang) if j < n else None
            if j < n and _is_verb(toks[j], ctx) and not action_set: focus = "ACTION"
            A.append(Atom("ONLY", focus, (i, i + 1))); i += 1; continue
        # --- 'no one' = none (must precede the bare number 'one')
        if f == "no" and i + 1 < n and fs[i + 1] in ("one", "body"):
            quant.append("none"); i += 2; continue
        # --- negation / deontic words
        if f in ("ni", "nem"): neg = max(neg, 1) if neg == 0 else neg; prev_modalish = was_modalish; i += 1; continue
        if f in L.QUANTIFIERS and f not in ("cada", "each"):
            quant.append(L.QUANTIFIERS[f]); i += 1
            if f in ("nadie", "nobody", "ninguem"): pass
            continue
        if f in ("cada", "each") : quant.append("each"); i += 1; continue
        if f in L.NEG_TOKENS and f not in ("nada",):
            nxt = toks[i + 1].f if i + 1 < n else ""
            if action_set and not (nxt in L.MODAL_MAY | L.MODAL_MUST or L.verb_action(nxt) and nxt not in L.NOUN_ONLY):
                items.append(("TOK", "NEG")); i += 1; continue          # local negation of a modifier ('no confidenciales'), not of the whole instruction
            neg += 1; prev_modalish = True; i += 1; continue
        if f in L.PROHIBITED: deontic = "DONT"; prev_modalish = True; i += 1; continue
        if f in L.AVOID and not action_set: avoid = True; prev_modalish = True; i += 1; continue
        if f in L.MODAL_MAY: deontic = "MAY" if deontic == "DO" else deontic; prev_modalish = True; i += 1; continue
        if f in L.MODAL_MUST: prev_modalish = True; i += 1; continue
        if f in L.MODAL_ADVISE: deontic = "ADVISE"; prev_modalish = True; i += 1; continue
        # --- ordinals (adverb 'primero' already removed during step splitting)
        if f in ("mas", "more") and i + 1 < n and fs[i + 1] in ("reciente", "recientes", "recent", "antiguo", "antigo", "antiguos") and fs[i + 1] in L.ORDINALS:
            A.append(Atom("ORD", L.ORDINALS[fs[i + 1]], (i, i + 2), "EXPLICIT")); items.append(("ORD", L.ORDINALS[fs[i + 1]])); i += 2; continue
        if f in L.FIRST_ADVERBS and (i + 1 >= n or fs[i + 1] in PUNCT or fs[i + 1] in L.CONJ) and not (i > 0 and fs[i - 1] in ctx.arts):
            items.append(("TOK", "FIRST")); i += 1; continue                  # 'ship X first' = priority adverb, not the ordinal 'first'
        if f in L.ORDINALS and not (f in L.FIRST_ADVERBS and i == 0 and i + 1 < n and _is_verb(toks[i + 1], ctx)):
            v = L.ORDINALS[f]
            cands = frozenset({"most_recent"}) if v == "last" else frozenset({"last"}) if v == "most_recent" else frozenset({"oldest"}) if v == 1 else frozenset({1}) if v == "oldest" else frozenset()
            A.append(Atom("ORD", v, (i, i + 1), "EXPLICIT", 0, 1.0, cands)); items.append(("ORD", v)); i += 1; continue
        if re.fullmatch(r"ORD\d+", raw): v = int(raw[3:]); A.append(Atom("ORD", v, (i, i + 1))); items.append(("ORD", v)); i += 1; continue
        # --- verbs
        if not action_set and (was_modalish or not items) and _is_verb(toks[i], ctx, True):
            act = L.verb_action(f)
            A.append(Atom("ACTION", act, (i, i + 1)))
            action_set = True
            for cl in L.clitics_of(f):
                if cl == "me": A.append(Atom("RECIPIENT", "speaker", (i, i + 1)))
                elif cl in ("le", "les"): A.append(Atom("REF", "io", (i, i + 1), "INFERRED", 0, 0.5, frozenset({"unresolved"})))
                elif cl in ("lo", "la", "los", "las"): A.append(Atom("REF", "do", (i, i + 1), "INFERRED", 0, 0.5, frozenset({"unresolved"})))
            i += 1; continue
        if action_set and f in ("y", "and", "e"):
            if any(at(i + 1, p) for p, _ in L.QTY_PHRASES): i += 1; continue          # 'at least 10 AND at most 20' is one range, not a list
            items.append(("TOK", "AND")); i += 1; continue
        # --- bare number (implicit exactness)
        r = read_number(i) if (_num(f) is not None and f not in ("un", "una", "uno", "um", "uma")) or tuple(fs[i:i + 2]) in L.PAIR_WORDS or (f in ("docena", "docenas", "dozen", "duzia", "duzias")) else None
        if r and isinstance(_num(f), int) and 1900 <= _num(f) <= 2100 and read_unit(r[1])[0] is None:
            items.append(("TOK", f"N:{_num(f)}")); i += 1; continue          # a year, not a quantity
        if r:
            v, j, amb = r; u, j2 = read_unit(j)
            if u is None and j2 < n and fs[j2] not in PUNCT and fs[j2] not in L.CONJ and fs[j2] not in ctx.arts and not _is_verb(toks[j2], ctx) and fs[j2] not in L.PREPS_ALL:
                u = norm_token(fs[j2], lang); j2 += 1
            qty_acc.append(("exact_implicit", v, u, prov_default))
            if amb: flags_here.append(("AMBIGUOUS_QUANTITY", "'un par' / 'a couple'"))
            i = j2; continue
        # --- pronouns
        if raw.lower() == "él" or f in ("ella", "ellos", "ellas", "she", "he", "they", "ele", "ela", "su", "sus", "his", "her", "their", "seu", "sua", "seus", "suas", "its", "eles", "elas"):
            g = "m" if (raw.lower() == "él" or f in ("he", "ele", "ellos", "eles", "his")) else "f" if f in ("ella", "she", "ela", "ellas", "elas", "her") else "x"   # English his/her are gendered; Spanish/Portuguese su/seu are not
            A.append(Atom("REF", f"person:{g}", (i, i + 1), "INFERRED", 0, 0.4, frozenset({"unresolved"}))); i += 1; continue
        if f in ("it", "them"): A.append(Atom("REF", "do", (i, i + 1), "INFERRED", 0, 0.5, frozenset({"unresolved"}))); i += 1; continue
        # --- fillers, articles, copula
        if f in ctx.arts or f in L.COPULA[lang] or f in L.COPULA["en"] or f in L.FILLER_WORDS or f in L.SE_TOKENS or f in ("por", "favor") and fs[i:i + 2] == ["por", "favor"]:
            if f in ("por", "favor") : i += 1; continue
            i += 1; continue
        if (f == "sin" and fs[i:i + 2] == ["sin", "falta"]) or fs[i:i + 2] in (["without", "fail"], ["sem", "falta"]): i += 2; continue
        if f in L.DEMONSTRATIVES: items.append(("TOK", "DEM")); i += 1; continue
        # --- content token
        if not toks[i].initial and raw[:1].isupper() and raw.isalpha() and not raw.isupper() and f in ctx.names:
            items.append(("NAME", f))
        else:
            items.append(("TOK", norm_token(f, lang)))
        i += 1

    # ----- fail-closed flags for constructions this parser folds silently (arena scope --other, 2026-10-13: each produced a false EQUIVALENT)
    if any(fs[j] in ("may", "might") and j + 1 < n and fs[j + 1] == "not" for j in range(n - 1)):
        flags_here.append(("AMBIGUOUS_MAY_NOT", "'may not' = not permitted OR not necessarily: not the same as 'must not'"))
    _nw = ("ninguno", "ninguna", "ningun", "ningunos", "ningunas", "nenhum", "nenhuma", "nenhuns", "none", "nobody", "nadie", "ninguem")
    _cx = [j for j, w in enumerate(fs) if w in ("que", "that") and any(fs[k] in _nw for k in range(j + 1, n))]
    if _cx and any(w in _nw for w in fs):
        flags_here.append(("AMBIGUOUS_EMBEDDED_NEGATION", "negative quantifier inside a that/que complement: negation scope not resolved"))
    if any(at(j, p_) for j in range(n) for p_ in L.EXCEPT_WORDS if p_ != ("menos",)) and not any(a.type == "EXCEPT" for a in A):
        flags_here.append(("UNREPRESENTABLE_EXCEPTION", "exception clause present but not modelled for this step"))
    if any(isinstance(q[2], str) and q[2].startswith("N:") for q in qty_acc):
        flags_here.append(("UNREPRESENTABLE_COMPOUND_NUMBER", "spelled compound number ('mil quinientas', 'dos mil'): the parts are not combined"))
    if not_required and neg >= 1:
        flags_here.append(("AMBIGUOUS_DOUBLE_NEGATION", "'not necessary' together with another negation: permission, prohibition and obligation are all reachable"))
    # ----- compose deontic status
    modal_seen =any(w in L.MODAL_MAY | L.MODAL_MUST | L.PROHIBITED | L.MODAL_ADVISE for w in fs)
    double_neg_modal = neg >= 2 and modal_seen and not litotes and not not_true and not not_required
    if litotes: neg = 0; deontic = "DO"
    if quant and "none" in quant and neg == 0:
        neg = 1
    _pro = next((j for j, w in enumerate(fs) if w in L.PROHIBITED), None)
    _ng = next((j for j, w in enumerate(fs) if w in L.NEG_TOKENS and w != "nada"), None)
    if neg == 1 and deontic == "DONT" and _pro is not None and _ng is not None and _ng < _pro and not litotes and not not_true and not not_required and not avoid:
        deontic = "MAY"; neg = 0          # 'no está prohibido / not forbidden' = permitted (the negation comes BEFORE the prohibition word; 'prohibido no X' is left as it was)
        flags_here.append(("AMBIGUOUS_NOT_PROHIBITED", "'not prohibited' may be mere tolerance, not an explicit permission (blind25 M020)"))
    if neg % 2 == 1:
        deontic = {"DO": "DONT", "MAY": "DONT", "ADVISE": "DISCOURAGE", "DONT": "DONT"}.get(deontic, deontic)
    cands = frozenset()
    if avoid: deontic = "DISCOURAGE"
    if deontic == "DISCOURAGE": cands = frozenset({"DONT"})
    if deontic == "ADVISE": cands = frozenset({"DO"})
    if neg % 2 == 1 and deontic == "DONT" and not any(w in L.PROHIBITED for w in fs) and not any(w in ("nunca", "jamas", "never") for w in fs):
        gt = [q for q in qty_acc if q[0] in ("greater_than", "less_than")]
        if len(gt) == 1:             # 'do not send MORE THAN 10' == 'send AT MOST 10'
            q = gt[0]; qty_acc[qty_acc.index(q)] = ("at_most" if q[0] == "greater_than" else "at_least", q[1], q[2], "INFERRED"); deontic = "DO"; neg = 0
            quant[:] = ["each" if x in ("none", "any") else x for x in quant]       # 'no bus may carry more than 40' = each bus carries at most 40
    if neg % 2 == 1 and any(a.type == "TIME" and a.value[0] == "until" for a in A):
        flags_here.append(("AMBIGUOUS_NEGATED_TEMPORAL", "negation over 'until' (not-until = after?)"))
    if double_neg_modal:       # 'no está permitido no registrar' = must register, not 'permitted': the two negations do NOT simply cancel
        cands = frozenset({"DO", "MAY", "DONT"}) - {deontic}
        flags_here.append(("AMBIGUOUS_DOUBLE_NEGATION", "two negations around a modal: obligation / permission / prohibition are all reachable"))
    if not_required: deontic = "NOT_REQUIRED"
    if not_true:
        if deontic == "DO": deontic = "NOT_REQUIRED"
        elif deontic in ("DONT",):
            deontic, cands = "DO", frozenset({"MAY"}); flags_here.append(("AMBIGUOUS_DOUBLE_NEGATION", "negated modal under 'it is not true that'"))
        else: flags_here.append(("AMBIGUOUS_DOUBLE_NEGATION", "nested negation"))
    A.append(Atom("DEONTIC", deontic, (0, n), "EXPLICIT", 0, 1.0, cands))
    # quantifier / negation scope
    for q in dict.fromkeys(quant):
        if q == "all" and neg % 2 == 1 and deontic in ("DONT", "DISCOURAGE"):
            A.append(Atom("QUANT", "not_all", (0, n), "EXPLICIT", 0, 0.5, frozenset({"any"}))); flags_here.append(("AMBIGUOUS_NEGATED_ALL", "not-all vs none"))
        elif q == "some" and neg % 2 == 1:
            A.append(Atom("QUANT", "not_all", (0, n), "INFERRED"))         # 'some visitors do NOT need X' = 'not every visitor needs X'
        elif q in ("none", "any") and neg % 2 == 1:
            A.append(Atom("QUANT", "any", (0, n)))
        else:
            A.append(Atom("QUANT", q, (0, n)))
    # merge at_least + at_most with the same unit into a range (canonicalization)
    lo = [q for q in qty_acc if q[0] == "at_least"]; hi = [q for q in qty_acc if q[0] == "at_most"]
    if len(lo) == 1 and len(hi) == 1 and (lo[0][2] == hi[0][2] or None in (lo[0][2], hi[0][2])):
        qty_acc = [q for q in qty_acc if q not in (lo[0], hi[0])] + [("range", (lo[0][1], hi[0][1]), lo[0][2] or hi[0][2], "EXPLICIT")]
    for mode, v, u, prov in qty_acc:
        A.append(Atom("QTY", (mode, v, u), (0, n), prov))
    if neg % 2 == 1 and deontic == "DONT" and ("TOK", "AND") in items and not any(w in ("neither", "nor", "ni", "nem") for w in fs):
        flags_here.append(("AMBIGUOUS_NEGATED_COORDINATION", "'not A and B': neither, or not both?"))
    if any(a.type == "TIME" and a.value[1] == "T0000" for a in A) and any(a.type == "TIME" and a.value[1] in set(L.DAYS.values()) | {"next:" + d for d in L.DAYS.values()} for a in A):
        flags_here.append(("AMBIGUOUS_MIDNIGHT", "midnight of <day>: start or end of that day?"))
    and_pos = [k for k, it in enumerate(items) if it == ("TOK", "AND")]
    if and_pos and any(q[0] in ("less_than", "greater_than", "at_least", "at_most") and q[2] in ("years", "months", "days", "weeks") for q in qty_acc):
        flags_here.append(("AMBIGUOUS_MODIFIER_SCOPE", "a trailing modifier after 'A y B': does it apply to both?"))
    for code, d in flags_here: ctx.flags.append((code, d))
    # same-step recipient / reference simplification
    return st


def _resolve_refs(steps, ctx):
    """Resolve clitic / pronoun references against earlier steps. Resolved => INFERRED item; otherwise the REF atom stays AMBIGUOUS."""
    people = ctx.names | ctx.roles
    for k, s in enumerate(steps):
        new_atoms = []
        for a in s.atoms:
            if a.type != "REF": new_atoms.append(a); continue
            if a.value == "do":
                prev = steps[k - 1] if k > 0 else None
                objs = [it for it in (prev.items if prev else []) if it[0] == "TOK" and it[1] not in FUNCTIONAL and it[1] != "AND"] if prev else []
                objs = list(dict.fromkeys(objs))
                if len(objs) == 1:
                    s.items.append(("TOK", objs[0][1])); new_atoms.append(Atom("REF", "do", a.span, "INFERRED", 0, 0.9)); continue
                new_atoms.append(a)
            elif a.value == "io":
                has_to = any(it[0] == "NAME" for it in s.items) or any(it[0] == "TOK" and it[1] in ctx.roles for it in s.items)
                new_atoms.append(Atom("REF", "io", a.span, "INFERRED", 0, 0.9) if has_to else a)
            else:  # person pronoun. Gendered forms (he/she/él/ella) are never auto-resolved: a name's gender is unknown, so a single candidate is not evidence.
                gendered = a.value in ("person:m", "person:f")
                if len(people) == 1 and not gendered: new_atoms.append(Atom("REF", a.value, a.span, "INFERRED", 0, 0.8))
                else:
                    new_atoms.append(Atom("REF", a.value, a.span, "INFERRED", 0, 0.3, frozenset(sorted(people)) or frozenset({"unresolved"})))
        s.atoms = new_atoms
