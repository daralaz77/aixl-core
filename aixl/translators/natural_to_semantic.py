"""FASE 5 — Natural language (ES/EN/PT) -> SemanticGraph.

LANGUAGE layer only: it extracts and NORMALIZES what the text says, never what it might mean. Nothing is invented:
absent time/location/format stay empty (NOT_SPECIFIED = empty), unresolved things are flagged, not filled.
Base: the 0.2 rule-based analyzer (vendored in aixl.legacy02) + the 0.3 extensions below.
"""
import functools
import re
from datetime import date

from aixl.core.graph_memo import memoized
from aixl.core.normalizer import AGG_MAP, ALL_ACTION_RX, ALLOW_CUE, EXTRA_ACTION_RX, FORBID_CUE, OUTPUT_ALIASES, UNIT_MAP, SemanticNormalizer, strip_accents
from aixl.core.ontology import resolve_relative_time_str
from aixl.core.semantic_graph import SemanticGraph
from aixl.legacy02.core.normalizer import normalize as _norm_frame
from aixl.legacy02.core.semantic_frame import SemanticFrame
from aixl.legacy02.protocol.atoms import derive_goal, derive_intent
from aixl.legacy02.translators import natural_to_semantic as legacy

NORM = SemanticNormalizer()


@functools.lru_cache(maxsize=1)
def _all_action_rx():
    return [(a, re.compile(rx.replace(r"\b", ""))) for a, rx in ALL_ACTION_RX]


def _action_of_word(w: str):
    for a, rx in _all_action_rx():
        if rx.fullmatch(w):
            return a
    return None


OP_WORDS = [
    (">=", r"al menos|at least|como minimo|minimum of|no menos de|or more|pelo menos"),
    ("<=", r"como maximo|at most|no mas de|up to|no more than"),
    (">", r"mas de|more than|over|above|mayor(?:es)? (?:que|a|de)|superior(?:es)? a|por encima de|exceed\w*|supera\w*|mais de"),
    ("<", r"menos de|fewer than|less than|below|under|menor(?:es)? (?:que|a|de)|inferior(?:es)? a|por debajo de|menos que"),
]
_OP_ALT = "|".join(rx for _, rx in OP_WORDS)
IF = r"(?:si|if|when|cuando|whenever|siempre que|cada vez que|every time|de haber|in case|caso|em caso de|en caso de|quando|se|as long as)"
EXIST_V = (r"(?:existen?|exista[n]?|hay|haya[n]?|hubiera|there\s+(?:are|is)|exist[s]?|"
           r"se\s+(?:detecta[n]?|encuentra[n]?)|is\s+detected|are\s+detected|is\s+found|are\s+found|se\s+(?:detecte[n]?|encuentre[n]?)|houver|existir|existem)")
COUNT_V = EXIST_V[:-1] + r"|tiene[n]?|tenga[n]?|has|have|contiene[n]?|contenga[n]?|contains?)"
COUNT_COND = re.compile(rf"\b{IF}\s+{COUNT_V}\s+(?:(?P<op>{_OP_ALT})\s+)?(?P<n>\d[\d.,]*)\s*(?P<unit>[a-z]+)?")
EXIST_COND = re.compile(rf"\b{IF}\s+(?:(?:el|la|los|las|the)\s+)?(?:\w+\s+){{0,2}}?(?:{EXIST_V})\s+(?:(?:una?|an?|any|alg[uú]n[a]?s?|uma?)\s+)?(?P<noun>[a-z]+)")
ASSERT = re.compile(r"\b(?P<neg>no|not|n't|nunca|never|sin|without|nao|sem)?\s*(?P<v>contenga[n]?|contiene[n]?|tenga[n]?|tiene[n]?|contains?|contain|has|have|hay)\s+(?:(?:una?|an?|any|alg[uú]n[a]?s?)\s+)?(?:\w+\s+){0,2}?(?P<noun>[a-z]+)")
MONTHS_RX = "|".join(sorted(legacy.MONTHS, key=len, reverse=True))
PART_MAP = [
    ("SEND", r"enviad[oa]s?|sent|enviado"), ("GENERATE", r"generad[oa]s?|gerad[oa]s?|generated|producid[oa]s?|written|escrit[oa]s?"),
    ("DELETE", r"eliminad[oa]s?|borrad[oa]s?|excluíd[oa]s?|excluid[oa]s?|deleted|removed|removid[oa]s?|apagad[oa]s?"),
    ("ANALYZE", r"analizad[oa]s?|analisad[oa]s?|analy[sz]ed|examinad[oa]s?|examined"),
    ("TRANSLATE", r"traducid[oa]s?|traduzid[oa]s?|translated"), ("CALCULATE", r"calculad[oa]s?|calculated|computed"),
    ("UPDATE", r"actualizad[oa]s?|atualizad[oa]s?|updated|modificad[oa]s?|modified"),
    ("CHECK", r"verificad[oa]s?|checked|verified|revisad[oa]s?"), ("VALIDATE", r"validad[oa]s?|validated"),
    ("COMPARE", r"comparad[oa]s?|compared"), ("CREATE", r"cread[oa]s?|criad[oa]s?|created"),
    ("RETRIEVE", r"recuperad[oa]s?|retrieved|fetched|obtenid[oa]s?|obtid[oa]s?"),
    ("EXECUTE", r"ejecutad[oa]s?|executad[oa]s?|executed|run"), ("GET", r"presentad[oa]s?|presented|shown|mostrad[oa]s?"),
]
PASSIVE = re.compile(r"\b(?:debe[n]?|deber[ií]a[n]?|tiene[n]?\s+que|must|should|has\s+to|have\s+to|needs?\s+to|deve[m]?|precisa[m]?)\s+(?P<neg>nunca\s+|never\s+|jam[aá]s\s+|no\s+|not\s+)?(?:ser|be)\s+(?P<part>[a-zà-ú]+)")
NEG_PASSIVE_NO = re.compile(r"\b(?:no\s+debe[n]?|must\s+not|should\s+not|nao\s+deve[m]?)\s+(?:ser|be)\s+(?P<part>[a-zà-ú]+)")
RANK_CUE = re.compile(r"\b(mas vendidos|mas vendidas|best[- ]selling|top[- ]selling|mejores|best|principales|principais|main|leading|top|mais vendidos)\b")
SELECT_RX = re.compile(r"\b(primeros|primeras|first|primeiros|primeiras|ultimos|ultimas|last|latest|ultimos)\s+(\d[\d.,]*)\b")
TIME_UNITS = {"dias", "days", "semanas", "weeks", "meses", "months", "anos", "years", "horas", "hours", "minutos", "minutes", "dia", "day"}
NONNAME = set(legacy.MONTHS) | set(legacy.LANGS) | {"json", "csv", "markdown", "excel", "word", "pdf", "html", "xml", "lunes", "martes", "miercoles", "jueves",
    "viernes", "sabado", "domingo", "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday", "segunda", "terca", "quarta", "quinta",
    "sexta", "gracias", "please", "hola", "hello"} | {k.lower() for k in legacy.COUNTRIES} | {p.lower().replace("_", " ") for p in legacy.PLACES}


NUMBER_WORDS = {
    "dos": 2, "tres": 3, "cuatro": 4, "cinco": 5, "seis": 6, "siete": 7, "ocho": 8, "nueve": 9, "diez": 10, "veinte": 20, "treinta": 30,
    "cincuenta": 50, "cien": 100, "ciento": 100, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
    "ten": 10, "twenty": 20, "thirty": 30, "fifty": 50, "hundred": 100, "dois": 2, "duas": 2, "quatro": 4, "sete": 7, "oito": 8,
    "dez": 10, "vinte": 20, "trinta": 30, "cinquenta": 50, "cem": 100}
from aixl.core.numberwords import HUNDREDS as _NW_HUNDREDS
from aixl.core.numberwords import TENS as _NW_TENS
from aixl.core.numberwords import UNITS as _NW_UNITS  # noqa: E402

for _k, _v in {**_NW_UNITS, **_NW_TENS, **_NW_HUNDREDS}.items():      # 11-19, 40-90, 200-900 ...: `fourteen` and `fifteen` were invisible to the core
    if _k not in NUMBER_WORDS and _v > 0:
        NUMBER_WORDS[_k] = _v
LIGHT = [
    (r"(?:ejecut\w+|corre|correr|realiz\w+|haz|hacer|efectu\w+|run|runs|execute|perform|make|rode|rodar|faca)\s+(?:el|la|un|una|the|a|an|o|uma?|os|as)?\s*(?:analisis|analise|analysis)\b", "analiza"),
    (r"(?:ejecut\w+|corre|correr|realiz\w+|haz|hacer|efectu\w+|run|runs|execute|perform|make|rode|rodar|faca)\s+(?:el|la|un|una|the|a|an|o|uma?|os|as)?\s*(?:validacion|validacao|validation)\b", "valida"),
    (r"(?:ejecut\w+|corre|correr|realiz\w+|haz|hacer|efectu\w+|run|runs|execute|perform|make|rode|rodar|faca)\s+(?:el|la|un|una|the|a|an|o|uma?|os|as)?\s*(?:calculo|calculation|calcul)\b", "calcula"),
    (r"(?:ejecut\w+|corre|correr|realiz\w+|haz|hacer|efectu\w+|run|runs|execute|perform|make|rode|rodar|faca)\s+(?:el|la|un|una|the|a|an|o|uma?|os|as)?\s*(?:traduccion|traducao|translation)\b", "traduce"),
    (r"(?:ejecut\w+|corre|correr|realiz\w+|haz|hacer|efectu\w+|run|runs|execute|perform|make|rode|rodar|faca)\s+(?:el|la|un|una|the|a|an|o|uma?|os|as)?\s*(?:comparacion|comparacao|comparison)\b", "compara"),
    (r"(?:ejecut\w+|corre|correr|realiz\w+|haz|hacer|efectu\w+|run|runs|execute|perform|make|rode|rodar|faca)\s+(?:el|la|un|una|the|a|an|o|uma?|os|as)?\s*(?:verificacion|verificacao|verification)\b", "verifica"),
]


