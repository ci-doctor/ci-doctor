"""Checking a setup: the dry run behind `ci-doctor config --validate` and `check_setup`, and `init`'s connection check."""

import logging
import os
from pathlib import Path

from ci_doctor.config.loader import load_config
from ci_doctor.config.schemas import Config
from ci_doctor.config.trust import Uses
from ci_doctor.core.models import RunFilter
from ci_doctor.errors import SetupError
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
    return f"{summary} {token_status(cfg)}".rstrip()


def token_status(cfg: Config) -> str:
    """Whether the CI system's API token is set, in words the user can act on. Never the token."""
    block = getattr(cfg, cfg.ci, None)
    env = getattr(block, "token_env", None)
    if block is None or env is None:
        return ""
    if read_token(block.token_file, env, os.environ):
        return "API token: set."
    return f"No API token: set {env} to read private projects and job logs.{_other_ci(cfg)}"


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
        raise WrongAddress(f"something other than {HOSTS[cfg.ci].label} answers there") from None
    except ValueError as err:  # no git remote, or an unreadable certificate file
        return False, f"not checked: {err}"
    finally:
        logger.setLevel(level)
    return (True, "can read this repo's runs") if _has_token(cfg) else (False, token_status(cfg))


def why_failed(err: ApiError, cfg: Config, run_id: str | None = None) -> str:
    """What to do about a failed call to the CI system.

    Args:
        err: The failure.
        cfg: The effective config.
        run_id: The run asked for, if any: a 404 may be about it.

    Returns:
        A sentence or two, naming the token's variable but never the token.
    """
    block, label = getattr(cfg, cfg.ci), HOSTS[cfg.ci].label
    if err.status is None:
        return f"{err.detail.removesuffix('.')}.{_other_ci(cfg)}"
    if err.status >= 500:
        return server_error(label, err.detail)
    if err.foreign:
        return f"something other than {label} answers there ({err.detail})"
    if "rate limited" in err.detail:
        return f"{label}: {err.detail}"
    if err.status == 401 and _has_token(cfg):
        return f"the token in {block.token_env} was refused: it is wrong or expired"
    if err.status in (401, 403, 404):
        run = f"no run {run_id} here, or " if run_id and err.status == 404 else ""
        if _has_token(cfg):
            return f"{run}the token in {block.token_env} can't see this repo's runs ({err.detail}).{_other_ci(cfg)}"
        return f"{run}this repo isn't visible without an API token: set {block.token_env}.{_other_ci(cfg)}"
    return f"{label}: {err.detail}"


def _wrong_address(err: ApiError) -> bool:
    """Whether typing another address could help."""
    if err.outage:
        return err.outage.unreachable
    return err.status is None or (err.foreign and err.status < 500)


def _has_token(cfg: Config) -> bool:
    block = getattr(cfg, cfg.ci)
    return bool(read_token(block.token_file, block.token_env, os.environ))
