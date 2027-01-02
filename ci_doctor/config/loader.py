"""Layered config: schema defaults < defaults.yml < user file < repo file < env < flags.

Mappings deep-merge; lists and scalars replace, so a repo's `matchers.include` is the
whole selection. Unknown keys in a file are an error; env vars are laxer
(:func:`env_overlay`).
"""

import logging
import os
from collections.abc import Iterable, Mapping
from copy import deepcopy
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import click
import yaml
from pydantic import ValidationError

from ci_doctor.config import trust
from ci_doctor.config.explain import explain
from ci_doctor.config.schemas import Config
from ci_doctor.errors import SetupError
from ci_doctor.lib.environ import switched_on
from ci_doctor.lib.files import ENCODING
from ci_doctor.providers.git_origin import checkout_root
from ci_doctor.providers.hosts import HOSTS

log = logging.getLogger(__name__)

#: libyaml's safe loader when the wheel ships it (~10x faster than pure Python, and
#: `defaults.yml` is parsed on every run), else pure Python.
_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)

_ENV_PREFIX = "CI_DOCTOR_"
_TOP_LEVEL = set(Config.model_fields)  # provider, gitlab, llm, ...
REPO_CONFIG = Path(".ci-doctor.yml")


def project_config() -> Path:
    """The project's config file, whether or not it exists: the one for where the command runs.

    Returns:
        The nearest `.ci-doctor.yml`, from the working directory up to the root of its git checkout,
        else the one to create at that root. Outside a checkout, the working directory's. The path
        is relative to the working directory.
    """
    here, root = Path.cwd(), checkout_root()
    if root is None:
        return REPO_CONFIG
    folders = [d for d in (here, *here.parents) if d.is_relative_to(root)]
    folder = next((d for d in folders if (d / REPO_CONFIG).is_file()), root)
    return Path(os.path.relpath(folder / REPO_CONFIG, here))


def user_config() -> Path:
    """The user's config file (click's per-platform app dir), whether or not it exists.

    Returns:
        The path.
    """
    return Path(click.get_app_dir("ci-doctor")) / "config.yml"


def _deep_merge(base: dict, over: dict, path: str = "") -> dict:
    """Recursively overlay ``over`` onto ``base``.

    Args:
        base: The lower-precedence layer. Not mutated.
        over: The higher-precedence layer.
        path: Dotted prefix of the current node, for override warnings.

    Returns:
        A new dict: mappings deep-merged, everything else (lists included)
        replaced by ``over``.
    """
    out = deepcopy(base)
    for key, value in over.items():
        here = f"{path}.{key}" if path else key
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _deep_merge(out[key], value, here)
        else:
            out[key] = deepcopy(value)
    return out


def _load_yaml(text: str) -> dict:
    """Parse a YAML config document.

    Args:
        text: Raw YAML source.

    Returns:
        The parsed mapping; an empty dict for empty input.

    Raises:
        TypeError: If the document's root is not a mapping.
    """
    data = yaml.load(text, Loader=_LOADER) or {}  # noqa: S506 - _LOADER is a *safe* loader
    if not isinstance(data, dict):
        raise TypeError("the top level must be a mapping, such as `ci: github`")
    return data


def _shipped_defaults() -> dict:
    """Read the packaged ``defaults.yml`` (phase map, matcher registries, noise patterns).

    Returns:
        The baseline config layer, before any user input.
    """
    text = resources.files("ci_doctor.config").joinpath("defaults.yml").read_text(encoding=ENCODING)
    return _load_yaml(text)


def default_config() -> Config:
    """Build the config as shipped, ignoring the repo file, env and CLI flags.

    This is the baseline ``ci-doctor config --diff`` compares against.

    Returns:
        The validated schema-defaults + ``defaults.yml`` config.
    """
    return Config(**_shipped_defaults())


def _coerce(raw: str) -> Any:  # noqa: ANN401 - a YAML scalar is genuinely any type
    """Parse an env var's string value into a YAML scalar.

    Args:
        raw: The raw environment value.

    Returns:
        The parsed value so ``true``, ``0.7`` and ``[a, b]` arrive typed; the
        original string if it is not valid YAML.
    """
    # Env values are strings; parse via YAML so `true`, `0.7`, `[a, b]` work.
    try:
        return yaml.safe_load(raw)
    except yaml.YAMLError:
        return raw