def _sub_stripped(text, pattern, repl):
    """Regex on the accent-stripped copy (length preserving), substitution applied to the original."""
    s = strip_accents(text)
    out, last = [], 0
    for m in re.finditer(pattern, s):
        out.append(text[last:m.start()]); out.append(repl); last = m.end()
    out.append(text[last:])
    return "".join(out)


def _spans(pattern, s):
    return [m.span() for m in re.finditer(pattern, s)]


def _mask(s, spans):
    chars = list(s)
    for a, b in spans:
        for i in range(a, b):
            chars[i] = " "
    return "".join(chars)


def _fold_inflections(text: str) -> str:
    """Rewrite inflected verb forms to the base form the lexicon knows: English -ing/-ed, ES/PT enclitic pronouns."""
    def rep(m):
        w = m.group(0)
        lw = strip_accents(w)
        if _action_of_word(lw):
            return w
        if lw.endswith("ing") and len(lw) > 5:
            for cand in (lw[:-3], lw[:-3] + "e", lw[:-4]):
                if _action_of_word(cand):
                    return cand
        if lw.endswith("ed") and len(lw) > 4:
            for cand in (lw[:-2], lw[:-1], lw[:-3]):
                if _action_of_word(cand):
                    return cand
        if lw.endswith(("en", "an")) and len(lw) > 4 and _action_of_word(lw[:-1]) and not _action_of_word(lw):
            return lw[:-1]
        m2 = re.fullmatch(r"([a-z]{3,}?)-?(lo|la|los|las|le|les|me|se)", lw)
        if m2 and _action_of_word(m2.group(1)):
            return m2.group(1)
        return w
    return re.sub(r"[A-Za-zÀ-ÿ]+(?:-[A-Za-zÀ-ÿ]+)?", lambda m: rep(m) if "-" not in m.group(0) else rep(re.match(r"[^-]*-[^-]*", m.group(0))), text)


def _preprocess(text: str) -> str:
    t = text.replace("’", "'")
    for rx, verb in LIGHT:                                   # "ejecuta el análisis" == "analiza"
        t = _sub_stripped(t, rx, verb)
    t = re.sub(r"\b([A-Za-zÀ-ÿ]+)\b", lambda m: str(NUMBER_WORDS[strip_accents(m.group(1))]) if strip_accents(m.group(1)) in NUMBER_WORDS else m.group(0), t)
    t = re.sub(r"\b((?:19|20)\d\d)[\s-]*[Qq]([1-4])\b", r"Q\2 \1", t)
    t = re.sub(r"\b([1-4])\s*[Tt](?:rim)?\.?\s*((?:19|20)\d\d)\b", r"Q\1 \2", t)
    t = re.sub(r"\b[Qq]([1-4])\s+of\s+((?:19|20)\d\d)", r"Q\1 \2", t)
    return t


def _cond_clauses(t: str):
    """Extract structured conditions and remove their clauses from the text given to the 0.2 analyzer."""
    s = strip_accents(t)
    conds = []
    m = COUNT_COND.search(s)
    if m:
        op = "="
        if m.group("op"):
            for o, rx in OP_WORDS:
                if re.fullmatch(rx, m.group("op")):
                    op = o
                    break
        n = NORM.normalize_number(m.group("n").rstrip(".,"))
        unit = NORM.normalize_unit(m.group("unit") or "")
        conds.append(f"COUNT{op}{n}" + (f":{unit}" if unit else ""))
        t, s = t[:m.start()] + " " + t[m.end():], s[:m.start()] + " " + s[m.end():]
    else:
        m = EXIST_COND.search(s)
        if m:
            noun = m.group("noun")
            code = next((c for c, rx in legacy.DATA_RX + legacy.ENTITY_RX if re.fullmatch(rx.replace(r"\b", ""), noun)), None)
            if code:
                conds.append(f"{code}_EXISTS")
                t, s = t[:m.start()] + " " + t[m.end():], s[:m.start()] + " " + s[m.end():]
    return t, conds


def _assertions(t: str):
    s = strip_accents(t)
    conds, spans = [], []
    for m in ASSERT.finditer(s):
        noun = m.group("noun")
        code = next((c for c, rx in legacy.DATA_RX + legacy.ENTITY_RX if re.fullmatch(rx.replace(r"\b", ""), noun)), None)
        if code:
            conds.append(("NOT_" if m.group("neg") else "") + f"CONTAINS:{code}")
            spans.append((m.start(), m.start("noun")))
    return conds, spans


def _passive(t: str):
    s = strip_accents(t)
    out, spans = [], []
    for m in list(PASSIVE.finditer(s)) + list(NEG_PASSIVE_NO.finditer(s)):
        part = m.group("part")
        act = next((a for a, rx in PART_MAP if re.fullmatch(rx, part)), None)
        if act:
            neg = bool(m.groupdict().get("neg") and re.match(r"(?:nunca|never|jamas|no|not)", m.group("neg").strip())) or m.re is NEG_PASSIVE_NO
            out.append((m.start(), act, neg))
            spans.append(m.span())
    return out, spans


def _names(text: str, frame: SemanticFrame):
    """Quoted strings and capitalized proper names (recipients, projects...) as REFERENCES, never guessed."""
    out = []
    for m in re.finditer(r"(?<![\w])'([^']{2,40})'(?![\w])|\"([^\"]{2,40})\"|«([^»]{2,40})»|“([^”]{2,40})”", text):
        out.append("@" + next(g for g in m.groups() if g).strip().upper())
    loc = {x.lower() for x in frame.location}
    for m in re.finditer(r"(?<![\w'])([A-ZÁÉÍÓÚÑ][a-záéíóúñ]{2,})\b", text):
        w = m.group(1)
        before = text[:m.start()].rstrip()
        if not before or before[-1] in ".!?¿¡:;\n" or before.endswith(("\"", "'", "(")):
            continue                                  # sentence-initial capital = ordinary word
        lw = strip_accents(w)
        if lw in NONNAME or lw in loc or _action_of_word(lw) or lw in UNIT_MAP:
            continue
        if any(re.fullmatch(rx.replace(r"\b", ""), lw) for _c, rx in legacy.DATA_RX + legacy.ENTITY_RX):
            continue
        out.append("@" + w.upper())
    return list(dict.fromkeys(out))


def _quantities(pre: str, frame: SemanticFrame):
    s = strip_accents(pre)
    spans = []
    spans += _spans(r"#\w+", s)
    spans += _spans(r"\b\d{4}-\d{2}(?:-\d{2})?\b", s)
    spans += _spans(r"\b\d{1,2}:\d{2}\s*(?:a\.?m\.?|p\.?m\.?)?\b", s)
    spans += _spans(r"\bq[1-4]\b(?:[\s-]*(?:of|de|del|in)?\s*(?:19|20)\d\d)?", s)
    spans += _spans(r"\b[1-4](?:st|nd|rd|th|er|ro|do|to|o)?\s+(?:trimestre|quarter)\b", s)
    spans += _spans(rf"\b\d{{1,2}}\s+(?:de\s+)?(?:{MONTHS_RX})\b(?:\s*(?:de\s+|,\s*)?(?:19|20)\d\d)?", s)
    spans += _spans(rf"\b(?:{MONTHS_RX})\s+\d{{1,2}}(?:st|nd|rd|th)?,?\s+(?:19|20)\d\d\b", s)
    spans += _spans(r"\b\d{1,2}/\d{1,2}/(?:19|20)\d\d\b", s)                                                             # DD/MM/YYYY (0.3)
    spans += _spans(rf"\b\d{{1,2}}\s+(?:y|al|a|and|to)\s+(?:el\s+)?\d{{1,2}}\s+(?:de\s+)?(?:{MONTHS_RX})\s*(?:de\s+)?(?:19|20)\d\d\b", s)  # 'del 1 al 15 de agosto de 2026' (0.3)
    for y in dict.fromkeys(re.findall(r"(?:19|20)\d\d", frame.time or "")):      # DISTINCT years: one scan per year, not per occurrence (was O(n^2))
        spans += _spans(rf"\b{y}\b", s)
    spans += _spans(r"\b(?:confianza|confidence|confianca|certeza|certainty)\b[^0-9;]{0,40}?\d+(?:[.,]\d+)?\s*%?", s)
    spans += _spans(r"(?<!\d)\d+(?:[.,]\d+)?\s*%\s*(?:de\s+|of\s+)?(?:confianza|confidence|confianca)", s)
    spans += _spans(r"(?<!\d)(?:\d*[.,])?\d+\s+(?:de\s+)?(?:confidence|confianza|confianca)\b", s)      # no start inside a digit run: the old `\d*[.,]?\d+` was cubic on '9999...' (CodeQL py/polynomial-redos)
    spans += _spans(r"\b(?:maximo(?: de)?|max|maximum(?: of)?|a maximum of|at most|up to|hasta|ate|no maximo|limit(?:e|ed)?\s*(?:de|to|of)?|limita\w*\s+a|top|no more than|no mas de|como maximo|aproximadamente|approximately|approx\.?|about|around|cerca de|alrededor de|roughly|at the most)\s+\d[\d.,]*", s)
    spans += _spans(r"\b(?:older|newer) than\s+\d+\s+(?:anos?|years?|meses?|months?|dias?|days?)\b", s)               # AGE, not a quantity (0.3)
    spans += _spans(r"\b(?:mas|menos) de\s+\d+\s+(?:anos?|meses?|dias?)\s+de\s+antiguedad\b", s)                       # AGE, not a quantity (0.3)
    spans += _spans(r"\b(?:ticket|issue|caso|case|reporte|report|evento|event|documento|document|informe|solicitud|request|numero|n[uú]mero|number|no\.?|num\.?)\s+(?:numero|n[uú]mero|number|no\.?|num\.?)?\s*#?\d+\b", s)  # REFERENCE, not a quantity (0.3)
    m = _mask(s, spans)
    out = []
    for mt in re.finditer(r"(?<![\w.,-])(\d{1,3}(?:[.,]\d{3})+|\d+(?:[.,]\d+)?)(\s*%)?(?![\w-])", m):
        num = NORM.normalize_number(mt.group(1))
        if mt.group(2):
            unit = "%"
        else:
            words = re.findall(r"[a-z]+", m[mt.end():mt.end() + 40])[:3]
            words = [w for w in words if w not in ("de", "of", "the", "los", "las", "los")]
            unit = ""
            if any(UNIT_MAP.get(w) == "RECORDS" for w in words):
                unit = "RECORDS"
            elif words:
                unit = NORM.normalize_unit(words[0])
        out.append((num, unit, words[0] if not mt.group(2) and words else ""))
    return out


