"""One analysis per text inside one operation.

A comparison, an envelope check or a negotiation asks `to_graph` for the graph of the same text several times (the comparator, the completeness rule, the
gate). Inside a function marked `one_analysis_per_text` the first result is kept and the others are copies of it. Nothing outlives the outermost marked call,
so a vocabulary changed between two calls is honoured, and no text stays in memory."""
import functools
import pickle
from contextvars import ContextVar

_MEMO: ContextVar = ContextVar("aixl_graph_memo", default=None)


def one_analysis_per_text(fn):
    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        if _MEMO.get() is not None:                       # already inside an operation: share its memory
            return fn(*args, **kwargs)
        token = _MEMO.set({})
        try:
            return fn(*args, **kwargs)
        finally:
            _MEMO.reset(token)
    return wrapper


def memoized(key, build):
    """`build()`, or a private copy of what it returned earlier in this operation for `key`. The copy is our own pickle: nothing external is ever loaded."""
    memo = _MEMO.get()
    if memo is None:
        return build()
    if key in memo:
        return pickle.loads(memo[key])
    result = build()
    memo[key] = pickle.dumps(result, pickle.HIGHEST_PROTOCOL)
    return result
