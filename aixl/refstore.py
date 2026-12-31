"""Option C (V1 audit): content references instead of resending. Within ONE conversation, a run of lines already sent earlier is replaced by
a pointer ⟦=<msg>:<first>-<last>⟧ to an earlier message. Lossless by construction; every encode is verified by decode()==original (else sent raw).
Scope is deliberately one conversation: the receiver already holds those messages, so the pointer is resolvable without a shared store."""
import hashlib
import re
from collections import defaultdict

MIN_CHARS = 200      # a run must be at least this long (~50 tokens) to be worth a pointer
MIN_LINE = 12        # shorter lines ('}', 'end', blanks) are neutral: they never start a run
MARK = "⟦="
_ESCAPED = MARK + "="                            # a literal marker in the message travels as this: it can never be read as a pointer
_REF = re.compile(r"⟦==|⟦=(\d+):(\d+)-(\d+)(?: \(\d+ lines\))?⟧")


# wire mode (two programs, each with its own store): pointer + 16 hex of SHA-256 of the lines it stands for, and an escape for literal marks
_WIRE = re.compile(r"⟦=(\d+):(\d+)-(\d+)(?: \(\d+ lines\))?#([0-9a-f]{16})⟧|⟦~([=~])")


def _digest(lines) -> str:
    return hashlib.sha256("\n".join(lines).encode("utf-8", "surrogatepass")).hexdigest()[:16]


def _escape(line: str) -> str:
    return line.replace("⟦~", "⟦~~").replace("⟦=", "⟦~=")


class RefStore:
    """Default: pointers a MODEL reads (the measured format). `wire=True`: between two programs; the receiver calls `receive` on every message, in order.
    A lost or reordered message makes `receive` raise instead of resolving to other content, and any text survives the round trip."""
    def __init__(self, annotate: bool = False, wire: bool = False):
        self.wire = wire
        self.annotate = annotate                 # pointer also states how many lines it stands for: '⟦=0:3-9 (7 lines)⟧'
        self.msgs: list[list[str]] = []          # original lines of every message sent so far
        self.idx = defaultdict(list)             # line -> [(msg, lineno)] (most recent last, capped)

    def _add(self, lines):
        mid = len(self.msgs)
        self.msgs.append(lines)
        for n, ln in enumerate(lines):
            if len(ln) >= MIN_LINE:
                c = self.idx[ln]
                c.append((mid, n))
                if len(c) > 6: del c[0]
        return mid

    def encode(self, text: str) -> str:
        lines = text.split("\n")
        out, i, used = [], 0, False
        escape = _escape if self.wire else (lambda ln: ln.replace(MARK, _ESCAPED))
        while i < len(lines):
            best = None
            if len(lines[i]) >= MIN_LINE:
                for (m, n) in self.idx.get(lines[i], ()):
                    src, k = self.msgs[m], 0
                    while i + k < len(lines) and n + k < len(src) and lines[i + k] == src[n + k]:
                        k += 1
                    # trim trailing neutral lines so a pointer ends on content
                    while k and len(lines[i + k - 1]) < MIN_LINE: k -= 1
                    span = sum(len(x) + 1 for x in lines[i:i + k])
                    if span >= MIN_CHARS and (best is None or span > best[0]):
                        best = (span, m, n, k)
            if best:
                _, m, n, k = best
                tail = (f" ({k} lines)" if self.annotate else "") + (f"#{_digest(self.msgs[m][n:n + k])}" if self.wire else "")
                out.append(f"{MARK}{m}:{n}-{n + k - 1}" + tail + "⟧"); i += k; used = True
            else:
                out.append(escape(lines[i])); i += 1
        raw = "\n".join(map(escape, lines))
        enc = "\n".join(out) if used else raw
        if used and self.decode(enc) != text:       # never ship an encoding we cannot reverse
            enc = raw
        self._add(lines)
        return enc

    def receive(self, enc: str) -> str:
        """Receiving end of wire mode: decode the next message and remember it, so later pointers resolve."""
        if not self.wire:
            raise ValueError("receive() needs RefStore(wire=True)")
        text = self.decode(enc)
        self._add(text.split("\n"))
        return text

    def _lines(self, mo, m, a, b):
        if m >= len(self.msgs) or not a <= b < len(self.msgs[m]):
            raise ValueError(f"unresolvable reference {mo.group(0)}: no such message or line range")
        return self.msgs[m][a:b + 1]

    def decode(self, enc: str) -> str:
        if self.wire:
            def one(mo):
                if mo.group(5):
                    return "⟦" + mo.group(5)
                lines = self._lines(mo, *map(int, mo.groups()[:3]))
                if _digest(lines) != mo.group(4):
                    raise ValueError(f"reference {mo.group(0)} points at other content: a message was lost or reordered")
                return "\n".join(lines)
            return _WIRE.sub(one, enc)
        def sub(mo):
            if mo.group(1) is None:
                return MARK
            m, a, b = map(int, mo.groups())
            if m >= len(self.msgs) or not a <= b < len(self.msgs[m]):
                raise ValueError(f"unresolvable reference {mo.group(0)}: no such message or line range")
            return "\n".join(self.msgs[m][a:b + 1])
        return _REF.sub(sub, enc)
