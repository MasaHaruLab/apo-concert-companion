"""Commit archive changes and push, so ChatGPT reads the latest state from GitHub."""
from __future__ import annotations

import os
import subprocess
import threading

from .config import Config

_lock = threading.Lock()


def _git(cfg: Config, *args: str, check: bool = True) -> subprocess.CompletedProcess:
    env = {**os.environ, "LC_ALL": "C"}  # English messages so error text can be matched
    return subprocess.run(["git", "-C", str(cfg.root), *args], capture_output=True, text=True, check=check, env=env)


def _remote(cfg: Config) -> str:
    # A LaunchAgent cannot rely on an interactive HTTPS credential helper.
    return os.environ.get("CM_GIT_REMOTE") or cfg.section("github").get("git_remote") or "origin"


def current_branch(cfg: Config) -> str:
    """Configured branch if it exists on origin, otherwise the branch checked out here."""
    here = _git(cfg, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip()
    want = os.environ.get("CM_GIT_BRANCH") or cfg.section("github").get("branch")
    if want and want != here and not _git(cfg, "ls-remote", "--heads", _remote(cfg), want, check=False).stdout.strip():
        return here
    return want or here


# Captured at import so publication checks always talk to real git.
_run = subprocess.run


def ensure_current(cfg: Config) -> str:
    """Refuse to publish from a checkout that is behind its published branch.

    A stale working copy once redeployed production three times a day while its
    own pulls were failing; deploying now requires that the remote head is
    already part of this checkout.
    """
    if not (cfg.root / ".git").exists():
        return "not a git checkout"
    env = {**os.environ, "LC_ALL": "C"}
    branch = current_branch(cfg)
    fetched = _run(["git", "-C", str(cfg.root), "fetch", "--quiet", _remote(cfg), branch],
                   capture_output=True, text=True, env=env)
    if fetched.returncode != 0:
        raise RuntimeError(f"cannot confirm this checkout is current before publishing: {fetched.stderr[-300:]}")
    behind = _run(["git", "-C", str(cfg.root), "merge-base", "--is-ancestor", "FETCH_HEAD", "HEAD"],
                  capture_output=True, text=True, env=env)
    if behind.returncode != 0:
        raise RuntimeError(f"this checkout is behind {branch}; publishing from it is refused")
    return f"current with {branch}"


def pull(cfg: Config) -> str:
    """Bring in files ChatGPT wrote directly to GitHub (e.g. discussion/*.md)."""
    with _lock:
        p = _git(cfg, "pull", "--rebase", "--autostash", _remote(cfg), current_branch(cfg), check=False)
        if p.returncode != 0:
            _git(cfg, "rebase", "--abort", check=False)
            raise RuntimeError(f"git pull failed: {p.stderr[-800:]}")
        return p.stdout.strip().splitlines()[-1] if p.stdout.strip() else "up to date"


def _rebuild_indexes(cfg: Config) -> None:
    """Regenerate navigation after any GitHub-side discussion write-back."""
    from .archive import Archive
    from . import indexer
    indexer.build(Archive(cfg))


def sync(cfg: Config, message: str, push: bool = True) -> str:
    with _lock:
        branch = current_branch(cfg) if push else None
        if push:
            pull = _git(cfg, "pull", "--rebase", "--autostash", _remote(cfg), branch, check=False)
            if pull.returncode != 0 and "couldn't find remote ref" not in pull.stderr:
                _git(cfg, "rebase", "--abort", check=False)
                raise RuntimeError(f"git pull --rebase failed: {pull.stderr[-800:]}")
        # ChatGPT may have written discussion/*.md directly to GitHub.  Build only
        # after that pull, so README and index.json describe the current archive.
        _rebuild_indexes(cfg)
        _git(cfg, "add", "concerts")
        # English editions belong to the same archive revision as their sources.
        root = getattr(cfg, "root", None)
        if root is not None and (root / "content/en").is_dir():
            _git(cfg, "add", "content/en")
        if _git(cfg, "diff", "--cached", "--quiet", check=False).returncode == 0:
            committed = False
        else:
            _git(cfg, "commit", "-m", message)
            committed = True
        if not push:
            return "committed" if committed else "nothing to commit"
        for attempt in range(4):
            p = _git(cfg, "push", "-u", _remote(cfg), f"HEAD:{branch}", check=False)
            if p.returncode == 0:
                return f"pushed to {branch}" + ("" if committed else " (no new commit)")
            import time
            time.sleep(2 ** (attempt + 1))
        raise RuntimeError(f"git push failed: {p.stderr[-800:]}")
