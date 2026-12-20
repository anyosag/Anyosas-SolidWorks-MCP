"""Tests for the server's version and commit (solidworks_mcp.build_info)."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from solidworks_mcp import build_info as build_info_module
from solidworks_mcp.build_info import (
    PACKAGE_PATH,
    BuildInfo,
    GitDirs,
    build_info,
    current_head,
    find_git_dirs,
    full_version,
    read_build_info,
    read_head,
    resolve_ref,
    run_git,
)
from solidworks_mcp.version import CHECKOUT, __version__

SHA = "b4d6d1f8a2c94e0b7f5d3c1a9e8b7d6c5f4e3d2a"
OTHER = "0a1b2c3d4e5f60718293a4b5c6d7e8f901234567"


def _write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _repo(
    root: Path,
    head: str = "ref: refs/heads/main",
    refs: dict[str, str] | None = None,
    packed: str | None = None,
) -> GitDirs:
    """A checkout with a ``.git`` folder holding the given files."""
    git = root / ".git"
    _write(git / "HEAD", head + "\n")
    for name, value in (refs or {}).items():
        _write(git / name, value + "\n")
    if packed is not None:
        _write(git / "packed-refs", packed)
    return GitDirs(root, git, git)


# -- finding the git folders ---------------------------------------------------


def test_a_git_folder_is_its_own_common_folder(tmp_path):
    _repo(tmp_path)
    assert find_git_dirs(tmp_path) == GitDirs(
        tmp_path, tmp_path / ".git", tmp_path / ".git"
    )


def test_a_worktree_follows_its_git_file_and_commondir(tmp_path):
    main_git = tmp_path / "main" / ".git"
    worktree_git = main_git / "worktrees" / "feature"
    _write(worktree_git / "commondir", "../..\n")
    checkout = tmp_path / "feature"
    _write(checkout / ".git", f"gitdir: {worktree_git}\n")

    dirs = find_git_dirs(checkout)

    assert dirs == GitDirs(checkout, worktree_git.resolve(), main_git.resolve())


def test_a_relative_gitdir_is_read_from_the_checkout(tmp_path):
    _write(tmp_path / "repo.git" / "HEAD", "ref: refs/heads/main\n")
    checkout = tmp_path / "work"
    _write(checkout / ".git", "gitdir: ../repo.git\n")

    dirs = find_git_dirs(checkout)

    assert dirs is not None
    assert dirs.git_dir == dirs.common_dir == (tmp_path / "repo.git").resolve()


def test_no_checkout_without_a_usable_git(tmp_path):
    assert find_git_dirs(tmp_path) is None
    _write(tmp_path / ".git", "not a pointer\n")
    assert find_git_dirs(tmp_path) is None


# -- reading HEAD ----------------------------------------------------------------


def test_head_on_a_branch_reads_its_loose_ref(tmp_path):
    dirs = _repo(tmp_path, refs={"refs/heads/main": SHA})
    assert read_head(dirs) == (SHA, "main")


def test_head_on_a_branch_reads_packed_refs(tmp_path):
    packed = (
        "# pack-refs with: peeled fully-peeled sorted\n"
        f"{OTHER} refs/heads/feature\n"
        f"{SHA} refs/heads/main\n"
        f"^{OTHER}\n"
    )
    dirs = _repo(tmp_path, packed=packed)
    assert read_head(dirs) == (SHA, "main")


def test_a_loose_ref_wins_over_packed_refs(tmp_path):
    dirs = _repo(
        tmp_path, refs={"refs/heads/main": OTHER}, packed=f"{SHA} refs/heads/main\n"
    )
    assert read_head(dirs)[0] == OTHER


def test_a_worktree_head_with_the_main_repositorys_refs(tmp_path):
    common = tmp_path / "main" / ".git"
    own = common / "worktrees" / "feature"
    _write(own / "HEAD", "ref: refs/heads/feature\n")
    _write(common / "refs" / "heads" / "feature", SHA + "\n")
    dirs = GitDirs(tmp_path / "feature", own, common)
    assert read_head(dirs) == (SHA, "feature")


def test_a_detached_head_has_no_branch(tmp_path):
    assert read_head(_repo(tmp_path, head=SHA)) == (SHA, None)
    assert read_head(_repo(tmp_path, head="garbage")) == (None, None)


def test_a_missing_head_or_a_new_branch_has_no_commit(tmp_path):
    dirs = GitDirs(tmp_path, tmp_path / ".git", tmp_path / ".git")
    assert read_head(dirs) == (None, None)
    assert read_head(_repo(tmp_path)) == (None, "main")


def test_symbolic_refs_are_followed_but_not_forever(tmp_path):
    dirs = _repo(
        tmp_path,
        refs={
            "refs/heads/alias": "ref: refs/heads/main",
            "refs/heads/main": SHA,
            "refs/heads/loop": "ref: refs/heads/loop",
            "refs/heads/bad": "not-a-commit",
        },
    )
    assert resolve_ref(dirs, "refs/heads/alias") == SHA
    assert resolve_ref(dirs, "refs/heads/loop") is None
    assert resolve_ref(dirs, "refs/heads/bad") is None
    assert resolve_ref(dirs, "refs/heads/missing") is None


def test_current_head_is_the_short_commit_now(tmp_path):
    _repo(tmp_path, refs={"refs/heads/main": SHA})
    assert current_head(tmp_path) == SHA[:7]
    assert current_head(str(tmp_path / "elsewhere")) is None
    _write(tmp_path / ".git" / "HEAD", "ref: refs/heads/new\n")
    assert current_head(tmp_path) is None


# -- the version string ----------------------------------------------------------


@pytest.mark.parametrize(
    ("commit", "commits", "dirty", "expected"),
    [
        (SHA, 736, False, "1.7.0+736.gb4d6d1f"),
        (SHA, 736, True, "1.7.0+736.gb4d6d1f.dirty"),
        (SHA, None, None, "1.7.0+gb4d6d1f"),
        (None, None, None, "1.7.0"),
    ],
)
def test_full_version(commit, commits, dirty, expected):
    assert full_version("1.7.0", commit, commits, dirty) == expected


def test_describe_is_one_line():
    info = _info(branch="main", commit_date="2026-12-15T21:53:51-05:00")
    assert info.describe() == (
        "1.7.0+736.gb4d6d1f (main, 2026-12-15T21:53:51-05:00) from C:/work"
    )
    assert _info(branch=None, commit_date=None).describe() == (
        "1.7.0+736.gb4d6d1f from C:/work"
    )


def _info(**fields: Any) -> BuildInfo:
    values: dict[str, Any] = {
        "version": "1.7.0+736.gb4d6d1f",
        "commit": "b4d6d1f",
        "branch": "main",
        "dirty": False,
        "commit_date": None,
        "commits": 736,
        "started_at": "2026-12-19T09:00:00-05:00",
        "python": "3.13.18",
        "pid": 1,
        "path": "C:/work",
    }
    return BuildInfo(**{**values, **fields})


# -- running git -----------------------------------------------------------------


def test_run_git_gives_each_commands_output_or_none(tmp_path, monkeypatch):
    monkeypatch.setenv("GIT_DIR", "somewhere-else")
    found = run_git(
        tmp_path,
        {
            "env": [
                "-c",
                "import os; print(os.environ.get('GIT_DIR'), "
                "os.environ['GIT_OPTIONAL_LOCKS'], os.getcwd())",
            ],
            "failed": ["-c", "raise SystemExit(1)"],
            "slow": ["-c", "import time; time.sleep(30)"],
        },
        git=sys.executable,
        timeout=3.0,
    )

    assert found["env"] == f"None 0 {tmp_path}"
    assert found["failed"] is None
    assert found["slow"] is None


def test_run_git_without_git(tmp_path):
    missing = str(tmp_path / "no-git.exe")
    assert run_git(tmp_path, {"a": ["status"]}, git=missing) == {"a": None}


# -- reading the build info ------------------------------------------------------


class _Git:
    """A stand-in for run_git that records the commands and answers them."""

    def __init__(self, **answers: str | None) -> None:
        self.answers = answers
        self.commands: dict[str, list[str]] = {}

    def __call__(self, work_tree: Path, commands: dict[str, list[str]], **_: Any):
        self.commands = commands
        return {name: self.answers.get(name) for name in commands}


def test_a_checkout_reports_its_commit(tmp_path, monkeypatch):
    _repo(tmp_path, refs={"refs/heads/main": SHA})
    git = _Git(commits="736", date="2026-12-15T21:53:51-05:00", status="")
    monkeypatch.setattr(build_info_module, "run_git", git)

    info = read_build_info(tmp_path)

    assert info.version == f"{__version__}+736.gb4d6d1f"
    assert (info.commit, info.branch, info.dirty, info.commits) == (
        "b4d6d1f",
        "main",
        False,
        736,
    )
    assert info.commit_date == "2026-12-15T21:53:51-05:00"
    assert info.path == str(tmp_path)
    assert info.pid == os.getpid()
    assert info.python == ".".join(map(str, sys.version_info[:3]))
    assert git.commands == {
        "commits": ["rev-list", "--count", SHA],
        "date": ["show", "-s", "--format=%cI", SHA],
        "status": ["status", "--porcelain", "--untracked-files=no", "--", PACKAGE_PATH],
    }


def test_changed_package_files_make_it_dirty(tmp_path, monkeypatch):
    _repo(tmp_path, refs={"refs/heads/main": SHA})
    git = _Git(commits="736", status="M src/solidworks_mcp/server.py")
    monkeypatch.setattr(build_info_module, "run_git", git)

    info = read_build_info(tmp_path)

    assert info.dirty is True
    assert info.version.endswith("+736.gb4d6d1f.dirty")


def test_without_git_the_commit_still_shows(tmp_path, monkeypatch):
    _repo(tmp_path, head=SHA)
    monkeypatch.setattr(build_info_module, "run_git", _Git(commits="not a number"))

    info = read_build_info(tmp_path)

    assert info.version == f"{__version__}+gb4d6d1f"
    assert (info.commit, info.branch, info.dirty, info.commits) == (
        "b4d6d1f",
        None,
        None,
        None,
    )


def test_git_finds_a_commit_the_files_dont_show(tmp_path, monkeypatch):
    _repo(tmp_path)  # refs/heads/main isn't a file (a reftable repository)
    git = _Git(commit=SHA, commits="5", status="")
    monkeypatch.setattr(build_info_module, "run_git", git)

    info = read_build_info(tmp_path)

    assert info.version == f"{__version__}+5.gb4d6d1f"
    assert git.commands["commit"] == ["rev-parse", "--verify", "--quiet", "HEAD"]
    assert git.commands["commits"] == ["rev-list", "--count", "HEAD"]


def test_a_branch_with_no_commits_reports_the_release(tmp_path, monkeypatch):
    _repo(tmp_path)
    monkeypatch.setattr(build_info_module, "run_git", _Git())

    info = read_build_info(tmp_path)

    assert info.version == __version__
    assert (info.commit, info.branch, info.dirty) == (None, "main", None)
    assert info.path == str(tmp_path)


def test_an_installed_copy_reports_the_release(tmp_path):
    info = read_build_info(tmp_path)

    assert info.version == __version__
    assert info.commit is None and info.branch is None
    assert info.path == str(Path(build_info_module.__file__).resolve().parent)


def test_build_info_is_read_once():
    assert build_info() is build_info()


@pytest.mark.skipif(
    shutil.which("git") is None or find_git_dirs(CHECKOUT) is None,
    reason="needs git and a git checkout of this repository",
)
def test_this_checkout_matches_git():
    def git(*args: str) -> str:
        return subprocess.run(
            ["git", *args], cwd=CHECKOUT, capture_output=True, text=True, check=True
        ).stdout.strip()

    info = read_build_info()

    assert info.commit == git("rev-parse", "HEAD")[:7]
    assert info.commits == int(git("rev-list", "--count", "HEAD"))
    branch = git("branch", "--show-current") or None
    assert info.branch == branch
    assert info.version.startswith(f"{__version__}+{info.commits}.g{info.commit}")
