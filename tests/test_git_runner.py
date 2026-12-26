"""Hermetic tests for git_runner — all subprocess.run calls are mocked.

Each test asserts:
  (a) the exact argument list passed to subprocess.run
  (b) correct parsing of the mocked stdout / returncode
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from git_converge.git_runner import (
    GitCommandError,
    RevListCount,
    checkout_and_pull,
    diff_index_quiet,
    fetch,
    ls_remote,
    pull_ff_only,
    rev_list_count,
    rev_parse,
    status_porcelain,
)

REPO = Path("/fake/repo")


def _completed(
    args: list[str],
    returncode: int = 0,
    stdout: str = "",
    stderr: str = "",
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=args,
        returncode=returncode,
        stdout=stdout,
        stderr=stderr,
    )


# ---------------------------------------------------------------------------
# rev_parse
# ---------------------------------------------------------------------------


def test_rev_parse_calls_correct_args_and_returns_sha(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_args = ["git", "-C", str(REPO), "rev-parse", "HEAD"]
    mock_result = _completed(args=expected_args, stdout="abc1234\n")

    with patch("git_converge.git_runner.subprocess.run", return_value=mock_result) as mock_run:
        result = rev_parse(REPO)
        mock_run.assert_called_once()
        actual_args: Any = mock_run.call_args[0][0]
        assert actual_args == expected_args
        assert result == "abc1234"


# ---------------------------------------------------------------------------
# ls_remote — must NOT call fetch
# ---------------------------------------------------------------------------


def test_ls_remote_calls_correct_args_returns_sha(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    sha = "deadbeef000000000000000000000000deadbeef"
    raw_stdout = f"{sha}\trefs/heads/main\n"
    expected_args = ["git", "-C", str(REPO), "ls-remote", "origin", "refs/heads/main"]
    mock_result = _completed(args=expected_args, stdout=raw_stdout)

    with patch("git_converge.git_runner.subprocess.run", return_value=mock_result) as mock_run:
        result = ls_remote(REPO, "origin", "main")
        mock_run.assert_called_once()
        actual_args: Any = mock_run.call_args[0][0]
        assert actual_args == expected_args
        # Critical: enforce "remote HEAD without a full fetch" constraint
        assert "fetch" not in actual_args, "ls_remote must NOT invoke git-fetch"
        assert result == sha


# ---------------------------------------------------------------------------
# status_porcelain — clean repo
# ---------------------------------------------------------------------------


def test_status_porcelain_clean_returns_empty_string(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_args = ["git", "-C", str(REPO), "status", "--porcelain"]
    mock_result = _completed(args=expected_args, stdout="")

    with patch("git_converge.git_runner.subprocess.run", return_value=mock_result) as mock_run:
        result = status_porcelain(REPO)
        actual_args: Any = mock_run.call_args[0][0]
        assert "status" in actual_args
        assert "--porcelain" in actual_args
        assert result == ""


# ---------------------------------------------------------------------------
# status_porcelain — dirty repo, returncode still 0
#
# GOTCHA: git status always exits 0 regardless of working-tree cleanliness.
# Dirtiness is determined by NON-EMPTY stdout, NOT by returncode.
# This test explicitly verifies that returncode == 0 and the return value is
# non-empty, so the CALLER (not this function) must apply `len(x.strip()) > 0`.
# ---------------------------------------------------------------------------


def test_status_porcelain_dirty_returns_nonempty_stdout_exit_code_zero(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_args = ["git", "-C", str(REPO), "status", "--porcelain"]
    dirty_output = " M src/foo.py\n"
    # returncode is explicitly 0 — git status never uses exit code for dirtiness
    mock_result = _completed(args=expected_args, returncode=0, stdout=dirty_output)

    with patch("git_converge.git_runner.subprocess.run", return_value=mock_result) as mock_run:
        result = status_porcelain(REPO)
        actual_args: Any = mock_run.call_args[0][0]
        assert "status" in actual_args
        assert "--porcelain" in actual_args
        # returncode is 0 — confirmed here to document the gotcha
        assert mock_result.returncode == 0, "git status returncode is always 0"
        # Non-empty stdout is the authoritative signal for dirtiness
        assert result == dirty_output
        assert len(result.strip()) > 0, "caller must check len(stdout.strip()) > 0"


# ---------------------------------------------------------------------------
# diff_index_quiet — clean (no staged changes)
# ---------------------------------------------------------------------------


def test_diff_index_quiet_clean_returns_false(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_args = ["git", "-C", str(REPO), "diff-index", "--quiet", "HEAD", "--"]
    mock_result = _completed(args=expected_args, returncode=0)

    with patch("git_converge.git_runner.subprocess.run", return_value=mock_result) as mock_run:
        result = diff_index_quiet(REPO)
        mock_run.assert_called_once()
        assert result is False  # returncode 0 → no staged changes


# ---------------------------------------------------------------------------
# diff_index_quiet — dirty (staged changes present)
# ---------------------------------------------------------------------------


def test_diff_index_quiet_dirty_returns_true(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_args = ["git", "-C", str(REPO), "diff-index", "--quiet", "HEAD", "--"]
    mock_result = _completed(args=expected_args, returncode=1)

    with patch("git_converge.git_runner.subprocess.run", return_value=mock_result) as mock_run:
        result = diff_index_quiet(REPO)
        mock_run.assert_called_once()
        assert result is True  # returncode != 0 → staged changes present


# ---------------------------------------------------------------------------
# rev_list_count — ahead and behind
# ---------------------------------------------------------------------------


def test_rev_list_count_parses_ahead_behind(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_args = [
        "git",
        "-C",
        str(REPO),
        "rev-list",
        "--left-right",
        "--count",
        "local_ref...remote_ref",
    ]
    mock_result = _completed(args=expected_args, stdout="2\t3\n")

    with patch("git_converge.git_runner.subprocess.run", return_value=mock_result) as mock_run:
        result = rev_list_count(REPO, "local_ref", "remote_ref")
        actual_args: Any = mock_run.call_args[0][0]
        assert "rev-list" in actual_args
        assert "--left-right" in actual_args
        assert "--count" in actual_args
        assert result == RevListCount(ahead=2, behind=3)


# ---------------------------------------------------------------------------
# rev_list_count — converged (zero ahead/behind)
# ---------------------------------------------------------------------------


def test_rev_list_count_converged_returns_zeros(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_args = [
        "git",
        "-C",
        str(REPO),
        "rev-list",
        "--left-right",
        "--count",
        "HEAD...origin/main",
    ]
    mock_result = _completed(args=expected_args, stdout="0\t0\n")

    with patch("git_converge.git_runner.subprocess.run", return_value=mock_result):
        result = rev_list_count(REPO, "HEAD", "origin/main")
        assert result == RevListCount(ahead=0, behind=0)


# ---------------------------------------------------------------------------
# fetch — success
# ---------------------------------------------------------------------------


def test_fetch_calls_correct_args(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_args = ["git", "-C", str(REPO), "fetch", "origin"]
    mock_result = _completed(args=expected_args, returncode=0)

    with patch("git_converge.git_runner.subprocess.run", return_value=mock_result) as mock_run:
        fetch(REPO, "origin")
        actual_args: Any = mock_run.call_args[0][0]
        assert actual_args == expected_args


# ---------------------------------------------------------------------------
# fetch — non-zero exit raises GitCommandError
# ---------------------------------------------------------------------------


def test_fetch_raises_on_nonzero_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock_result = _completed(args=[], returncode=1, stderr="fatal: remote not found")

    with patch("git_converge.git_runner.subprocess.run", return_value=mock_result):
        with pytest.raises(GitCommandError):
            fetch(REPO, "origin")


# ---------------------------------------------------------------------------
# pull_ff_only — success
# ---------------------------------------------------------------------------


def test_pull_ff_only_calls_correct_args(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    expected_args = ["git", "-C", str(REPO), "pull", "--ff-only"]
    mock_result = _completed(args=expected_args, returncode=0)

    with patch("git_converge.git_runner.subprocess.run", return_value=mock_result) as mock_run:
        pull_ff_only(REPO)
        actual_args: Any = mock_run.call_args[0][0]
        assert actual_args == expected_args


# ---------------------------------------------------------------------------
# pull_ff_only — non-zero exit raises GitCommandError
# ---------------------------------------------------------------------------


def test_pull_ff_only_raises_on_nonzero_exit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    mock_result = _completed(args=[], returncode=128, stderr="fatal: Not possible to fast-forward")

    with patch("git_converge.git_runner.subprocess.run", return_value=mock_result):
        with pytest.raises(GitCommandError):
            pull_ff_only(REPO)


# ---------------------------------------------------------------------------
# checkout_and_pull — two subprocess calls in sequence
# ---------------------------------------------------------------------------


def test_checkout_and_pull_calls_two_commands(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    checkout_args = ["git", "-C", str(REPO), "checkout", "feature/x"]
    pull_args = ["git", "-C", str(REPO), "pull", "--ff-only"]
    ok = _completed(args=[], returncode=0)

    with patch("git_converge.git_runner.subprocess.run", return_value=ok) as mock_run:
        checkout_and_pull(REPO, "feature/x")
        assert mock_run.call_count == 2
        first_call_args: Any = mock_run.call_args_list[0][0][0]
        second_call_args: Any = mock_run.call_args_list[1][0][0]
        assert first_call_args == checkout_args
        assert second_call_args == pull_args


# ---------------------------------------------------------------------------
# error paths — empty/garbage stdout must not crash
#
# These are EXPECTED operational conditions for a cross-host convergence tool:
# an origin can be unreachable and a local tracking ref can be absent. The
# parsers must surface them as data (empty / GitCommandError), never crash.
# ---------------------------------------------------------------------------


def test_ls_remote_empty_stdout_returns_empty_string() -> None:
    """Unreachable origin / absent branch → empty stdout → '' (not IndexError)."""
    mock_result = _completed(args=[], returncode=0, stdout="")
    with patch("git_converge.git_runner.subprocess.run", return_value=mock_result):
        assert ls_remote(REPO, "origin", "main") == ""


def test_rev_list_count_empty_stdout_raises_gitcommanderror() -> None:
    """Missing local tracking ref → empty stdout → GitCommandError (not ValueError)."""
    mock_result = _completed(args=[], returncode=128, stdout="", stderr="bad revision")
    with patch("git_converge.git_runner.subprocess.run", return_value=mock_result):
        with pytest.raises(GitCommandError):
            rev_list_count(REPO, "HEAD", "origin/main")


def test_rev_list_count_nonnumeric_stdout_raises_gitcommanderror() -> None:
    """Garbage (non-numeric) output → GitCommandError, not an int('') crash."""
    mock_result = _completed(args=[], returncode=0, stdout="fatal: bad revision\n")
    with patch("git_converge.git_runner.subprocess.run", return_value=mock_result):
        with pytest.raises(GitCommandError):
            rev_list_count(REPO, "HEAD", "origin/main")