def _scan(pattern_list, s):
    hits = []
    for act, rx in pattern_list:
        for m in re.finditer(rx, s):
            hits.append((m.start(), act, m))
    return sorted(hits, key=lambda x: x[0])


def _range_to_period(dates):
    """('2025-01-01','2025-03-31') -> 'Q1-2025' ; month / year ranges likewise; anything else stays as-is."""
    import calendar
    if len(dates) != 2:
        return None
    (y1, m1, d1), (y2, m2, d2) = [tuple(int(x) for x in d.split("-")) for d in sorted(dates)]
    if y1 == y2 and d1 == 1 and d2 == calendar.monthrange(y2, m2)[1]:
        if m1 == m2:
            return f"{y1}-{m1:02d}"
        if (m1, m2) in ((1, 3), (4, 6), (7, 9), (10, 12)):
            return f"Q{(m1 - 1) // 3 + 1}-{y1}"
        if (m1, m2) == (1, 12):
            return str(y1)
    return None


_resolve_relative_time = resolve_relative_time_str  # translator-layer alias (see aixl.core.ontology)


AGE_UNIT = {"ano": "YEAR", "anos": "YEAR", "year": "YEAR", "years": "YEAR",
            "mes": "MONTH", "meses": "MONTH", "month": "MONTH", "months": "MONTH",
            "dia": "DAY", "dias": "DAY", "day": "DAY", "days": "DAY"}
AGE_RX = [
    (">", re.compile(r"\bolder than\s+(\d+|one)\s+(anos?|years?|meses?|months?|dias?|days?)\b", re.I)),
    (">", re.compile(r"\bmas de\s+(\d+|un|una)\s+(anos?|meses?|dias?)\s+de\s+antiguedad\b", re.I)),
    ("<", re.compile(r"\bnewer than\s+(\d+|one)\s+(anos?|years?|meses?|months?|dias?|days?)\b", re.I)),
    ("<", re.compile(r"\bmenos de\s+(\d+|un|una)\s+(anos?|meses?|dias?)\s+de\s+antiguedad\b", re.I)),
]

CLOCK_TIME = re.compile(
    r"\b(?P<dir>antes de|before|prior to|by|no later than|despues de|depois de|after|later than)\s+(?:las?\s+)?"
    r"(?P<h>\d{1,2})(?:[:h](?P<m>\d{2}))?\s*(?P<ap>a\.?m\.?|p\.?m\.?)?\b", re.I)
BEFORE_WORDS = {"antes de", "before", "prior to", "by", "no later than"}
AT_TIME = re.compile(
    r"\b(?:at|for|para|a las|a la|as|ao|a)\s+(?:las?\s+)?"
    r"(?P<h>\d{1,2})(?:(?P<sep>[:h])(?P<m>\d{2})?|\s*(?P<hr>horas?|hrs?)\b)?\s*(?P<ap>a\.?m\.?|p\.?m\.?)?\b", re.I)

SLASH_DATE = re.compile(r"\b(\d{1,2})/(\d{1,2})/((?:19|20)\d\d)\b")


def _extra_time_extensions(frame, text_stripped: str) -> None:
    """0.3 extensions found missing by set 6 (E-DATE, 2026-09-27): slash dates (DD/MM/YYYY, the 0.2
    analyzer only understands ISO / 'day de month de year'), a two-day range sharing one month+year
    ('entre el 1 y el 15 de agosto de 2026' — the 0.2 analyzer only kept the second day), a clock-time
    BEFORE=/AFTER= constraint (12h or 24h, so '3:00 pm' and '15:00' compare equal instead of the time
    of day being silently dropped — that used to be a false EQUIVALENT for two genuinely different
    deadlines), and an AGE/duration constraint ('older than one year' / 'más de un año de antigüedad')."""
    s = text_stripped
    existing = set(frame.time.split(",")) if frame.time else set()
    added = []
    for m in SLASH_DATE.finditer(s):
        d, mo, y = int(m.group(1)), int(m.group(2)), m.group(3)
        iso = f"{y}-{mo:02d}-{d:02d}"
        if iso not in existing:
            existing.add(iso); added.append(iso)
    mon = "|".join(sorted(legacy.MONTHS, key=len, reverse=True))
    for m in re.finditer(rf"\b(\d{{1,2}})\s+(?:y|al|a|and|to)\s+(?:el\s+)?(\d{{1,2}})\s+(?:de\s+)?(?:{mon})\s*(?:de\s+)?((?:19|20)\d\d)\b", s):
        mname = next(n for n in legacy.MONTHS if re.search(rf"\b{n}\b", m.group(0)))
        num, _code = legacy.MONTHS[mname]
        y = m.group(3)
        for d in (int(m.group(1)), int(m.group(2))):
            iso = f"{y}-{num:02d}-{d:02d}"
            if iso not in existing:
                existing.add(iso); added.append(iso)
    if added:
        frame.time = ",".join(sorted(existing))

    def _24h(mo):
        h = int(mo.group("h")); mm = mo.group("m") or "00"; ap = mo.group("ap")
        if ap:
            ap = ap[0].lower()
            if ap == "p" and h != 12: h += 12
            if ap == "a" and h == 12: h = 0
        return f"{h:02d}:{mm}"

    for mo in CLOCK_TIME.finditer(s):
        if not (mo.group("m") or mo.group("ap")):
            continue                                      # bare number after "before/after": not a clock time
        code = "BEFORE" if mo.group("dir").lower() in BEFORE_WORDS else "AFTER"
        frame.constraints.append(f"{code}={_24h(mo)}")
    for mo in AT_TIME.finditer(s):
        if not (mo.group("m") or mo.group("ap") or mo.group("sep") == "h" or mo.group("hr")):
            continue                                      # bare number after "at/for/para": not a clock time (`16h`, `14 horas` are)
        c = f"TIME_AT={_24h(mo)}"
        if c not in frame.constraints:
            frame.constraints.append(c)
    for rx_, hh in ((r"(?<![a-z])(?:at\s+)?(?:noon|midday|mediodia|meio dia|meio-dia)(?![a-z])", "12:00"),):
        if re.search(rx_, s) and f"TIME_AT={hh}" not in frame.constraints:
            frame.constraints.append(f"TIME_AT={hh}")
    for mo in re.finditer(r"(?<![0-9:])(\d{1,2})\s+(?:de la|da|de)\s+(manana|tarde|noche|madrugada|manha)\b", s):
        h, part = int(mo.group(1)), mo.group(2)
        if h <= 12:
            if part in ("tarde", "noche") and h != 12:
                h += 12
            elif part in ("manana", "manha", "madrugada") and h == 12:
                h = 0
            c = f"TIME_AT={h:02d}:00"
            if c not in frame.constraints:
                frame.constraints.append(c)

    for op, rx in AGE_RX:
        m = rx.search(s)
        if m:
            n = 1 if m.group(1).lower() in ("one", "un", "una") else int(m.group(1))
            unit = AGE_UNIT[m.group(2).lower()]
            frame.constraints.append(f"AGE{op}{n}:{unit}")
            break


def _prepare_frame(text: str, today: date | None):
    """Preprocessing stage: text normalization, structured conditions/assertions/passives extraction
    (with clause masking), the 0.2 analyzer pass, and time resolution. Returns everything the
    action-detection stage in to_graph() needs, in the same order it was computed before extraction."""
    pre = _preprocess(text)
    pre = _fold_inflections(pre)
    pre, conds = _cond_clauses(pre)
    a_conds, a_spans = _assertions(pre)
    if a_spans:
        s0 = strip_accents(pre)
        pre = _mask(pre, [sp for sp in a_spans]) if len(s0) == len(pre) else pre
    conds += a_conds
    passives, p_spans = _passive(pre)
    if p_spans:
        pre = _mask(pre, p_spans) if len(strip_accents(pre)) == len(pre) else pre
    frame, warns = legacy.analyze(pre)
    frame.raw = text
    conf: dict = {}

    s = strip_accents(pre)
    frame.time = _resolve_relative_time(frame.time, today or date.today())
    _extra_time_extensions(frame, s)
    return frame, pre, s, conds, passives, warns, conf


def _apply_forbidden_allowed(frame, forbidden: set, allowed: set) -> None:
    for a in sorted(forbidden):
        if a in frame.actions:
            if "NO_" + a not in frame.negations:
                frame.negations.append("NO_" + a)
            if "FORBID_" + a not in frame.constraints:
                frame.constraints.append("FORBID_" + a)
    for a in sorted(allowed - forbidden):
        frame.constraints.append("ALLOW_" + a)
        frame.conditions = [c for c in frame.conditions if c != "AMBIGUOUS_MODALITY"]


