"""config_loader — TOML config reader producing typed AppConfig models.

Reads config.toml via stdlib tomllib (Python 3.11+).
Raises ConfigError (wrapping the underlying cause) on any parse or
validation failure — callers get a single exception type to catch.

Config resolution:
  Windows:     %APPDATA%\\git-converge\\config.toml
  Linux/macOS: ~/.config/git-converge/config.toml
  Override:    --config <path> CLI flag
"""
from __future__ import annotations

import os
import sys
import tomllib
from pathlib import Path
from typing import cast

from git_converge.models import AppConfig, RemoteSpec, RepoConfig

# Injected by tests to override platform detection
_platform: str = sys.platform

# TOML tables parse as dict[str, object] under strict checking.
# We use a local alias so internal helpers share one annotation site.
_Table = dict[str, object]


class ConfigError(Exception):
    """Raised for any configuration load or validation failure."""


def load_config(path: Path) -> AppConfig:
    """Load and validate config from *path*; return a typed AppConfig.

    Raises:
        ConfigError: on an unreadable or non-UTF-8 file, TOML syntax errors,
                     unknown keys, no repos, or missing required fields (name,
                     local_path, branch in each repo; host, path, branch in
                     each remote).
    """
    try:
        raw = path.read_bytes()
    except FileNotFoundError as exc:
        raise ConfigError(f"Config file not found: {path}") from exc
    except OSError as exc:
        raise ConfigError(f"Cannot read config file {path}: {exc}") from exc

    try:
        # tomllib returns dict[str, Any]; cast to our stricter alias
        data: _Table = cast(_Table, tomllib.loads(raw.decode("utf-8")))
    except (tomllib.TOMLDecodeError, UnicodeDecodeError) as exc:
        raise ConfigError(f"TOML parse error in {path}: {exc}") from exc

    try:
        return _parse_config(data)
    except (KeyError, ValueError, TypeError) as exc:
        raise ConfigError(f"Config validation error in {path}: {exc}") from exc


def resolve_config_path() -> Path:
    """Return the platform-specific default config file path.

    Windows:     %APPDATA%\\git-converge\\config.toml
    Linux/macOS: ~/.config/git-converge/config.toml
    """
    if _platform == "win32":
        appdata = os.environ.get("APPDATA", "")
        return Path(appdata) / "git-converge" / "config.toml"
    return Path.home() / ".config" / "git-converge" / "config.toml"


def _require_str(d: _Table, key: str, context: str) -> str:
    """Extract a required non-empty string field; raise ValueError on missing/invalid."""
    if key not in d:
        raise ValueError(f"Missing required field '{key}' in {context}")
    value = d[key]
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"Field '{key}' in {context} must be a non-empty string")
    return value


def _reject_unknown(d: _Table, allowed: set[str], context: str) -> None:
    """Raise on a key we do not read: a misspelled one would silently skip checks."""
    unknown = sorted(set(d) - allowed)
    if unknown:
        raise ValueError(f"Unknown key(s) in {context}: {', '.join(unknown)}")


def _parse_remote(data: object, context: str) -> RemoteSpec:
    """Parse a single [[repos.remotes]] entry."""
    if not isinstance(data, dict):
        raise ValueError(f"{context} must be a TOML table")
    tbl: _Table = cast(_Table, data)
    _reject_unknown(tbl, {"host", "path", "branch"}, context)
    host = _require_str(tbl, "host", context)
    path = _require_str(tbl, "path", context)
    branch = _require_str(tbl, "branch", context)
    if path.startswith("~"):
        # The path is quoted for the remote shell, so "~" would never expand there
        raise ValueError(f"Field 'path' in {context} must be an absolute path, not {path!r}")
    return RemoteSpec(host=host, path=path, branch=branch)


def _parse_repo(data: object, index: int) -> RepoConfig:
    """Parse a single [[repos]] entry."""
    if not isinstance(data, dict):
        raise ValueError(f"repos[{index}] must be a TOML table")
    tbl: _Table = cast(_Table, data)
    context = f"repos[{index}]"
    _reject_unknown(tbl, {"name", "local_path", "branch", "remotes"}, context)
    name = _require_str(tbl, "name", context)
    local_path_str = _require_str(tbl, "local_path", f"{context} (name={name!r})")
    branch = _require_str(tbl, "branch", f"{context} (name={name!r})")

    raw_remotes = tbl.get("remotes", [])
    if not isinstance(raw_remotes, list):
        raise ValueError(f"{context}.remotes must be a TOML array")
    remote_list: list[object] = cast(list[object], raw_remotes)
    remotes = [
        _parse_remote(r, f"{context}.remotes[{j}]")
        for j, r in enumerate(remote_list)
    ]
    return RepoConfig(name=name, local_path=Path(local_path_str), branch=branch, remotes=remotes)


def _parse_config(data: _Table) -> AppConfig:
    """Construct AppConfig from the raw parsed TOML dict."""
    _reject_unknown(data, {"log_path", "repos"}, "the top level")
    raw_log_path = data.get("log_path")
    if raw_log_path is not None and not isinstance(raw_log_path, str):
        raise ValueError(f"'log_path' must be a string, got {type(raw_log_path).__name__}")
    log_path = Path(raw_log_path).expanduser() if isinstance(raw_log_path, str) else None

    raw_repos = data.get("repos", [])
    if not isinstance(raw_repos, list):
        raise ValueError("'repos' must be a TOML array")
    repo_list: list[object] = cast(list[object], raw_repos)
    if not repo_list:
        raise ValueError("no [[repos]] entries, so nothing would be checked")

    repos = [_parse_repo(repo_data, i) for i, repo_data in enumerate(repo_list)]
    return AppConfig(repos=repos, log_path=log_path)
