"""reporter — render ConvergenceResult as a human-readable table + atomic JSONL log.

Timestamps are always UTC ISO-8601 (timezone-aware, never naive).
Log writes use temp + os.replace for crash-safe atomicity.
"""
from __future__ import annotations

import json
import os
import tempfile
from datetime import UTC, datetime
from pathlib import Path

from git_converge.convergence import ConvergenceResult, OverallVerdict

# Column widths for the table
_COL_LOCATION = 45
_COL_SHA = 9
_COL_STATUS = 15
_SEPARATOR = "─" * (_COL_LOCATION + _COL_SHA + _COL_STATUS + 4)

_OVERALL_LABELS: dict[OverallVerdict, str] = {
    OverallVerdict.PASS: "CONVERGED — all locations at origin HEAD",
    OverallVerdict.WOULD_CONVERGE: "WOULD CONVERGE — run with --apply to pull stale trees",
    OverallVerdict.BLOCKED: "BLOCKED — resolve blockers before converging",
}


def _now_utc() -> str:
    """Return current UTC time as ISO-8601 string."""
    return datetime.now(UTC).isoformat()


def print_table(result: ConvergenceResult, repo_name: str, branch: str) -> None:
    """Render *result* as a human-readable convergence table to stdout.

    Example::

        git-converge run — 2026-06-10T14:32:11.000000+00:00
        repo: demo-app  branch: main  origin: a1b2c3d

        Location                                      SHA       Status
        ─────────────────────────────────────────────────────────────────────
        local                                         a1b2c3d   OK
        server-02:/opt/repos/demo-app                 9e8f7a6   STALE

        Result: WOULD CONVERGE — run with --apply to pull stale trees
    """
    ts = _now_utc()
    print(f"git-converge run — {ts}")
    print(f"repo: {repo_name}  branch: {branch}  origin: {result.origin_sha}")
    print()

    header = (
        f"{'Location':<{_COL_LOCATION}}  {'SHA':<{_COL_SHA}}  {'Status':<{_COL_STATUS}}"
    )
    print(header)
    print(_SEPARATOR)

    for loc_result in result.locations:
        name = loc_result.name
        sha = loc_result.sha[:7] or "—"
        status = loc_result.verdict.name
        # Truncate long location names for display
        display_name = name if len(name) <= _COL_LOCATION else name[: _COL_LOCATION - 1] + "…"
        print(f"{display_name:<{_COL_LOCATION}}  {sha:<{_COL_SHA}}  {status:<{_COL_STATUS}}")

    print()

    label = _OVERALL_LABELS.get(result.overall, result.overall.name)
    print(f"Result: {label}")

    if result.blockers:
        print()
        print("Blockers:")
        for b in result.blockers:
            print(f"  • {b}")


def write_log(
    result: ConvergenceResult,
    repo_name: str,
    branch: str,
    log_path: Path,
) -> None:
    """Atomically append a UTC JSONL entry for *result* to *log_path*.

    Uses temp-file + os.replace for crash safety:
    1. Write existing content + new line to a temp file in the same directory.
    2. os.replace() atomically replaces the log file (or creates it).
    3. On any exception, unlink the temp file and re-raise.
    The original file is never modified until os.replace() succeeds.
    """
    log_path.parent.mkdir(parents=True, exist_ok=True)

    entry = _build_entry(result, repo_name, branch)
    line = json.dumps(entry) + "\n"

    fd, tmp = tempfile.mkstemp(dir=log_path.parent, prefix=".gitconverge-log-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            if log_path.exists():
                f.write(log_path.read_text(encoding="utf-8"))
            f.write(line)
        os.replace(tmp, log_path)
    except Exception:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def _build_entry(
    result: ConvergenceResult,
    repo_name: str,
    branch: str,
) -> dict[str, object]:
    """Build the JSONL dict for one run."""
    return {
        "ts": _now_utc(),
        "repo": repo_name,
        "branch": branch,
        "origin_sha": result.origin_sha,
        "converged": result.overall == OverallVerdict.PASS,
        "would_converge": result.overall == OverallVerdict.WOULD_CONVERGE,
        "blockers": list(result.blockers),
        "locations": [
            {"name": lr.name, "status": lr.verdict.name}
            for lr in result.locations
        ],
    }
