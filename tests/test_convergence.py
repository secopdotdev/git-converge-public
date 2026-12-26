"""Pure unit tests for the convergence checker.

No subprocess mock, no patching — convergence.check() is a pure function
that takes LocationState inputs and returns a ConvergenceResult.
"""
from __future__ import annotations

from git_converge.convergence import (
    LocationState,
    LocationVerdict,
    OverallVerdict,
    check,
)

# ---------------------------------------------------------------------------
# All locations at origin HEAD, no blockers → PASS
# ---------------------------------------------------------------------------


def test_converged_all_at_origin_head_no_blockers() -> None:
    origin = "abc"
    local = LocationState("local", sha=origin, dirty=False, ahead=0, behind=0)
    remote = LocationState("node-01", sha=origin, dirty=False, ahead=0, behind=0)

    result = check(local, origin, [remote])

    assert result.overall == OverallVerdict.PASS
    assert result.blockers == []
    assert all(lr.verdict == LocationVerdict.OK for lr in result.locations)


# ---------------------------------------------------------------------------
# Local is stale (behind, not dirty) → WOULD_CONVERGE
# ---------------------------------------------------------------------------


def test_stale_no_blockers_returns_would_converge() -> None:
    local = LocationState("local", sha="old", dirty=False, ahead=0, behind=2)

    result = check(local, "new", [])

    assert result.overall == OverallVerdict.WOULD_CONVERGE
    assert result.blockers == []
    local_result = next(lr for lr in result.locations if lr.name == "local")
    assert local_result.verdict == LocationVerdict.STALE


# ---------------------------------------------------------------------------
# Dirty local → BLOCKED
# ---------------------------------------------------------------------------


def test_dirty_local_returns_blocked() -> None:
    local = LocationState("local", sha="old", dirty=True, ahead=0, behind=1)

    result = check(local, "new", [])

    assert result.overall == OverallVerdict.BLOCKED
    assert len(result.blockers) >= 1
    local_result = next(lr for lr in result.locations if lr.name == "local")
    assert local_result.verdict == LocationVerdict.DIRTY


# ---------------------------------------------------------------------------
# Dirty remote → BLOCKED, blocker references remote name
# ---------------------------------------------------------------------------


def test_dirty_remote_returns_blocked() -> None:
    origin = "abc"
    local = LocationState("local", sha=origin, dirty=False, ahead=0, behind=0)
    remote = LocationState("node-01", sha="old", dirty=True, ahead=0, behind=1)

    result = check(local, origin, [remote])

    assert result.overall == OverallVerdict.BLOCKED
    assert any("node-01" in b for b in result.blockers)
    remote_result = next(lr for lr in result.locations if lr.name == "node-01")
    assert remote_result.verdict == LocationVerdict.DIRTY


# ---------------------------------------------------------------------------
# Local is ahead → BLOCKED
# ---------------------------------------------------------------------------


def test_ahead_local_returns_blocked() -> None:
    local = LocationState("local", sha="xyz", dirty=False, ahead=2, behind=0)

    result = check(local, "abc", [])

    assert result.overall == OverallVerdict.BLOCKED
    local_result = next(lr for lr in result.locations if lr.name == "local")
    assert local_result.verdict == LocationVerdict.AHEAD


# ---------------------------------------------------------------------------
# Local is diverged (ahead AND behind) → BLOCKED
# ---------------------------------------------------------------------------


def test_diverged_local_returns_blocked() -> None:
    local = LocationState("local", sha="xyz", dirty=False, ahead=1, behind=2)

    result = check(local, "abc", [])

    assert result.overall == OverallVerdict.BLOCKED
    local_result = next(lr for lr in result.locations if lr.name == "local")
    assert local_result.verdict == LocationVerdict.DIVERGED


# ---------------------------------------------------------------------------
# One STALE remote + one DIRTY remote → BLOCKED wins over WOULD_CONVERGE
# ---------------------------------------------------------------------------


def test_mixed_stale_and_dirty_blocked_wins() -> None:
    origin = "abc"
    local = LocationState("local", sha=origin, dirty=False, ahead=0, behind=0)
    stale = LocationState("node-01", sha="old", dirty=False, ahead=0, behind=1)
    dirty = LocationState("node-02", sha="old", dirty=True, ahead=0, behind=0)

    result = check(local, origin, [stale, dirty])

    # DIRTY blocker prevents WOULD_CONVERGE
    assert result.overall == OverallVerdict.BLOCKED


# ---------------------------------------------------------------------------
# SHA matches origin but dirty=True → BLOCKED (explicit gotcha coverage)
#
# dirty=True was derived from non-empty status_porcelain stdout, not from
# returncode (which is always 0). The convergence checker trusts the bool
# from git_runner; this test confirms the blocker fires even when sha == origin_sha.
# ---------------------------------------------------------------------------


def test_status_dirty_flag_not_returncode_is_authoritative() -> None:
    origin = "abc"
    # SHA matches origin but dirty=True — dirtiness must still block
    local = LocationState("local", sha=origin, dirty=True, ahead=0, behind=0)

    result = check(local, origin, [])

    assert result.overall == OverallVerdict.BLOCKED
    local_result = next(lr for lr in result.locations if lr.name == "local")
    assert local_result.verdict == LocationVerdict.DIRTY


# ---------------------------------------------------------------------------
# Unreachable remote → BLOCKED (UNREACHABLE is a blocker)
# ---------------------------------------------------------------------------


def test_unreachable_is_blocker() -> None:
    """A remote with reachable=False yields UNREACHABLE verdict and BLOCKED overall."""
    origin = "abc"
    local = LocationState("local", sha=origin, dirty=False, ahead=0, behind=0)
    remote = LocationState(
        "node-01", sha="", dirty=False, ahead=0, behind=0, reachable=False
    )

    result = check(local, origin, [remote])

    assert result.overall == OverallVerdict.BLOCKED
    assert any("node-01" in b for b in result.blockers)
    remote_result = next(lr for lr in result.locations if lr.name == "node-01")
    assert remote_result.verdict == LocationVerdict.UNREACHABLE


# ---------------------------------------------------------------------------
# BRANCH_MISSING is a blocker — would_converge must be False even if
# another remote is STALE (guards against false WOULD_CONVERGE promise)
# ---------------------------------------------------------------------------


def test_branch_missing_is_blocker() -> None:
    """A remote with branch_present=False blocks even when a STALE remote exists."""
    origin = "abc"
    local = LocationState("local", sha=origin, dirty=False, ahead=0, behind=0)
    stale_remote = LocationState("node-01", sha="old", dirty=False, ahead=0, behind=1)
    missing_branch_remote = LocationState(
        "node-02", sha="", dirty=False, ahead=0, behind=0, branch_present=False
    )

    result = check(local, origin, [stale_remote, missing_branch_remote])

    # BRANCH_MISSING must prevent WOULD_CONVERGE even though node-01 is STALE
    assert result.overall == OverallVerdict.BLOCKED
    assert any("node-02" in b for b in result.blockers)
    missing_result = next(lr for lr in result.locations if lr.name == "node-02")
    assert missing_result.verdict == LocationVerdict.BRANCH_MISSING
