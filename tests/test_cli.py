"""Integration tests for the CLI.

All subprocess.run calls are mocked. Tests drive main() via argparse args
and assert on stdout output and exit codes.
"""
from __future__ import annotations

import subprocess
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from git_converge.cli import _re_check, main  # pyright: ignore[reportPrivateUsage]
from git_converge.convergence import LocationState
from git_converge.models import RemoteSpec, RepoConfig

# ---------------------------------------------------------------------------
# Shared helpers
# ---------------------------------------------------------------------------

_SHA_ORIGIN = "abc1234def5678901234567890abcdef12345678"
_SHA_LOCAL = _SHA_ORIGIN
_SHA_STALE = "000000000000000000000000000000000000dead"


def _completed(
    returncode: int = 0,
    stdout: str = "",
    stderr: str = "",
) -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(
        args=[], returncode=returncode, stdout=stdout, stderr=stderr
    )


def _make_config_toml(tmp_path: Path, num_remotes: int = 1) -> Path:
    """Write a minimal config.toml into tmp_path and return its path."""
    remotes = "\n".join(
        f"""  [[repos.remotes]]
  host   = "server-0{i+1}"
  path   = "/home/dev/repos/demo-app"
  branch = "main"
"""
        for i in range(num_remotes)
    )
    content = f"""\
[[repos]]
name        = "demo-app"
local_path  = "{str(tmp_path / "demo-app").replace(chr(92), "/")}"
branch      = "main"

{remotes}
"""
    cfg = tmp_path / "config.toml"
    cfg.write_text(content, encoding="utf-8")
    return cfg


def _make_two_repo_config(tmp_path: Path) -> Path:
    """Config with two repos: demo-app and demo-service."""
    content = f"""\
[[repos]]
name        = "demo-app"
local_path  = "{str(tmp_path / "demo-app").replace(chr(92), "/")}"
branch      = "main"

  [[repos.remotes]]
  host   = "server-01"
  path   = "/home/dev/repos/demo-app"
  branch = "main"

[[repos]]
name        = "demo-service"
local_path  = "{str(tmp_path / "demo-service").replace(chr(92), "/")}"
branch      = "main"

  [[repos.remotes]]
  host   = "server-01"
  path   = "/home/dev/repos/demo-service"
  branch = "main"
"""
    cfg = tmp_path / "config.toml"
    cfg.write_text(content, encoding="utf-8")
    return cfg


# ---------------------------------------------------------------------------
# Subprocess mock factory
# ---------------------------------------------------------------------------

