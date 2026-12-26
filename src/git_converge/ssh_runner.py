"""ssh_runner — thin subprocess wrapper for remote SSH git commands.

Executes commands on remote hosts via the system `ssh` binary.
Supports parallel fan-out over N hosts via ThreadPoolExecutor.

Authentication is via the system SSH agent (ssh-agent / Pageant / Windows
OpenSSH agent service). Keys are never embedded here; the subprocess inherits
the agent socket from the environment.

Windows ControlMaster note: OpenSSH for Windows does not support Unix-domain
ControlPath sockets, so multiplexing is unavailable. Each parallel ssh call
opens a separate TCP connection. Running the calls in parallel keeps this
acceptable for a handful of hosts.
"""
from __future__ import annotations

import subprocess  # noqa: S404
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field


@dataclass
class RemoteResult:
    """Result of a single remote SSH command invocation."""

    host: str
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool = field(default=False)


def run_remote(host: str, remote_cmd: str, timeout: int = 30) -> RemoteResult:
    """Execute *remote_cmd* on *host* via the system SSH binary.

    Uses BatchMode=yes to fail fast (exit 255) if SSH agent auth is not
    available — never prompts for a password. ConnectTimeout is set at
    the SSH layer as a second gate; subprocess timeout is the primary gate.

    Return codes:
      0        — success
      1–254    — command-level failure on remote
      255      — SSH-level connection failure (unreachable, auth refused, etc.)
      -1       — timed out (subprocess.TimeoutExpired) or unexpected exception
    """
    args = [
        "ssh",
        "-o", "BatchMode=yes",
        "-o", f"ConnectTimeout={timeout}",
        "--",  # a host beginning with "-" must not be read as an option
        host,
        remote_cmd,
    ]
    try:
        result = subprocess.run(  # noqa: S603, S607
            args,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return RemoteResult(
            host=host,
            returncode=result.returncode,
            stdout=result.stdout,
            stderr=result.stderr,
            timed_out=False,
        )
    except subprocess.TimeoutExpired:
        return RemoteResult(
            host=host,
            returncode=-1,
            stdout="",
            stderr="",
            timed_out=True,
        )


def run_all(
    host_cmds: list[tuple[str, str]],
    timeout: int = 30,
) -> list[RemoteResult]:
    """Fan-out *host_cmds* over N hosts in parallel via ThreadPoolExecutor.

    Each element of *host_cmds* is a (host, remote_cmd) pair.

    Never re-raises exceptions from individual futures — captures each as a
    RemoteResult with returncode=-1 and the exception message in stderr.
    Results come back in the order of *host_cmds*, so callers match them by
    position (two entries may name the same host).

    Empty *host_cmds* returns [] without creating a ThreadPoolExecutor
    (ThreadPoolExecutor(max_workers=0) raises ValueError).
    """
    if not host_cmds:
        return []

    results: list[RemoteResult] = []

    with ThreadPoolExecutor(max_workers=len(host_cmds)) as executor:
        futures = [
            (host, executor.submit(run_remote, host, cmd, timeout))
            for host, cmd in host_cmds
        ]
        for host, future in futures:
            try:
                results.append(future.result())
            except Exception as exc:  # noqa: BLE001
                results.append(
                    RemoteResult(
                        host=host,
                        returncode=-1,
                        stdout="",
                        stderr=str(exc),
                        timed_out=False,
                    )
                )

    return results
