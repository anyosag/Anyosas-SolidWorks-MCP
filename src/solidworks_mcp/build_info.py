"""Which code this server runs: its version and the git commit of its checkout.

Several sessions can run a server each from one checkout, and each reloads
when the checkout changes (``relay.py``). :func:`build_info` says which code
this process runs. It is read once, when the server starts, and kept for the
life of the process; a reload starts a new process, which reads it again.

The version is the release version (``version.py``) plus a PEP 440 local
part that changes with every commit: ``1.7.0+737.gb4d6d1f`` is commit
``b4d6d1f``, the 737th in its history, and ``.dirty`` is added when the
package's files differ from that commit. A merge to ``main`` always adds
commits, so the number grows with every merge and nobody edits a version by
hand; ``pyproject.toml``'s version changes only for a release.

The commit and branch come from the files under ``.git``: ``HEAD``, the
loose ref or ``packed-refs``, following a worktree's ``.git`` file and its
``commondir``. The commit count, the commit date and the dirty check need git
itself: one ``git`` run each, side by side, at startup (about 50 ms). Without
git they are left out (``1.7.0+gb4d6d1f``); an installed copy, with no
checkout, reports the release version alone.
"""

from __future__ import annotations

import os
import platform
import subprocess
import time
from dataclasses import asdict, dataclass
from datetime import datetime
from functools import cache
from pathlib import Path
from typing import Any

from .version import CHECKOUT, __version__

#: The package's folder in the checkout; only its files make a build dirty.
PACKAGE_PATH = "src/solidworks_mcp"
#: How long all the startup ``git`` runs together may take.
GIT_TIMEOUT_SECONDS = 5.0
#: The length of a short commit id.
SHORT = 7

# Git variables that would point git at another repository or index (they are
# set inside git hooks, for example).
_GIT_LOCATION_VARIABLES = (
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_INDEX_FILE",
    "GIT_COMMON_DIR",
)
_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)


@dataclass(frozen=True)
class GitDirs:
    """Where a checkout's git data lives.

    Attributes:
        work_tree: The checkout.
        git_dir: Its own git folder, which holds ``HEAD`` (a worktree's is
            under the main repository's ``.git/worktrees``).
        common_dir: The folder shared by all its worktrees, which holds the
            refs and ``packed-refs``.
    """

    work_tree: Path
    git_dir: Path
    common_dir: Path


@dataclass(frozen=True)
class BuildInfo:
    """The code a server process runs.

    Attributes:
        version: The full version, e.g. ``1.7.0+737.gb4d6d1f``.
        commit: The short commit id, or None outside a git checkout.
        branch: The checked-out branch; None when detached or unknown.
        dirty: True when the package's files differ from the commit; None
            when git couldn't tell.
        commit_date: The commit's date (ISO 8601), when git could tell.
        commits: The number of commits in the commit's history, when git
            could tell.
        started_at: When the server read this, i.e. when it started.
        python: The Python version.
        pid: The server's process id.
        path: The checkout the server runs from, or the package's folder.
    """

    version: str
    commit: str | None
    branch: str | None
    dirty: bool | None
    commit_date: str | None
    commits: int | None
    started_at: str
    python: str
    pid: int
    path: str

    def as_dict(self) -> dict[str, Any]:
        """Every field by name."""
        return asdict(self)

    def describe(self) -> str:
        """One line for the log, e.g. ``1.7.0+737.gb4d6d1f (main, 2026-12-15T...)``."""
        where = ", ".join(filter(None, (self.branch, self.commit_date)))
        return f"{self.version}{f' ({where})' if where else ''} from {self.path}"


def find_git_dirs(checkout: Path) -> GitDirs | None:
    """The git folders of ``checkout``, or None when it isn't a git checkout.

    Args:
        checkout: The folder that would hold ``.git``.

    Returns:
        GitDirs | None: Its git folders. ``.git`` is either the folder itself
        or, in a linked worktree, a file naming it.
    """
    dot_git = checkout / ".git"
    if dot_git.is_dir():
        git_dir = dot_git
    else:
        pointer = _read(dot_git)
        if pointer is None or not pointer.startswith("gitdir:"):
            return None
        git_dir = (checkout / pointer.removeprefix("gitdir:").strip()).resolve()
    common = _read(git_dir / "commondir")
    common_dir = (git_dir / common).resolve() if common else git_dir
    return GitDirs(checkout, git_dir, common_dir)


def read_head(dirs: GitDirs) -> tuple[str | None, str | None]:
    """HEAD's commit and branch, read from the files.

    Args:
        dirs: The checkout's git folders.

    Returns:
        tuple: The full commit id (None when HEAD names no commit, as on a
        new branch with no commits yet) and the branch (None when detached).
    """
    head = _read(dirs.git_dir / "HEAD")
    if head is None:
        return None, None
    if not head.startswith("ref:"):
        return (head if _is_commit_id(head) else None), None
    ref = head.removeprefix("ref:").strip()
    return resolve_ref(dirs, ref), ref.removeprefix("refs/heads/")


def resolve_ref(dirs: GitDirs, ref: str) -> str | None:
    """The commit id ``ref`` names, from its file or ``packed-refs``.

    Args:
        dirs: The checkout's git folders.
        ref: A full ref name, e.g. ``refs/heads/main``.

    Returns:
        str | None: The full commit id, or None when the ref doesn't exist.
    """
    for _ in range(5):  # a symbolic ref names another ref
        value = (
            _read(dirs.git_dir / ref)
            or _read(dirs.common_dir / ref)
            or _packed_ref(dirs.common_dir, ref)
        )
        if value is None or not value.startswith("ref:"):
            return value if value and _is_commit_id(value) else None
        ref = value.removeprefix("ref:").strip()
    return None


