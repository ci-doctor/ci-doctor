"""Telemetry consent, read from every config layer and saved to one, with no terminal in it.

The merged config can't decide it: a yes counts only in the person's own config or
environment (`telemetry/consent.py`), so each layer is read on its own here.
"""

import os
from collections.abc import Mapping
from pathlib import Path

from pydantic import ValidationError

from ci_doctor.config.edit import read_block
from ci_doctor.config.files import ConfigFiles
from ci_doctor.config.loader import env_overlay, repo_paths, user_config
from ci_doctor.config.schemas.telemetry import TelemetryConfig
from ci_doctor.errors import SetupError
from ci_doctor.telemetry.consent import Answer, Decision, decide
from ci_doctor.telemetry.events import CONTRACT

KEY = "telemetry"


def decision(
    files: ConfigFiles, environ: Mapping[str, str] | None = None, *, flag_off: bool = False
) -> Decision:
    """Whether telemetry is on for this invocation, and why.

    Args:
        files: The config files this invocation reads.
        environ: The environment; `os.environ` when None.
        flag_off: `--no-telemetry` was passed.

    Returns:
        The decision.

    Raises:
        SetupError: If a layer's `telemetry:` block is unreadable or invalid.
    """
    environ = os.environ if environ is None else environ
    answers = [Answer("--no-telemetry", enabled=False)] if flag_off else []
    answers.append(_answer("the environment", env_overlay(environ).get(KEY), personal=True))
    answers.append(_answer(str(user_config()), read_block(user_config(), KEY), personal=True))
    answers += [_answer(str(p), read_block(p, KEY)) for p in repo_paths(files.paths()) if p != user_config()]
    return decide(answers, environ)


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
            block["contract"] = CONTRACT

    target.edit(KEY, answer)
    return target.target()


def _answer(source: str, block: object, *, personal: bool = False) -> Answer:
    """One layer's `telemetry:` block as an answer; an absent block says nothing."""
    try:
        cfg = TelemetryConfig.model_validate(block or {})
    except ValidationError as err:
        raise SetupError(f"{source}: invalid telemetry config: {err}") from None
    return Answer(source, cfg.enabled, cfg.contract, cfg.log, personal)
