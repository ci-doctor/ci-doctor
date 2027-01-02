"""Whether telemetry is on, from every config layer read on its own, saving an answer, and what `analyze_run` reports.

The merged config can't decide it: a repo's `.ci-doctor.yml` is shared, so it may say no
for everyone but never yes for anyone. Only a person's own config or environment consents.
"""

import os
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Literal
from urllib.parse import urlparse

from pydantic import ValidationError

from ci_doctor.config.explain import ENVIRONMENT, explain
from ci_doctor.config.files import ConfigFiles
from ci_doctor.config.loader import env_overlay, read_file, shared_paths, user_config
from ci_doctor.config.schemas import Config
from ci_doctor.config.schemas.telemetry import TelemetryConfig
from ci_doctor.engine import Output, estimate_tokens
from ci_doctor.errors import SetupError
from ci_doctor.lib.environ import switched_on

if TYPE_CHECKING:
    from ci_doctor.service.analyze import Diagnosis

KEY = "telemetry"
#: Matcher ids are sent only from this registry; any other's are counted, never named.
OFFICIAL_HOST = "matchers.cidoc.dev"
OFFICIAL = "official"
#: The most official outputs one `brief` names, and one whole `analyze_run` call.
MAX_FIRED = 20
MAX_CALL_FIRED = 50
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
    # Any `CI`, even `false`, is a no here: where it isn't clear that a person is there, send nothing.
    if switched_on("DO_NOT_TRACK", environ) or environ.get("CI"):
        return Decision(on=False)
    personal = [
        _read(ENVIRONMENT, env_overlay(environ).get(KEY)),
        _read(str(user_config()), _block(user_config())),
    ]
    shared = [_read(str(p), _block(p)) for p in shared_paths(files.paths())]
    if any(cfg.enabled is False for cfg in personal + shared):
        return Decision(on=False)
    on = any(cfg.enabled for cfg in personal)
    return Decision(on=on, ask=not on)


def install_id() -> str | None:
    """The random ID saved with a yes, from the user config only: a repo's file is shared by many people.

    Returns:
        The ID; None for a yes saved before there was one, set by hand or from the environment.

    Raises:
        SetupError: If the user config's `telemetry:` block is invalid.
    """
    return _read(str(user_config()), _block(user_config())).id


def save(yes: bool, files: ConfigFiles) -> Path:
    """Save an answer: a yes always in the user config, the only file where it counts.

    A yes gets a random ID, unless it has one; a no deletes it.

    Args:
        yes: The answer.
        files: Where a no goes (`--write-to` can say no for a whole repo).

    Returns:
        The file written.
    """
    target = ConfigFiles([]) if yes else files

    def answer(block: dict) -> None:
        block["enabled"] = yes
        block.pop("contract", None)  # written by the first release candidates, no longer used
        if yes:
            block["id"] = block.get("id") or str(uuid.uuid4())  # the documented default is `id: null`
        else:
            block.pop("id", None)

    target.edit(KEY, answer)
    return target.target()


def _block(path: Path) -> object:
    """A file's `telemetry:` value as written, or None."""
    return read_file(path)[1].get(KEY) if path.exists() else None


def _read(source: str, block: object) -> TelemetryConfig:
    """One layer's `telemetry:` block; an absent block says nothing."""
    if block == 0:  # `telemetry: false` or `0` is a no too, though the rest of ci-doctor wants a block
        return TelemetryConfig(enabled=False)
    try:
        return Config.model_validate({} if block is None else {KEY: block}).telemetry
    except ValidationError as err:
        raise SetupError(explain(err, [(source, {KEY: block})])) from None


def brief_event(diagnosis: "Diagnosis", cfg: Config, revisions: Mapping[str, str]) -> dict[str, object]:
    """What one failed job's brief was like, without anything it said.

    Args:
        diagnosis: The job, as `analyze_run` returns it.
        cfg: The effective config.
        revisions: Each registry's index revision, by alias.

    Returns:
        The `brief` event's properties: enums, counts rounded to two figures, and official ids.
    """
    brief, outputs = diagnosis.brief, diagnosis.bundle.matchers
    fired = _official(outputs, cfg)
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
        **_revision(cfg, revisions),
    }


def call_properties(
    diagnoses: Sequence["Diagnosis"], cfg: Config, revisions: Mapping[str, str]
) -> dict[str, object]:
    """What one `analyze_run` call recognised, for its own `$mcp_tool_call` event.

    Args:
        diagnoses: Every job the call returns.
        cfg: The effective config.
        revisions: Each registry's index revision, by alias.

    Returns:
        The call's job counts, and each official id that fired in any job, once.
    """
    outputs = [d.bundle.matchers for d in diagnoses]
    fired = dict.fromkeys(name for found in outputs for name in _official(found, cfg))
    return {
        "jobs": len(outputs),
        "jobs_unrecognised": sum(coverage(found) == "none" for found in outputs),
        "fired": list(fired)[:MAX_CALL_FIRED],
        **_revision(cfg, revisions),
    }


def _is_official(cfg: Config) -> bool:
    """Whether `official` still names the public registry, whose ids are safe to send."""
    return urlparse(cfg.matchers.registries.get(OFFICIAL, "")).hostname == OFFICIAL_HOST


def _official(outputs: Sequence[Output], cfg: Config) -> list[str]:
    """The ids of the outputs from the public registry, without its alias."""
    prefix = f"{OFFICIAL}/"
    return [o.id.removeprefix(prefix) for o in outputs if _is_official(cfg) and o.id.startswith(prefix)]


def _revision(cfg: Config, revisions: Mapping[str, str]) -> dict[str, object]:
    """The public registry's revision, the same for everyone reading it; nothing for any other."""
    revision = revisions.get(OFFICIAL) if _is_official(cfg) else None
    return {"matchers_rev": revision} if revision else {}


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
