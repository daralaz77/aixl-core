"""Surface guard (hypothesis test 2026-12-27). Three changes the closed vocabulary reads past, found by mutating provably-equal sentences: the direction of a preposition
(`to the client` / `from the client`, `al cliente` / `del cliente`), the sign of a number (`>= -0.9` / `>= 0.9`) and the letter case of a literal (`'sales_q1'` / `'SALES_q1'`).
Each one withheld is a claim of sameness not made (safe direction); none of them ever grants one. Known limits: the preposition check needs the same word on both sides, so across
languages it only sees a `from` / `desde` facing a text that names a destination and no source, and it looks only at the two words that follow the preposition."""
import re
from collections import Counter
from decimal import Decimal

from aixl.core.normalizer import strip_accents

_TO = frozenset("to into a al ao aos para".split())
_FROM = frozenset("from desde de del do da dos das".split())
_SKIP = frozenset("the a an el la los las lo o os as un una um uma unos unas my your his her its our their mi tu su sus seu sua nuestro nuestra".split())
_ONLY_SOURCE = frozenset(("from", "desde"))                                    # never possessive: safe to compare across languages
_ONLY_DESTINATION = frozenset(("to", "al", "ao", "para"))
_END = frozenset("not nao no and or y e ou".split())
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


def surface_difference(a: str, b: str) -> str:
    """Why the two texts must not be called the same, or "" when this guard sees nothing."""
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
