"""Cases that must never read as converged, or exit with the "blockers" code."""

from __future__ import annotations

import subprocess
import time
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from git_converge.cli import main

_SHA = "abc1234def5678901234567890abcdef12345678"


def _done(returncode: int = 0, stdout: str = "") -> subprocess.CompletedProcess[str]:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr="")


def _remote(path: str) -> str:
    return f'[[repos.remotes]]\nhost = "h"\npath = "{path}"\nbranch = "main"\n'


def _clean(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
    return _git(" ".join(args))


def _config(tmp_path: Path, *remote_paths: str) -> Path:
    local = (tmp_path / "local").as_posix()
    cfg = tmp_path / "config.toml"
    cfg.write_text(
        f'[[repos]]\nname = "demo"\nlocal_path = "{local}"\nbranch = "main"\n'
        + "".join(_remote(p) for p in remote_paths),
        encoding="utf-8",
    )
    return cfg


def _run(cfg: Path, side_effect: Any) -> int | str | None:
    with patch("subprocess.run", side_effect=side_effect):
        with pytest.raises(SystemExit) as exc_info:
            main(["--config", str(cfg)])
    return exc_info.value.code


def _git(cmd: str) -> subprocess.CompletedProcess[str]:
    """A clean, level tree answering any git command, local or remote."""
    if "ls-remote" in cmd:
        return _done(stdout=f"{_SHA}\trefs/heads/main\n")
    if "rev-list" in cmd:
        return _done(stdout="0\t0\n")
    if "rev-parse" in cmd:
        return _done(stdout=f"{_SHA}\n")
    return _done()


@pytest.mark.parametrize("paths", [("/dirty", "/clean"), ("/clean", "/dirty")])
def test_two_trees_on_one_host_are_both_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], paths: tuple[str, str]
) -> None:
    def side_effect(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        cmd = " ".join(args)
        if args[0] == "ssh" and "/clean" in cmd:
            time.sleep(0.05)  # finishes last, whatever the order in the config
        if args[0] == "ssh" and "/dirty" in cmd and "status" in cmd:
            return _done(stdout=" M file\n")
        return _git(cmd)

    assert _run(_config(tmp_path, *paths), side_effect) == 1
    assert "h:/dirty: dirty" in capsys.readouterr().out


@pytest.mark.parametrize(("returncode", "stdout"), [(128, ""), (0, "junk\n"), (1, "0\t0\n")])
def test_remote_branch_that_cannot_be_compared_blocks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], returncode: int, stdout: str
) -> None:
    def side_effect(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        cmd = " ".join(args)
        if args[0] == "ssh" and "rev-list" in cmd:
            return _done(returncode=returncode, stdout=stdout)
        return _git(cmd)

    assert _run(_config(tmp_path, "/tree"), side_effect) == 1
    assert "BRANCH_MISSING" in capsys.readouterr().out


_REPO = '[[repos]]\nname = "a"\nlocal_path = "/a"\nbranch = "main"\n'


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"\xff\xfe",
        _REPO.replace("repos", "repo").encode(),
        (_REPO + _REPO.replace("repos", "repo")).encode(),
        (_REPO + _remote("/r").replace("remotes", "remote")).encode(),
        (_REPO + _remote("/r") + 'brnach = "x"\n').encode(),
    ],
    ids=["empty", "non-utf8", "repo-typo", "extra-repo-typo", "remote-typo", "key-typo"],
)
def test_bad_config_exits_2(tmp_path: Path, content: bytes) -> None:
    cfg = tmp_path / "config.toml"
    cfg.write_bytes(content)

    assert _run(cfg, _clean) == 2


def test_config_path_that_is_a_directory_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    assert _run(tmp_path, _clean) == 2
    assert "Cannot read config file" in capsys.readouterr().err