def current_head(path: str | Path) -> str | None:
    """The short commit id the checkout at ``path`` is on now, or None."""
    dirs = find_git_dirs(Path(path))
    commit = read_head(dirs)[0] if dirs else None
    return commit[:SHORT] if commit else None


def run_git(
    work_tree: Path,
    commands: dict[str, list[str]],
    *,
    git: str = "git",
    timeout: float = GIT_TIMEOUT_SECONDS,
) -> dict[str, str | None]:
    """Run git commands in ``work_tree`` side by side.

    The server's stdin is its MCP channel, so git gets none. Optional locks
    are off, so ``git status`` doesn't write the index another git may be
    using.

    Args:
        work_tree: The checkout to run them in.
        commands: Each command's arguments (without ``git``), by name.
        git: The git executable.
        timeout: How long they may take together.

    Returns:
        dict[str, str | None]: Each command's output, stripped; None for one
        that couldn't start, failed, or ran out of time.
    """
    env = {k: v for k, v in os.environ.items() if k not in _GIT_LOCATION_VARIABLES}
    env["GIT_OPTIONAL_LOCKS"] = "0"
    running: dict[str, subprocess.Popen[bytes] | None] = {}
    for name, args in commands.items():
        try:
            running[name] = subprocess.Popen(
                [git, *args],
                cwd=work_tree,
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.DEVNULL,
                creationflags=_NO_WINDOW,
            )
        except OSError:
            running[name] = None
    deadline = time.monotonic() + timeout
    return {
        name: _output(process, deadline - time.monotonic())
        for name, process in running.items()
    }


def full_version(
    release: str, commit: str | None, commits: int | None, dirty: bool | None
) -> str:
    """The release version with the commit's local part.

    Args:
        release: The release version, e.g. ``1.7.0``.
        commit: The full or short commit id, if any.
        commits: The number of commits in its history, if known.
        dirty: Whether the package's files differ from it.

    Returns:
        str: e.g. ``1.7.0+737.gb4d6d1f``, ``1.7.0+737.gb4d6d1f.dirty``,
        ``1.7.0+gb4d6d1f`` without a count, or ``1.7.0`` without a commit.
    """
    if not commit:
        return release
    parts = [str(commits)] if commits is not None else []
    parts.append(f"g{commit[:SHORT]}")
    if dirty:
        parts.append("dirty")
    return f"{release}+{'.'.join(parts)}"


def read_build_info(checkout: Path = CHECKOUT, *, git: str = "git") -> BuildInfo:
    """Read which code runs from ``checkout``.

    Args:
        checkout: The folder that would hold ``.git`` and ``pyproject.toml``.
        git: The git executable.

    Returns:
        BuildInfo: The version, commit and process facts.
    """
    fields: dict[str, Any] = {
        "version": __version__,
        "commit": None,
        "branch": None,
        "dirty": None,
        "commit_date": None,
        "commits": None,
        "started_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "python": platform.python_version(),
        "pid": os.getpid(),
        "path": str(Path(__file__).resolve().parent),
    }
    dirs = find_git_dirs(checkout)
    if dirs is None:
        return BuildInfo(**fields)
    commit, branch = read_head(dirs)
    fields.update(branch=branch, path=str(checkout))
    revision = commit or "HEAD"
    commands = {
        "commits": ["rev-list", "--count", revision],
        "date": ["show", "-s", "--format=%cI", revision],
        "status": ["status", "--porcelain", "--untracked-files=no", "--", PACKAGE_PATH],
    }
    if commit is None:  # refs git keeps where the files don't show them
        commands["commit"] = ["rev-parse", "--verify", "--quiet", "HEAD"]
    found = run_git(checkout, commands, git=git)
    commit = commit or found.get("commit")
    if not commit:  # a new branch with no commits yet
        return BuildInfo(**fields)
    count, status = found["commits"], found["status"]
    commits = int(count) if count and count.isdigit() else None
    dirty = None if status is None else bool(status)
    fields.update(
        version=full_version(__version__, commit, commits, dirty),
        commit=commit[:SHORT],
        dirty=dirty,
        commit_date=found["date"],
        commits=commits,
    )
    return BuildInfo(**fields)


@cache
def build_info() -> BuildInfo:
    """This process's :class:`BuildInfo`, read on the first call and kept."""
    return read_build_info()


def _read(path: Path) -> str | None:
    """A small text file's stripped content, or None when it can't be read."""
    try:
        return path.read_text(encoding="utf-8").strip()
    except (OSError, ValueError):
        return None


def _packed_ref(common_dir: Path, ref: str) -> str | None:
    """The commit id ``packed-refs`` gives ``ref``, or None."""
    for line in (_read(common_dir / "packed-refs") or "").splitlines():
        commit, _, name = line.partition(" ")
        if name == ref:
            return commit
    return None


def _is_commit_id(value: str) -> bool:
    """Whether ``value`` is a full SHA-1 or SHA-256 commit id."""
    return len(value) in (40, 64) and all(c in "0123456789abcdef" for c in value)


def _output(process: subprocess.Popen[bytes] | None, timeout: float) -> str | None:
    """A started git's stripped output, or None when it failed or ran too long."""
    if process is None:
        return None
    try:
        stdout, _ = process.communicate(timeout=max(timeout, 0.0))
    except subprocess.TimeoutExpired:
        process.kill()
        process.communicate()
        return None
    if process.returncode != 0:
        return None
    return stdout.decode("utf-8", "replace").strip()
