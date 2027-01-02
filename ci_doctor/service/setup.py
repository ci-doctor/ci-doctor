"""Checking a setup: the dry run behind `ci-doctor config --validate` and `check_setup`, and `init`'s connection check."""

import logging
import os
from math import ceil
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from ci_doctor.config.loader import load_config
from ci_doctor.config.schemas import Config
from ci_doctor.config.trust import Uses
from ci_doctor.core.models import RunFilter
from ci_doctor.errors import LogUnavailable, SetupError
from ci_doctor.lib.outage import server_error
from ci_doctor.matchers.models import Ref
from ci_doctor.matchers.registry.resolve import load as load_matchers
from ci_doctor.providers.api_client import ApiError
from ci_doctor.providers.git_origin import checkout_root, origin
from ci_doctor.providers.hosts import HOSTS, likely
from ci_doctor.providers.registry import make_ci_provider
from ci_doctor.providers.tokens import read_token

log = logging.getLogger("ci_doctor.setup")


class WrongAddress(SetupError):
    """Nothing answered at the CI system's address, or something other than its API did."""


def validate(paths: list[Path], uses: Uses = ("ci", "llm")) -> str:
    """Load the config and every selected matcher; summarize the setup in one line.

    Args:
        paths: The `-f` files, lowest precedence first.
        uses: Whose secrets the caller would use; see :func:`~ci_doctor.config.loader.load_config`.

    Returns:
        A one-line summary, including whether the CI system's API token is set.

    Raises:
        SetupError: On the first setup problem.
    """
    cfg = load_config(paths, uses=uses)
    matchers = load_matchers(cfg.matchers)
    registries = len({Ref.parse(r).alias for r in cfg.matchers.include})
    summary = f"config ok: ci={cfg.ci}, scm={cfg.scm_vendor}, {len(matchers)} matchers from {registries} registries."
    if cfg.ci in HOSTS and not _repo(cfg):
        summary += " There is no repository here, so runs can only be read by their URL."
    try:
        return f"{summary} {token_status(cfg)}".rstrip()
    except ValueError as err:  # an unreadable token file
        raise SetupError(str(err)) from None


def token_status(cfg: Config) -> str:
    """Whether the CI system's API token is set, in words the user can act on. Never the token."""
    block = getattr(cfg, cfg.ci, None)
    env = getattr(block, "token_env", None)
    if block is None or env is None:
        return ""
    if read_token(block.token_file, env, os.environ):
        return "The API token is set."
    return f"No API token. Set {env} to read private projects and job logs.{_other_ci(cfg)}"


def _other_ci(cfg: Config) -> str:
    """A hint for a repo of another CI system than the default, which nobody chose here."""
    if (
        "ci" in cfg.model_fields_set
        or (guess := likely(checkout_root() or Path.cwd(), origin()[0])) == cfg.ci
    ):
        return ""
    return f" This looks like a {HOSTS[guess].label} repo: set `ci: {guess}`, or run `ci-doctor init`."


def check_ci(cfg: Config) -> tuple[bool, str]:
    """Try the CI connection with one read-only request: this repo's latest run.

    That one call proves the address, the certificate, the token and its access to CI runs.

    Args:
        cfg: The effective config.

    Returns:
        Whether everything is in place, and what to tell the user.

    Raises:
        WrongAddress: If the address itself looks wrong.
    """
    block = getattr(cfg, cfg.ci)
    # A person is waiting: no rate-limit waits, and no half a minute for a host that never answers.
    quick = block.model_copy(
        update={
            "timeout_seconds": min(block.timeout_seconds, 10),
            "limits": block.limits.model_copy(update={"rate_limit_retries": 0}),
        }
    )
    logger = logging.getLogger("ci_doctor")
    level = logger.level
    if not logger.isEnabledFor(logging.DEBUG):
        logger.setLevel(logging.ERROR)  # the answer says it all; a warning would land between the questions
    try:
        make_ci_provider(cfg.model_copy(update={cfg.ci: quick})).list_runs(RunFilter(limit=1))
    except ApiError as err:
        if _wrong_address(err):
            raise WrongAddress(why_failed(err, cfg)) from None
        return False, why_failed(err, cfg)
    except (AttributeError, KeyError, TypeError):  # JSON, but not this API's
        log.debug("the CI check got an unexpected reply", exc_info=True)
        raise WrongAddress(_not_the_api(cfg, "an unexpected reply")) from None
    except ValueError as err:  # no git remote, or an unreadable certificate file
        return False, f"not checked: {err}"
    finally:
        logger.setLevel(level)
    return (True, "can read this repo's runs") if _has_token(cfg) else (False, token_status(cfg))


