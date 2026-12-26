"""cli — entry point for git-converge.

Parses arguments, loads config, orchestrates the convergence sequence,
handles dry-run vs --apply, and exits with an appropriate code.

Exit codes:
  0 — all repos converged (or WOULD_CONVERGE with no blockers in dry-run)
  1 — one or more repos have blockers (dirty/ahead/diverged/unreachable)
  2 — config error or unrecoverable internal error
"""
from __future__ import annotations

import argparse
import shlex
import sys
from pathlib import Path

from git_converge import __version__
from git_converge.config_loader import ConfigError, load_config, resolve_config_path
from git_converge.convergence import (
    ConvergenceResult,
    LocationState,
    LocationVerdict,
    OverallVerdict,
    check,
)
from git_converge.git_runner import (
    GitCommandError,
    checkout_and_pull,
    diff_index_quiet,
    fetch,
    ls_remote,
    repository_error,
    rev_list_count,
    rev_parse,
    status_porcelain,
)
from git_converge.models import RepoConfig
from git_converge.reporter import print_table, write_log
from git_converge.ssh_runner import RemoteResult, run_all


def main(argv: list[str] | None = None) -> None:
    """CLI entry point. Calls sys.exit() with the appropriate code."""
    try:
        _run(argv)
    except Exception as exc:
        # An uncaught traceback exits 1, which means "blockers found"
        print(f"Error: internal error: {type(exc).__name__}: {exc}", file=sys.stderr)
        sys.exit(2)


def _run(argv: list[str] | None) -> None:
    parser = _build_parser()
    args = parser.parse_args(argv)

    # Resolve config path
    config_path = Path(args.config) if args.config else resolve_config_path()
    try:
        config = load_config(config_path)
    except ConfigError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(2)

    # Filter repos if --repo is specified
    repos = config.repos
    if args.repo:
        repos = [r for r in repos if r.name == args.repo]
        if not repos:
            print(f"Error: no repo named {args.repo!r} in config", file=sys.stderr)
            sys.exit(2)

    # Check every tree before touching any, so a bad entry cannot stop a run half way
    for repo in repos:
        error = repository_error(repo.local_path)
        if error:
            print(
                f"Error: [{repo.name}] local_path {repo.local_path} is not a git repository: "
                f"{error}",
                file=sys.stderr,
            )
            sys.exit(2)

    log_path: Path | None = Path(args.log) if args.log else config.log_path

    # Process each repo
    any_blocked = False
    for repo in repos:
        blocked = _process_repo(repo, apply=args.apply, timeout=args.timeout, log_path=log_path)
        if blocked:
            any_blocked = True

    sys.exit(1 if any_blocked else 0)


def _process_repo(
    repo: RepoConfig,
    *,
    apply: bool,
    timeout: int,
    log_path: Path | None,
) -> bool:
    """Converge one repo. Return True if any blockers were found."""
    local_path = repo.local_path

    # Determine origin HEAD
    origin_sha = ls_remote(local_path, "origin", repo.branch)
    if not origin_sha:
        print(f"[{repo.name}] Error: could not reach origin", file=sys.stderr)
        return True

    # Local dirty check
    porcelain = status_porcelain(local_path)
    local_dirty = len(porcelain.strip()) > 0 or diff_index_quiet(local_path)

    # Fetch (read-only-safe; runs in both dry-run and --apply)
    try:
        fetch(local_path, "origin")
    except GitCommandError as exc:
        print(f"[{repo.name}] Warning: local fetch failed: {exc}", file=sys.stderr)

    # Divergence check (local)
    # GitCommandError here means origin/<branch> tracking ref is absent (e.g.
    # branch was never fetched or was deleted remotely).  Treat as BRANCH_MISSING
    # so the convergence checker classifies it as a blocker rather than crashing.
    local_branch_present = True
    local_counts_ahead = 0
    local_counts_behind = 0
    try:
        local_counts = rev_list_count(local_path, "HEAD", f"origin/{repo.branch}")
        local_counts_ahead = local_counts.ahead
        local_counts_behind = local_counts.behind
    except GitCommandError:
        local_branch_present = False

    # Collect local HEAD SHA
    local_sha = rev_parse(local_path)

    local_state = LocationState(
        name="local",
        sha=local_sha,
        dirty=local_dirty,
        ahead=local_counts_ahead,
        behind=local_counts_behind,
        branch_present=local_branch_present,
    )

    # The same checks for the remotes — parallel SSH fan-out
    remote_states: list[LocationState] = []
    if repo.remotes:
        # Each remote is compared with origin's copy of its own branch
        origin_shas = {repo.branch: origin_sha}
        for branch in {r.branch for r in repo.remotes} - {repo.branch}:
            origin_shas[branch] = ls_remote(local_path, "origin", branch)
        remote_states = _collect_remote_states(repo, origin_shas, timeout=timeout)

    # Dry-run verdict
    result = check(local_state, origin_sha, remote_states)
    print_table(result, repo.name, repo.branch)

    if result.overall == OverallVerdict.BLOCKED:
        if log_path:
            _safe_write_log(result, repo.name, repo.branch, log_path)
        return True

    # --apply (mutations only if no blockers)
    if apply and result.overall == OverallVerdict.WOULD_CONVERGE:
        failed = _apply_pulls(result, local_path, repo, timeout=timeout)
        # Re-assertion. After --apply every tree must be CONVERGED. A
        # swallowed pull failure (failed list) OR a re-check that is not fully
        # converged is a POST_PULL_DIVERGENCE: surface it as a
        # blocker (exit 1), never a silent exit 0.
        result = _re_check(repo, origin_sha, local_state, remote_states, timeout=timeout)
        print_table(result, repo.name, repo.branch)
        if failed or result.overall != OverallVerdict.PASS:
            detail = f" ({', '.join(failed)})" if failed else ""
            print(
                f"[{repo.name}] Error: --apply did not converge all trees{detail}",
                file=sys.stderr,
            )
            if log_path:
                _safe_write_log(result, repo.name, repo.branch, log_path)
            return True

    if log_path:
        _safe_write_log(result, repo.name, repo.branch, log_path)

    # Every blocker path (dry-run BLOCKED, post-apply non-PASS) has already
    # returned True above; reaching here means PASS or dry-run WOULD_CONVERGE,
    # neither of which is a blocker.
    return False