def env_overlay(environ: Mapping[str, str]) -> dict:
    """CI_DOCTOR_LLM__MODEL=x -> {"llm": {"model": "x"}}. "__" nests.

    Only vars whose first segment is a known top-level config field are consumed.
    That deliberately skips secret env vars like CI_DOCTOR_GITLAB_TOKEN (referenced
    by *name* via `token_env`, not a config key) so their presence never turns into
    an extra-key validation error.
    """
    out: dict = {}
    for key, value in environ.items():
        if not key.startswith(_ENV_PREFIX):
            continue
        path = key[len(_ENV_PREFIX) :].lower().split("__")
        if path[0] not in _TOP_LEVEL:
            continue
        node = out
        for part in path[:-1]:
            node = node.setdefault(part, {})
        node[path[-1]] = _coerce(value)
    return out


def anchor_registry(value: Any, base: Path) -> Any:  # noqa: ANN401 - unvalidated config
    """Resolve a relative registry path against the directory of the file that names it.

    `local: ./reg` in `sub/.ci-doctor.yml` means `sub/reg`, wherever the command runs.
    Only a config file has a directory; a location from the env stays relative to the cwd.

    Args:
        value: A `matchers.registries` value as written, not yet validated.
        base: The config file's directory.

    Returns:
        `base / value` for a relative path; anything else (a URL, an absolute path, a
        non-string) unchanged.
    """
    if not isinstance(value, str) or not base.parts or urlsplit(value).scheme or Path(value).is_absolute():
        return value
    return str(base / value)


def repo_paths(repo_config: str | Path | Iterable[str | Path] | None) -> list[Path]:
    """The repo config files to layer, lowest precedence first.

    Args:
        repo_config: As given to :func:`load_config`.

    Returns:
        The given files, or :func:`project_config` when none were given and it exists.

    Raises:
        SetupError: If a given file does not exist.
    """
    if isinstance(repo_config, (str, Path)):
        repo_config = [repo_config]
    paths = [Path(p) for p in repo_config or []]
    if not paths:
        return [found] if (found := project_config()).is_file() else []
    if missing := [p for p in paths if not p.is_file()]:
        raise SetupError(f"config file not found: {missing[0]}")
    return paths


def shared_paths(repo_config: str | Path | Iterable[str | Path] | None) -> list[Path]:
    """The config files that come with the repo: all of :func:`repo_paths` but the user's own."""
    return [p for p in repo_paths(repo_config) if p != user_config()]


def read_file(path: Path) -> tuple[str, dict]:
    """Read one config file.

    Args:
        path: An existing config file.

    Returns:
        Its text and its mapping, not yet validated.

    Raises:
        SetupError: If it can't be read, or isn't a YAML mapping.
    """
    try:
        text = path.read_text(encoding=ENCODING)
        return text, _load_yaml(text)
    except yaml.YAMLError as err:
        mark = getattr(err, "problem_mark", None)
        line = f" on line {mark.line + 1}" if mark else ""
        why = getattr(err, "problem", None) or "it can't be parsed"
        raise SetupError(f"{_shown(path)}: not valid YAML{line}: {why}") from None
    except UnicodeDecodeError:
        raise SetupError(f"{_shown(path)}: not UTF-8 text") from None
    except OSError as err:
        raise SetupError(f"{_shown(path)}: can't be read: {err.strerror}") from None
    except TypeError as err:
        raise SetupError(f"{_shown(path)}: {err}") from None


def _file_layer(path: Path) -> dict:
    """One config file's layer, its relative registry paths anchored to its directory.

    So is a `ca_bundle` of the project's config found in a parent folder: it means the same file
    wherever in the project the command runs.
    """
    layer = read_file(path)[1]
    if path != REPO_CONFIG and path == project_config():
        for vendor in HOSTS:
            if isinstance(block := layer.get(vendor), dict) and "ca_bundle" in block:
                block["ca_bundle"] = anchor_registry(block["ca_bundle"], path.parent)
    matchers = layer.get("matchers")
    registries = matchers.get("registries") if isinstance(matchers, dict) else None
    if isinstance(registries, dict):  # anything else fails validation later
        for alias, value in registries.items():
            registries[alias] = anchor_registry(value, path.parent)
    return layer


