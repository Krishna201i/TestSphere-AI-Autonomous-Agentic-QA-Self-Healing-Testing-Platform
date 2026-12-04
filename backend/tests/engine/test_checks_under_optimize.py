"""A test's checks still fail under ``python -O``, which strips assert statements.

Written as ``assert``, a failed check would vanish and the test would pass.
Ruff's S101 keeps assert out of production code; this runs a real check in
an optimized interpreter to prove the result.
"""

import pathlib
import subprocess
import sys

BACKEND = pathlib.Path(__file__).resolve().parents[2]

_SCRIPT = """
from types import SimpleNamespace
from engine.runner import _check_status
from engine.schemas import ActionType, Step

assert False, "unreachable under -O"  # proves the interpreter strips asserts
for expected, status in (("", 500), ("404", 200)):
    step = Step(step_id="open", action=ActionType.GOTO, value="https://x.test/", expected=expected)
    try:
        _check_status(step, "https://x.test/", SimpleNamespace(status=status))
    except AssertionError as exc:
        print("failed:", exc)
    else:
        print("passed")
"""


def test_a_failed_check_fails_in_an_optimized_interpreter():
    out = subprocess.run([sys.executable, "-O", "-c", _SCRIPT], cwd=BACKEND, capture_output=True,
                         text=True, timeout=120, check=True).stdout.splitlines()
    assert out == ["failed: goto 'https://x.test/': the page answered HTTP 500",
                   "failed: goto 'https://x.test/': expected HTTP 404, got 200"]
