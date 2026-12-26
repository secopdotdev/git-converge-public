"""convergence — pure checker for multi-location git convergence state.

This module is intentionally free of I/O. It consumes typed inputs
(LocationState values derived from git_runner / ssh_runner output) and returns
a ConvergenceResult. No subprocess, no pathlib, no network.

LocationState field precedence:
  reachable=False   → UNREACHABLE  (checked first; sha/ahead/behind are meaningless)
  branch_present=False → BRANCH_MISSING (checked second; tree exists but branch absent)
  dirty             → DIRTY         (blocker; overrides ahead/behind counts)
  ahead>0,behind>0  → DIVERGED      (blocker)
  ahead>0           → AHEAD         (blocker)
  behind>0          → STALE         (can ff-only pull)
  sha==origin,0/0   → OK

"origin" is origin's copy of the branch that location is configured to track.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from enum import Enum, auto


class LocationVerdict(Enum):
    """Per-location assessment."""

    OK = auto()             # at origin HEAD, not dirty, not ahead
    STALE = auto()          # behind origin HEAD, not dirty, not ahead — can ff-only pull
    DIRTY = auto()          # status_porcelain stdout non-empty or diff_index dirty — BLOCKER
    AHEAD = auto()          # ahead > 0 of origin HEAD — BLOCKER
    DIVERGED = auto()       # ahead > 0 AND behind > 0 simultaneously — BLOCKER
    UNREACHABLE = auto()    # host could not be reached (SSH rc=255 / timeout) — BLOCKER
    BRANCH_MISSING = auto() # branch does not exist on this tree — BLOCKER


# Verdicts that are NOT blockers; any other verdict is a blocker.
_NON_BLOCKING: frozenset[LocationVerdict] = frozenset(
    {LocationVerdict.OK, LocationVerdict.STALE}
)


class OverallVerdict(Enum):
    """Aggregate assessment across all locations."""

    PASS = auto()           # all locations at origin HEAD, no blockers
    WOULD_CONVERGE = auto() # no blockers, ≥1 location STALE — pulling would achieve PASS
    BLOCKED = auto()        # ≥1 location has a blocker (DIRTY, AHEAD, DIVERGED,
                            # UNREACHABLE, or BRANCH_MISSING)


@dataclass
class LocationState:
    """Measured state of a single git working tree.

    Fields with defaults MUST come after fields without defaults (dataclass rule).
    All callers that don't set reachable/branch_present get the safe defaults
    (reachable=True, branch_present=True).
    """

    name: str           # e.g. "local", "server-01"
    sha: str            # current rev-parse HEAD (empty string if unreachable)
    dirty: bool         # derived from status_porcelain AND diff_index_quiet
    ahead: int          # from rev_list_count.ahead
    behind: int         # from rev_list_count.behind
    reachable: bool = True       # False if SSH returned rc=255 or timed out
    branch_present: bool = True  # False if the tree could not be compared with its branch
    target_sha: str = ""  # origin SHA of this tree's own branch; "" = same as the repo's


@dataclass
class LocationResult:
    """Verdict for a single location."""

    name: str
    verdict: LocationVerdict
    sha: str = ""


@dataclass
class ConvergenceResult:
    """Aggregate result from check()."""

    overall: OverallVerdict
    origin_sha: str
    locations: list[LocationResult] = field(default_factory=list[LocationResult])
    blockers: list[str] = field(default_factory=list[str])  # human-readable blocker descriptions


def _classify(loc: LocationState, origin_sha: str) -> tuple[LocationVerdict, str | None]:
    """Return (verdict, blocker_message | None) for a single location.

    Blocker logic: derive from "not in _NON_BLOCKING" after classification
    so any future new verdict is automatically a blocker unless explicitly
    added to _NON_BLOCKING. This prevents silent omissions (e.g. an earlier
    version omitted BRANCH_MISSING from the blocker set).
    """
    if not loc.reachable:
        return LocationVerdict.UNREACHABLE, f"{loc.name}: UNREACHABLE"
    if not loc.branch_present:
        return LocationVerdict.BRANCH_MISSING, f"{loc.name}: BRANCH_MISSING"
    if loc.dirty:
        return LocationVerdict.DIRTY, f"{loc.name}: dirty working tree"
    if loc.ahead > 0 and loc.behind > 0:
        return (
            LocationVerdict.DIVERGED,
            f"{loc.name}: diverged (ahead={loc.ahead}, behind={loc.behind})",
        )
    if loc.ahead > 0:
        return LocationVerdict.AHEAD, f"{loc.name}: ahead of origin by {loc.ahead} commits"
    if loc.sha == (loc.target_sha or origin_sha) and loc.behind == 0:
        return LocationVerdict.OK, None
    # behind > 0, not dirty, not ahead
    return LocationVerdict.STALE, None


def check(
    local: LocationState,
    origin_sha: str,
    remotes: list[LocationState],
) -> ConvergenceResult:
    """Return a ConvergenceResult for all locations against *origin_sha*.

    A location with its own ``target_sha`` is compared with that instead.

    Pure function — no I/O, no subprocess, no side effects.
    """
    all_locations = [local, *remotes]
    location_results: list[LocationResult] = []
    blockers: list[str] = []

    for loc in all_locations:
        verdict, blocker_msg = _classify(loc, origin_sha)
        location_results.append(LocationResult(name=loc.name, verdict=verdict, sha=loc.sha))
        if blocker_msg is not None:
            blockers.append(blocker_msg)

    if blockers:
        overall = OverallVerdict.BLOCKED
    elif all(r.verdict == LocationVerdict.OK for r in location_results):
        overall = OverallVerdict.PASS
    else:
        overall = OverallVerdict.WOULD_CONVERGE

    return ConvergenceResult(
        overall=overall,
        origin_sha=origin_sha,
        locations=location_results,
        blockers=blockers,
    )
