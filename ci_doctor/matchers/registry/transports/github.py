"""A registry in a GitHub repository, read through the API so a private one works too.

`github://owner/repo[/folder][@ref]`. A raw.githubusercontent.com URL serves only public
repositories, and a token in an `https://` location would sit in the config. Here the
config names where the token is, and :func:`authorize` attaches it to requests for
`API_HOST` alone: whoever edits a registry's location can't have the token sent elsewhere.
"""

import functools
import os
import re
from collections.abc import Callable, Mapping
from urllib.parse import quote

import httpx

from ci_doctor.config.schemas.matchers import MatchersConfig
from ci_doctor.errors import SetupError
from ci_doctor.matchers.registry.transports import Unreachable
from ci_doctor.matchers.registry.transports.http import HttpTransport
from ci_doctor.providers.tokens import read_token

# ponytail: github.com only; GitHub Enterprise Server needs a trusted, non-repo setting for its host.
API_HOST = "api.github.com"

_SEGMENT = r"(?!\.{1,2}(?:[/@]|$))[\w.-]+"
_LOCATION = re.compile(
    rf"github://(?P<repo>{_SEGMENT}/{_SEGMENT})(?P<folder>(?:/{_SEGMENT})*)/?(?:@(?P<ref>[\w./+-]+))?",
    re.ASCII,
)


class GitHubTransport(HttpTransport):
    """GET a registry's files from GitHub's repository contents API."""

    headers = {"accept": "application/vnd.github.raw+json", "x-github-api-version": "2022-11-28"}  # noqa: RUF012 - typed ClassVar on the base

    def locate(self, value: str) -> str:
        """Check the location's shape.

        Args:
            value: As written under `matchers.registries`.

        Returns:
            The location, without a trailing `/` on its folder.

        Raises:
            SetupError: If it isn't `github://owner/repo[/folder][@ref]`.
        """
        m = _match(value)
        return f"github://{m['repo']}{m['folder']}" + (f"@{m['ref']}" if m["ref"] else "")

    def _url(self, location: str, rel: str) -> str:
        """The contents API URL of one file, at the location's ref or the default branch."""
        m = _match(location)
        url = f"https://{API_HOST}/repos/{m['repo']}/contents{m['folder']}/{quote(rel)}"
        return url + (f"?ref={quote(m['ref'], safe='')}" if m["ref"] else "")

    def _refused(self, rel: str, resp: httpx.Response) -> SetupError:
        """GitHub's answer, with what to check: it hides a private repository behind a 404."""
        status, sent = resp.status_code, "authorization" in resp.request.headers
        if status == 429 or (status == 403 and _rate_limited(resp)):
            hint = "" if sent else "; a token raises the limit (`matchers.github_token_env`)"
            return Unreachable(f"GET {rel}: HTTP {status}, GitHub's rate limit is used up{hint}")
        if status == 401:
            return SetupError(f"GET {rel}: HTTP 401, GitHub rejected the token")
        if status in (403, 404):
            hint = (
                "check the repository, folder and ref, and that the token has read access to its contents"
                if sent
                else "check the repository, folder and ref; a private one needs a token, "
                "in the variable `matchers.github_token_env` names"
            )
            return SetupError(f"GET {rel}: HTTP {status}, {hint}")
        return super()._refused(rel, resp)


def _match(location: str) -> re.Match[str]:
    """Split a `github://` location into its parts.

    Args:
        location: As configured, or from `locate`.

    Returns:
        The match, with groups `repo`, `folder` and `ref`.

    Raises:
        SetupError: If the location has another shape.
    """
    if m := _LOCATION.fullmatch(location):
        return m
    raise SetupError("write it as github://owner/repo[/folder][@ref]")


def _rate_limited(resp: httpx.Response) -> bool:
    """Whether a 403 is a rate limit rather than a refusal.

    Args:
        resp: The response.

    Returns:
        True for a used-up quota or a secondary limit's `Retry-After`.
    """
    return resp.headers.get("x-ratelimit-remaining") == "0" or "retry-after" in resp.headers


def authorize(
    cfg: MatchersConfig, environ: Mapping[str, str] | None = None
) -> Callable[[httpx.Request], None]:
    """An httpx request hook that adds the registry token to requests for `API_HOST`, and no other.

    It runs on each request, redirects included, and looks at the host really asked.

    Args:
        cfg: The `matchers:` block, naming where the token is.
        environ: Where the token is read from. Defaults to `os.environ`.

    Returns:
        The hook. The token is read on the first request that needs it.
    """

    @functools.cache
    def token() -> str:
        env = os.environ if environ is None else environ
        return (read_token(cfg.github_token_file, cfg.github_token_env, env) or "").strip()

    def hook(request: httpx.Request) -> None:
        if request.url.scheme == "https" and request.url.host == API_HOST and token():
            request.headers["authorization"] = f"Bearer {token()}"

    return hook
