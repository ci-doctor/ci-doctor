"""Which run to read, and the config that goes with its repository."""

from dataclasses import dataclass
from os import environ

from ci_doctor.config.files import ConfigFiles
from ci_doctor.config.loader import load_config, project_config
from ci_doctor.config.schemas import Config
from ci_doctor.config.trust import Uses
from ci_doctor.errors import CiUnavailable, SetupError
from ci_doctor.providers.address import Address, is_address, locate, parse, repository
from ci_doctor.providers.git_origin import origin
from ci_doctor.providers.hosts import HOSTS


class NoRepository(SetupError):
    """Nothing says which repository a run is in: no address, no CI variable, no git remote."""


@dataclass(frozen=True)
class Target:
    """The run to read.

    Attributes:
        run_id: The run; None when a job's address doesn't name it.
        job_id: The only job wanted, or None.
        repo: The repository, or None for the current one.
    """

    run_id: str | None = None
    job_id: str | None = None
    repo: str | None = None


def resolve(
    files: ConfigFiles, uses: Uses, run: str | None = None, repo: str | None = None, job_id: str | None = None
) -> tuple[Config, Target]:
    """Find the run someone named, and load the config for it.

    A project's own config file is left out when the run is in another repository.

    Args:
        files: The config files this invocation reads.
        uses: Whose secrets are about to be used; see :func:`~ci_doctor.config.loader.load_config`.
        run: A run's id or its web address, or a job's.
        repo: The repository's path or web address, or the run's address; None for the current one.
        job_id: The only job wanted; wins over the address's.

    Returns:
        The effective config, its `ci` naming the run's CI system, and the run.

    Raises:
        CiUnavailable: If `run` is neither an id nor an address: a typo, or a variable that isn't set.
        NoRepository: If there is no repository to read the run from.
        SetupError: If the config or the address can't be used.
    """
    address = next((parse(text) for text in (run, repo) if text and is_address(text)), None)
    run_id = None if run and is_address(run) else run
    if run_id is not None and not run_id.strip().isdecimal():
        if not run_id.strip():
            raise CiUnavailable("The run id is empty. Check that the variable it comes from is set.")
        raise CiUnavailable(f"{run_id!r} isn't a run id. Pass the number in the run's URL, or the whole URL.")
    if address is None and repo is None:
        cfg = load_config(files.paths(), uses=uses)
        if not (environ.get(HOSTS[cfg.ci].repo_env) or origin()[1]):
            raise NoRepository(
                "There is no repository here to read that run from. Pass the run's URL instead."
            )
        return cfg, Target(run_id, job_id)

    local = _is_here(address, repo)
    paths = (
        files.paths() if local else [p for p in files.paths() if p in files.files or p != project_config()]
    )
    cfg = load_config(paths, uses=(), local=local)  # only to match the address: nothing is contacted
    if address:
        vendor, repo = locate(address, cfg)
    else:
        vendor = cfg.ci
        repo = repository(repo or "", vendor) if vendor in HOSTS else repo
    overrides: dict[str, str | None] = {"ci": vendor}
    if not local and cfg.scm != "none":
        overrides["scm"] = None  # a note can only go where the run is
    cfg = load_config(paths, overrides, uses=uses, local=local)
    if address:
        return cfg, Target(address.run_id or run_id, job_id or address.job_id, repo)
    return cfg, Target(run_id, job_id, repo)


def _is_here(address: Address | None, repo: str | None) -> bool:
    """Whether a run is in the current checkout's repository, or nothing says what that is."""
    host, here = origin()
    if here is None:
        return True
    if here.lower() != (address.path if address else repo or "").strip().lower():
        return False
    # An SSH remote can use a host of its own, such as ssh.github.com.
    return not (address and host) or f".{host}".endswith(f".{address.site}")
