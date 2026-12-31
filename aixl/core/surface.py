"""Surface guard (hypothesis test 2026-12-27). Three changes the closed vocabulary reads past, found by mutating provably-equal sentences: the direction of a preposition
(`to the client` / `from the client`, `al cliente` / `del cliente`), the sign of a number (`>= -0.9` / `>= 0.9`) and the letter case of a literal (`'sales_q1'` / `'SALES_q1'`).
Each one withheld is a claim of sameness not made (safe direction); none of them ever grants one. Known limits: the preposition check needs the same word on both sides, so across
languages it only sees a `from` / `desde` facing a text that names a destination and no source, and it looks only at the two words that follow the preposition."""
import re
import unicodedata
from collections import Counter
from decimal import Decimal

from aixl.core.composed import unread_words
from aixl.core.normalizer import strip_accents

_TO = frozenset("to into a al ao aos para".split())
_FROM = frozenset("from desde de del do da dos das".split())
_SKIP = frozenset("the a an el la los las lo o os as un una um uma unos unas my your his her its our their mi tu su sus seu sua nuestro nuestra".split())
_ONLY_SOURCE = frozenset(("from", "desde"))                                    # never possessive: safe to compare across languages
_ONLY_DESTINATION = frozenset(("to", "al", "ao", "para"))
_END = frozenset("not nao no and or y e ou".split())
_EACH = re.compile(r"\b(?:ningun|ninguna|nenhum|nenhuma|any|each|every|cada)\s+([a-z]+)")
_SIGNED = re.compile(r"(?<![\w.,\-])[-\u2212](\d+(?:[.,]\d+)?)")
_QUOTED = re.compile(r"(?<!\w)(?:'([^'\n]+)'|\"([^\"\n]+)\"|\u201c([^\u201d\n]+)\u201d|\u2018([^\u2019\n]+)\u2019|\u00ab([^\u00bb\n]+)\u00bb|`([^`\n]+)`)(?!\w)")
_IDENTIFIER = re.compile(r"[\w\-]*(?:[_/\\][\w\-.]+|\.[A-Za-z][A-Za-z0-9]{1,4}\b)+")


def _directions(text: str) -> dict:
    words = re.findall(r"\w+", strip_accents(text).lower())
    seen: dict = {}
    for i, w in enumerate(words):
        side = "to" if w in _TO else "from" if w in _FROM else None
        if side is None:
            continue
        taken = 0
        for nxt in words[i + 1:]:
            if nxt in _TO or nxt in _FROM or nxt in _END:
                if not (nxt == "a" and not taken):                        # `from a server`: here `a` is the article
                    break
            if nxt in _SKIP:
                if taken:
                    break
                continue
            seen.setdefault(nxt, set()).add(side)
            taken += 1
            if taken == 2:
                break
    return seen


def _signed(text: str) -> Counter:
    return Counter(Decimal(n.replace(",", ".")) for n in _SIGNED.findall(text))


def _literals(text: str) -> list:
    return sorted(["".join(g) for g in _QUOTED.findall(text)] + _IDENTIFIER.findall(text))


def _marks(text: str) -> tuple:
    """What changes how a sentence is meant without adding a word: a question, struck-through text, pictograms (a `no entry` sign after an order)."""
    return "?" in text, text.count("~~"), Counter(c for c in text if c == "¬" or unicodedata.category(c) == "So")


def _number_differs(a: str, b: str) -> bool:
    """One side says `report`, the other `reports` (or `error` / `errores`), in the same language."""
    texts = [strip_accents(t).lower() for t in (a, b)]
    wa, wb = (Counter(re.findall(r"[a-z]+", t)) for t in texts)
    free = {w for t in texts for w in _EACH.findall(t)}                # `ningun archivo` says what `archivos` says
    only_a, only_b = wa - wb, wb - wa
    return any(w not in free and w + end in there for here, there in ((only_a, only_b), (only_b, only_a)) for w in here if len(w) > 2 for end in ("s", "es"))


_JOINERS = re.compile(r"(?<=\d)[-\u2013\u2014/](?=\d)|(?<!\S)--?[A-Za-z]+")           # `5-10`, `1/2`, the flags of `rm -rf` (not `15:00`: the parser reads clocks)
_EMPHASIS = re.compile(r"\*\*|__(?=\w)|(?<=\w)__")
_ANSWER_SLASH = re.compile(r"\b(no|nao|n\u00e3o|yes|si|s\u00ed|sim)/(?=\s)", re.I)     # `No/ fewer than five` is punctuation after an answer


def symbols(text: str) -> list:
    """What a word tokenizer throws away and still changes an instruction, in order: `x > 5`, `5%`, `*.log`, `/tmp/a`, `user_1`, an emoji."""
    text = _ANSWER_SLASH.sub(r"\1", _EMPHASIS.sub("", text))                  # markdown bold is formatting
    return [c for c in text if c in "%#@*/\\_&~|\u2030" or (c not in "$\u20ac`" and unicodedata.category(c)[0] == "S")] + _JOINERS.findall(text)


_ES_PT_ACCENTED = frozenset("\u00e1\u00e9\u00ed\u00f3\u00fa\u00fc\u00f1\u00e0\u00e2\u00e3\u00ea\u00f4\u00f5\u00e7")


def _foreign_accents(text: str) -> list:
    """Letters with a mark that ES / PT writing does not use (`\u0107`, `\u010d`, `\u0151`): accent folding reads them as the bare letter, and they are not typos."""
    return sorted(c for c in unicodedata.normalize("NFC", text).lower() if c not in _ES_PT_ACCENTED and c.isalpha() and len(unicodedata.normalize("NFD", c)) > 1)


def reading_difference(a: str, b: str) -> str:
    """For a comparator that reads words only: why two texts it finds equal must still not be called the same ("" = nothing seen)."""
    if unread_words(a) != unread_words(b):
        return "words in letters the vocabulary cannot read differ"
    if _foreign_accents(a) != _foreign_accents(b):
        return "a letter that accent folding would merge with another differs"
    if symbols(a) != symbols(b) or _signed(a) != _signed(b):
        return "symbols the word tokenizer does not read differ"
    if _marks(a)[:2] != _marks(b)[:2]:
        return "marks: a question mark or struck-through text appears on one side only"
    return ""                                                      # to/from and singular/plural are not looked at here: the parser models them


def surface_difference(a: str, b: str) -> str:
    """Why the two texts must not be called the same, or "" when this guard sees nothing."""
    if _marks(a) != _marks(b):
        return "marks: a question mark, struck-through text or a pictogram appears on one side only"
    if _number_differs(a, b):
        return "number: a word is singular on one side and plural on the other"
    if _signed(a) != _signed(b):
        return "sign: a negative number appears on one side only"
    la, lb = _literals(a), _literals(b)
    if la != lb and sorted(x.casefold() for x in la) == sorted(x.casefold() for x in lb):
        return "literal: a quoted name or identifier differs only in letter case"
    wa, wb = (set(re.findall(r"\w+", strip_accents(t).lower())) for t in (a, b))
    if any(x & _ONLY_SOURCE and y & _ONLY_DESTINATION and not y & _FROM for x, y in ((wa, wb), (wb, wa))):
        return "direction: one text names a source and the other only a destination"
    da, db = _directions(a), _directions(b)
    for word in da.keys() & db.keys():
        if len(da[word]) == 1 and len(db[word]) == 1 and da[word] != db[word]:
            return f"direction: '{word}' is a destination on one side and a source on the other"
    return ""
