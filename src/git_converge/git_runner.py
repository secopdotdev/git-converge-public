"""git_runner — subprocess wrappers for git commands (read-only + mutation).

All functions run git as a subprocess (shell=False, explicit arg lists).
Mutation ops (fetch, pull, checkout) are in this module — CLI routes them
only when --apply is passed.

Caller contract: derive dirty from:
  status = status_porcelain(path)
  dirty = len(status.strip()) > 0 or diff_index_quiet(path)
Pass the resulting bool to LocationState.dirty.
NEVER derive dirty from a git status returncode — it is always 0.
"""
from __future__ import annotations

import subprocess  # noqa: S404
from pathlib import Path
from typing import NamedTuple


class GitCommandError(Exception):
    """Raised when a git command returns a non-zero exit code."""


class RevListCount(NamedTuple):
    """Number of commits a ref is ahead/behind another."""

    ahead: int
    behind: int


def repository_error(repo_path: Path) -> str:
    """Return git's message if *repo_path* is not a usable repository, else ""."""
    result = subprocess.run(
        ["git", "-C", str(repo_path), "rev-parse", "--git-dir"],
        capture_output=True, text=True, check=False,
    )
    if result.returncode == 0:
        return ""
    return result.stderr.strip() or f"git exited {result.returncode}"


def rev_parse(repo_path: Path, ref: str = "HEAD") -> str:
    """Return the SHA for *ref* in the repo at *repo_path*."""
    result = subprocess.run(
        ["git", "-C", str(repo_path), "rev-parse", ref],
        capture_output=True, text=True, check=False,
    )
    return result.stdout.strip()


def ls_remote(repo_path: Path, remote: str, branch: str) -> str:
    """Return the remote SHA for *branch* on *remote* without fetching.

    Returns an empty string when the remote is unreachable or the branch does
    not exist on the remote (empty stdout).  Callers check ``if not sha`` to
    detect the origin-unreachable / missing-branch case and surface it as a
    blocker rather than raising IndexError.
    """
    result = subprocess.run(
        ["git", "-C", str(repo_path), "ls-remote", remote, f"refs/heads/{branch}"],
        capture_output=True, text=True, check=False,
    )
    parts = result.stdout.split()
    if not parts:
        return ""
    return parts[0]


def status_porcelain(repo_path: Path) -> str:
    """Return raw --porcelain stdout.

    Dirtiness = len(return_value.strip()) > 0.
    DO NOT use returncode — git status always exits 0.
    """
    result = subprocess.run(
        ["git", "-C", str(repo_path), "status", "--porcelain"],
        capture_output=True, text=True, check=False,
    )
    return result.stdout


def diff_index_quiet(repo_path: Path) -> bool:
    """Return True when the index has staged changes (returncode != 0)."""
    result = subprocess.run(
        ["git", "-C", str(repo_path), "diff-index", "--quiet", "HEAD", "--"],
        capture_output=True, text=True, check=False,
    )
    return result.returncode != 0


def rev_list_count(repo_path: Path, left: str, right: str) -> RevListCount:
    """Return ahead/behind counts between *left* and *right* refs.

    Raises :exc:`GitCommandError` when the output is empty or non-numeric,
    which happens when the local tracking ref for *right* does not exist (e.g.
    ``origin/<branch>`` was never fetched, or the branch was deleted).  Callers
    catch this to set ``branch_present=False`` on the corresponding
    :class:`~git_converge.convergence.LocationState` so the checker classifies
    the tree as ``BRANCH_MISSING`` — a proper blocker — instead of silently
    raising ``ValueError`` / ``IndexError``.
    """
    result = subprocess.run(
        ["git", "-C", str(repo_path), "rev-list", "--left-right", "--count", f"{left}...{right}"],
        capture_output=True, text=True, check=False,
    )
    parts = result.stdout.strip().split("\t")
    if len(parts) != 2 or not parts[0].isdigit() or not parts[1].isdigit():
        raise GitCommandError(
            f"rev-list --left-right --count {left}...{right} produced unexpected output "
            f"(rc={result.returncode}): {result.stdout.strip()!r}"
        )
    return RevListCount(ahead=int(parts[0]), behind=int(parts[1]))


# ---------------------------------------------------------------------------
# Mutation operations — only called in --apply mode
# ---------------------------------------------------------------------------


def fetch(repo_path: Path, remote: str) -> None:
    """Fetch from *remote* to update remote-tracking refs.

    Also called in dry-run mode (read-only-safe) so that
    rev-list counts are computed against a current remote-tracking ref.
    Raises GitCommandError on non-zero exit.
    """
    result = subprocess.run(  # noqa: S603, S607
        ["git", "-C", str(repo_path), "fetch", remote],
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0:
        raise GitCommandError(
            f"git fetch {remote} failed (rc={result.returncode}): {result.stderr.strip()}"
        )


def pull_ff_only(repo_path: Path) -> None:
    """Pull with --ff-only; raises GitCommandError if fast-forward is not possible."""
    result = subprocess.run(  # noqa: S603, S607
        ["git", "-C", str(repo_path), "pull", "--ff-only"],
        capture_output=True, text=True, check=False,
    )
    if result.returncode != 0:
        raise GitCommandError(
            f"git pull --ff-only failed (rc={result.returncode}): {result.stderr.strip()}"
        )


def checkout_and_pull(repo_path: Path, branch: str) -> None:
    """Checkout *branch* then pull --ff-only (two sequential subprocess calls).

    Used when the remote tree is parked on a different branch.
    Raises GitCommandError on either call failing.
    """
    checkout = subprocess.run(  # noqa: S603, S607
        ["git", "-C", str(repo_path), "checkout", branch],
        capture_output=True, text=True, check=False,
    )
    if checkout.returncode != 0:
        raise GitCommandError(
            f"git checkout {branch} failed (rc={checkout.returncode}): {checkout.stderr.strip()}"
        )
    pull = subprocess.run(  # noqa: S603, S607
        ["git", "-C", str(repo_path), "pull", "--ff-only"],
        capture_output=True, text=True, check=False,
    )
    if pull.returncode != 0:
        raise GitCommandError(
            f"git pull --ff-only failed after checkout (rc={pull.returncode}): "
            f"{pull.stderr.strip()}"
        )
