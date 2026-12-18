"""Whether telemetry is on, from every config layer read on its own, and saving an answer.

The merged config can't decide it: a repo's `.ci-doctor.yml` is shared, so it may say no
for everyone but never yes for anyone. Only a person's own config or environment consents.
"""

import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from pydantic import ValidationError

from ci_doctor.config.edit import read_block
from ci_doctor.config.files import ConfigFiles
from ci_doctor.config.loader import env_overlay, repo_paths, user_config
from ci_doctor.config.schemas.telemetry import TelemetryConfig
from ci_doctor.errors import SetupError
from ci_doctor.telemetry import TELEMETRY_CONTRACT_VERSION

KEY = "telemetry"


@dataclass(frozen=True)
class Decision:
    """Whether to send, and whether a person may be asked: nobody said no, and no yes counts.

    Attributes:
        on: Send events.
        ask: Ask the question now.
    """

    on: bool
    ask: bool = False


def decision(files: ConfigFiles, environ: Mapping[str, str] | None = None) -> Decision:
    """Decide for this invocation; every no beats every yes.

    Args:
        files: The config files this invocation reads.
        environ: The environment; `os.environ` when None.

    Returns:
        The decision.

    Raises:
        SetupError: If a layer's `telemetry:` block is invalid.
    """
    environ = os.environ if environ is None else environ
    if environ.get("DO_NOT_TRACK", "").strip().lower() not in ("", "0", "false") or environ.get("CI"):
        return Decision(on=False)
    personal = [
        _read("the environment", env_overlay(environ).get(KEY)),
        _read(str(user_config()), read_block(user_config(), KEY)),
    ]
    shared = [_read(str(p), read_block(p, KEY)) for p in repo_paths(files.paths()) if p != user_config()]
    if any(cfg.enabled is False for cfg in personal + shared):
        return Decision(on=False)
    on = any(cfg.enabled and cfg.contract >= TELEMETRY_CONTRACT_VERSION for cfg in personal)
    return Decision(on=on, ask=not on)


def save(yes: bool, files: ConfigFiles) -> Path:
    """Save an answer: a yes always in the user config, the only file where it counts.

    Args:
        yes: The answer.
        files: Where a no goes (`--write-to` can say no for a whole repo).

    Returns:
        The file written.
    """
    target = ConfigFiles([]) if yes else files

    def answer(block: dict) -> None:
        block["enabled"] = yes
        if yes:
            block["contract"] = TELEMETRY_CONTRACT_VERSION

    target.edit(KEY, answer)
    return target.target()


def _read(source: str, block: object) -> TelemetryConfig:
    """One layer's `telemetry:` block; an absent block says nothing."""
    try:
        return TelemetryConfig.model_validate(block or {})
    except ValidationError as err:
        raise SetupError(f"{source}: invalid telemetry config: {err}") from None