def why_failed(err: ApiError, cfg: Config, run_id: str | None = None, repo: str | None = None) -> str:
    """What to do about a failed call to the CI system.

    Args:
        err: The failure.
        cfg: The effective config.
        run_id: The run asked for, if any: a 404 may be about it.
        repo: The repository asked for; None for the current one.

    Returns:
        A sentence or two, naming the token's variable but never the token.
    """
    block, label = getattr(cfg, cfg.ci), HOSTS[cfg.ci].label
    if err.status is None:
        return f"{err.detail.removesuffix('.')}.{_other_ci(cfg)}"
    if err.status >= 500:
        return server_error(label, err.detail)
    if err.foreign:
        return _not_the_api(cfg, err.detail)
    if err.wait is not None:
        minutes = ceil(err.wait / 60)
        when = f"{minutes} minutes" if minutes > 1 else "a minute"
        more = "" if _has_token(cfg) else f", or set {block.token_env} for a higher limit"
        return f"{label} is limiting requests. Try again in {when}{more}."
    if err.status == 401 and _has_token(cfg):
        return f"the token in {_source(block)} was refused: it is wrong or expired. Put a new one there."
    if err.status in (401, 403, 404):
        run = f"no run {run_id} here, or " if run_id and err.status == 404 else ""
        if _has_token(cfg):
            said = f"the token in {_source(block)} can't see this repo's runs ({err.detail})."
        else:  # no `token: X`: redaction would blank it on the way to an agent
            said = f"this repo isn't visible without an API token. Set {block.token_env} to one that can read its CI runs."
        asked = f"ci-doctor asked {_host(cfg)} for {name}." if (name := repo or _repo(cfg)) else ""
        return f"{run}{said} {asked}".rstrip() + _other_ci(cfg)
    return f"{label} refused the request ({err.detail})."


def why_no_log(err: LogUnavailable, cfg: Config) -> str:
    """What to do about a job log that could not be read."""
    cause = err.__cause__
    # Logs can come from a storage host of their own: a reply that isn't the API's says nothing about `base_url`.
    if not isinstance(cause, ApiError) or (cause.foreign and cause.status and cause.status < 500):
        return str(err)
    if cause.status != 403 or cause.wait is not None:
        return why_failed(cause, cfg)
    block = getattr(cfg, cfg.ci)
    if _has_token(cfg):
        return f"the token in {_source(block)} isn't allowed to read job logs ({cause.detail.removesuffix('.')})."
    return f"{HOSTS[cfg.ci].label} wants an API token for job logs. Set {block.token_env} to one that can read CI runs."


def why_no_note(err: Exception, cfg: Config) -> str:
    """What to do about a note that could not be posted; `scm` names the git host."""
    if not isinstance(err, ApiError):
        return str(err)
    host = cfg.model_copy(update={"ci": cfg.scm_vendor})
    if err.status not in (401, 403, 404) or err.wait is not None or err.foreign:
        return why_failed(err, host)
    block, scope = getattr(cfg, cfg.scm_vendor), f"`{HOSTS[cfg.scm_vendor].note_scope}`"
    if _has_token(host):
        return f"the token in {_source(block)} can't comment there ({err.detail}). It needs {scope}."
    return f"that needs an API token. Set {block.token_env} to one with {scope}."


def _not_the_api(cfg: Config, detail: str) -> str:
    return (
        f"{_host(cfg)} doesn't answer like {HOSTS[cfg.ci].label}'s API ({detail}). "
        f"Check {cfg.ci}.base_url, or sign in to your proxy or VPN."
    )


def _host(cfg: Config) -> str | None:
    """The CI system's host; its whole address can hold a password."""
    return urlsplit(getattr(cfg, cfg.ci).base_url).hostname


def _repo(cfg: Config) -> str | None:
    """The current repository, as the adapters find it."""
    return os.environ.get(HOSTS[cfg.ci].repo_env) or origin()[1]


def _source(block: Any) -> str:  # noqa: ANN401 - a vendor's settings
    """Where the token came from: the file, when it has one."""
    return block.token_file if read_token(block.token_file, block.token_env, {}) else block.token_env


def _wrong_address(err: ApiError) -> bool:
    """Whether typing another address could help."""
    if err.outage:
        return err.outage.unreachable
    return err.status is None or (err.foreign and err.status < 500)


def _has_token(cfg: Config) -> bool:
    block = getattr(cfg, cfg.ci)
    return bool(read_token(block.token_file, block.token_env, os.environ))
