"""What a repo's own config may not decide alone: which secret is read, and where it is sent.

You clone a repo, and its `.ci-doctor.yml` is in effect. It could name any environment variable as
the token and any server to send it to. So on a person's computer these settings count only once the
same value is in that person's environment or user config.
"""

import shlex
from collections.abc import Collection, Iterator
from typing import Any

import httpx

from ci_doctor.config.schemas import Config
from ci_doctor.providers.git_origin import origin
from ci_doctor.providers.hosts import HOSTS, base_url

_LOOPBACK = ("localhost", "127.0.0.1", "::1")


def unconfirmed(cfg: Config, theirs: dict, own: dict, uses: Collection[str]) -> str:
    """The settings of a repo's config that need this person's yes.

    Args:
        cfg: The effective config.
        theirs: What the repo's files set, merged.
        own: What the person set: user config, environment and flags, merged.
        uses: Whose secrets are about to be used: `ci`, `llm` or both.

    Returns:
        What the config does and how to allow it, or an empty string when there is nothing to ask.
    """
    risky = [*(_ci(cfg, theirs) if "ci" in uses else ()), *(_llm(cfg, theirs) if "llm" in uses else ())]
    asked = [(path, value, does) for path, value, does in risky if _at(own, path) != value]
    if not asked:
        return ""
    allow = " and ".join(f"CI_DOCTOR_{'__'.join(path).upper()}={_quoted(value)}" for path, value, _ in asked)
    told = "\n".join(f"This repo's config {does}." for *_, does in asked)
    return f"{told}\nIf you trust it, set {allow} in your environment."


def _ci(cfg: Config, theirs: dict) -> Iterator[tuple[tuple[str, ...], Any, str]]:
    """The risky settings for the CI system and the git host: path, value, and what it does."""
    for vendor in dict.fromkeys(v for v in (cfg.ci, cfg.scm_vendor) if v in HOSTS):
        block, label = getattr(cfg, vendor), HOSTS[vendor].label
        if _at(theirs, (vendor, "token_env")) is not None:
            yield (
                (vendor, "token_env"),
                block.token_env,
                f"reads your {label} token from {_quoted(block.token_env)}",
            )
        if _at(theirs, (vendor, "token_file")) is not None:
            yield (
                (vendor, "token_file"),
                block.token_file,
                f"reads your {label} token from the file {_quoted(block.token_file)}",
            )
        if _at(theirs, (vendor, "base_url")) is not None:
            public = base_url(vendor, HOSTS[vendor].public)
            remote = origin()[0]
            expected = [public, *([base_url(vendor, remote)] if remote else [])]
            if not _expected(block.base_url, expected, public):
                yield (
                    (vendor, "base_url"),
                    block.base_url,
                    f"sends your {label} token to {_quoted(block.base_url)}",
                )
        if _at(theirs, (vendor, "verify_ssl")) is not None and not block.verify_ssl:
            yield (vendor, "verify_ssl"), False, f"turns off the certificate check for {label}"


def _llm(cfg: Config, theirs: dict) -> Iterator[tuple[tuple[str, ...], Any, str]]:
    """The risky settings for the model, when one is called at all."""
    llm = cfg.llm
    if not (llm.enabled and llm.model):
        return
    if _at(theirs, ("llm", "api_key_env")) is not None:
        yield ("llm", "api_key_env"), llm.api_key_env, f"reads your LLM key from {_quoted(llm.api_key_env)}"
    remote = origin()[0]
    public = "https://api.openai.com"
    expected = [*([public] if llm.backend == "openai" else []), *([f"https://{remote}"] if remote else [])]
    for path, address in (
        (("llm", "api_base"), llm.api_base),
        (("llm", "azure", "endpoint"), llm.azure.endpoint if llm.azure else None),
    ):
        if _at(theirs, path) is not None and address and not _expected(address, expected, public, _LOOPBACK):
            yield path, address, f"sends your logs and LLM key to {_quoted(address)}"


def _expected(address: str, expected: list[str], public: str, local: Collection[str] = ()) -> bool:
    """Whether an address is on one of these hosts, and not plain http to the public one.

    Parsed by the library that connects, so both see the same host.
    """
    try:
        url = httpx.URL(address)
    except httpx.InvalidURL:
        return False
    if url.host == httpx.URL(public).host and url.scheme != "https":
        return False
    return url.host in {httpx.URL(e).host for e in expected} | set(local)


def _at(layer: dict, path: tuple[str, ...]) -> Any:  # noqa: ANN401 - unvalidated config
    node: Any = layer
    for part in path:
        node = node.get(part) if isinstance(node, dict) else None
    return node


def _quoted(value: object) -> str:
    """A value from someone else's file, safe to print and to paste into a shell."""
    if isinstance(value, bool):
        return str(value).lower()
    return shlex.quote("".join(c for c in str(value) if c.isprintable()))