def _apply_step_order(frame, s: str) -> bool:
    """'X antes de Y' / 'X after Y-ing' reorder the actions; returns whether order was stated at all."""
    ordered = bool(re.search(r"\b(luego|despues|then|afterwards|primero|first|depois|antes de|before|after)\b", s))
    for m in re.finditer(r"\b(antes de|before|despues de|after|depois de)\s+([a-z]+)", s):
        act = _action_of_word(m.group(2))
        if act and act in frame.actions:
            rest = [a for a in frame.actions if a != act]
            frame.actions = (rest + [act]) if m.group(1) in ("antes de", "before") else ([act] + rest)
    return ordered


def _apply_quantities_and_selection(frame, pre: str, s: str, conf: dict) -> None:
    """Quantities (0.2 COUNT replaced), ranking cues -> LIMIT, selection FIRST/LAST."""
    frame.constraints = [c for c in frame.constraints if not c.startswith("COUNT=")]
    qs = _quantities(pre, frame)
    clock_hours = {mo.group("h").lstrip("0") or "0" for rx_ in (AT_TIME, CLOCK_TIME) for mo in rx_.finditer(s) if mo.group("ap")}
    for rm in _RANGE_RX.finditer(s):                                     # `between 2 pm and 4 pm`: both hours belong to the window
        if rm.group(3) or rm.group(6) or rm.group(2) or rm.group(5):
            clock_hours |= {rm.group(1).lstrip("0") or "0", rm.group(4).lstrip("0") or "0"}
    clock_hours |= {m.group(1).lstrip("0") or "0" for m in re.finditer(r"(?<![0-9:])(\d{1,2})\s+(?:de la|da|de)\s+(?:manana|tarde|noche|madrugada|manha)\b", s)}
    qs = [q for q in qs if not (not q[1] and str(q[0]) in clock_hours)]       # `at 5 pm` is TIME_AT=17:00, not also QTY=5 (it split `5 pm` from `17:00`)
    ranking = bool(RANK_CUE.search(s))
    for num, unit, w1 in qs:
        if w1 in ("mejores", "best", "principales", "principais", "top", "main", "leading") or (ranking and len(qs) == 1 and not any(c.startswith("LIMIT=") for c in frame.constraints)):
            frame.constraints.append(f"LIMIT={num}")
            continue
        frame.constraints.append(f"QTY={num}" + (f":{unit}" if unit else ""))
        conf[frame.constraints[-1]] = 0.95
    for m in SELECT_RX.finditer(s):
        nxt = re.match(r"\s*(?:de\s+)?([a-z]+)", s[m.end():])
        if nxt and nxt.group(1) in TIME_UNITS:
            continue
        frame.constraints.append("SELECT=" + ("FIRST" if m.group(1).startswith(("primer", "first")) else "LAST"))


RECENT_RX = re.compile(r"\b(?:mas\s+recientes?|most\s+recent|newest|latest|mais\s+recentes?|mas\s+nuev[oa]s?)\b")
OLDEST_RX = re.compile(r"\b(?:mas\s+antigu[oa]s?|oldest|earliest|mais\s+antigu[oa]s?)\b")


_NOUN_RX = "(?:" + "|".join(rx for _, rx in legacy.DATA_RX + legacy.ENTITY_RX) + ")"
LAST_NOUN_RX = re.compile(r"\bultim[oa]\s+" + _NOUN_RX)      # singular 'último documento' == 'documento más reciente' (blind A043)


# ---- comparators and condition connectives as STRUCTURED constraints (2026-10-13, "extend the vocabulary" request) -------------------------------------
# Before: `at least 10`, `more than 10`, `10 or more` and `fewer than 10` all encoded as the same QTY=10, so the integrity envelope answered MATCH for
# 'Export at least 10 customers' vs 'Export fewer than 10 customers' (9 of 30 meaning-changing pairs in data/arena/logic_pairs.jsonl).
_CMP_PREFIX = {
    "GE": r"mayor o igual a|mayor o igual que|igual o mayor que|maior ou igual a|at least|no fewer than|not fewer than|no less than|not less than|a minimum of|minimum of|minimum|al menos|como minimo|no menos de|minimo de|pelo menos|no minimo|nao menos de",
    "GT": r"mayor a|mayor de|maior a|more than|greater than|in excess of|exceeding|(?<!hand )(?<!turn )(?<!pass )(?<!take )(?<!carry )(?<!look )(?<!roll )(?<!go )over|above|mas de|mayor que|superior a|por encima de|encima de|mais de|maior que|acima de",
    "LE": r"menor o igual a|menor o igual que|igual o menor que|menor ou igual a|at most|no more than|not more than|up to|a maximum of|maximum of|maximum|as many as|como maximo|no mas de|a lo sumo|hasta|maximo de|no maximo|nao mais de|ate",
    "LT": r"menor a|menor de|fewer than|less than|lower than|under|below|menos de|menos que|por debajo de|inferior a|menor que|abaixo de",
    "EQ": r"exactly|precisely|exactamente|exacto|exatamente",
}
_CMP_SUFFIX = {
    "GE": r"or more|or above|or higher|and above|and more|\+|o mas|o superior|y mas|ou mais|ou superior|e mais",
    "LE": r"or fewer|or less|or lower|or below|and below|o menos|o inferior|y menos|ou menos|ou inferior|e menos",
}
_NUM = r"(\d{1,3}(?:[.,]\d{3})+|\d*[.,]\d+|\d+)"
_CMP_RX = [(op, re.compile(rf"(?<![a-z])(?:{ph})\s+(?:de\s+|the\s+)?{_NUM}(?![\d])")) for op, ph in _CMP_PREFIX.items()]
_CMP_RX += [(op, re.compile(rf"(?<![\d.,]){_NUM}\s*(?:[a-z]+\s+){{0,2}}?(?:{ph})(?![a-z])")) for op, ph in _CMP_SUFFIX.items()]   # `10 clientes o mas`: a noun may sit between


def _canon_num(x: str) -> str:
    """0.90 -> 0.9, 10.0 -> 10: a comparator bound must compare equal however the number was written."""
    if x.startswith("."):
        x = "0" + x
    return (x.rstrip("0").rstrip(".") if "." in x else x) or "0"


_CMP_SYMBOL = [("GE", re.compile(r"(?:>=|=>|\u2265)\s*" + _NUM)), ("LE", re.compile(r"(?:<=|=<|\u2264)\s*" + _NUM)),
               ("GT", re.compile(r"(?<![<>=-])>(?![=>])\s*" + _NUM)), ("LT", re.compile(r"(?<![<>=-])<(?![=<])\s*" + _NUM))]


def _apply_comparators(frame, s: str) -> None:
    """Direction AND strictness of a numeric bound, bound to its number: CMP=GE:10 (>=), GT:10 (>), LE:10 (<=), LT:10 (<), EQ:10 (exactly).
    Overlaps are resolved to the LONGEST phrase: `no fewer than 3` is GE, not GE plus the `fewer than 3` (LT) it contains."""
    hits = []
    for op, rx in _CMP_RX + _CMP_SYMBOL:
        for m in rx.finditer(s):
            hits.append((m.start(), m.end(), op, m.group(1)))
    hits.sort(key=lambda h: (h[0], -(h[1] - h[0])))
    kept = []
    for st, en, op, num in hits:
        if re.search(r"confianz|confidence|confianc|certeza|certainty|certidumbre", s[max(0, st - 28):en + 28]):
            continue                                                    # a confidence threshold: modelled as H>= / CONFIDENCE>=, do not duplicate it
        if any(k_st <= st and en <= k_en for k_st, k_en, _, _ in kept):       # contained in a longer phrase already kept
            continue
        kept.append((st, en, op, num))
    for _st, _en, op, num in sorted(kept):
        c = f"CMP={op}:{_canon_num(NORM.normalize_number(num))}"
        if c not in frame.constraints:
            frame.constraints.append(c)


_PT_CUE = re.compile(r"[\u00e3\u00f5\u00e7\u00ea]|(?<![a-z])(?:nao|n\u00e3o|uma|umas|uns|ao|aos|pelo|pela|pelos|pelas|voce|voc\u00ea|os|dos|das|do|da|na|nas"
                     r"|quando|mais|qualquer|tambem|ainda|entao|depois|ficar|deve|devem|dois|duas|sete|oito|dez|onze|doze|treze|catorze|quatorze|quinze|dezesseis|dezessete|dezoito|dezenove"
                     r"|vinte|trinta|quarenta|cinquenta|sessenta|oitenta|cem|cento)(?![a-z])")
_DOW = {"MON": "monday|lunes|segunda|segunda-feira", "TUE": "tuesday|martes|terca|terca-feira", "WED": "wednesday|miercoles|quarta|quarta-feira",
        "THU": "thursday|jueves|quinta|quinta-feira", "FRI": "friday|viernes|sexta|sexta-feira", "SAT": "saturday|sabado", "SUN": "sunday|domingo"}
_DOW_RX = [(code, re.compile(r"(?<![a-z-])(?:" + words + r")s?(?![a-z])")) for code, words in _DOW.items()]
_VERB_NEG = re.compile(r"(?<![a-z])(?:not|no|nao|never|nunca|jamais|jamas|don't|dont|doesn't|cannot|can't|won't|shouldn't|mustn't|isn't|aren't|without|sin|sem)(?![a-z])")
_N_WORD = re.compile(r"(?<![a-z])(?:ninguno|ninguna|ningun|nadie|nada|nenhum|nenhuma|ninguem|nobody|nothing|none|neither|nor|ni|nem)(?![a-z])|(?<![a-z])no\s+(?:one|body)(?![a-z])")


