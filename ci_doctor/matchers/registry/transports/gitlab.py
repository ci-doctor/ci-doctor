"""A registry in a GitLab project, read through the API so a private one works too.

`gitlab://group/project[//folder][@ref]`; the `//` is there because groups nest. The
location doesn't say which GitLab: the config is repository content, and the server is
where the token goes. It comes from the environment instead: `CI_DOCTOR_MATCHERS_GITLAB_URL`,
else the `CI_SERVER_URL` GitLab gives every job, else gitlab.com.
"""

import os
import re
from collections.abc import Mapping
from urllib.parse import quote

import httpx

from ci_doctor.config.schemas.matchers import MatchersConfig
from ci_doctor.errors import SetupError
from ci_doctor.matchers.registry.transports.forge import REF, SEGMENT, ForgeTransport, Grant
from ci_doctor.providers.tokens import read_token

URL_ENV = "CI_DOCTOR_MATCHERS_GITLAB_URL"


class GitLabTransport(ForgeTransport):
    """GET a registry's files from GitLab's repository files API."""

    vendor = "GitLab"
    shape = "gitlab://group/project[//folder][@ref]"
    pattern = re.compile(
        rf"gitlab://(?P<repo>{SEGMENT}(?:/{SEGMENT})+)(?://(?P<folder>{SEGMENT}(?:/{SEGMENT})*))?/?(?:@(?P<ref>{REF}))?",
        re.ASCII,
    )
    token_headers = ("private-token", "job-token")
    token_key = "matchers.gitlab_token_env"  # noqa: S105 - a config key

    def locate(self, value: str) -> str:
        """Check the location's shape and add the server, so two servers never share a cache entry.

        Args:
            value: As written under `matchers.registries`.

        Returns:
            `gitlab://<server>/` and the location's parts.

        Raises:
            SetupError: If it has another shape, or the server's URL isn't https.
        """
        m = self._parts(value)
        folder = f"//{m['folder']}" if m["folder"] else ""
        return self._server() + m["repo"] + folder + (f"@{m['ref']}" if m["ref"] else "")

    def _url(self, location: str, rel: str) -> str:
        """The files API URL of one file, at the location's ref or the default branch."""
        m = self._parts("gitlab://" + location.removeprefix(self._server()))
        path = f"{m['folder']}/{rel}" if m["folder"] else rel
        return (
            f"{_base(os.environ)}api/v4/projects/{quote(m['repo'], safe='')}"
            f"/repository/files/{quote(path, safe='')}/raw?ref={quote(m['ref'] or 'HEAD', safe='')}"
        )

    def _denied(self) -> str:
        """What to check for a token GitLab refused; a job token has its own allowlist."""
        return (
            "check that the token has read access to it. A job token needs this project on that "
            "project's job token allowlist, and the pipeline's user to be a member there"
        )

    @staticmethod
    def _server() -> str:
        """A located registry's start: `gitlab://<host>/`."""
        return "gitlab://" + _base(os.environ).removeprefix("https://")


def _base(environ: Mapping[str, str]) -> str:
    """The GitLab server registries are read from.

    Args:
        environ: The environment to read.

    Returns:
        Its URL, ending in `/`.

    Raises:
        SetupError: If it isn't an `https://` URL: a token must not travel unencrypted.
    """
    for name in (URL_ENV, "CI_SERVER_URL"):
        if value := environ.get(name, "").strip():
            base = _normal(value)
            if not base:
                raise SetupError(f"{name} must be an https:// URL to read a gitlab:// registry")
            return base
    return "https://gitlab.com/"


def _normal(value: str) -> str:
    """A server URL in the form httpx sends it, so it compares as a prefix.

    Args:
        value: The URL as written.

    Returns:
        The URL ending in `/`, or an empty string if it isn't a plain `https://` URL.
    """
    try:
        url = httpx.URL(value)
    except httpx.InvalidURL:
        return ""
    if url.scheme != "https" or not url.host or url.userinfo or url.query or url.fragment:
        return ""
    return str(url).rstrip("/") + "/"


def grant(cfg: MatchersConfig, environ: Mapping[str, str]) -> Grant:
    """GitLab's token, for the environment's server alone.

    Args:
        cfg: The `matchers:` block, naming where the token is.
        environ: The environment to read.

    Returns:
        The grant: the configured token, else the job's own when the server is the one running the job.
    """
    try:
        base = _base(environ)
    except SetupError:  # only a gitlab:// registry needs it, and reading one reports this
        return Grant("https://gitlab.com/api/v4/", {})
    prefix = f"{base}api/v4/"
    if token := (read_token(cfg.gitlab_token_file, cfg.gitlab_token_env, environ) or "").strip():
        return Grant(prefix, {"private-token": token})
    job_token = environ.get("CI_JOB_TOKEN", "")
    if job_token and base == _normal(environ.get("CI_SERVER_URL", "")):
        return Grant(prefix, {"job-token": job_token})
    return Grant(prefix, {})
