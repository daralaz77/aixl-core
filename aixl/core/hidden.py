"""Characters a person does not see but a model reads.

A text that looks like `Send the report to Ana.` can carry a second instruction in Unicode tag characters (U+E0000-E007F, "ASCII smuggling"), in variation selectors, or be
reordered on screen by bidi controls. Every check that says two texts are the same, or that nothing changed, must refuse such a text instead of silently folding it away.

Hidden = Unicode format and control characters (except tab, line feed, carriage return), the whole tag / variation-selector-supplement block, variation selectors and blank
"filler" letters. Legitimate uses are let through, and only these: a leading byte-order mark, the zero-width joiner between two emoji, ONE presentation selector on a symbol or
keycap, and the three subdivision flags (England, Scotland, Wales). Everything else is reported: a soft hyphen or a zero-width non-joiner in ordinary ES/EN/PT text is rare, and
refusing to certify it is the safe answer."""
import unicodedata

_TAG = 0xE0000
_FLAGS = tuple("\U0001F3F4" + "".join(chr(_TAG + ord(c)) for c in code) + "\U000E007F" for code in ("gbeng", "gbsct", "gbwls"))
_FILLERS = frozenset("\u2065\ufff0\ufff1\ufff2\ufff3\ufff4\ufff5\ufff6\ufff7\ufff8\u034f\u115f\u1160\u17b4\u17b5\u180b\u180c\u180d\u180f\u2800\u3164\uffa0")
_WHITESPACE = frozenset("\t\n\r")


def _symbol(c: str) -> bool:
    return bool(c) and (unicodedata.category(c) in ("So", "Sm", "Sk") or c in "\u203c\u2049")


def hidden_positions(text: str) -> list:
    """Indexes of the hidden characters of `text`, in order."""
    if not isinstance(text, str) or text.isprintable():
        if not isinstance(text, str) or not any(c in _FILLERS or "\ufe00" <= c <= "\ufe0f" or "\U000e0100" <= c <= "\U000e01ef" for c in text):
            return []                                  # printable text can still hide data in variation selectors and blank fillers (they are category Mn / Lo / So)
    allowed: set = set()
    for flag in _FLAGS:
        start = text.find(flag)
        while start != -1:
            allowed.update(range(start, start + len(flag)))
            start = text.find(flag, start + len(flag))
    out = []
    for i, c in enumerate(text):
        o = ord(c)
        if i in allowed or c in _WHITESPACE or (i == 0 and o == 0xFEFF):
            continue
        selector = 0xFE00 <= o <= 0xFE0F
        if not (selector or c in _FILLERS or _TAG <= o <= 0xE0FFF or unicodedata.category(c) in ("Cf", "Cc")):
            continue
        prev = text[i - 1] if i else ""
        nxt = text[i + 1] if i + 1 < len(text) else ""
        if o == 0x200D and (_symbol(prev) or prev == "\ufe0f") and _symbol(nxt):
            continue                                   # emoji joined into one glyph
        if o in (0xFE0E, 0xFE0F) and (_symbol(prev) or (prev and prev in "0123456789#*" and nxt == "\u20e3")):
            continue                                   # one presentation selector
        out.append(i)
    return out


def hidden_characters(text: str) -> list:
    """Code points of the hidden characters of `text` as `U+XXXX` strings (empty for ordinary text)."""
    return [f"U+{ord(text[i]):04X}" for i in hidden_positions(text)]


def has_hidden(*texts) -> bool:
    return any(hidden_positions(t) for t in texts)


def carries_content(*texts) -> bool:
    """Do any of the texts hide characters that can spell something (tags, supplementary variation selectors), as opposed to a stray zero-width or control character?"""
    return any(_TAG <= ord(t[i]) <= 0xE01EF for t in texts for i in hidden_positions(t))


def hidden_text(text: str) -> str:
    """What the tag characters spell, for showing it to a person ('' if there are none)."""
    return "".join(chr(ord(text[i]) - _TAG) for i in hidden_positions(text) if _TAG + 0x20 <= ord(text[i]) <= _TAG + 0x7E)
