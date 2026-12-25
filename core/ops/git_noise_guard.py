"""
Silence ccxt vendored toolz versioneer git stderr on repos with no commits.

CCXT imports toolz which runs `git describe` walking up to this project's
.git — prints "fatal: bad revision 'HEAD'" harmlessly when HEAD is missing.
"""

from __future__ import annotations

import os
import subprocess

_INSTALLED = False


def install_git_noise_guard() -> None:
    global _INSTALLED
    if _INSTALLED:
        return
    _INSTALLED = True

    repo = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
    git_dir = os.path.join(repo, ".git")
    if not os.path.isdir(git_dir):
        return

    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo,
            capture_output=True,
            timeout=2,
            check=False,
        )
        if proc.returncode == 0:
            return
    except Exception:
        pass

    _orig_popen = subprocess.Popen

    def _quiet_git_popen(*args, **kwargs):
        cmd = args[0] if args else kwargs.get("args")
        if isinstance(cmd, (list, tuple)) and cmd and str(cmd[0]) == "git":
            kwargs = dict(kwargs)
            kwargs["stderr"] = subprocess.DEVNULL
        return _orig_popen(*args, **kwargs)

    subprocess.Popen = _quiet_git_popen  # type: ignore[misc, assignment]
