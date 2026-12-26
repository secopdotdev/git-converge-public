"""models — typed data models for configuration.

These models represent the structure loaded from config.toml.
Convergence models (LocationState, ConvergenceResult, etc.) remain in
convergence.py where they were originally defined.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path


@dataclass
class RemoteSpec:
    """A single remote SSH working tree declaration."""

    host: str    # SSH Host alias (matches ~/.ssh/config)
    path: str    # Absolute path on the remote host
    branch: str  # Branch to track on this remote


@dataclass
class RepoConfig:
    """Configuration for a single repository and all its remote working trees."""

    name: str
    local_path: Path
    branch: str
    remotes: list[RemoteSpec] = field(default_factory=list[RemoteSpec])


@dataclass
class AppConfig:
    """Top-level application configuration."""

    repos: list[RepoConfig]
    log_path: Path | None = None
