"""Whether telemetry is on, from every config layer read on its own, saving an answer, and the `brief` event.

The merged config can't decide it: a repo's `.ci-doctor.yml` is shared, so it may say no
for everyone but never yes for anyone. Only a person's own config or environment consents.
"""

import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlparse

from pydantic import ValidationError

from ci_doctor.config.edit import read_block
from ci_doctor.config.files import ConfigFiles
from ci_doctor.config.loader import env_overlay, repo_paths, user_config
from ci_doctor.config.schemas import Config
from ci_doctor.config.schemas.telemetry import TelemetryConfig
from ci_doctor.engine import Output, estimate_tokens
from ci_doctor.errors import SetupError
from ci_doctor.telemetry import TELEMETRY_CONTRACT_VERSION

if TYPE_CHECKING:
    from ci_doctor.service.analyze import Diagnosis

KEY = "telemetry"
#: Matcher ids are sent only from this registry; any other's are counted, never named.
OFFICIAL_HOST = "matchers.cidoc.dev"
#: The most official outputs one `brief` names.
MAX_FIRED = 20
SPECIFIC = frozenset({"issue", "tool", "gate"})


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


def brief_event(diagnosis: "Diagnosis", cfg: Config) -> dict[str, object]:
    """What one failed job's brief was like, without anything it said.

    Args:
        diagnosis: The job, as `analyze_run` returns it.
        cfg: The effective config.

    Returns:
        The `brief` event's properties: enums, counts rounded to two figures, and official ids.
    """
    brief, outputs = diagnosis.brief, diagnosis.bundle.matchers
    official = urlparse(cfg.matchers.registries.get("official", "")).hostname == OFFICIAL_HOST
    fired = [o.id.removeprefix("official/") for o in outputs if official and o.id.startswith("official/")]
    return {
        "ci": cfg.ci,
        "phase": brief.failure_phase.value,
        "reason": brief.reason.value,
        "rule": brief.rule,
        "confidence": brief.confidence,
        "coverage": coverage(outputs),
        "fired": fired[:MAX_FIRED],
        "custom_fired": len(outputs) - len(fired),
        "evidence": _evidence(diagnosis),
        "evidence_tokens": two_figures(estimate_tokens(brief.excerpt)),
    }


def coverage(outputs: Sequence[Output]) -> Literal["specific", "generic", "none"]:
    """Whether the failure was recognised: by a specific matcher, only a generic one, or none.

    Args:
        outputs: The matcher outputs behind the excerpt.

    Returns:
        `specific` when an issue, tool or gate output fired; `generic` for only wrappers and
        fallbacks; `none` when nothing did.
    """
    if any(o.role in SPECIFIC for o in outputs):
        return "specific"
    return "generic" if outputs else "none"


def _evidence(diagnosis: "Diagnosis") -> str:
    """What the agent got to read: `full`, `cut` by the budget, `duplicate` of a twin, or `none`."""
    brief = diagnosis.brief
    if brief.same_failure_as:
        return "duplicate"
    if brief.log_error or not brief.excerpt:
        return "none"
    return "cut" if brief.truncated else "full"


def two_figures(n: int) -> int:
    """`6843` -> `6800`: precise enough for p50 and p95, too coarse to match one log by.

    Args:
        n: A count.

    Returns:
        It, rounded to two significant figures.
    """
    return int(float(f"{n:.2g}"))
