"""What is known of each vendor before connecting: its name, its public host, its API's address.

`init`, the setup checks and the rule on a repo's own settings (`config/trust.py`) read it.

Separate from `registry.py`'s tables, which build an adapter once all of this is configured.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from ci_doctor.config.schemas._base import NOT_AN_ADDRESS, web_address


@dataclass(frozen=True)
class Host:
    """One CI system that is also a git host.

    Attributes:
        label: Its name, as people write it.
        public: The public instance's host, as in a git remote.
        marker: The file or folder that says a repo uses its CI.
        api: Turns the address of an instance, as seen in a browser, into its `base_url`.
        repo_env: The variable its CI jobs have the repository in.
        run_page: Matches the path of a run's or a job's page, without the `/` before it.
        note_scope: What its token needs to post a note.
        depth: How many parts a repository's path has; None when it varies.
    """

    label: str
    public: str
    marker: str
    api: Callable[[str], str]
    repo_env: str
    run_page: re.Pattern[str]
    note_scope: str
    depth: int | None = None


def _github_api(address: str) -> str:
    """github.com and `<company>.ghe.com` serve the API on a host of its own, a GitHub Enterprise server on a path."""
    parts = urlsplit(address)
    if parts.netloc in ("github.com", "api.github.com"):
        return "https://api.github.com"
    if parts.netloc.endswith(".ghe.com"):
        return f"{parts.scheme}://api.{parts.netloc.removeprefix('api.')}"
    return address if parts.path else f"{address}/api/v3"


HOSTS: dict[str, Host] = {
    "github": Host(
        "GitHub",
        "github.com",
        ".github/workflows",
        _github_api,
        repo_env="GITHUB_REPOSITORY",
        run_page=re.compile(
            r"(?P<repo>[^/]+/[^/]+)/actions/runs/(?P<run>\d+)"
            r"(?:/attempts/(?P<attempt>\d+))?(?:/job/(?P<job>\d+))?(?:/|$)"
        ),
        note_scope="pull-requests: write",
        depth=2,
    ),
    "gitlab": Host(
        "GitLab",
        "gitlab.com",
        ".gitlab-ci.yml",
        lambda address: address,
        repo_env="CI_PROJECT_ID",
        run_page=re.compile(r"(?P<repo>.+?)/-/(?:pipelines/(?P<run>\d+)|jobs/(?P<job>\d+))(?:/|$)"),
        note_scope="api",
    ),
}


def likely(root: Path, remote_host: str | None) -> str:
    """The CI system a repo probably uses: by its files, then by its git remote, then the default.

    Args:
        root: The repo's directory.
        remote_host: The git remote's host, or None.

    Returns:
        A `HOSTS` key.
    """
    marked = [vendor for vendor, host in HOSTS.items() if (root / host.marker).exists()]
    named = [vendor for vendor in HOSTS if vendor in (remote_host or "")]
    return next(iter(marked if len(marked) == 1 else named or marked), next(iter(HOSTS)))


def base_url(vendor: str, address: str) -> str:
    """The `base_url` to save for an address someone typed.

    Args:
        vendor: A `HOSTS` key.
        address: As typed: with or without `https://`, as seen in a browser or the API's own.

    Returns:
        The API's address, without a `/` at the end.

    Raises:
        ValueError: If it is not a web address, or has a password or token in it.
    """
    address = address.strip()
    if "@" in address:
        raise ValueError("leave the password or token out: the address is saved in a file")
    parts = urlsplit(web_address(address if "://" in address else f"https://{address}"))
    if parts.scheme not in ("http", "https") or parts.query or parts.fragment:
        raise ValueError(NOT_AN_ADDRESS)
    return HOSTS[vendor].api(parts._replace(netloc=parts.netloc.lower()).geturl().rstrip("/"))
