"""Hermetic tests for ssh_runner — all subprocess.run calls are mocked.

Each test group asserts:
  (a) correct SSH argument list (BatchMode=yes, ConnectTimeout flag)
  (b) correct RemoteResult fields parsed from mocked output
"""
from __future__ import annotations

import subprocess
from typing import Any
from unittest.mock import patch

from git_converge.ssh_runner import run_all, run_remote

# ---------------------------------------------------------------------------
# Single host success
# ---------------------------------------------------------------------------


def test_run_remote_success_returns_correct_result() -> None:
    """rc=0 → RemoteResult with correct fields and timed_out=False."""
    with patch("git_converge.ssh_runner.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=0,
            stdout="abc123\n",
            stderr="",
        )
        result = run_remote("h1", "git rev-parse HEAD")

    assert result.host == "h1"
    assert result.returncode == 0
    assert result.stdout == "abc123\n"
    assert result.stderr == ""
    assert result.timed_out is False

    # Confirm SSH args: BatchMode=yes, ConnectTimeout, no password prompts
    actual_args: Any = mock_run.call_args[0][0]
    assert actual_args[0] == "ssh"
    assert "-o" in actual_args
    assert "BatchMode=yes" in actual_args
    assert any("ConnectTimeout" in a for a in actual_args)
    assert "h1" in actual_args
    assert "git rev-parse HEAD" in actual_args


# ---------------------------------------------------------------------------
# Single host connection failure (rc=255)
# ---------------------------------------------------------------------------


def test_run_remote_connection_failure_rc255() -> None:
    """rc=255 → returncode=255, timed_out=False (SSH-level connect failure)."""
    with patch("git_converge.ssh_runner.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess(
            args=[],
            returncode=255,
            stdout="",
            stderr="ssh: connect to host h2 port 22: Connection refused",
        )
        result = run_remote("h2", "echo hello")

    assert result.host == "h2"
    assert result.returncode == 255
    assert result.timed_out is False


# ---------------------------------------------------------------------------
# Timeout — subprocess raises TimeoutExpired
# ---------------------------------------------------------------------------


def test_run_remote_timeout_returns_timed_out_result() -> None:
    """TimeoutExpired → timed_out=True, returncode=-1."""
    with patch("git_converge.ssh_runner.subprocess.run") as mock_run:
        mock_run.side_effect = subprocess.TimeoutExpired(cmd=["ssh"], timeout=30)
        result = run_remote("h3", "git status")

    assert result.host == "h3"
    assert result.timed_out is True
    assert result.returncode == -1


# ---------------------------------------------------------------------------
# Fan-out — 3 hosts, host-2 times out; all three RemoteResult returned
# ---------------------------------------------------------------------------


def test_run_all_fanout_one_timeout() -> None:
    """Fan-out 3 hosts; host-2 times out; all three results returned preserving identity."""

    def side_effect(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        # args structure: ["ssh", "-o", "BatchMode=yes", "-o", "ConnectTimeout=N", host, cmd]
        h = args[-2]
        if h == "host-b":
            raise subprocess.TimeoutExpired(cmd=args, timeout=30)
        return subprocess.CompletedProcess(args=args, returncode=0, stdout=f"sha-{h}\n", stderr="")

    host_cmds = [
        ("host-a", "git rev-parse HEAD"),
        ("host-b", "git rev-parse HEAD"),
        ("host-c", "git rev-parse HEAD"),
    ]

    with patch("git_converge.ssh_runner.subprocess.run", side_effect=side_effect):
        results = run_all(host_cmds)

    assert len(results) == 3
    by_host = {r.host: r for r in results}
    assert by_host["host-a"].returncode == 0
    assert by_host["host-a"].stdout == "sha-host-a\n"
    assert by_host["host-b"].timed_out is True
    assert by_host["host-b"].returncode == -1
    assert by_host["host-c"].returncode == 0
    assert by_host["host-c"].stdout == "sha-host-c\n"


# ---------------------------------------------------------------------------
# Empty host_cmds list → returns empty list (no ValueError)
# ---------------------------------------------------------------------------


def test_run_all_empty_input_returns_empty_list() -> None:
    """run_all([]) must return [] without raising (ThreadPoolExecutor(0) guard)."""
    results = run_all([])
    assert results == []


# ---------------------------------------------------------------------------
# Exception other than TimeoutExpired → captured as rc=-1 result
# ---------------------------------------------------------------------------


def test_run_all_unexpected_exception_captured_not_raised() -> None:
    """Unexpected OSError from subprocess is captured; other hosts still succeed."""
    call_count = 0

    def side_effect(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal call_count
        call_count += 1
        h = args[-2]
        if h == "bad-host":
            raise OSError("No such file: ssh")
        return subprocess.CompletedProcess(args=args, returncode=0, stdout="ok\n", stderr="")

    with patch("git_converge.ssh_runner.subprocess.run", side_effect=side_effect):
        results = run_all([("good-host", "echo 1"), ("bad-host", "echo 2")])

    assert len(results) == 2
    by_host = {r.host: r for r in results}
    assert by_host["good-host"].returncode == 0
    assert by_host["bad-host"].returncode == -1
    assert "No such file" in by_host["bad-host"].stderr


def test_run_remote_host_cannot_be_read_as_an_option() -> None:
    with patch("git_converge.ssh_runner.subprocess.run") as mock_run:
        mock_run.return_value = subprocess.CompletedProcess([], 0, "", "")
        run_remote("-oProxyCommand=x", "true")

    assert mock_run.call_args[0][0][-3:] == ["--", "-oProxyCommand=x", "true"]
