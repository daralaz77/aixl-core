"""Characters a person does not see but a model reads.

A text that looks like `Send the report to Ana.` can carry a second instruction in Unicode tag characters (U+E0000-E007F, "ASCII smuggling"), in variation selectors, or be
reordered on screen by bidi controls. Every check that says two texts are the same, or that nothing changed, must refuse such a text instead of silently folding it away.

Hidden = Unicode format and control characters (except tab, line feed, carriage return), the whole tag / variation-selector-supplement block, variation selectors, blank
"filler" letters, private-use characters and noncharacters. Legitimate uses are let through, and only these: a leading byte-order mark, the zero-width joiner between two emoji, ONE presentation selector on an emoji or
keycap, and the three subdivision flags (England, Scotland, Wales). Everything else is reported: a soft hyphen or a zero-width non-joiner in ordinary ES/EN/PT text is rare, and
refusing to certify it is the safe answer."""
import unicodedata

_TAG = 0xE0000
_FLAGS = tuple("\U0001F3F4" + "".join(chr(_TAG + ord(c)) for c in code) + "\U000E007F" for code in ("gbeng", "gbsct", "gbwls"))
_FILLERS = frozenset("\u2065\ufff0\ufff1\ufff2\ufff3\ufff4\ufff5\ufff6\ufff7\ufff8\u034f\u115f\u1160\u17b4\u17b5\u180b\u180c\u180d\u180f\u2800\u3164\uffa0\U00013441\U00013442\U00016fe4\U0001d159")
_WHITESPACE = frozenset("\t\n\r")
# emoji that are not "other symbol" characters above U+2300: the only other bases a presentation selector or a joiner may sit on
_EMOJI_EXTRA = frozenset("\u00a9\u00ae\u203c\u2049\u2122\u2139\u2194\u2195\u2196\u2197\u2198\u2199\u21a9\u21aa\u25fb\u25fc\u25fd\u25fe\u2934\u2935\u3030\u303d")
_MAX_LISTED = 32


def _emoji(c: str) -> bool:
    return bool(c) and (c in _EMOJI_EXTRA or (ord(c) >= 0x2300 and unicodedata.category(c) == "So"))


def _blank_code_point(c: str) -> bool:
    """Private use (no agreed appearance) and the noncharacters: both can spell a message in glyphs a person cannot read."""
    o = ord(c)
    return unicodedata.category(c) == "Co" or 0xFDD0 <= o <= 0xFDEF or (o & 0xFFFF) >= 0xFFFE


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
        if not (selector or c in _FILLERS or _TAG <= o <= 0xE0FFF or unicodedata.category(c) in ("Cf", "Cc") or _blank_code_point(c)):
            continue
        prev = text[i - 1] if i else ""
        nxt = text[i + 1] if i + 1 < len(text) else ""
        if o == 0x200D and nxt and _emoji(nxt) and (_emoji(prev) or prev == "\ufe0f" or "\U0001f3fb" <= prev <= "\U0001f3ff"):
            continue                                   # emoji joined into one glyph
        if o in (0xFE0E, 0xFE0F) and (_emoji(prev) or (prev and prev in "0123456789#*" and nxt == "\u20e3")):
            continue                                   # one presentation selector
        out.append(i)
    return out


def hidden_characters(text: str) -> list:
    """Code points of the hidden characters of `text` as `U+XXXX` strings (empty for ordinary text)."""
    found = hidden_positions(text)
    listed = [f"U+{ord(text[i]):04X}" for i in found[:_MAX_LISTED]]                # a reply must not grow with what a peer sends
    return listed + [f"+{len(found) - _MAX_LISTED} more"] if len(found) > _MAX_LISTED else listed


def has_hidden(*texts) -> bool:
    return any(hidden_positions(t) for t in texts)


def carries_content(*texts) -> bool:
    """Do any of the texts hide enough to spell something (tags, supplementary variation selectors, private-use or noncharacters, or eight or more of any hidden kind),
    as opposed to a stray zero-width or control character left by copy and paste?"""
    for t in texts:
        found = hidden_positions(t)
        if len(found) >= 8 or any(_TAG <= ord(t[i]) <= 0xE01EF or _blank_code_point(t[i]) for i in found):
            return True
    return False


def hidden_text(text: str) -> str:
    """What the tag characters spell, for showing it to a person ('' if there are none)."""
    return "".join(chr(ord(text[i]) - _TAG) for i in hidden_positions(text) if _TAG + 0x20 <= ord(text[i]) <= _TAG + 0x7E)
