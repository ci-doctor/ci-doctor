"""What a registry read through a git host's API shares: its errors, and who gets its token.

A token is bound to an API's URL by :func:`authorize`, never to a registry: a registry's
location is repository content, and whoever edits it can't have the token sent elsewhere.
"""

import functools
import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from importlib import import_module
from typing import ClassVar

import httpx

from ci_doctor.config.schemas.matchers import MatchersConfig
from ci_doctor.errors import SetupError
from ci_doctor.matchers.registry.transports import Unreachable
from ci_doctor.matchers.registry.transports.http import HttpTransport

#: One path segment of a location, `.` and `..` excluded.
SEGMENT = r"(?!\.{1,2}(?:[/@]|$))[\w.-]+"
#: A branch, tag or commit.
REF = r"[\w./+-]+"

#: The modules whose `grant` says which token goes where.
_FORGES = (
    "ci_doctor.matchers.registry.transports.github",
    "ci_doctor.matchers.registry.transports.gitlab",
)


@dataclass(frozen=True)
class Grant:
    """A token, and the only URLs it may be sent to.

    Attributes:
        prefix: The API's URL, ending in `/`.
        headers: The headers carrying the token; empty when there is none.
    """

    prefix: str
    headers: Mapping[str, str]


class ForgeTransport(HttpTransport):
    """GET a registry's files from a git host's API."""

    #: The host's name, for messages.
    vendor: ClassVar[str]
    #: How a location is written, for messages.
    shape: ClassVar[str]
    #: The whole location, for `fullmatch`.
    pattern: ClassVar[re.Pattern[str]]
    #: Header names that carry a token.
    token_headers: ClassVar[tuple[str, ...]]
    #: The config key naming the token's variable, for messages.
    token_key: ClassVar[str]

    def _parts(self, location: str) -> re.Match[str]:
        """Split a location into `pattern`'s groups.

        Args:
            location: As configured, or from `locate`.

        Returns:
            The match.

        Raises:
            SetupError: If the location has another shape.
        """
        if m := self.pattern.fullmatch(location):
            return m
        raise SetupError(f"write it as {self.shape}")

    def _refused(self, rel: str, resp: httpx.Response) -> SetupError:
        """The host's answer, with what to check: a private repository is hidden behind a 404."""
        status = resp.status_code
        sent = any(name in resp.request.headers for name in self.token_headers)
        if status == 429 or (status == 403 and _rate_limited(resp)):
            hint = "" if sent else f"; a token raises the limit (`{self.token_key}`)"
            return Unreachable(f"GET {rel}: HTTP {status}, {self.vendor}'s rate limit is used up{hint}")
        if status == 401:
            return SetupError(f"GET {rel}: HTTP 401, {self.vendor} rejected the token")
        if status in (403, 404):
            hint = (
                self._denied()
                if sent
                else ("a private one needs a token, in the variable `" + self.token_key + "` names")
            )
            return SetupError(f"GET {rel}: HTTP {status}, check the repository, folder and ref; {hint}")
        return super()._refused(rel, resp)

    def _denied(self) -> str:
        """What to check when the host refused a request that carried a token."""
        return "check that the token has read access to it"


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
    """An httpx request hook that adds each host's token to requests for its API, and no other.

    It runs on each request, redirects included, and looks at the URL really asked.

    Args:
        cfg: The `matchers:` block, naming where the tokens are.
        environ: Where they are read from. Defaults to `os.environ`.

    Returns:
        The hook. The tokens are read once, on the first request.
    """

    @functools.cache
    def grants() -> list[Grant]:
        env = os.environ if environ is None else environ
        return [import_module(name).grant(cfg, env) for name in _FORGES]

    def hook(request: httpx.Request) -> None:
        url = str(request.url)
        for grant in grants():
            if url.startswith(grant.prefix):
                request.headers.update(grant.headers)

    return hook
