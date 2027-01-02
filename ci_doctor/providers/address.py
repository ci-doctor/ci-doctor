"""The repository, run and job a pasted web address names.

Nothing here decides where a request goes: that is always the configured `base_url`. An address on
any other server is refused, so a pasted one can't take a token anywhere (invariant #14).
"""

import logging
import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from ci_doctor.config.schemas import Config
from ci_doctor.errors import SetupError
from ci_doctor.providers.hosts import HOSTS, base_url

log = logging.getLogger("ci_doctor.address")

_REPO = re.compile(r"[\w-][\w.-]*(?:/[\w-][\w.-]*)+", re.ASCII)
EXPECTED = "Give owner/name, or the run's URL."


class BadAddress(SetupError):
    """Not a repository or a run that can be read; the message says why."""


@dataclass(frozen=True)
class Address:
    """A parsed web address, not yet matched to a configured server.

    Attributes:
        site: The host, with its port when it has one of its own.
        path: The repository's path, after an instance's own prefix (`/gitlab`) if it has one.
        vendor: The `HOSTS` key whose run pages look like this; None for a repository's address.
        run_id: The run, or None when the address names only a repository or a job.
        job_id: The job, or None.
    """

    site: str
    path: str
    vendor: str | None = None
    run_id: str | None = None
    job_id: str | None = None


def is_address(text: str) -> bool:
    """Whether someone typed a web address, with or without `https://`, rather than an id or a name."""
    site, _, path = text.partition("/")
    return "://" in text or (
        "." in site
        and bool(path)
        and (
            site.lower() in [host.public for host in HOSTS.values()]
            or any(host.run_page.match(path) for host in HOSTS.values())
        )
    )


def parse(text: str) -> Address:
    """Read a run's, a job's or a repository's web address.

    Args:
        text: As pasted; :func:`is_address` said it is one.

    Returns:
        What it names.

    Raises:
        BadAddress: If it isn't a web address. Without the text, which can hold a password.
    """
    try:
        parts = urlsplit(text if "://" in text else f"https://{text}")
        site, port = parts.hostname, parts.port
    except ValueError:
        site, port = None, None
    if not site or parts.scheme not in ("http", "https"):
        raise BadAddress(f"That isn't a web address. {EXPECTED}")
    if port not in (None, 443):
        site = f"{site}:{port}"
    path = parts.path.strip("/")
    for vendor, host in HOSTS.items():
        if page := host.run_page.match(path):
            found = page.groupdict()
            if found.get("attempt"):
                log.warning(f"reading the run's latest attempt, not attempt {found['attempt']}")
            return Address(site, found["repo"], vendor, found.get("run"), found.get("job"))
    return Address(site, path.partition("/-/")[0].removesuffix(".git"))


def locate(address: Address, cfg: Config) -> tuple[str, str]:
    """Match an address to a configured server.

    Args:
        address: The parsed address.
        cfg: The effective config.

    Returns:
        The vendor, and the repository's path on its server.

    Raises:
        BadAddress: If no configured server is at that host, or the path names no repository.
    """
    for vendor in [address.vendor] if address.vendor else HOSTS:
        prefix = _prefix(vendor, getattr(cfg, vendor).base_url, address.site)
        if prefix is None or not f"{address.path}/".startswith(prefix):
            continue
        path = address.path.removeprefix(prefix)
        # A page inside a repository names it too, where a repository's path has a fixed depth.
        if depth := HOSTS[vendor].depth:
            path = "/".join(path.split("/")[:depth])
        return vendor, repository(path, vendor)
    setting = f"`{address.vendor}.base_url`" if address.vendor else "`github.base_url` or `gitlab.base_url`"
    raise BadAddress(
        f"{address.site} isn't a server ci-doctor is set up for. If it is yours, set {setting} in your config."
    )


def repository(name: str, vendor: str) -> str:
    """Check a repository's path.

    Raises:
        BadAddress: If it can't be one on that vendor's servers.
    """
    name = name.strip()
    depth = HOSTS[vendor].depth
    if not _REPO.fullmatch(name) or (depth and name.count("/") != depth - 1):
        raise BadAddress(f"That isn't a repository. {EXPECTED}")
    return name


def _prefix(vendor: str, configured: str, site: str) -> str | None:
    """The path a server's pages start with, `""` for most; None when `site` isn't this server."""
    parts = urlsplit(configured.rstrip("/"))
    own = parts._replace(netloc=parts.netloc.lower()).geturl()
    for prefix in ("", parts.path):
        try:
            if base_url(vendor, f"{parts.scheme}://{site}{prefix}") == own:
                return f"{prefix.strip('/')}/" if prefix else ""
        except ValueError:
            return None
    return None
