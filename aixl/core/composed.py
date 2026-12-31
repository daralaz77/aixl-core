"""The same text can arrive composed (`á`) or decomposed (`a` + accent): macOS file names, some editors and some transports change one into the other.
Unicode calls them the same text, so every comparison reads the composed form (NFC). Signatures and `exact_text` still look at the raw characters."""
import unicodedata


def nfc(text):
    return unicodedata.normalize("NFC", text) if isinstance(text, str) else text


def fold_letters(text: str) -> str:
    """Ligatures, full-width and other compatibility LETTERS as plain ones. Digits are left alone: `10³` must not read as `103`."""
    if text.isascii():
        return text
    return "".join(unicodedata.normalize("NFKC", c) if c.isalpha() else c for c in text)


def _unread_letter(c: str) -> bool:
    return not c.isascii() and c.isalpha() and not unicodedata.normalize("NFD", c)[0].isascii()


def unread_words(text: str) -> list:
    """Words with letters no closed vocabulary here reads (any non-Latin script, `ß`, `ł`...), in order. Every word tokenizer of the deterministic layers
    matches `a-z` only, so these words were invisible to them: `Delete the logs. 不要删除` (do not delete) was EQUIVALENT to `Delete the logs.`"""
    text = str(text)
    if text.isascii():
        return []
    out = []
    for token in nfc(fold_letters(text)).split():
        if any(map(_unread_letter, token)):
            i, j = 0, len(token)
            while i < j and unicodedata.category(token[i])[0] in "PZ":
                i += 1
            while i < j and unicodedata.category(token[j - 1])[0] in "PZ":
                j -= 1
            out.append(token[i:j].casefold())
    return out