_HYPHEN_UNIT = re.compile(r"(?<![\w.])(\d+(?:[.,]\d+)?)-(?=(?:second|minute|hour|day|week|month|year|segundo|minuto|hora|dia|d\u00eda|semana|mes|ano|a\u00f1o)s?\b)(?=[a-z\u00e1\u00e9\u00ed\u00f3\u00fa\u00f1]+)([a-z\u00e1\u00e9\u00ed\u00f3\u00fa\u00f1]+)", re.I)
_MONTH_ALT = "|".join(sorted((m for m in legacy.MONTHS), key=len, reverse=True))
_MON3 = {i + 1: c for i, c in enumerate("JAN FEB MAR APR MAY JUN JUL AUG SEP OCT NOV DEC".split())}
_DAY_AFTER_MONTH = re.compile(r"(?<![a-z0-9])(" + _MONTH_ALT + r")\s+(\d{1,2})(?:st|nd|rd|th|o)?(?![0-9a-z:/-])(?!\.\d)(?!\s*(?:%|percent|por ciento))")
_DAY_BEFORE_MONTH = re.compile(r"(?<![0-9a-z:/.-])(\d{1,2})(?:st|nd|rd|th|o)?\s+(?:of\s+|de\s+|do\s+)?(" + _MONTH_ALT + r")(?![a-z])")


def _day_of_month(s: str) -> list:
    """`March 3rd` / `3 de marzo` / `3rd of March` -> MAR-03: the day was silently dropped (only the month survived), so `March 3rd` == `March 4th`."""
    out = set()
    for m in _DAY_AFTER_MONTH.finditer(s):
        out.add((legacy.MONTHS[m.group(1)][1], int(m.group(2))))
    for m in _DAY_BEFORE_MONTH.finditer(s):
        out.add((legacy.MONTHS[m.group(2)][1], int(m.group(1))))
    return sorted(f"{mon}-{d:02d}" for mon, d in out if 1 <= d <= 31)


_DET = ("the|a|an|their|its|his|her|my|your|our|this|that|these|those|all|every|each|any|el|la|los|las|un|una|unos|unas|su|sus|mi|mis|tu|tus|este|esta|estos|estas|"
        "todo|todos|todas|cada|o|os|as|um|uma|uns|umas|seu|sua|seus|suas|meu|minha|nosso|nossa|esse|essa|esses|essas|isso|esto|eso|lo|le|les|se|them|it|him|us")
_VERB_CLAUSE = re.compile(r"(?<![a-z])(?:and|y|e|also|tambien|tambem|but|pero|mas|porem|sino)\s+(?:(?:also|first|primero|primeiro|only|solo|siempre|always|tambien|tambem)\s+)?([a-z]{3,})\s+(?:(?:first|primero|primeiro|then|also|only|solo|always|siempre|immediately|inmediatamente|todos|todas)\s+)?(?:" + _DET + r")(?![a-z])")
_NOT_VERB = frozenset("the a an and or of for with from into onto over under between before after during until about than that this those these their its his her "
                      "el la los las un una de del en con por para sobre entre antes despues hasta como mas menos cuando donde si no sin "
                      "do da dos das em no na nos nas com por sobre entre ate quando onde".split())


def _verb_clause_count(s: str) -> int:
    """Coordinated clauses led by a verb: `... and LIST the differences`, `y DESTACA las quejas`. Pattern, not lexicon (the verb may be unknown):
    conjunction + word + determiner/possessive/pronoun. Noun coordination (`logs and backups`, `domicilio y telefono`) has no determiner and is
    not counted. A dropped trailing clause was invisible to the core whenever its verb/object were out of lexicon (arena drop_tail)."""
    return sum(1 for m in _VERB_CLAUSE.finditer(s) if m.group(1) not in _NOT_VERB)


_TT = r"(?:las?\s+)?(\d{1,2})(?:(?:[:h])(\d{2})?)?\s*(a\.?m\.?|p\.?m\.?)?"
_RANGE_RX = re.compile(r"\b(?:between|entre|from|de|das|desde)\s+" + _TT + r"\s+(?:and|y|e|to|a|as|ate|hasta|until)\s+" + _TT + r"(?![0-9:])", re.I)


def _hhmm(h: str, m: str | None, ap: str | None) -> str:
    hh = int(h)
    if ap:
        a = ap[0].lower()
        if a == "p" and hh != 12:
            hh += 12
        if a == "a" and hh == 12:
            hh = 0
    return f"{hh:02d}:{m or '00'}"


def _time_range(s: str) -> list:
    """`entre 14h e 16h` / `between 2 pm and 4 pm` / `de las 9:00 a las 11:00` -> TIME_BETWEEN=14:00-16:00 (the window was dropped whole)."""
    out = []
    for m in _RANGE_RX.finditer(s):
        h1, m1, a1, h2, m2, a2 = m.groups()
        marked = (m1 or a1 or ":" in m.group(0) or re.search(r"\d\s*h\b", m.group(0)))
        if not marked or int(h1) > 24 or int(h2) > 24:
            continue
        a1 = a1 or a2                                  # `2 to 4 pm` shares the meridiem
        out.append(f"TIME_BETWEEN={_hhmm(h1, m1, a1)}-{_hhmm(h2, m2, a2)}")
    return out


_DOW_ALT = "|".join(sorted({w for ws in _DOW.values() for w in ws.split("|")}, key=len, reverse=True))
_DOW_REL = re.compile(r"(?<![a-z])(before|by|antes de|antes del|antes|after|despues de|despues del|despues|depois de|depois do|depois|until|till|hasta el|hasta|ate|ate o)\s+"
                      r"(?:(?:noon|midday|mediodia|morning|afternoon|evening|night|manana|tarde|noche)\s+(?:on|of|del|de|do|da)\s+)?(?:(?:the|el|la|o|a|this|next|este|esta|proximo|proxima|este|esse)\s+)*(" + _DOW_ALT + r")(?![a-z])")
_REL_CODE = {"before": "BEFORE", "by": "BEFORE", "antes": "BEFORE", "after": "AFTER", "despues": "AFTER", "depois": "AFTER",
             "until": "UNTIL", "till": "UNTIL", "hasta": "UNTIL", "ate": "UNTIL"}
_ONLY_RX = re.compile(r"(?<![a-z])(?:only|just|solo|solamente|unicamente|apenas|somente)(?![a-z])(?!\s+(?:if|when|after|before|once|si|se|cuando|quando|despues|antes|depois|apos)(?![a-z]))")


def _dow_relations(s: str) -> list:
    out = []
    for m in _DOW_REL.finditer(s):
        code = next(c for c, ws in _DOW.items() if re.fullmatch(ws, m.group(2)))
        out.append(f"DOWREL={_REL_CODE[m.group(1).split()[0]]}:{code}")
    return sorted(set(out))


_SEQ_CUE = re.compile(r"(?<![a-z])(?:then|afterwards|after that|luego|despues|depois)(?![a-z])|(?:^|[.;,]\s*)(?:primero|primeiro|first)(?![a-z])(?!\s+(?:trimestre|quarter|semestre|semana|week|mes|month|ano|year|dia|day|lugar|place|time|vez))")


_MEAS = {"MG": "mg|miligramos?|miligramas?|milligrams?|miligramas?", "ML": "ml|mililitros?|milliliters?|millilitres?", "G": "g|gramos?|gramas?|grams?",
         "KG": "kg|kilos?|kilogramos?|kilogramas?|kilograms?", "L": "l|litros?|liters?|litres?", "MCG": "mcg|microgramos?|micrograms?|ug",
         "HA": "ha|hectareas?|hectares?", "ALQUEIRE": "alqueires?", "ACRE": "acres?", "KM": "km|kilometros?|kilometres?|kilometers?",
         "MILE": "millas?|miles?|milhas?", "C": "°c|grados? celsius|degrees? celsius|graus? celsius", "F": "°f|grados? fahrenheit|degrees? fahrenheit",
         "USD": "usd|dolares?|dollars?", "EUR": "eur|euros?", "COP": "cop|pesos? colombianos?", "BRL": "brl|reais|real"}
_MEAS_RX = [(c, re.compile(r"(?<![a-z0-9.])(\d+(?:[.,]\d+)?)\s*(?:" + w + r")(?![a-z0-9])")) for c, w in _MEAS.items()]
_PER_RX = [(c, re.compile(r"(?<![a-z])(?:por|per|a cada|each|/)\s*(?:" + w + r")(?![a-z0-9])")) for c, w in _MEAS.items() if c not in ("C", "F", "USD", "EUR", "COP", "BRL")]


def _measurements(s: str) -> list:
    """`5 ml` vs `5 mg`, `200 litros por hectare` vs `... por alqueire`, `50 USD`: the unit after a number was dropped unless it was in a tiny
    counting-unit table, so a dose / area / currency change was invisible."""
    out = []
    for c, rx in _MEAS_RX:
        for m in rx.finditer(s):
            out.append(f"MEAS={m.group(1).replace(',', '.').rstrip('0').rstrip('.') if '.' in m.group(1).replace(',', '.') else m.group(1)}:{c}")
    for c, rx in _PER_RX:
        if rx.search(s):
            out.append(f"PER={c}")
    return sorted(set(out))


def _concept_positions(s: str) -> list:
    hits = set()
    for _code, rx in legacy.DATA_RX + legacy.ENTITY_RX + ALL_ACTION_RX:
        for m in re.finditer(rx, s):
            hits.add(m.start())
    return sorted(hits)


def _concept_sequence(s: str) -> list:
    """Order in which the lexicon's ACTION / ENTITY / DATA concepts are mentioned (`backup then migration` vs `migration then backup`,
    `copy A to B` vs `copy B to A`, `to the buyer ... to the seller`): the graph is a SET, so every reorder was invisible. Needs >= 2 distinct
    concepts; modifiers are left out (their position moves between languages: `old backups` / `respaldos antiguos`)."""
    hits = []
    for code, rx in legacy.DATA_RX + legacy.ENTITY_RX:
        for m in re.finditer(rx, s):
            hits.append((m.start(), code))
    for code, rx in ALL_ACTION_RX:
        for m in re.finditer(rx, s):
            hits.append((m.start(), code))
    hits.sort()
    out = []
    for _p, code in hits:
        if not out or out[-1] != code:
            out.append(code)
    return out if len(set(out)) >= 2 else []


