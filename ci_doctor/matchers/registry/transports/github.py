"""A registry in a GitHub repository, read through the API so a private one works too.

`github://owner/repo[/folder][@ref]`. A raw.githubusercontent.com URL serves only public
repositories, and a token in an `https://` location would sit in the config.
"""

import re
from collections.abc import Mapping
from urllib.parse import quote

from ci_doctor.config.schemas.matchers import MatchersConfig
from ci_doctor.matchers.registry.transports.forge import REF, SEGMENT, ForgeTransport, Grant
from ci_doctor.providers.tokens import read_token

# ponytail: github.com only; GitHub Enterprise Server needs its host from the environment, as GitLab's is.
_API = "https://api.github.com/"


class GitHubTransport(ForgeTransport):
    """GET a registry's files from GitHub's repository contents API."""

    headers = {"accept": "application/vnd.github.raw+json", "x-github-api-version": "2022-11-28"}  # noqa: RUF012 - typed ClassVar on the base
    vendor = "GitHub"
    shape = "github://owner/repo[/folder][@ref]"
    pattern = re.compile(
        rf"github://(?P<repo>{SEGMENT}/{SEGMENT})(?P<folder>(?:/{SEGMENT})*)/?(?:@(?P<ref>{REF}))?", re.ASCII
    )
    token_headers = ("authorization",)
    token_key = "matchers.github_token_env"  # noqa: S105 - a config key

    def locate(self, value: str) -> str:
        """Check the location's shape.

        Args:
            value: As written under `matchers.registries`.

        Returns:
            The location, without a trailing `/` on its folder.

        Raises:
            SetupError: If it has another shape.
        """
        m = self._parts(value)
        return f"github://{m['repo']}{m['folder']}" + (f"@{m['ref']}" if m["ref"] else "")

    def _url(self, location: str, rel: str) -> str:
        """The contents API URL of one file, at the location's ref or the default branch."""
        m = self._parts(location)
        url = f"{_API}repos/{m['repo']}/contents{m['folder']}/{quote(rel)}"
        return url + (f"?ref={quote(m['ref'], safe='')}" if m["ref"] else "")


def grant(cfg: MatchersConfig, environ: Mapping[str, str]) -> Grant:
    """GitHub's token, for api.github.com alone.

    Args:
        cfg: The `matchers:` block, naming where the token is.
        environ: The environment to read.

    Returns:
        The grant.
    """
    token = (read_token(cfg.github_token_file, cfg.github_token_env, environ) or "").strip()
    return Grant(_API, {"authorization": f"Bearer {token}"} if token else {})
