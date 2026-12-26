"""Hermetic tests for reporter.

Tests capture stdout via capsys and use tmp_path for log file atomicity.
No real subprocess, no network.
"""
from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import pytest

from git_converge.convergence import (
    ConvergenceResult,
    LocationResult,
    LocationVerdict,
    OverallVerdict,
)
from git_converge.reporter import print_table, write_log

# ---------------------------------------------------------------------------
# Shared fixtures
# ---------------------------------------------------------------------------

ORIGIN_SHA = "a1b2c3d"
REPO_NAME = "demo-app"
BRANCH = "main"


def _make_ok_result() -> ConvergenceResult:
    """All locations OK."""
    return ConvergenceResult(
        overall=OverallVerdict.PASS,
        origin_sha=ORIGIN_SHA,
        locations=[
            LocationResult(name="local", verdict=LocationVerdict.OK),
            LocationResult(
                name="server-01:/home/dev/repos/demo-app",
                verdict=LocationVerdict.OK,
            ),
        ],
        blockers=[],
    )


def _make_stale_result() -> ConvergenceResult:
    """One location STALE."""
    return ConvergenceResult(
        overall=OverallVerdict.WOULD_CONVERGE,
        origin_sha=ORIGIN_SHA,
        locations=[
            LocationResult(name="local", verdict=LocationVerdict.OK),
            LocationResult(
                name="server-02:/opt/repos/demo-app",
                verdict=LocationVerdict.STALE,
            ),
        ],
        blockers=[],
    )


def _make_blocked_result() -> ConvergenceResult:
    """One location DIRTY."""
    node_name = "server-01:/home/dev/repos/demo-app"
    return ConvergenceResult(
        overall=OverallVerdict.BLOCKED,
        origin_sha=ORIGIN_SHA,
        locations=[
            LocationResult(name="local", verdict=LocationVerdict.OK),
            LocationResult(name=node_name, verdict=LocationVerdict.DIRTY),
        ],
        blockers=[f"{node_name}: dirty working tree"],
    )


# ---------------------------------------------------------------------------
# print_table headers present
# ---------------------------------------------------------------------------


def test_print_table_headers(capsys: pytest.CaptureFixture[str]) -> None:
    print_table(_make_ok_result(), REPO_NAME, BRANCH)
    out = capsys.readouterr().out
    assert "Location" in out
    assert "SHA" in out
    assert "Status" in out


# ---------------------------------------------------------------------------
# STALE verdict appears in output
# ---------------------------------------------------------------------------


def test_print_table_stale_row(capsys: pytest.CaptureFixture[str]) -> None:
    print_table(_make_stale_result(), REPO_NAME, BRANCH)
    out = capsys.readouterr().out
    assert "STALE" in out


# ---------------------------------------------------------------------------
# BLOCKED result shows blocker info in output
# ---------------------------------------------------------------------------


def test_print_table_blocked(capsys: pytest.CaptureFixture[str]) -> None:
    print_table(_make_blocked_result(), REPO_NAME, BRANCH)
    out = capsys.readouterr().out
    assert "DIRTY" in out
    assert "BLOCKED" in out or "dirty working tree" in out


# ---------------------------------------------------------------------------
# write_log creates JSONL file with correct fields
# ---------------------------------------------------------------------------


def test_write_log_creates_file(tmp_path: Path) -> None:
    log_file = tmp_path / "runs.jsonl"
    write_log(_make_stale_result(), REPO_NAME, BRANCH, log_file)

    assert log_file.exists()
    lines = log_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 1
    entry = json.loads(lines[0])
    assert entry["repo"] == REPO_NAME
    assert entry["branch"] == BRANCH
    assert entry["origin_sha"] == ORIGIN_SHA
    assert entry["converged"] is False
    assert entry["would_converge"] is True
    assert isinstance(entry["locations"], list)
    assert len(entry["locations"]) == 2


# ---------------------------------------------------------------------------
# write_log appends on second call
# ---------------------------------------------------------------------------


def test_write_log_appends(tmp_path: Path) -> None:
    log_file = tmp_path / "runs.jsonl"
    write_log(_make_ok_result(), REPO_NAME, BRANCH, log_file)
    write_log(_make_stale_result(), REPO_NAME, BRANCH, log_file)

    lines = log_file.read_text(encoding="utf-8").strip().splitlines()
    assert len(lines) == 2
    e1 = json.loads(lines[0])
    e2 = json.loads(lines[1])
    assert e1["converged"] is True
    assert e2["would_converge"] is True


# ---------------------------------------------------------------------------
# write_log timestamp is UTC ISO-8601
# ---------------------------------------------------------------------------


def test_write_log_timestamp_utc(tmp_path: Path) -> None:
    log_file = tmp_path / "runs.jsonl"
    write_log(_make_ok_result(), REPO_NAME, BRANCH, log_file)

    entry = json.loads(log_file.read_text(encoding="utf-8").strip())
    ts: str = entry["ts"]
    # datetime.now(timezone.utc).isoformat() produces +00:00 suffix
    assert ts.endswith("+00:00") or ts.endswith("Z"), f"Expected UTC timestamp, got: {ts}"


# ---------------------------------------------------------------------------
# write_log atomic write — crash mid-replace leaves original intact
# ---------------------------------------------------------------------------


def test_write_log_atomic_crash_leaves_original(tmp_path: Path) -> None:
    """Simulate a crash during os.replace; original file must be unchanged."""
    log_file = tmp_path / "runs.jsonl"
    original_content = '{"ts":"2026-01-01T00:00:00+00:00","repo":"original"}\n'
    log_file.write_text(original_content, encoding="utf-8")

    with patch("git_converge.reporter.os.replace", side_effect=OSError("disk full")):
        with pytest.raises(OSError):
            write_log(_make_ok_result(), REPO_NAME, BRANCH, log_file)

    # Original must still be intact
    assert log_file.read_text(encoding="utf-8") == original_content
    # No leftover temp files
    temp_files = list(tmp_path.glob(".gitconverge-log-*"))
    assert len(temp_files) == 0, f"Temp file not cleaned up: {temp_files}"


def test_print_table_shows_short_sha(capsys: pytest.CaptureFixture[str]) -> None:
    result = _make_ok_result()
    result.locations[0].sha = "9e8f7a6b5c4d"

    print_table(result, REPO_NAME, BRANCH)

    row = next(line for line in capsys.readouterr().out.splitlines() if line.startswith("local"))
    assert row.split() == ["local", "9e8f7a6", "OK"]
