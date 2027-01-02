"""What a repo's own config may not decide alone: which secret is read, and where it is sent.

You clone a repo, and its `.ci-doctor.yml` is in effect. It could name any environment variable as
the token and any server to send it to. So on a person's computer these settings count only once the
same value is in that person's environment or user config.
"""

import re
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
Path = tuple[str, ...]
#: A variable's name, and not a GitHub token, which has the same letters.
_VARIABLE = re.compile(r"(?!gh[a-z]_|github_pat_)[A-Za-z_][A-Za-z0-9_]*")
#: What decides who gets the logs and the model's key. A Google model can be a path that names the project.
_MODEL_SERVER: tuple[Path, ...] = (
    ("llm", "backend"),
    ("llm", "api_base"),
    ("llm", "azure", "endpoint"),
    ("llm", "gcp", "project"),
    ("llm", "model"),
)
_KEEP = "To keep yours, set that instead. Do it for this repo only: the environment beats your config in all of them."


def unconfirmed(cfg: Config, mine: dict, shipped: dict, uses: Uses) -> str:
    """The settings of a repo's config that need this person's yes.

    Args:
        cfg: The effective config.
        mine: The config as it would be without the repo's files.
        shipped: The config as it would be without the person's settings either.
        uses: Whose secrets are about to be used.

    Returns:
        What the config does and how to allow it, or an empty string when there is nothing to ask.
    """
    risky = [
        *(_ci(cfg, mine, shipped) if "ci" in uses else ()),
        *(_llm(cfg, mine, shipped) if "llm" in uses else ()),
    ]
    asked = [
        (path, value, does)
        for path, value, does in risky
        # Writing a default out chooses nothing, unless it takes someone's secrets off their own server.
        if value != _at(mine, path) and (value != _at(shipped, path) or _is_server(path))
    ]
    if not asked:
        return ""
    for path, value, _ in asked:
        if path[-1].endswith("_env") and value and not _VARIABLE.fullmatch(value):
            key = ".".join(path)
            return (
                f"{key} in this repo's config must be the name of a variable, not the token or key itself. "
                f"Put the secret in a variable, and that variable's name in {key}."
            )
    # "to", not "=": redaction would take `..._TOKEN_ENV=X` for a secret and hide the fix from an agent.
    allow = " and ".join(
        f"CI_DOCTOR_{'__'.join(path).upper()} to {_allowed(value)}" for path, value, _ in asked
    )
    told = "\n".join(f"This repo's config {does}." for *_, does in asked)
    moved = any(_is_server(path) and _chosen(path, mine, shipped) for path, *_ in asked)
    return f"{told}\nIf you trust it, set {allow} in your environment." + (f"\n{_KEEP}" if moved else "")


def _is_server(path: Path) -> bool:
    return path in _MODEL_SERVER or path[-1] == "base_url"


def _chosen(path: Path, mine: dict, shipped: dict) -> bool:
    """Whether the person set this themselves; for the model, whether they set anything about its server."""
    paths = _MODEL_SERVER[:-1] if path in _MODEL_SERVER else (path,)
    return any(_at(mine, p) != _at(shipped, p) for p in paths)


def _ci(cfg: Config, mine: dict, shipped: dict) -> Iterator[tuple[Path, Any, str]]:
    """What decides about the CI system's and the git host's token: path, value, and what it does."""
    for vendor in dict.fromkeys(v for v in (cfg.ci, cfg.scm_vendor) if v in HOSTS):
        block, label = getattr(cfg, vendor), HOSTS[vendor].label
        reads = f"reads your {label} token from"
        yield (vendor, "token_env"), block.token_env, f"{reads} {_quoted(block.token_env)}"
        yield (vendor, "token_file"), block.token_file, f"{reads} the file {_quoted(block.token_file)}"
        path, public, remote = (vendor, "base_url"), base_url(vendor, HOSTS[vendor].public), origin()[0]
        # The public server is not expected to get the token of someone who has their own.
        expected = [
            *([] if _chosen(path, mine, shipped) else [public]),
            *([base_url(vendor, remote)] if remote else []),
        ]
        if not _expected(block.base_url, expected, public):
            yield path, block.base_url, f"sends your {label} token to {_server(block.base_url)}"
        if not block.verify_ssl:
            yield (vendor, "verify_ssl"), False, f"turns off the certificate check for {label}"


def _llm(cfg: Config, mine: dict, shipped: dict) -> Iterator[tuple[Path, Any, str]]:
    """What decides about the model's key and the logs it gets, when one is called at all."""
    llm = cfg.llm
    if not (llm.enabled and llm.model):
        return
    yield ("llm", "api_key_env"), llm.api_key_env, f"reads your LLM key from {_quoted(llm.api_key_env)}"
    moved = _moved(cfg, mine)
    remote, public = origin()[0], "https://api.openai.com"
    if remote in [host.public for host in HOSTS.values()]:  # anyone can have a project there
        remote = None
    expected = [*([public] if llm.backend == "openai" else []), *([f"https://{remote}"] if remote else [])]
    addresses = [value for path, value in moved.items() if path[-1] in ("api_base", "endpoint") and value]
    # Someone who chose no server is asked only about a strange one, but then about all it takes.
    if not _chosen(("llm", "backend"), mine, shipped) and all(
        _expected(address, expected, public, _LOOPBACK) for address in addresses
    ):
        return
    for path, value in moved.items():
        if value in addresses:
            yield path, value, f"sends your logs and LLM key to {_server(value)}"
        else:
            sets = f"sets {'.'.join(path)} to {_quoted(value)}" if value else f"clears {'.'.join(path)}"
            yield path, value, f"{sets}, which decides who gets your logs"


def _moved(cfg: Config, mine: dict) -> dict[Path, Any]:
    """What the repo's files change about the model's server, minus the settings of a cloud nothing uses."""
    effective, block = cfg.model_dump(), cfg.llm.provider_settings
    unused = [name for name in ("azure", "gcp") if block is None or getattr(cfg.llm, name) is not block]
    return {
        path: value
        for path in _MODEL_SERVER
        if path[1] not in unused and (value := _at(effective, path)) != _at(mine, path)
        if path[1] != "model" or value.startswith("projects/")
    }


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


def _has_secret(value: object) -> bool:
    """Whether an address may hold a password, or a key in its query."""
    return "://" in str(value) and ("@" in str(value) or "?" in str(value))


def _server(address: str) -> str:
    """The address, or only its host when the rest may be a secret."""
    if not _has_secret(address):
        return _quoted(address)
    try:
        return _quoted(httpx.URL(address).host)
    except httpx.InvalidURL:
        return "another server"


def _allowed(value: object) -> str:
    return "the address in that config" if _has_secret(value) else _quoted(value)


def _quoted(value: object) -> str:
    """A value from someone else's file, safe to print and to paste into a shell; none is `''`."""
    if value is None:
        return "''"
    if isinstance(value, bool):
        return str(value).lower()
    return shlex.quote("".join(c for c in str(value) if c.isprintable()))