def _collect_remote_states(
    repo: RepoConfig, origin_shas: dict[str, str], *, timeout: int
) -> list[LocationState]:
    """Fan-out SSH to all remotes and collect LocationState objects.

    Each command type is fanned-out across all remotes in parallel via run_all,
    which returns results in input order; we match them back to remotes by
    position, so several trees on one host stay separate.

    For single-remote configs this is equivalent to individual calls.
    For N-remote configs this parallelises across hosts per command round.
    """
    if not repo.remotes:
        return []

    def _run_cmd(cmd_template: str) -> list[RemoteResult]:
        """Run cmd_template on all remotes; return one result per remote, in order.

        Config-sourced path/branch are shlex.quote'd before interpolation so a
        value containing shell metacharacters cannot break out on the remote
        shell (defense in depth: the config is operator-trusted).
        """
        host_cmds: list[tuple[str, str]] = [
            (r.host, cmd_template.format(path=shlex.quote(r.path), branch=shlex.quote(r.branch)))
            for r in repo.remotes
        ]
        return run_all(host_cmds, timeout=timeout)

    # Round 1: status + diff (dirty check)
    status_results = _run_cmd("git -C {path} status --porcelain")
    diff_results = _run_cmd("git -C {path} diff-index --quiet HEAD --")
    # Round 2: fetch
    for remote, fr in zip(repo.remotes, _run_cmd("git -C {path} fetch origin"), strict=True):
        if fr.returncode != 0:
            detail = "timed out" if fr.timed_out else fr.stderr.strip() or f"rc={fr.returncode}"
            print(
                f"[{repo.name}] Warning: fetch failed on {remote.host}:{remote.path}: {detail}",
                file=sys.stderr,
            )
    # Round 3: rev-list + rev-parse
    rev_list_results = _run_cmd(
        "git -C {path} rev-list --left-right --count HEAD...origin/{branch}"
    )
    rev_parse_results = _run_cmd("git -C {path} rev-parse HEAD")

    remote_states: list[LocationState] = []
    for remote, sr, dr, rlr, rpr in zip(
        repo.remotes,
        status_results,
        diff_results,
        rev_list_results,
        rev_parse_results,
        strict=True,
    ):
        remote_name = f"{remote.host}:{remote.path}"

        # Reachability: any result rc=255 or timed_out → UNREACHABLE
        if any(r.returncode == 255 or r.timed_out for r in (sr, dr, rlr, rpr)):
            remote_states.append(
                LocationState(
                    name=remote_name,
                    sha="",
                    dirty=False,
                    ahead=0,
                    behind=0,
                    reachable=False,
                )
            )
            continue

        remote_dirty = len(sr.stdout.strip()) > 0 or dr.returncode != 0

        # Parse rev-list output
        parts = rlr.stdout.strip().split("\t")
        counted = rlr.returncode == 0 and len(parts) == 2 and all(p.isdigit() for p in parts)
        ahead, behind = (int(parts[0]), int(parts[1])) if counted else (0, 0)

        remote_sha = rpr.stdout.strip()

        # Branch missing if origin does not have it, it could not be compared with
        # origin (an unknown count must never read as 0 ahead) or HEAD could not be read
        target_sha = origin_shas[remote.branch]
        branch_present = bool(target_sha) and counted and rpr.returncode == 0 and bool(remote_sha)

        remote_states.append(
            LocationState(
                name=remote_name,
                sha=remote_sha,
                dirty=remote_dirty,
                ahead=ahead,
                behind=behind,
                reachable=True,
                branch_present=branch_present,
                target_sha=target_sha,
            )
        )

    return remote_states