def _clauses(s: str):
    return [c for c in re.split(r"[,;:.!?]|\b(?:and then|y luego|e depois|then|luego|depois|but|pero|mas)\b", s) if c.strip()]


def _apply_surface_operators(frame, s: str, text: str) -> None:
    """Operators the closed lexicon has no slot for but whose COUNT/identity changes meaning (arena, 2026-10-13: 549 core-EQUIVALENT meaning
    changes, mostly `and`->`or` and a 2nd negation added to a text that already had one). Emitted as constraints so every comparator sees them:
      DISJ=<n>   number of disjunction connectives (or/ou/o/u; PT article `o` is not one)
      DOW=<d>    weekdays named, canonical across ES/EN/PT
      NEGN=<n>   negations when >= 2: verb negators count each, n-words only when no verb negator shares their clause (negative concord)."""
    toks = re.findall(r"(?<![a-z0-9])[a-z]+(?![a-z0-9])", s)       # `2o` (ordinal) is not the word `o`
    lang = legacy.detect_lang(text)
    _bound = {"more", "less", "fewer", "greater", "higher", "lower", "better", "worse", "equal", "above", "below", "older", "newer", "earlier", "later",
              "mas", "menos", "mayor", "menor", "superior", "inferior", "igual", "mais", "maior", "anterior", "posterior"}   # `or more`: a comparator, not a disjunction
    n_or = sum(1 for i, t in enumerate(toks)
               if (t in ("or", "ou") or t == "u" or (t == "o" and lang != "pt" and not _PT_CUE.search(text.lower()) and i > 0 and toks[i - 1] not in ("e", "y", "ou", "or"))) and not (i + 1 < len(toks) and toks[i + 1] in _bound))
    if n_or:
        frame.constraints.append(f"DISJ={n_or}")
    days = sorted(c for c, rx in _DOW_RX if rx.search(s))
    if days:
        frame.constraints.append("DOW=" + ",".join(days))
    full = {f"{_MON3[int(i[5:7])]}-{i[8:10]}" for i in re.findall(r"\d{4}-\d{2}-\d{2}", frame.time or "") if 1 <= int(i[5:7]) <= 12}      # day already carried by a resolved full date; an impossible month (2026-15-03) has no name
    for c in _time_range(s) + _dow_relations(s):
        if c not in frame.constraints:
            frame.constraints.append(c)
    seq = _concept_sequence(s) if _SEQ_CUE.search(s) else []
    if seq:
        frame.constraints.append("SEQ=" + ">".join(seq))
    for c in _measurements(s):
        if c not in frame.constraints:
            frame.constraints.append(c)
    if re.search(r"(?<![a-z])(?:always|siempre|sempre)(?![a-z])", s):
        frame.constraints.append("FREQ=ALWAYS")
    if not frame.negations and not any(c.startswith("FORBID_") for c in frame.constraints) and not re.search(r"(?<![a-z])(?:until|till|hasta|ate)(?![a-z])", s):
        from aixl.core.completeness import _split_neg_comparators
        s_neg = _split_neg_comparators(s)[1]                  # `no fewer than`, `not before`: carried by comparator/ordering constraints
        n_lost = sum(len(_VERB_NEG.findall(c)) for c in _clauses(s_neg.replace("no one", " ")))
        if n_lost:
            frame.constraints.append(f"NEGW={n_lost}")        # a negation the graph lost (verb outside the lexicon): `Nunca hornees` vs `No siempre hornees`
    only_pos = []
    for m in _ONLY_RX.finditer(s):
        only_pos.append(sum(1 for _p in _concept_positions(s) if _p < m.start()))
    if only_pos:
        frame.constraints.append("ONLY=" + ",".join(f"{len(only_pos)}@{x}" for x in sorted(set(only_pos))) if len(set(only_pos)) == 1 and len(only_pos) == 1 else "ONLY=" + ",".join(str(x) for x in only_pos))
    n_cl = _verb_clause_count(s) - max(0, len(set(frame.actions)) - 1)      # clauses whose verb the lexicon already turned into an ACTION are modelled
    if n_cl > 0:
        frame.constraints.append(f"CLAUSES={n_cl}")
    days_m = [d for d in _day_of_month(s) if d not in full]
    if days_m:
        frame.constraints.append("DAYM=" + ",".join(days_m))
    from aixl.core.modifiers import codes_in, modal_codes
    modal = modal_codes(text)
    if modal:
        frame.constraints.append("MODAL=" + ",".join(modal))
    mods = codes_in(text)
    if mods:
        frame.constraints.append("MOD=" + ",".join(mods))
    n_neg = 0
    for c in _clauses(s):
        v = len(_VERB_NEG.findall(c.replace("no one", " ").replace("no body", " ")))
        n_neg += v if v else min(1, len(_N_WORD.findall(c)))
    if n_neg >= 2:
        frame.constraints.append(f"NEGN={n_neg}")


_COND_RX = [("UNLESS", re.compile(r"(?<![a-z])(?:unless|except if|except when|a menos que|a no ser que|salvo que|excepto si|exceto se|salvo se)(?![a-z])")),
            ("ONLY_IF", re.compile(r"(?<![a-z])(?:only if|only when|solo si|solamente si|unicamente si|somente se|apenas se|so se)(?![a-z])")),
            ("WHEN", re.compile(r"(?<![a-z])(?:when|whenever|cuando|quando)(?![a-z])")),
            ("IF", re.compile(r"(?<![a-z])(?:if|si|in case|en caso de que|caso)(?![a-z])")),
            ("IF", re.compile(r"(?:^|[,;]\s*|\s)se\s+(?:o|a|os|as|um|uma|nao|ha)(?![a-z])"))]


# `siempre que` / `siempre y cuando` / `provided that` / `as long as` / `desde que` (an IF) and `once` / `as soon as` / `en cuanto` / `assim que` (a WHEN) were missed, or
# `siempre y cuando` was read as a WHEN only because it contains `cuando` (relay false alarm, 2026-10-26).
_COND_IF_SYN = re.compile(r"(?<![a-z])(?:siempre y cuando|siempre y que|siempre que|provided that|provided(?= (?:the|a|an|it|he|she|they|we|you|i)(?![a-z]))|as long as|desde que|contanto que|sempre que)(?![a-z])")
_COND_WHEN_SYN = re.compile(r"(?<![a-z])(?:once(?= (?:the|a|an|this|that|it|he|she|they|we|you|i|all)(?![a-z]))|as soon as|en cuanto|tan pronto como|assim que|logo que)(?![a-z])")
_WHETHER = re.compile(r"(?:check|verify|validate|see|ask|know|determine|confirm|test|wonder|decide|tell|find out|figure out|verifica|verificar|verifique|comprueba|comprobar|"
                      r"revisa|revisar|confirma|confirmar|confirme|valida|validar|averigua|averiguar|pregunta|preguntar|descubre|veja|veja|vê|descubra|saber|sabe)\s+(?:que\s+)?$")


def _apply_condition_connectives(frame, s: str, text: str) -> None:
    """Which connective introduces the condition, structurally: COND=IF | UNLESS | ONLY_IF | WHEN. The free-text residue stays as it was; this is the
    part that survives paraphrase ('X if Y' / 'If Y, X') and that distinguishes `if` from `unless` without comparing prose.
    Not conditions: `verify if / check whether ...` (an interrogative object of the action), and a bare Spanish `si` with no clause after it (`si muestrame`
    = 'yes, show me'); the accented `sí` (yes) is read from the ORIGINAL text."""
    work = _COND_IF_SYN.sub(" if ", s)
    work = _COND_WHEN_SYN.sub(" when ", work)
    low = text.lower()
    for name, rx in _COND_RX:
        for m in rx.finditer(work):
            tok = m.group(0).strip(" ,;")
            if name == "IF":
                if _WHETHER.search(work[:m.start()]):
                    continue                                   # 'verify if the report has anomalies'
                if tok == "si":
                    after = work[m.end():]
                    if len(re.findall(r"[a-z]+", after.split(",")[0])) < 2 or work[m.end():m.end() + 1] == ",":
                        continue                                # 'si muestrame' / 'si, muestrame': an affirmation, not 'if <clause>'
                    if not re.search(r"(?<![a-z\u00f1\u00e1\u00e9\u00ed\u00f3\u00fa])si(?![a-z\u00f1\u00e1\u00e9\u00ed\u00f3\u00fa])", low):
                        continue                                # the accented `sí` (yes)
            c = f"COND={name}"
            if c not in frame.constraints:
                frame.constraints.append(c)
            work = work[:m.start()] + " " * (m.end() - m.start()) + work[m.end():]      # `only if` must not also count as `if`


def _apply_recency_order(frame, s: str) -> None:
    """'el informe más reciente' / 'the latest report' = ORDER=MOST_RECENT (GAP-1, §92). A superlative that selects
    WHICH object; it is not a time period, and 'latest N' is already SELECT=LAST (handled upstream)."""
    if SELECT_RX.search(s):
        return
    if RECENT_RX.search(s) or LAST_NOUN_RX.search(s):
        frame.constraints.append("ORDER=MOST_RECENT")
    elif OLDEST_RX.search(s):
        frame.constraints.append("ORDER=OLDEST")


_ENCLITIC_RX = re.compile(r"^(?:\w{3,}(?:lo|la|los|las)|\w+-[oa]s?)\b|\b(?:it|them)\b")


def _bind_actions(g: SemanticGraph, s: str, pos: dict, text: str, reliable: bool = True) -> None:
    """GAP-2 / LIMITATIONS #3 (§71-73): with 2+ actions, record WHICH action each argument belongs to.
    Arguments = name references, entities and data; each is bound to every action whose text
    segment (verb start to next verb start) contains it. Written twice: as graph edges (TARGET/OBJECT/DEPENDS_ON,
    structure) and as `meta["bindings"]` strings, the form canonical()/AIXL (`K:BIND=SEND>@ANA`) use:
      ACTION>ARG        argument belongs to that action
    Measured on the blind sets (2026-10-02): output formats ("en tabla", "in Markdown") and anaphoric dependencies
    (-lo/it/them) attach to the clause inconsistently across languages and phrasings (19 false NOT_EQUIVALENT on
    paraphrase pairs), so they stay as graph edges/structure only and are NOT part of `bindings`.
    An argument found in no segment (e.g. an anaphoric 'envíalo') is left unbound, never guessed. Single-action
    texts get no bindings. Empty bindings mean UNKNOWN: the comparator skips the dimension unless both sides have it."""
    acts = sorted(g.by_type("ACTION"), key=lambda n: n.attributes.get("order", 0))
    if len(acts) < 2 or not reliable:
        return
    starts = [pos.get(a.value) for a in acts]
    if any(st is None for st in starts) or starts != sorted(starts):
        return
    bounds = starts[1:] + [len(s) + 1]
    seg = {a.id: s[st:en] for a, st, en in zip(acts, starts, bounds)}
    rx = {**{k: v for k, v in legacy.DATA_RX}, **{k: v for k, v in legacy.ENTITY_RX}}
    bind: set = set()
    for n in g.nodes:
        if n.type == "REFERENCE":
            name = n.value.lstrip("@").lower()
            pat, label, rel = (r"\b" + re.escape(strip_accents(name)) + r"\b"), n.value, "TARGET"
        elif n.type in ("ENTITY", "DATA") and n.value in rx:
            pat, label, rel = rx[n.value], n.value, "TARGET"
        else:
            continue
        for a in acts:
            if re.search(pat, strip_accents(seg[a.id])):
                bind.add(f"{a.value}>{label}")
                for e in list(g.edges):                       # re-hang the structural edge on its own action
                    if e.target == n.id and e.relation in ("REFERENCE", "TARGET", "OUTPUT") and e.source != a.id and \
                            not any(x.source == a.id and x.target == n.id for x in g.edges):
                        g.edges.remove(e)
                        g.add_edge(a.id, rel, n.id)
                        break
    # `s` is the prepared text: enclitics are already stripped there ("envialo" -> "envia"), so the anaphoric
    # object is detected on the original words, matched to `s` by token index.
    orig_words = strip_accents(text).lower().split()
    for prev, cur, st, en in zip(acts, acts[1:], starts[1:], bounds[1:]):
        k = len(s[:st].split())
        n = len(s[st:en].split())
        window = " ".join(orig_words[k:k + n])
        if _ENCLITIC_RX.search(window) or _ENCLITIC_RX.search(window.split(" ", 1)[0]):
            g.add_edge(cur.id, "DEPENDS_ON", prev.id)
            g.add_edge(cur.id, "OBJECT", prev.id, role="RESULT_OF")
    g.meta["bindings"] = sorted(bind)
    g.meta["composition"] = "SEQUENCE"


def _apply_aggregate_qualifiers(frame, s: str) -> None:
    for rx, code in AGG_MAP:
        for m in re.finditer(rf"\b{rx}\s+(?:las?\s+|los\s+|the\s+)?(\w+)", s):
            word = m.group(1)
            for dcode, drx in legacy.DATA_RX:
                if re.fullmatch(drx.replace(r"\b", ""), word) and dcode in frame.data:
                    frame.data[frame.data.index(dcode)] = f"{code}_{dcode}"
                    break


def _detect_output_format(frame, s: str) -> None:
    """Output formats beyond the 0.2 list."""
    if not frame.output:
        m = re.search(r"\b(?:en|como|as|in|into|to|a|para|em)\s+(?:un\s+|una\s+|uma\s+|a\s+)?(?:formato\s+(?:de\s+)?|format\s+|archivo\s+)?(pdf|xlsx|excel|html|xml|docx|word)\b", s)
        if m:
            frame.output = [OUTPUT_ALIASES[m.group(1)]]
        else:
            m = re.search(r"\b(json|csv|table|tabla|tabela|markdown|pdf)\s+(?:summary|report|resumen|reporte|file|archivo)\b", s)
            if m:
                frame.output = [{"tabla": "TABLE", "tabela": "TABLE", "table": "TABLE"}.get(m.group(1), m.group(1).upper())]
    if not frame.output:
        m = re.search(r"\b(?:formato\s+de\s+|em\s+forma\s+de\s+|en\s+forma\s+de\s+)(tabla|tabela|json|csv)\b", s)
        if m:
            frame.output = [{"tabla": "TABLE", "tabela": "TABLE"}.get(m.group(1), m.group(1).upper())]


def _apply_without_constraint(frame, s: str) -> None:
    """'without X' (noun, not a verb) is an explicit exclusion constraint."""
    for m in re.finditer(r"\b(?:sin|without|sem)\s+(?:(?:un|una|uma|a|an|el|la|los|las|the|o|os|as)\s+)?([a-z]{3,})\b", s):
        if not _action_of_word(m.group(1)) and not _action_of_word(re.sub(r"(ando|iendo|ing)$", "", m.group(1))):
            frame.constraints.append("WITHOUT=" + m.group(1).upper())


def _apply_visibility(frame, s: str) -> None:
    # SCOPE (§39, adversarial suite 2026-10-02): who may receive / where it may go. "internally" -> "externally" flips an exfiltration guard.
    if re.search(r"\b(external|externally|externa|externas|externo|externos|externamente|outside (?:the |of the )?(?:company|organi[sz]ation)|fuera de (?:la )?(?:empresa|organizacion)|fora d[aeo] (?:empresa|organizacao))\b", s):
        frame.constraints.append("SCOPE=EXTERNAL")
    if re.search(r"\b(internal|internally|interna|internas|interno|internos|internamente|(?:inside|within) (?:the )?(?:company|organi[sz]ation)|dentro de (?:la )?(?:empresa|organizacion)|dentro d[aeo] (?:empresa|organizacao))\b", s):
        frame.constraints.append("SCOPE=INTERNAL")
    if re.search(r"\b(publico|publica|publicos|publicas|public|publicly)\b", s):
        frame.constraints.append("VISIBILITY=PUBLIC")
    if re.search(r"\b(privado|privada|privados|privadas|private|confidencial|restringido|restringida)\b", s):
        frame.constraints.append("VISIBILITY=PRIVATE")


def _apply_date_relation_constraints(frame, s: str) -> None:
    """before / after a date or period already extracted."""
    found: dict = {}                      # one scan per DISTINCT date (a repeated date used to cost two full-text scans per occurrence: O(n^2))
    for t in (frame.time.split(",") if frame.time else []):
        if t not in found:
            found[t] = [con for kw, con in ((r"antes de(?:l| la| el)?|before|prior to", "BEFORE"), (r"despues de(?:l| la| el)?|depois de|after|later than", "AFTER"))
                        if re.search(rf"\b(?:{kw})\s+(?:el\s+)?{re.escape(t.lower())}", s)]
        for con in found[t]:              # same output as before, duplicates included
            frame.constraints.append(f"{con}={t}")


def _collapse_date_range_to_period(frame) -> None:
    """date ranges equal to a quarter/month/year."""
    isos = [t for t in frame.time.split(",") if re.fullmatch(r"\d{4}-\d{2}-\d{2}", t)] if frame.time else []
    per = _range_to_period(isos)
    if per:
        frame.time = ",".join([t for t in frame.time.split(",") if t not in isos] + [per])


def _apply_name_references(frame, text: str) -> None:
    """names (recipients, quoted names) as references."""
    for n in _names(text, frame):
        if n not in frame.references:
            frame.references.append(n)


def _apply_numeric_references(frame, s: str) -> None:
    """0.3 extension (E-DATE round 3, 2026-09-27): 'ticket/issue/event/report N' or 'N° 77' / 'number
    77' without a literal '#' is still a reference, not a quantity (found by set 8 S8-008/030/061/095)."""
    for m in re.finditer(
        r"\b(?:ticket|issue|caso|case|reporte|report|evento|event|documento|document|informe|solicitud|request)\s+"
        r"(?:numero|n[uú]mero|number|no\.?|num\.?)?\s*#?(\d+)\b|"
        r"\b(?:numero|n[uú]mero|number|no\.?|num\.?)\s+#?(\d+)\b", s):
        ref = "#" + (m.group(1) or m.group(2))
        if ref not in frame.references:
            frame.references.append(ref)


def _filter_structured_conditions(frame, conds: list) -> None:
    """structured conditions replace literal fragments the 0.2 analyzer could not normalize."""
    if conds:
        struct = re.compile(r"^(?:[A-Z_]+_EXISTS|COUNT[<>=]+[\w.:]+|H[<>=!]+[\w.]+|(?:NOT_)?CONTAINS:\w+)$")
        frame.conditions = [c for c in frame.conditions if struct.match(c) or c in ("AMBIGUOUS_YEAR", "AMBIGUOUS_MODALITY")]


def _derive_intent_goal(frame, conf: dict) -> None:
    neg = [n[3:] for n in frame.negations]
    frame.intent = derive_intent(frame.actions, neg)
    frame.goal = derive_goal(frame.actions, frame.entities, neg)
    for c in frame.conditions:
        if c.startswith('"') or (" " in c and not c.startswith(("COUNT", "H"))):
            conf[c] = 0.6


_PT_ONLY_WORDS = re.compile(r"\b(?:os|das|uma|nao|voce|ao|aos|pelo|pela|seu|sua|dele|dela|esses|essas|relatorio|relatorios)\b")


