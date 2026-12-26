"""Hermetic tests for config_loader and models.

No real filesystem reads except via tmp_path (pytest fixture).
All TOML is provided as inline strings or written to tmp_path.
"""
from __future__ import annotations

from pathlib import Path

import pytest

from git_converge.config_loader import ConfigError, load_config, resolve_config_path

# ---------------------------------------------------------------------------
# Shared TOML fixture strings
# ---------------------------------------------------------------------------

VALID_TOML = """\
log_path = "~/.local/share/git-converge/runs.jsonl"

[[repos]]
name        = "demo-app"
local_path  = "/home/dev/repos/demo-app"
branch      = "main"

  [[repos.remotes]]
  host   = "server-01"
  path   = "/home/dev/repos/demo-app"
  branch = "main"

  [[repos.remotes]]
  host   = "server-02"
  path   = "/opt/repos/demo-app"
  branch = "main"

[[repos]]
name        = "demo-service"
local_path  = "/home/dev/repos/demo-service"
branch      = "main"

  [[repos.remotes]]
  host   = "server-01"
  path   = "/home/dev/repos/demo-service"
  branch = "main"
"""

TOML_NO_LOG_PATH = """\
[[repos]]
name        = "only-repo"
local_path  = "/srv/repos/only-repo"
branch      = "dev"
"""

TOML_MISSING_NAME = """\
[[repos]]
local_path  = "/srv/repos/unnamed"
branch      = "main"
"""

TOML_MISSING_LOCAL_PATH = """\
[[repos]]
name   = "no-path"
branch = "main"
"""

TOML_MISSING_BRANCH = """\
[[repos]]
name       = "no-branch"
local_path = "/srv/repos/no-branch"
"""

TOML_BAD_SYNTAX = """\
log_path = "this is not valid toml
[[repos
"""


# ---------------------------------------------------------------------------
# Valid full config → correct AppConfig fields
# ---------------------------------------------------------------------------


def test_load_config_valid_toml(tmp_path: Path) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text(VALID_TOML, encoding="utf-8")

    config = load_config(config_file)

    assert len(config.repos) == 2
    repo = config.repos[0]
    assert repo.name == "demo-app"
    assert repo.local_path == Path("/home/dev/repos/demo-app")
    assert repo.branch == "main"
    assert len(repo.remotes) == 2
    assert repo.remotes[0].host == "server-01"
    assert repo.remotes[0].path == "/home/dev/repos/demo-app"
    assert repo.remotes[0].branch == "main"
    assert config.log_path is not None


# ---------------------------------------------------------------------------
# log_path absent → AppConfig.log_path is None
# ---------------------------------------------------------------------------


def test_load_config_no_log_path(tmp_path: Path) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text(TOML_NO_LOG_PATH, encoding="utf-8")

    config = load_config(config_file)

    assert config.log_path is None
    assert len(config.repos) == 1


# ---------------------------------------------------------------------------
# Missing required field 'name' → ConfigError raised
# ---------------------------------------------------------------------------


def test_load_config_missing_name_raises_config_error(tmp_path: Path) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text(TOML_MISSING_NAME, encoding="utf-8")

    with pytest.raises(ConfigError, match="name"):
        load_config(config_file)


# ---------------------------------------------------------------------------
# Missing required field 'local_path' → ConfigError raised
# ---------------------------------------------------------------------------


def test_load_config_missing_local_path_raises_config_error(tmp_path: Path) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text(TOML_MISSING_LOCAL_PATH, encoding="utf-8")

    with pytest.raises(ConfigError, match="local_path"):
        load_config(config_file)


# ---------------------------------------------------------------------------
# Bad TOML syntax → ConfigError raised
# ---------------------------------------------------------------------------


def test_load_config_bad_toml_syntax_raises_config_error(tmp_path: Path) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text(TOML_BAD_SYNTAX, encoding="utf-8")

    with pytest.raises(ConfigError):
        load_config(config_file)


# ---------------------------------------------------------------------------
# File not found → ConfigError raised
# ---------------------------------------------------------------------------


def test_load_config_file_not_found_raises_config_error(tmp_path: Path) -> None:
    missing = tmp_path / "nonexistent.toml"

    with pytest.raises(ConfigError, match="nonexistent"):
        load_config(missing)


# ---------------------------------------------------------------------------
# Windows path expansion — resolve_config_path uses %APPDATA% on Windows
# ---------------------------------------------------------------------------


def test_resolve_config_path_windows(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("APPDATA", "C:\\Users\\dev\\AppData\\Roaming")
    monkeypatch.setattr("git_converge.config_loader._platform", "win32")

    path = resolve_config_path()

    assert path == Path("C:\\Users\\dev\\AppData\\Roaming") / "git-converge" / "config.toml"


# ---------------------------------------------------------------------------
# POSIX path expansion — resolve_config_path uses ~/.config on non-Windows
# ---------------------------------------------------------------------------


def test_resolve_config_path_posix(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setattr("git_converge.config_loader._platform", "linux")
    monkeypatch.setattr(Path, "home", lambda: tmp_path)

    path = resolve_config_path()

    assert path == tmp_path / ".config" / "git-converge" / "config.toml"


def test_load_config_expands_home_in_log_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("USERPROFILE", str(tmp_path))
    config_file = tmp_path / "config.toml"
    config_file.write_text(VALID_TOML, encoding="utf-8")

    config = load_config(config_file)

    assert config.log_path == tmp_path / ".local" / "share" / "git-converge" / "runs.jsonl"


def test_load_config_rejects_tilde_in_remote_path(tmp_path: Path) -> None:
    config_file = tmp_path / "config.toml"
    config_file.write_text(
        VALID_TOML.replace('path   = "/opt/repos/demo-app"', 'path   = "~/demo-app"'),
        encoding="utf-8",
    )

    with pytest.raises(ConfigError, match="absolute"):
        load_config(config_file)