def test_missing_git_exits_2(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    def side_effect(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        raise FileNotFoundError("git")

    assert _run(_config(tmp_path), side_effect) == 2
    assert "internal error" in capsys.readouterr().err


_RELEASE_SHA = "fedcba9876543210fedcba9876543210fedcba98"


def _release_config(tmp_path: Path) -> Path:
    cfg = _config(tmp_path, "/tree")
    text = cfg.read_text(encoding="utf-8")
    head, remote = text.split("[[repos.remotes]]")
    cfg.write_text(
        head + "[[repos.remotes]]" + remote.replace('"main"', '"release"'), encoding="utf-8"
    )
    return cfg


def _release_git(args: list[str], *, head: str, behind: int) -> subprocess.CompletedProcess[str]:
    """Origin has main and release at different commits; the remote tree follows release."""
    cmd = " ".join(args)
    if "ls-remote" in cmd and "refs/heads/release" in cmd:
        return _done(stdout=f"{_RELEASE_SHA}\trefs/heads/release\n")
    if args[0] == "ssh" and "rev-parse" in cmd:
        return _done(stdout=f"{head}\n")
    if args[0] == "ssh" and "rev-list" in cmd:
        return _done(stdout=f"0\t{behind}\n")
    return _git(cmd)


def test_remote_level_with_its_own_branch_is_converged(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def side_effect(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        return _release_git(args, head=_RELEASE_SHA, behind=0)

    assert _run(_release_config(tmp_path), side_effect) == 0
    assert "Result: CONVERGED" in capsys.readouterr().out


def test_apply_converges_a_remote_on_its_own_branch(tmp_path: Path) -> None:
    pulled: list[str] = []

    def side_effect(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "pull --ff-only" in args[-1]:
            pulled.append(args[-1])
            return _done()
        head = _RELEASE_SHA if pulled else _SHA
        return _release_git(args, head=head, behind=0 if pulled else 1)

    with patch("subprocess.run", side_effect=side_effect):
        with pytest.raises(SystemExit) as exc_info:
            main(["--config", str(_release_config(tmp_path)), "--apply"])

    assert exc_info.value.code == 0
    assert len(pulled) == 1


def test_remote_branch_absent_from_origin_blocks(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def side_effect(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if "refs/heads/release" in args:
            return _done()
        return _git(" ".join(args))

    assert _run(_release_config(tmp_path), side_effect) == 1
    assert "h:/tree: BRANCH_MISSING" in capsys.readouterr().out


def test_failed_remote_fetch_is_reported(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    def side_effect(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[0] == "ssh" and "fetch" in args[-1]:
            return subprocess.CompletedProcess(args, 128, "", "no route to origin\n")
        return _git(" ".join(args))

    _run(_config(tmp_path, "/tree"), side_effect)

    err = capsys.readouterr().err
    assert "fetch failed on h:/tree" in err
    assert "no route to origin" in err


def test_local_path_that_is_not_a_repository_exits_2(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exc_info:
        main(["--config", str(_config(tmp_path))])

    assert exc_info.value.code == 2
    assert "local_path" in capsys.readouterr().err


def test_every_remote_command_quotes_path_and_branch(tmp_path: Path) -> None:
    path, branch = "/srv/a b; false", "x;y"
    cfg = _config(tmp_path, path)
    head, remote = cfg.read_text(encoding="utf-8").split("[[repos.remotes]]")
    cfg.write_text(
        head + "[[repos.remotes]]" + remote.replace('"main"', f'"{branch}"'), encoding="utf-8"
    )
    commands: list[str] = []

    def side_effect(args: list[str], **kwargs: Any) -> subprocess.CompletedProcess[str]:
        if args[0] == "ssh":
            commands.append(args[-1])
            if "rev-list" in args[-1]:
                return _done(stdout="0\t1\n")  # stale, so --apply pulls
        return _git(" ".join(args))

    with patch("subprocess.run", side_effect=side_effect):
        with pytest.raises(SystemExit):
            main(["--config", str(cfg), "--apply"])

    git = "git -C '/srv/a b; false'"
    assert set(commands) == {
        f"{git} status --porcelain",
        f"{git} diff-index --quiet HEAD --",
        f"{git} fetch origin",
        f"{git} rev-list --left-right --count HEAD...origin/'x;y'",
        f"{git} rev-parse HEAD",
        f"{git} checkout 'x;y' && {git} pull --ff-only",
    }
