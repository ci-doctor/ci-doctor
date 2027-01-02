"""Repository identity from the local git checkout.

ci-doctor also runs on a laptop, where none of a CI system's predefined variables
exist. Rather than making the user export `GITHUB_REPOSITORY` / `CI_PROJECT_ID`
by hand, adapters fall back to whatever `origin` points at — and say so, loudly,
because a guessed repository is worth one warning line.

Shared by every adapter, so the guess is parsed once and identically. Lives here
rather than in `core/` only because it is I/O; it names no provider.
"""

import logging
import os
import subprocess
from functools import cache
from pathlib import Path
from urllib.parse import urlsplit

log = logging.getLogger("ci_doctor.git")


def checkout_root() -> Path | None:
    """The top folder of the git checkout the working directory is in.

    Returns:
        The nearest folder with a `.git`, or None outside a checkout. Also None when that folder is a
        parent owned by someone else: git doesn't trust one either, and in a shared folder such as
        `/tmp` anybody could have put it there.
    """
    here = Path.cwd()
    root = next((d for d in (here, *here.parents) if (d / ".git").exists()), None)
    if root in (None, here) or not hasattr(os, "getuid") or root.stat().st_uid == os.getuid():
        return root
    log.debug(f"{root} belongs to another user; not looking for the project there")
    return None


def origin() -> tuple[str | None, str | None]:
    """The host and the repository path of the `origin` remote.

    Returns:
        E.g. `("git.acme.com", "group/project")`, the host with its port when an https remote has
        one of its own. The host is None for a local path or an SSH
        alias; both are None outside a checkout or with no `origin`.
    """
    try:
        proc = subprocess.run(
            ["git", "remote", "get-url", "origin"],  # noqa: S607 — git off PATH is the point
            capture_output=True,
            text=True,
            timeout=5,
            check=False,  # a missing remote is an answer, not an error
        )
    except (OSError, subprocess.SubprocessError) as exc:  # no git, no repo, hung command
        log.debug(f"could not read git origin: {exc}")
        return None, None
    url = proc.stdout.strip().removesuffix(".git")
    # Two shapes: "https://host/group/project" and scp-style "git@host:group/project".
    # Splitting on the path (not a regex over the tail) keeps GitLab's nested groups.
    if "://" in url:
        try:
            parts = urlsplit(url)
            host, path, port = parts.hostname, parts.path, parts.port
        except ValueError:  # not an address git could use either
            return None, None
        # A web server's port is part of its address; an SSH port says nothing about it.
        if host and parts.scheme == "https" and port not in (None, 443):
            host = f"{host}:{port}"
    else:
        host, _, path = url.partition(":")
        host = host.rpartition("@")[2].lower()
    return host if host and path and "." in host else None, path.strip("/") or None


@cache
def origin_repo(env_var: str) -> str | None:
    """Derive "owner/name" (or "group/sub/project") from the `origin` remote.

    Args:
        env_var: Name of the variable that should have carried this, used in the
            warning so the user knows what to set to silence it.

    Returns:
        The repository path, or None outside a checkout / with no usable origin.
        Cached: the answer cannot change mid-run, and neither should the warning
        repeat once per job log.
    """
    _, repo = origin()
    if repo is None:
        return None
    log.warning(f"{env_var} is not set; using {repo!r} from git origin")
    return repo
