"""Small git helpers shared by ``sync_shared.py`` and ``port_core.py``.

Work happens in a throwaway detached worktree, so a pack repository's own
working tree and checked-out branch are never touched, and nothing is ever
pushed: every result is a local branch.
"""

import contextlib
import os
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "ci"))

from ci_common import CIError  # noqa: E402,F401


def _env() -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    env.setdefault("GIT_COMMITTER_NAME", "Simaptic pack tools")
    env.setdefault("GIT_COMMITTER_EMAIL", "noreply@bc-security.org")
    env.setdefault("GIT_AUTHOR_NAME", env["GIT_COMMITTER_NAME"])
    env.setdefault("GIT_AUTHOR_EMAIL", env["GIT_COMMITTER_EMAIL"])
    return env


def git(repo, *args, input=None, check=True, text=True):
    """Run git in ``repo``; text mode unless ``input`` is bytes or ``text`` is
    False (then stdout is bytes)."""
    binary = isinstance(input, bytes) or not text
    result = subprocess.run(
        [
            "git",
            "-c",
            "commit.gpgsign=false",
            "-c",
            "core.autocrlf=false",
            "-C",
            str(repo),
            *args,
        ],
        input=input,
        capture_output=True,
        text=not binary,
        env=_env(),
        check=False,
    )
    if check and result.returncode:
        err = result.stderr
        if isinstance(err, bytes):
            err = err.decode(errors="replace")
        raise CIError(f"git {' '.join(args[:3])} failed in {repo}: {err.strip()}")
    return result


def branch_exists(repo, branch: str) -> bool:
    return (
        git(
            repo, "rev-parse", "--verify", "-q", f"refs/heads/{branch}", check=False
        ).returncode
        == 0
    )


def tree_files(repo, rev: str = "HEAD") -> set[str]:
    out = git(repo, "ls-tree", "-r", "--name-only", "-z", rev).stdout
    return {p for p in out.split("\0") if p}


@contextlib.contextmanager
def branch_worktree(repo, branch: str):
    """A worktree on a new ``branch`` (from HEAD) of ``repo``. On a clean exit
    the branch is kept; on an exception it is deleted. The worktree is always
    removed."""
    if branch_exists(repo, branch):
        raise CIError(f"{repo}: branch {branch} already exists")
    tmp = Path(tempfile.mkdtemp(prefix="pack-tools-"))
    work = tmp / "wt"
    git(repo, "worktree", "add", "-q", "-b", branch, str(work), "HEAD")
    ok = False
    try:
        yield work
        ok = True
    finally:
        git(repo, "worktree", "remove", "--force", str(work), check=False)
        git(repo, "worktree", "prune", check=False)
        if not ok:
            git(repo, "branch", "-D", branch, check=False)
        with contextlib.suppress(OSError):
            tmp.rmdir()
