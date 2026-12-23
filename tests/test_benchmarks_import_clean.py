"""Phase 4 gate: importing ANY benchmarks module must be side-effect free (no output, no work, no error). Run in one subprocess so a stray
experiment cannot pollute the test session. Experiments live under `if __name__ == "__main__":`."""
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

SCRIPT = r'''
import contextlib, glob, importlib, io, os, sys
sys.path.insert(0, ".")
bad, skipped = [], []
OPTIONAL = {"tiktoken", "mcp", "a2a", "cryptography", "httpx", "uvicorn", "starlette", "opentelemetry"}            # optional packages: a benchmark that needs one is skipped (and listed), the rest are still checked
for f in sorted(glob.glob("benchmarks/*.py")):
    m = os.path.basename(f)[:-3]
    if m == "__init__":
        continue
    buf = io.StringIO()
    try:
        with contextlib.redirect_stdout(buf):
            importlib.import_module("benchmarks." + m)
        err = None
    except ModuleNotFoundError as e:
        if getattr(e, "name", None) in OPTIONAL:
            skipped.append((m, e.name))
            continue
        err = type(e).__name__ + ": " + str(e)[:80]
    except BaseException as e:
        err = type(e).__name__ + ": " + str(e)[:80]
    if buf.getvalue() or err:
        bad.append((m, err, len(buf.getvalue())))
print(repr(skipped))
print(repr(bad))
'''


def test_every_benchmark_module_imports_silently():
    r = subprocess.run([sys.executable, "-c", SCRIPT], cwd=ROOT, capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-300:]
    lines = r.stdout.strip().splitlines()
    assert lines[-1] == "[]", f"modules that run code or fail on import: {lines[-1]}"
    if lines[-2] != "[]":
        import warnings
        warnings.warn(f"benchmark modules not checked because an optional dependency is missing: {lines[-2]}", stacklevel=2)
