# git-converge

Checks that a repository's local working tree and its SSH-reachable copies are clean and level with
`origin` before you merge, push or deploy. It reports blockers and never resolves them by force.
No runtime dependencies.

Only the commit checked out in each tree is compared, with `origin`'s copy of the branch configured
for that tree. Unpushed commits on a branch that is not checked out are not detected.

## Install

Python 3.13 and [uv](https://docs.astral.sh/uv/), plus `git` and `ssh` on `PATH`. Run it from a
clone. It is not published to PyPI, and a package of this name there is not this one.

```bash
git clone https://github.com/secopdotdev/git-converge-public
cd git-converge-public
uv sync
uv run git-converge --help
uv tool install .        # puts `git-converge` on your PATH, as used below
```

## Configure

Copy [`config/config.toml.example`](config/config.toml.example) to
`~/.config/git-converge/config.toml` (Windows: `%APPDATA%\git-converge\config.toml`) and list your
repositories and their remote working trees. Hosts are aliases from your `~/.ssh/config`;
authentication is your SSH agent's job. Keep no keys or passwords in this file.

## Usage

```bash
git-converge                  # report only (it still runs `git fetch`)
git-converge --repo demo-app  # one repository
git-converge --apply          # if nothing blocks, check out the branch and pull stale trees
```

| Exit code | Meaning |
|---|---|
| 0 | No blockers (a dry run can still report trees that `--apply` would update) |
| 1 | Blockers: uncommitted changes, unpushed or diverged commits, a missing branch or an unreachable host |
| 2 | Bad configuration or internal error |

Other options: `--config PATH`, `--log PATH` (JSON lines run log), `--timeout SECONDS`.

## Development

```bash
uv run pytest
uv run ruff check .
uv run pyright
```

## License

[MIT](LICENSE)