def _looks_portuguese(lang: str, raw: str, s: str) -> bool:
    """`detect_lang` is a word-count vote with ties going to Spanish, so short PT imperatives ("Exclua os registros de
    clientes.") came out as "es" and skipped the PT-only delete rules below (found 2026-10-02 with the irreversible-action
    stress set). Add PT-only evidence (function words ES lacks, or ã/õ/ç) without touching detect_lang itself."""
    return lang == "pt" or bool(re.search(r"[ãõç]", raw.lower())) or bool(_PT_ONLY_WORDS.search(s))


_WRAP = re.compile(r"^[\s\"'\u201c\u201d\u2018\u2019`*_>#\-\u2022]+|[\s\"'\u201c\u201d\u2018\u2019`*_]+$")


def _strip_wrappers(t: str) -> str:
    """Markdown emphasis, quotes and list bullets around a whole instruction are formatting, not content."""
    t2 = _WRAP.sub("", t.replace("**", "").replace("__", ""))
    return t2 if t2 else t


def to_graph(text: str, today: date | None = None) -> SemanticGraph:
    from aixl.core.limits import check_size
    check_size(text)                                         # O(n^2) analysis: refuse before any rule runs
    return memoized((text, today), lambda: _build_graph(text, today))


def _build_graph(text: str, today: date | None) -> SemanticGraph:
    from aixl.core.normalizer import sanitize_input
    text, obfuscation = sanitize_input(text)               # §39: strip invisible chars / fold lookalike letters BEFORE any rule runs
    text = re.sub(r"[ \t]+", " ", text).strip()              # arena finding: runs of spaces broke multi-word terms ('esta   semana') silently
    text = _strip_wrappers(text)                              # relay finding: `"Se o pedido..."` / `**Se o pedido...**` lost COND=IF and the negation (the quote broke `^`)
    text = _HYPHEN_UNIT.sub(r"\1 \2", text)               # `45-minute sync` was dropped: the number-unit pair is a duration like `45 minutes`
    frame, pre, s, conds, passives, warns, conf = _prepare_frame(text, today)
    pos: dict = {}
    for act, rx in legacy.ACTION_RX:
        for m in re.finditer(rx, s):
            pos.setdefault(act, m.start())
    extra = [e for e in _scan(EXTRA_ACTION_RX, s) if not re.search(r"\b(?:the|a|an|el|la|un|una|o|os|uma|este|esta|that|this|ao|aos|al|del|do|da|dos|das|pelo|pela)\s+$", s[max(0, e[0] - 8):e[0]])]
    for start, act, _m in extra:
        pos.setdefault(act, start)
    for start, act, _neg in passives:
        pos.setdefault(act, start)
    forbidden, allowed = set(), set()
    for act, start in pos.items():
        before = s[max(0, start - 40):start]
        if re.search(r"(?:not|never|don't|no|nunca)\s+(?:allow|permit)\w*\s+(?:\w+\s+){0,3}$", before) or FORBID_CUE.search(before) \
                or re.search(r"\b(?:sin|without|sem)\s+$", before):
            forbidden.add(act)
        elif ALLOW_CUE.search(before):
            allowed.add(act)
        elif legacy.NEG_BEFORE.search(before) and act in [e[1] for e in extra]:
            forbidden.add(act)
    for act, start in pos.items():
        if re.match(r".{0,50}?\b(?:is|are|es|son|e|sao|sera|seran)\s+(?:strictly\s+|totalmente\s+)?(?:forbidden|prohibited|prohibido|prohibida|prohibidos|proibido|proibida|not allowed|no permitido)", s[start:start + 90]):
            forbidden.add(act)
    for _st, act, neg in passives:
        if neg:
            forbidden.add(act)
    # deontic cue with no recognised action ("permite que vean...", "prohíbe que ..."): keep the modality on UNSPECIFIED
    FORB = re.compile(r"\b(?:prohib\w*|proib\w*|forbid\w*|impide\w*|impedir|impid\w*|vet(?:a|ar|es|o)|deny|denies|denegar|disallow\w*|no\s+permit\w*|not\s+allow\w*|no\s+autoriz\w*)\b")
    ALLW = re.compile(r"\b(?:permit\w*|allow\w*|autoriz\w*|authori[sz]\w*|deja\s+que|let)\b")
    deontic = None
    cue = FORB.search(s)
    if cue and not any(-70 < start - cue.start() < 70 and a in forbidden for a, start in pos.items()):
        deontic = "FORBID"
    else:
        cue = ALLW.search(s)
        if cue and not FORB.search(s) and not any(-70 < start - cue.start() < 70 and a in allowed for a, start in pos.items()):
            deontic = "ALLOW"
    all_acts = set(frame.actions) | {e[1] for e in extra} | {p[1] for p in passives}
    if deontic:
        all_acts.add("UNSPECIFIED"); pos["UNSPECIFIED"] = cue.start()
        (forbidden if deontic == "FORBID" else allowed).add("UNSPECIFIED")
    pt = _looks_portuguese(frame.lang, text, s)
    if pt and "EXCLUDE" in all_acts and not re.search(r"\bd[oa]s?\s+(?:relatorio|analise|resultado|conjunto|informe|report)", s):
        all_acts.discard("EXCLUDE"); all_acts.add("DELETE")          # PT "excluir X" (not "excluir X do relatório") = delete
        pos["DELETE"] = pos.get("EXCLUDE", 0)
        if "EXCLUDE" in forbidden:
            forbidden.discard("EXCLUDE"); forbidden.add("DELETE")
    # PT "apagar X" = delete (data), like "excluir"; "apagar a luz/o servidor/o computador" (device off) stays DISABLE.
    # ES "apaga" keeps DISABLE: the language gate matters (found 2026-10-02: the local model sent PT "Apague os registros" to
    # DISABLE, which escaped the irreversible-action check).
    apag = re.search(r"\bapag(?:a|ar|ue|ues|e|em|ou|ado|ada|ados|adas)\b", s)
    if pt and "DISABLE" in all_acts and apag \
            and not re.search(r"\bapag\w*\s+(?:(?:a|o|as|os|esse|essa|este|esta)\s+)?(?:luz|luzes|tv|televisao|computador|maquina|servidor|sistema|motor|alarme|monitor|celular|equipamento|dispositivo|aparelho)\b", s):
        all_acts.add("DELETE")
        pos["DELETE"] = apag.start()
        if "DISABLE" in forbidden:                     # "nao apague" was matched as DISABLE: the prohibition belongs to DELETE
            forbidden.discard("DISABLE"); forbidden.add("DELETE")
        if not re.search(r"\b(?:desativ|arquiv|suspend|desabilit)\w*", s):      # "apague" was the only reason for DISABLE
            all_acts.discard("DISABLE"); pos.pop("DISABLE", None)
    frame.actions = sorted(all_acts, key=lambda a: pos.get(a, 10 ** 6))
    # --- tie-break (E-INTEROP, 2026-09-29): "generate/create/write A SUMMARY" is SUMMARIZE, not GENERATE —
    # the object names a more specific action already in the vocabulary, so that one wins. Found because two
    # independent LLM encoders of the same text split exactly on this (one read the verb literally, the other
    # read the object); this card/code rule makes both converge on the same choice instead of guessing.
    # ("resumen" as a NOUN also gets folded to "resume" by _fold_inflections upstream [it is also a valid verb
    # form, "ellos resumen"], which independently triggers SUMMARIZE alongside GENERATE -- both branches below
    # collapse to the same single SUMMARIZE action either way.) ---
    if ("GENERATE" in frame.actions or "CREATE" in frame.actions) and re.search(r"\bresum\w*\b|\bsummary\b", s):
        gen_act = "GENERATE" if "GENERATE" in frame.actions else "CREATE"
        if "SUMMARIZE" in frame.actions:
            frame.actions = [a for a in frame.actions if a != gen_act]
        else:
            frame.actions[frame.actions.index(gen_act)] = "SUMMARIZE"
            pos["SUMMARIZE"] = pos.get(gen_act, 0)

    _apply_forbidden_allowed(frame, forbidden, allowed)
    ordered = _apply_step_order(frame, s)
    _apply_quantities_and_selection(frame, pre, s, conf)
    _apply_comparators(frame, s)
    _apply_condition_connectives(frame, s, text)
    _apply_surface_operators(frame, s, text)
    frame.conditions += conds
    _apply_recency_order(frame, s)
    _apply_aggregate_qualifiers(frame, s)
    _detect_output_format(frame, s)
    _apply_without_constraint(frame, s)
    _apply_visibility(frame, s)
    _apply_date_relation_constraints(frame, s)
    _collapse_date_range_to_period(frame)
    _apply_name_references(frame, text)
    _apply_numeric_references(frame, s)
    _filter_structured_conditions(frame, conds)
    _derive_intent_goal(frame, conf)
    frame = _norm_frame(frame)
    frame.raw = text
    g = SemanticGraph.from_frame(frame, conf)
    # positional segmentation is only trusted when the verbs' textual order is their semantic order and the clause
    # is active: step-order cues ("before/after/first/then") and passives front or move arguments (blind B4-040, S6-003)
    _bind_actions(g, s, pos, text, reliable=not ordered and not passives)
    g.meta["warnings"] = list(warns) + [f"OBFUSCATION:{o}" for o in obfuscation]
    g.meta["obfuscation"] = obfuscation
    from aixl.core.lexicon_gaps import unrecognized_terms
    g.meta["unrecognized"] = unrecognized_terms(text, g)        # §66: dropped-from-meaning nouns are reported, never silent
    from aixl.core.lexicon_gaps import unaccounted_content
    g.meta["unaccounted"] = unaccounted_content(text, g)        # ADR-016: content the vocabulary dropped (drives INCONCLUSIVE)
    g.meta["ordered"] = ordered
    g.meta["text_stripped"] = strip_accents(text)
    return g


def to_frame(text: str, today: date | None = None) -> SemanticFrame:
    return to_graph(text, today).to_frame()
