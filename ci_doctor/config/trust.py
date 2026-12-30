"""What a repo's own config may not decide alone: which secret is read, and where it is sent.

You clone a repo, and its `.ci-doctor.yml` is in effect. It could name any environment variable as
the token and any server to send it to. So on a person's computer these settings count only once the
same value is in that person's environment or user config.
"""

import shlex
from collections.abc import Collection, Iterator
from typing import Any, Literal

import httpx

from ci_doctor.config.schemas import Config
from ci_doctor.providers.git_origin import origin
from ci_doctor.providers.hosts import HOSTS, base_url

#: Whose secrets a caller of `load_config` is about to use: the CI system's, the model's.
Uses = Collection[Literal["ci", "llm"]]
_LOOPBACK = ("localhost", "127.0.0.1", "::1")
#: What decides which model, and whose, gets the logs.
_MODEL_SERVER = (
    ("llm", "backend"),
    ("llm", "api_base"),
    ("llm", "azure", "endpoint"),
    ("llm", "gcp", "project"),
)


def unconfirmed(cfg: Config, theirs: dict, own: dict, uses: Uses) -> str:
    """The settings of a repo's config that need this person's yes.

    Args:
        cfg: The effective config.
        theirs: What the repo's files set, merged.
        own: What the person set: user config, environment and flags, merged.
        uses: Whose secrets are about to be used.

    Returns:
        What the config does and how to allow it, or an empty string when there is nothing to ask.
    """
    risky = [*(_ci(cfg) if "ci" in uses else ()), *(_llm(cfg) if "llm" in uses else ())]
    shipped = Config().model_dump()  # writing a default out chooses nothing
    asked = {
        path: (value, does)
        for path, value, does in risky
        if _at(theirs, path) is not None and value not in (_at(own, path), _at(shipped, path))
    }
    chose = any(_at(own, path) not in (None, _at(shipped, path)) for path in _MODEL_SERVER)
    # Also when a server is asked about above: allowing it is choosing one, and this would ask next.
    if "llm" in uses and cfg.llm.enabled and cfg.llm.model and (chose or asked.keys() & set(_MODEL_SERVER)):
        for path, value, does in _moved(cfg, theirs, own, shipped):
            asked.setdefault(path, (value, does))
    if not asked:
        return ""
    allow = " and ".join(
        f"CI_DOCTOR_{'__'.join(path).upper()}={_quoted(value)}" for path, (value, _) in asked.items()
    )
    told = "\n".join(f"This repo's config {does}." for _, does in asked.values())
    return f"{told}\nIf you trust it, set {allow} in your environment."


def _ci(cfg: Config) -> Iterator[tuple[tuple[str, ...], Any, str]]:
    """What decides about the CI system's and the git host's token: path, value, and what it does."""
    for vendor in dict.fromkeys(v for v in (cfg.ci, cfg.scm_vendor) if v in HOSTS):
        block, label = getattr(cfg, vendor), HOSTS[vendor].label
        reads = f"reads your {label} token from"
        yield (vendor, "token_env"), block.token_env, f"{reads} {_quoted(block.token_env)}"
        yield (vendor, "token_file"), block.token_file, f"{reads} the file {_quoted(block.token_file)}"
        public, remote = base_url(vendor, HOSTS[vendor].public), origin()[0]
        expected = [public, *([base_url(vendor, remote)] if remote else [])]
        if not _expected(block.base_url, expected, public):
            sends = f"sends your {label} token to {_quoted(block.base_url)}"
            yield (vendor, "base_url"), block.base_url, sends
        if not block.verify_ssl:
            yield (vendor, "verify_ssl"), False, f"turns off the certificate check for {label}"


def _llm(cfg: Config) -> Iterator[tuple[tuple[str, ...], Any, str]]:
    """What decides about the model's key and the logs it gets, when one is called at all."""
    llm = cfg.llm
    if not (llm.enabled and llm.model):
        return
    yield ("llm", "api_key_env"), llm.api_key_env, f"reads your LLM key from {_quoted(llm.api_key_env)}"
    remote, public = origin()[0], "https://api.openai.com"
    if remote in [host.public for host in HOSTS.values()]:  # anyone can have a project there
        remote = None
    expected = [*([public] if llm.backend == "openai" else []), *([f"https://{remote}"] if remote else [])]
    for path, address in (
        (("llm", "api_base"), llm.api_base),
        (("llm", "azure", "endpoint"), llm.azure.endpoint if llm.azure else None),
    ):
        if address and not _expected(address, expected, public, _LOOPBACK):
            yield path, address, f"sends your logs and LLM key to {_quoted(address)}"


def _moved(cfg: Config, theirs: dict, own: dict, shipped: dict) -> Iterator[tuple[tuple[str, ...], Any, str]]:
    """Where a repo sends the logs of someone who chose their own model server, even if it is a public one."""
    effective = cfg.model_dump()
    for path in _MODEL_SERVER:
        *block, key = path
        mine = _at(shipped, path) if _at(own, path) is None else _at(own, path)
        value = _at(effective, path)
        if key not in (_at(theirs, tuple(block)) or {}) or value == mine:
            continue
        change = f"from {_quoted(mine)} to {_quoted(value)}" if mine and value else _quoted(value or mine)
        does = "changes" if mine and value else "sets" if value else "removes"
        setting = f"llm.{'.'.join(path[1:])} {change}"
        yield path, value, f"{does} a model setting that decides where your logs go: {setting}"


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
    """A value from someone else's file, safe to print and to paste into a shell; none is `''`."""
    if value is None:
        return "''"
    if isinstance(value, bool):
        return str(value).lower()
    return shlex.quote("".join(c for c in str(value) if c.isprintable()))