def _apply_pulls(
    result: ConvergenceResult,
    local_path: Path,
    repo: RepoConfig,
    *,
    timeout: int,
) -> list[str]:
    """Pull each STALE location. Return the names of locations whose pull FAILED.

    A non-empty return signals a POST_PULL_DIVERGENCE: the caller must treat it
    as a blocker (exit 1) rather than re-checking to a false WOULD_CONVERGE.
    """
    failed: list[str] = []
    for loc_result in result.locations:
        if loc_result.verdict != LocationVerdict.STALE:
            continue

        if loc_result.name == "local":
            try:
                # checkout_and_pull (not bare pull_ff_only) guarantees the tree is
                # on the configured target branch before pulling. Checkout of the
                # current branch is an idempotent no-op.
                checkout_and_pull(local_path, repo.branch)
            except GitCommandError as exc:
                print(f"[{repo.name}] local pull failed: {exc}", file=sys.stderr)
                failed.append(loc_result.name)
            continue

        # Remote STALE pull via SSH
        remote_spec = next(
            (r for r in repo.remotes if f"{r.host}:{r.path}" == loc_result.name), None
        )
        if remote_spec is None:
            continue

        # checkout + pull: ensure the remote tree is on its declared
        # branch before the ff-only pull. Idempotent when already on that branch.
        # shlex.quote guards the remote shell against metacharacters in config.
        q_path = shlex.quote(remote_spec.path)
        q_branch = shlex.quote(remote_spec.branch)
        pull_cmd = (
            f"git -C {q_path} checkout {q_branch} && "
            f"git -C {q_path} pull --ff-only"
        )
        pull_results = run_all([(remote_spec.host, pull_cmd)], timeout=timeout)
        if not pull_results or pull_results[0].returncode != 0:
            detail = pull_results[0].stderr.strip() if pull_results else "no result"
            print(
                f"[{repo.name}] remote pull failed on {remote_spec.host}: {detail}",
                file=sys.stderr,
            )
            failed.append(loc_result.name)
    return failed


def _re_check(
    repo: RepoConfig,
    origin_sha: str,
    original_local: LocationState,
    original_remotes: list[LocationState],
    *,
    timeout: int,
) -> ConvergenceResult:
    """Re-collect SHAs after --apply and run check again."""
    # Re-collect local SHA
    new_local_sha = rev_parse(repo.local_path)
    local_state = LocationState(
        name=original_local.name,
        sha=new_local_sha,
        dirty=False,  # if we got here, local had no blockers
        ahead=0,
        behind=0,
    )

    # Re-collect remote SHAs
    remote_states: list[LocationState] = []
    for orig in original_remotes:
        if not orig.reachable:
            remote_states.append(orig)
            continue
        remote_spec = next(
            (r for r in repo.remotes if f"{r.host}:{r.path}" == orig.name), None
        )
        if remote_spec is None:
            remote_states.append(orig)
            continue
        sha_results = run_all(
            [(remote_spec.host, f"git -C {shlex.quote(remote_spec.path)} rev-parse HEAD")],
            timeout=timeout,
        )
        new_sha = sha_results[0].stdout.strip() if sha_results else orig.sha
        remote_states.append(
            LocationState(
                name=orig.name,
                sha=new_sha,
                dirty=False,
                ahead=0,
                behind=0,
                reachable=orig.reachable,
                branch_present=orig.branch_present,
                target_sha=orig.target_sha,
            )
        )

    return check(local_state, origin_sha, remote_states)


def _safe_write_log(
    result: ConvergenceResult,
    repo_name: str,
    branch: str,
    log_path: Path,
) -> None:
    """Write log entry; print warning on failure (never fatal)."""
    try:
        write_log(result, repo_name, branch, log_path)
    except OSError as exc:
        print(f"Warning: could not write log to {log_path}: {exc}", file=sys.stderr)


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="git-converge",
        description="Verify and optionally converge git working trees across all locations.",
    )
    parser.add_argument("--config", metavar="PATH", help="Override config file path")
    parser.add_argument(
        "--repo", metavar="NAME", help="Converge only this named repo (default: all)"
    )
    parser.add_argument(
        "--apply",
        action="store_true",
        default=False,
        help="Perform pulls (default: dry-run)",
    )
    parser.add_argument("--log", metavar="PATH", help="Override log file path from config")
    parser.add_argument(
        "--timeout",
        metavar="N",
        type=int,
        default=30,
        help="SSH timeout in seconds (default: 30)",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser
