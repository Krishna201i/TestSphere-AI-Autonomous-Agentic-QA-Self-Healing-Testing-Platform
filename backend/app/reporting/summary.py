"""
TestSphere-AI — A run in a few plain sentences.

Built from the run's own numbers, never by a model, so it cannot claim what
did not happen: how many passed, what changed since the previous run, where
the failures are and whether they count, and a verdict.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

GROUP_LABELS = {"smoke": "smoke", "functional": "goal scenario", "explored": "AI-explored goal", "content": "content",
                "link": "linked-page", "route": "code-route", "ai": "AI-written"}
MAX_NAMED = 3


def plural(n: int, word: str, many: str | None = None) -> str:
    """"1 test", "3 tests" ("1 fix", "2 fixes" with *many*): a count with its noun in agreement."""
    return f"{n} {word if n == 1 else many or word + 's'}"


def _verb(n: int, one: str, many: str) -> str:
    return one if n == 1 else many


def _names(rows: list[dict[str, Any]]) -> str:
    named = ", ".join(f"“{r['name']}”" for r in rows[:MAX_NAMED])
    return named + (f" and {len(rows) - MAX_NAMED} more" if len(rows) > MAX_NAMED else "")


def _headline(summary: dict[str, Any], total: int, passed: int) -> str:
    head = f"All {total} tests passed." if passed == total else f"{passed} of {total} tests passed ({round(100 * passed / total)}%)."
    if summary.get("healed"):
        head += f" {plural(summary['healed'], 'test')} passed only after self-healing repaired a broken locator."
    return head


def _proof(summary: dict[str, Any]) -> list[str]:
    """What the passes prove: a pass only means something if the test fails when its page breaks."""
    verified, render_only = summary.get("verified") or 0, summary.get("render_only") or 0
    if not (verified or render_only):
        return []
    proof = (f"{verified} of the passing tests {_verb(verified, 'is', 'are')} proven to catch a break "
             "(they failed on a deliberately broken copy of their page)")
    if render_only:
        proof += f"; {plural(render_only, 'test')} only {_verb(render_only, 'checks', 'check')} that a page opens"
    return [proof + "."]


def _since_last_run(previous: Any, tests_regressed: list[dict[str, Any]], reopened: list[dict[str, Any]]) -> list[str]:
    if previous is None:
        lines = ["This is the project's first run, so there is nothing to compare with yet."]
    elif tests_regressed:
        n = len(tests_regressed)
        lines = [f"{plural(n, 'test')} passed in run #{previous} and {_verb(n, 'fails', 'fail')} now: "
                 f"{_names(tests_regressed)}."]
    else:
        lines = [f"Nothing that passed in run #{previous} fails now."]
    if reopened:
        lines.append(f"{plural(len(reopened), 'resolved security finding')} reopened: {_names(reopened)}.")
    return lines


def _failures(failed: list[dict[str, Any]], counting: list[dict[str, Any]]) -> list[str]:
    """Where the failures are, whether they count, and their most common cause."""
    if not failed:
        return []
    kinds = Counter((r.get("diagnosis") or {}).get("label") for r in failed if r.get("diagnosis"))
    cause = f" Most common cause: {kinds.most_common(1)[0][0].lower()} ({kinds.most_common(1)[0][1]})." if kinds else ""
    if not counting:
        groups = Counter(GROUP_LABELS.get(r.get("category"), "saved") for r in failed)
        where = " and ".join(f"{n} {g}" for g, n in groups.most_common())
        return [f"{plural(len(failed), 'test')} failed, all quarantined ({where}), so they do not fail the run.{cause}"]
    n = len(counting)
    lines = [f"{plural(n, 'test')} failed and {_verb(n, 'fails', 'fail')} the run: {_names(counting)}.{cause}"]
    if len(failed) > len(counting):
        lines.append(f"{plural(len(failed) - len(counting), 'more quarantined test')} failed without counting.")
    return lines


def _serious(summary: dict[str, Any]) -> int:
    """Proven critical and high findings (only proven findings are counted)."""
    findings = summary.get("findings") or {}
    return sum(findings.get(s, 0) for s in ("critical", "high"))


def _also(summary: dict[str, Any]) -> list[str]:
    """Everything else worth a look, in one sentence."""
    extras = []
    if summary.get("flaky"):
        extras.append(f"{plural(summary['flaky'], 'test')} {_verb(summary['flaky'], 'is', 'are')} flaky "
                      "(results keep changing between runs)")
    if summary.get("visual_changes"):
        extras.append(f"{plural(summary['visual_changes'], 'visual change')} to review")
    findings = summary.get("findings") or {}  # proven findings only
    if serious := _serious(summary):
        extras.append(f"{plural(serious, 'proven critical or high security issue')}")
    elif sum(findings.values()):
        extras.append(plural(sum(findings.values()), "proven security issue") + " of medium or low severity")
    if summary.get("unconfirmed"):
        extras.append(f"{plural(summary['unconfirmed'], 'security signal')} to check by hand")
    if summary.get("hardening"):
        extras.append(f"{plural(summary['hardening'], 'hardening suggestion')} (missing defences, not counted)")
    if summary.get("goal_untested"):
        extras.append("parts of the written goal could not be turned into steps")
    return ["Also: " + "; ".join(extras) + "."] if extras else []


def run_summary(summary: dict[str, Any], results: list[dict[str, Any]], regressions: list[dict[str, Any]]) -> list[str]:
    """Plain sentences about a finished run (*summary* is the run's summary record)."""
    total, passed = summary.get("total", 0), summary.get("passed", 0)
    if not total:
        return ["No tests ran."]
    failed = [r for r in results if r.get("status") == "FAILED"]
    counting = [r for r in failed if not r.get("quarantined")]
    tests_regressed = [g for g in regressions if g.get("kind") == "test"]
    reopened = [g for g in regressions if g.get("kind") == "security"]
    lines = [_headline(summary, total, passed), *_proof(summary),
             *_since_last_run(summary.get("previous_run_id"), tests_regressed, reopened),
             *_failures(failed, counting), *_also(summary)]
    if counting or tests_regressed or reopened or _serious(summary):
        lines.append("Verdict: needs attention.")
    else:
        lines.append("Verdict: the app looks healthy" + (", but review the quarantined failures." if failed else "."))
    return lines
