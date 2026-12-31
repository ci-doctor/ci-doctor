"""Checking a setup: the dry run behind `ci-doctor config --validate` and `check_setup`, and `init`'s connection check."""

import logging
import os
from pathlib import Path
from urllib.parse import urlsplit

from ci_doctor.config.edit import read_block
from ci_doctor.config.loader import load_config
from ci_doctor.config.schemas import Config
from ci_doctor.core.models import RunFilter
from ci_doctor.errors import SetupError
from ci_doctor.matchers.models import Ref
from ci_doctor.matchers.registry.resolve import load as load_matchers
from ci_doctor.providers.api_client import ApiError
from ci_doctor.providers.git_origin import origin
from ci_doctor.providers.hosts import HOSTS, base_url
from ci_doctor.providers.registry import make_ci_provider
from ci_doctor.providers.tokens import read_token

log = logging.getLogger("ci_doctor.setup")

CERTIFICATE = "its certificate isn't trusted. Set REQUESTS_CA_BUNDLE to your company's certificates"


class WrongAddress(SetupError):
    """Nothing answered at the CI system's address, or something other than its API did."""


def validate(paths: list[Path]) -> str:
    """Load the config and every selected matcher; summarize the setup in one line.

    Args:
        paths: The `-f` files, lowest precedence first.

    Returns:
        A one-line summary, including whether the CI system's API token is set.

    Raises:
        SetupError: On the first setup problem.
    """
    cfg = load_config(paths)
    matchers = load_matchers(cfg.matchers)
    registries = len({Ref.parse(r).alias for r in cfg.matchers.include})
    summary = f"config ok: ci={cfg.ci}, scm={cfg.scm_vendor}, {len(matchers)} matchers from {registries} registries."
    return f"{summary} {token_status(cfg)}".rstrip()


def token_status(cfg: Config) -> str:
    """Whether the CI system's API token is set, in words the user can act on. Never the token."""
    block = getattr(cfg, cfg.ci, None)
    env = getattr(block, "token_env", None)
    if block is None or env is None:
        return ""
    if read_token(block.token_file, env, os.environ):
        return "API token: set."
    return f"No API token: set {env} to read private projects and job logs."


def sends_token_as_expected(cfg: Config, shared: list[Path]) -> bool:
    """Whether checking the connection sends the token only where its owner would expect.

    A cloned repo's config can name any server, and any variable to read the token from.

    Args:
        cfg: The effective config.
        shared: The config files that come with the repo.

    Returns:
        False when such a file picks the token's source, or a host that is neither the public
        one nor the git remote's.
    """
    keys = {key for path in shared for key in read_block(path, cfg.ci)}
    if keys & {"token_env", "token_file"}:
        return False
    if "base_url" not in keys:
        return True
    hosts = {HOSTS[cfg.ci].public, origin()[0]} - {None}
    expected = {urlsplit(base_url(cfg.ci, str(host))).hostname for host in hosts}
    return urlsplit(getattr(cfg, cfg.ci).base_url).hostname in expected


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
        return False, _explain(err, block.token_env, has_token=_has_token(cfg))
    except (AttributeError, KeyError, TypeError):  # JSON, but not this API's
        log.debug("the CI check got an unexpected reply", exc_info=True)
        raise WrongAddress("something else answers there") from None
    except ValueError as err:  # no git remote, or an unreadable certificate file
        return False, f"not checked: {err}"
    finally:
        logger.setLevel(level)
    return (True, "can read this repo's runs") if _has_token(cfg) else (False, token_status(cfg))


def _explain(err: ApiError, env: str, *, has_token: bool) -> str:
    """What to do about a failed check.

    Raises:
        WrongAddress: If the address itself looks wrong.
    """
    if "not valid for" in err.cause:
        raise WrongAddress("its certificate is for another name") from None
    if "certificate" in err.cause.lower():
        return CERTIFICATE
    if err.status is None:
        raise WrongAddress(f"no answer ({err.cause or err.detail})") from None
    if err.foreign and err.status < 500:  # an outage answers with a web page too
        raise WrongAddress(f"something else answers there ({err.detail})") from None
    if "rate limited" in err.detail:
        return f"not checked: {err.detail}"
    if err.status == 401 and has_token:
        return f"the token in {env} was refused: it is wrong or expired"
    if err.status in (401, 403, 404):
        if has_token:
            return f"the token in {env} can't see this repo's runs ({err.detail})"
        return f"this repo isn't visible without an API token: set {env}"
    return f"not checked: {err.detail}"


def _has_token(cfg: Config) -> bool:
    block = getattr(cfg, cfg.ci)
    return bool(read_token(block.token_file, block.token_env, os.environ))