def _make_subprocess_mock(
    ls_remote_sha: str = _SHA_ORIGIN,
    local_status: str = "",          # empty = clean
    local_diff_rc: int = 0,          # 0 = clean index
    local_rev_list: str = "0\t0",    # ahead\tbehind
    local_head_sha: str = _SHA_LOCAL,
    remote_status: str = "",
    remote_diff_rc: int = 0,
    remote_rev_list: str = "0\t0",
    remote_head_sha: str = _SHA_LOCAL,
) -> Any:
    """Return a side_effect function for subprocess.run that dispatches by args."""

    def side_effect(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        cmd = " ".join(args)

        # ls-remote call (no -C flag; called against local_path)
        if "ls-remote" in cmd:
            return _completed(stdout=f"{ls_remote_sha}\trefs/heads/main\n")

        # SSH calls — distinguish remote from local
        if args[0] == "ssh":
            remote_cmd = args[-1]  # last arg is the remote command string
            if "status --porcelain" in remote_cmd:
                return _completed(stdout=remote_status)
            if "diff-index" in remote_cmd:
                return _completed(returncode=remote_diff_rc)
            if "fetch" in remote_cmd:
                return _completed()
            if "rev-list" in remote_cmd:
                return _completed(stdout=f"{remote_rev_list}\n")
            if "rev-parse" in remote_cmd:
                return _completed(stdout=f"{remote_head_sha}\n")
            if "pull --ff-only" in remote_cmd:
                return _completed()
            return _completed()

        # Local git calls (git -C <path> ...)
        if "status" in cmd and "--porcelain" in cmd:
            return _completed(stdout=local_status)
        if "diff-index" in cmd:
            return _completed(returncode=local_diff_rc)
        if "fetch" in cmd:
            return _completed()
        if "rev-list" in cmd:
            return _completed(stdout=f"{local_rev_list}\n")
        if "rev-parse" in cmd:
            return _completed(stdout=f"{local_head_sha}\n")
        if "pull" in cmd:
            return _completed()

        return _completed()

    return side_effect


# ---------------------------------------------------------------------------
# Dry-run, all converged → exit 0
# ---------------------------------------------------------------------------


def test_dry_run_all_converged_exit_0(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    cfg = _make_config_toml(tmp_path)
    side_effect = _make_subprocess_mock()

    with patch("git_converge.git_runner.subprocess.run", side_effect=side_effect), \
         patch("git_converge.ssh_runner.subprocess.run", side_effect=side_effect):
        with pytest.raises(SystemExit) as exc_info:
            main(["--config", str(cfg)])

    assert exc_info.value.code == 0
    out = capsys.readouterr().out
    assert "CONVERGED" in out


# ---------------------------------------------------------------------------
# Dry-run, one remote stale → exit 0 (WOULD CONVERGE, no blockers)
# ---------------------------------------------------------------------------


def test_dry_run_stale_no_pull_exit_0(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """With a stale remote, dry-run exits 0 but does NOT call pull."""
    cfg = _make_config_toml(tmp_path)
    pull_called = False

    def side_effect(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        nonlocal pull_called
        cmd = " ".join(args)
        if "ls-remote" in cmd:
            return _completed(stdout=f"{_SHA_ORIGIN}\trefs/heads/main\n")
        if args[0] == "ssh":
            remote_cmd = args[-1]
            if "status --porcelain" in remote_cmd:
                return _completed(stdout="")
            if "diff-index" in remote_cmd:
                return _completed(returncode=0)
            if "fetch" in remote_cmd:
                return _completed()
            if "rev-list" in remote_cmd:
                return _completed(stdout="0\t2\n")  # 2 behind
            if "rev-parse" in remote_cmd:
                return _completed(stdout=f"{_SHA_STALE}\n")
            if "pull" in remote_cmd:
                pull_called = True
                return _completed()
            return _completed()
        if "status" in cmd and "--porcelain" in cmd:
            return _completed(stdout="")
        if "diff-index" in cmd:
            return _completed(returncode=0)
        if "fetch" in cmd:
            return _completed()
        if "rev-list" in cmd:
            return _completed(stdout="0\t0\n")
        if "rev-parse" in cmd:
            return _completed(stdout=f"{_SHA_ORIGIN}\n")
        if "pull" in cmd:
            pull_called = True
        return _completed()

    with patch("git_converge.git_runner.subprocess.run", side_effect=side_effect), \
         patch("git_converge.ssh_runner.subprocess.run", side_effect=side_effect):
        with pytest.raises(SystemExit) as exc_info:
            main(["--config", str(cfg)])

    assert exc_info.value.code == 0
    assert not pull_called, "dry-run must not call pull"
    out = capsys.readouterr().out
    assert "STALE" in out


# ---------------------------------------------------------------------------
# --apply, stale remote → pull called, exit 0
# ---------------------------------------------------------------------------


def test_apply_stale_calls_pull_exit_0(tmp_path: Path) -> None:
    cfg = _make_config_toml(tmp_path)
    pull_called: list[bool] = []

    def side_effect(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        cmd = " ".join(args)
        if "ls-remote" in cmd:
            return _completed(stdout=f"{_SHA_ORIGIN}\trefs/heads/main\n")
        if args[0] == "ssh":
            remote_cmd = args[-1]
            if "status --porcelain" in remote_cmd:
                return _completed(stdout="")
            if "diff-index" in remote_cmd:
                return _completed(returncode=0)
            if "fetch" in remote_cmd:
                return _completed()
            if "rev-list" in remote_cmd:
                return _completed(stdout="0\t2\n")
            if "rev-parse" in remote_cmd:
                return _completed(stdout=f"{_SHA_ORIGIN}\n")  # post-pull: at origin
            if "pull --ff-only" in remote_cmd:
                pull_called.append(True)
                return _completed()
            return _completed()
        if "status" in cmd and "--porcelain" in cmd:
            return _completed(stdout="")
        if "diff-index" in cmd:
            return _completed(returncode=0)
        if "fetch" in cmd:
            return _completed()
        if "rev-list" in cmd:
            return _completed(stdout="0\t0\n")
        if "rev-parse" in cmd:
            return _completed(stdout=f"{_SHA_ORIGIN}\n")
        return _completed()

    with patch("git_converge.git_runner.subprocess.run", side_effect=side_effect), \
         patch("git_converge.ssh_runner.subprocess.run", side_effect=side_effect):
        with pytest.raises(SystemExit) as exc_info:
            main(["--config", str(cfg), "--apply"])

    assert exc_info.value.code == 0
    assert len(pull_called) >= 1, "Expected pull to be called on stale remote"


# ---------------------------------------------------------------------------
# Dirty remote → blocks apply, exit 1
# ---------------------------------------------------------------------------


def test_dirty_remote_blocks_apply_exit_1(tmp_path: Path) -> None:
    cfg = _make_config_toml(tmp_path)
    pull_called: list[bool] = []

    def side_effect(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        cmd = " ".join(args)
        if "ls-remote" in cmd:
            return _completed(stdout=f"{_SHA_ORIGIN}\trefs/heads/main\n")
        if args[0] == "ssh":
            remote_cmd = args[-1]
            if "status --porcelain" in remote_cmd:
                return _completed(stdout=" M dirty_file.py\n")  # dirty!
            if "diff-index" in remote_cmd:
                return _completed(returncode=1)
            if "fetch" in remote_cmd:
                return _completed()
            if "rev-list" in remote_cmd:
                return _completed(stdout="0\t0\n")
            if "rev-parse" in remote_cmd:
                return _completed(stdout=f"{_SHA_ORIGIN}\n")
            if "pull" in remote_cmd:
                pull_called.append(True)
            return _completed()
        if "status" in cmd and "--porcelain" in cmd:
            return _completed(stdout="")
        if "diff-index" in cmd:
            return _completed(returncode=0)
        if "fetch" in cmd:
            return _completed()
        if "rev-list" in cmd:
            return _completed(stdout="0\t0\n")
        if "rev-parse" in cmd:
            return _completed(stdout=f"{_SHA_ORIGIN}\n")
        return _completed()

    with patch("git_converge.git_runner.subprocess.run", side_effect=side_effect), \
         patch("git_converge.ssh_runner.subprocess.run", side_effect=side_effect):
        with pytest.raises(SystemExit) as exc_info:
            main(["--config", str(cfg), "--apply"])

    assert exc_info.value.code == 1
    assert len(pull_called) == 0, "Pull must not be called when remote is dirty"


# ---------------------------------------------------------------------------
# --repo selector processes only the named repo
# ---------------------------------------------------------------------------


def test_repo_selector_only_processes_named_repo(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    cfg = _make_two_repo_config(tmp_path)
    processed_repos: list[str] = []

    def side_effect(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        cmd = " ".join(args)
        if "ls-remote" in cmd:
            # track which local_path / host is being processed
            for part in args:
                if "demo-app" in part:
                    processed_repos.append("demo-app")
                    break
                if "demo-service" in part:
                    processed_repos.append("demo-service")
                    break
            return _completed(stdout=f"{_SHA_ORIGIN}\trefs/heads/main\n")
        if args[0] == "ssh":
            remote_cmd = args[-1]
            if "status --porcelain" in remote_cmd:
                return _completed(stdout="")
            if "diff-index" in remote_cmd:
                return _completed(returncode=0)
            if "fetch" in remote_cmd:
                return _completed()
            if "rev-list" in remote_cmd:
                return _completed(stdout="0\t0\n")
            if "rev-parse" in remote_cmd:
                return _completed(stdout=f"{_SHA_ORIGIN}\n")
            return _completed()
        if "status" in cmd and "--porcelain" in cmd:
            return _completed(stdout="")
        if "diff-index" in cmd:
            return _completed(returncode=0)
        if "fetch" in cmd:
            return _completed()
        if "rev-list" in cmd:
            return _completed(stdout="0\t0\n")
        if "rev-parse" in cmd:
            return _completed(stdout=f"{_SHA_ORIGIN}\n")
        return _completed()

    with patch("git_converge.git_runner.subprocess.run", side_effect=side_effect), \
         patch("git_converge.ssh_runner.subprocess.run", side_effect=side_effect):
        with pytest.raises(SystemExit) as exc_info:
            main(["--config", str(cfg), "--repo", "demo-app"])

    assert exc_info.value.code == 0
    # Only demo-app should be processed; demo-service should not appear
    assert "demo-service" not in processed_repos


# ---------------------------------------------------------------------------
# unreachable origin (empty ls-remote) → blocked, exit 1
# ---------------------------------------------------------------------------


def test_unreachable_origin_blocks_exit_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """ls-remote empty stdout (origin unreachable) → graceful block, exit 1, no crash."""
    cfg = _make_config_toml(tmp_path)

    def side_effect(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        cmd = " ".join(args)
        if "ls-remote" in cmd:
            return _completed(stdout="")  # origin unreachable / branch absent
        return _completed()

    with patch("git_converge.git_runner.subprocess.run", side_effect=side_effect), \
         patch("git_converge.ssh_runner.subprocess.run", side_effect=side_effect):
        with pytest.raises(SystemExit) as exc_info:
            main(["--config", str(cfg)])

    assert exc_info.value.code == 1
    err = capsys.readouterr().err
    assert "could not reach origin" in err


# ---------------------------------------------------------------------------
# missing local tracking ref (empty rev-list) → BRANCH_MISSING, exit 1
# ---------------------------------------------------------------------------


def test_missing_local_tracking_ref_blocks_exit_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """Local rev-list empty (origin/<branch> never fetched) → blocker, exit 1, no crash."""
    cfg = _make_config_toml(tmp_path)
    # origin reachable, remote converged, but the LOCAL tracking ref is absent.
    side_effect = _make_subprocess_mock(local_rev_list="")

    with patch("git_converge.git_runner.subprocess.run", side_effect=side_effect), \
         patch("git_converge.ssh_runner.subprocess.run", side_effect=side_effect):
        with pytest.raises(SystemExit) as exc_info:
            main(["--config", str(cfg)])

    assert exc_info.value.code == 1


# ---------------------------------------------------------------------------
# --apply on a STALE local checks out the target branch then pulls
# ---------------------------------------------------------------------------


def test_apply_local_stale_runs_checkout_and_pull(tmp_path: Path) -> None:
    """A stale LOCAL tree under --apply is converged via checkout_and_pull, not bare pull."""
    cfg = _make_config_toml(tmp_path)
    local_cmds: list[str] = []
    pulled = {"done": False}

    def side_effect(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        cmd = " ".join(args)
        if "ls-remote" in cmd:
            return _completed(stdout=f"{_SHA_ORIGIN}\trefs/heads/main\n")
        if args and args[0] == "ssh":
            remote_cmd = args[-1]
            if "status --porcelain" in remote_cmd:
                return _completed(stdout="")
            if "diff-index" in remote_cmd:
                return _completed(returncode=0)
            if "fetch" in remote_cmd:
                return _completed()
            if "rev-list" in remote_cmd:
                return _completed(stdout="0\t0\n")  # remote converged
            if "rev-parse" in remote_cmd:
                return _completed(stdout=f"{_SHA_ORIGIN}\n")
            return _completed()
        # local git calls
        local_cmds.append(cmd)
        if "status" in cmd and "--porcelain" in cmd:
            return _completed(stdout="")
        if "diff-index" in cmd:
            return _completed(returncode=0)
        if "fetch" in cmd:
            return _completed()
        if "rev-list" in cmd:
            return _completed(stdout="0\t2\n")  # 2 behind → STALE
        if "checkout" in cmd:
            return _completed()
        if "pull" in cmd:
            pulled["done"] = True
            return _completed()
        if "rev-parse" in cmd:
            return _completed(stdout=f"{_SHA_ORIGIN if pulled['done'] else _SHA_STALE}\n")
        return _completed()

    with patch("git_converge.git_runner.subprocess.run", side_effect=side_effect), \
         patch("git_converge.ssh_runner.subprocess.run", side_effect=side_effect):
        with pytest.raises(SystemExit) as exc_info:
            main(["--config", str(cfg), "--apply"])

    assert exc_info.value.code == 0
    assert any("checkout main" in c for c in local_cmds), \
        "local --apply must checkout the target branch (checkout_and_pull wired)"
    assert any("pull --ff-only" in c for c in local_cmds), \
        "local --apply must ff-only pull after checkout"


# ---------------------------------------------------------------------------
# a FAILED --apply pull is a post-pull divergence → exit 1
# ---------------------------------------------------------------------------


def test_apply_failed_pull_blocks_exit_1(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """A swallowed pull failure must NOT silently exit 0 — it is a blocker."""
    cfg = _make_config_toml(tmp_path)

    def side_effect(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        cmd = " ".join(args)
        if "ls-remote" in cmd:
            return _completed(stdout=f"{_SHA_ORIGIN}\trefs/heads/main\n")
        if args and args[0] == "ssh":
            remote_cmd = args[-1]
            if "status --porcelain" in remote_cmd:
                return _completed(stdout="")
            if "diff-index" in remote_cmd:
                return _completed(returncode=0)
            if "fetch" in remote_cmd:
                return _completed()
            if "rev-list" in remote_cmd:
                return _completed(stdout="0\t2\n")  # 2 behind → STALE
            if "checkout" in remote_cmd or "pull --ff-only" in remote_cmd:
                return _completed(returncode=1, stderr="pull failed")  # FAILS
            if "rev-parse" in remote_cmd:
                return _completed(stdout=f"{_SHA_STALE}\n")  # never reaches origin
            return _completed()
        # local converged
        if "status" in cmd and "--porcelain" in cmd:
            return _completed(stdout="")
        if "diff-index" in cmd:
            return _completed(returncode=0)
        if "fetch" in cmd:
            return _completed()
        if "rev-list" in cmd:
            return _completed(stdout="0\t0\n")
        if "rev-parse" in cmd:
            return _completed(stdout=f"{_SHA_ORIGIN}\n")
        return _completed()

    with patch("git_converge.git_runner.subprocess.run", side_effect=side_effect), \
         patch("git_converge.ssh_runner.subprocess.run", side_effect=side_effect):
        with pytest.raises(SystemExit) as exc_info:
            main(["--config", str(cfg), "--apply"])

    assert exc_info.value.code == 1
    assert "did not converge" in capsys.readouterr().err


# ---------------------------------------------------------------------------
# Exit-code contract: exit 2 paths
# ---------------------------------------------------------------------------


def test_config_error_exit_2(tmp_path: Path) -> None:
    missing = tmp_path / "nonexistent.toml"

    with pytest.raises(SystemExit) as exc_info:
        main(["--config", str(missing)])

    assert exc_info.value.code == 2


def test_unknown_repo_name_exit_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """--repo <name> not present in config → exit 2 (misconfiguration)."""
    cfg = _make_config_toml(tmp_path)

    with pytest.raises(SystemExit) as exc_info:
        main(["--config", str(cfg), "--repo", "nonexistent-repo"])

    assert exc_info.value.code == 2
    err = capsys.readouterr().err
    assert "nonexistent-repo" in err


def test_re_check_quotes_remote_path() -> None:
    """The post-apply SHA read must not let a configured path reach the remote shell unquoted."""
    repo = RepoConfig(
        name="demo-app",
        local_path=Path("."),
        branch="main",
        remotes=[RemoteSpec(host="server-01", path="/srv/a b; false", branch="main")],
    )
    local = LocationState(name="local", sha="a", dirty=False, ahead=0, behind=0)
    remote = LocationState(
        name="server-01:/srv/a b; false", sha="a", dirty=False, ahead=0, behind=0
    )
    with (
        patch("git_converge.cli.rev_parse", return_value="a"),
        patch("git_converge.cli.run_all", return_value=[]) as fake,
    ):
        _re_check(repo, "a", local, [remote], timeout=1)
    assert fake.call_args.args[0] == [("server-01", "git -C '/srv/a b; false' rev-parse HEAD")]