def _shown(path: Path) -> str:
    """A path without the home folder's name: errors get pasted into public issues."""
    try:
        return f"~/{path.relative_to(Path.home()).as_posix()}"
    except (ValueError, RuntimeError):  # elsewhere, or no home folder
        return str(path)


def _merged(layers: Iterable[dict]) -> dict:
    merged: dict = {}
    for layer in layers:
        merged = _deep_merge(merged, layer)
    return merged


def unconfirmed(
    cfg: Config,
    uses: trust.Uses,
    overrides: dict | None = None,
    environ: Mapping[str, str] | None = None,
) -> str:
    """What the repo's files decide about this person's secrets that they haven't allowed.

    Args:
        cfg: The effective config, or one about to be saved.
        uses: Whose secrets are about to be used: `ci`, `llm` or both.
        overrides: The CLI-flag layer, as given to :func:`load_config`.
        environ: Environment to read.

    Returns:
        See :func:`ci_doctor.config.trust.unconfirmed`. Empty in CI, where the repo's own pipeline
        already decides which secrets it gets.
    """
    environ = os.environ if environ is None else environ
    if not uses or switched_on("CI", environ):
        return ""
    user, shipped = user_config(), default_config().model_dump()
    own = [_file_layer(user) if user.is_file() else {}, env_overlay(environ), overrides or {}]
    return trust.unconfirmed(cfg, _merged([shipped, *own]), shipped, uses)


def load_config(
    repo_config: str | Path | Iterable[str | Path] | None = None,
    overrides: dict | None = None,
    environ: Mapping[str, str] | None = None,
    uses: trust.Uses = ("ci", "llm"),
    *,
    local: bool = True,
) -> Config:
    """Assemble and validate the effective config from every layer.

    Args:
        repo_config: One config file path, or several applied left to right so the
            last one wins. Defaults to :func:`project_config` when that exists and
            none were given; no repo layer at all when it does not.
        overrides: The CLI-flag layer, applied last and therefore winning.
        environ: Environment to read. Defaults to :data:`os.environ`; tests pass
            ``{}`` to get a hermetic load.
        uses: What the caller will contact with the user's secrets: the CI system (`ci`), the
            model (`llm`). Pass `()` only when neither is contacted: it skips the checks for both.
        local: Read the project's config when no file is given. False for a run of another repository.

    Returns:
        The validated config.

    Raises:
        SetupError: If a file is missing, unreadable or not YAML, the result doesn't validate (an
            unknown or ill-typed key), `ci` names a system that can't be read, or a repo's file
            decides about a secret and the user hasn't allowed it.
    """
    environ = os.environ if environ is None else environ
    files = [
        *(p for p in [user_config()] if p.is_file()),
        *(repo_paths(repo_config) if repo_config or local else []),
    ]
    log.debug(f"config files: {', '.join(map(str, files)) or 'none'}")
    layers = [
        ("the shipped defaults", _shipped_defaults()),
        *((_shown(path), _file_layer(path)) for path in files),
        ("CI_DOCTOR_* environment variables", env_overlay(environ)),
        ("command line", overrides or {}),
    ]
    try:
        cfg = Config(**_merged(layer for _, layer in layers))  # extra="forbid" -> unknown keys raise
    except ValidationError as err:
        raise SetupError(explain(err, layers)) from None
    except TypeError as err:  # a top-level key that isn't text
        raise SetupError(f"invalid config: {err}") from None
    if "ci" in uses and cfg.ci not in HOSTS:
        raise SetupError(f"ci: {cfg.ci} isn't supported yet. Use {' or '.join(HOSTS)}.")
    if asked := unconfirmed(cfg, uses, overrides, environ):
        raise SetupError(asked)
    return cfg
