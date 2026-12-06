"""The brief: everything known about one failed job, built and redacted once.

Plain data, for whoever explains the failure: the configured LLM (`llm/report.py`)
or a coding agent over MCP. Only the instructions differ between them (GUIDELINES §2.4).
"""

from collections.abc import Mapping, Sequence
from importlib import resources
from string import Template
from typing import NamedTuple

from pydantic import BaseModel, Field

from ci_doctor.config.schemas import Config
from ci_doctor.core.attribution import Attribution
from ci_doctor.core.evidence import EvidenceBundle
from ci_doctor.core.models import Confidence, FailureReason, Job, Phase
from ci_doctor.core.redact import redact_text
from ci_doctor.lib.files import ENCODING

#: A matrix of every OS by every version is a few dozen jobs; past that the list is noise.
MAX_RUN_JOBS = 50


class FiredMatcher(BaseModel):
    """A matcher output whose anchor reached the excerpt."""

    id: str = Field(description="`registry/matcher`, or `registry/matcher.output`.")
    role: str = Field(description="issue, tool, gate, wrapper or fallback: how to read its lines.")
    description: str = Field(description="What its evidence means, in the matcher author's words.")


class Brief(BaseModel):
    """Everything known about one failed job, for the reader to explain."""

    # First, so a reader meets what to do next before a long excerpt.
    instructions: str = Field(description="What to do next, and how to read this brief.")
    job_id: str = Field(description="The CI system's job id.")
    job_name: str = Field(description="The job's name.")
    stage: str | None = Field(description="The job's stage, when the CI system has stages.")
    web_url: str | None = Field(description="Where the job can be opened, when known.")
    duration: float | None = Field(description="How long the job ran, in seconds, when known.")
    needs: list[str] = Field(description="The upstream jobs this one depends on.")
    run_jobs: list[str] = Field(
        description="Every other job in the run as `name: status`; empty for a replayed log. The same job "
        "passing on another matrix entry points at what differs (OS, version, runner)."
    )
    failure_phase: Phase = Field(description="Where the job failed. Decided deterministically; settled.")
    reason: FailureReason = Field(description="The normalised failure reason behind that phase.")
    raw_reason: str = Field(description="The CI system's own failure reason, as it spelled it.")
    rule: str = Field(description="Which attribution rule decided the phase.")
    confidence: Confidence = Field(description="How much to trust the phase.")
    terminal_evidence: str | None = Field(description="The single most telling line, when one exists.")
    log_error: str | None = Field(
        description="Why the job's log could not be read, when it could not. Then the excerpt is empty and "
        "the verdict rests on the CI system's failure reason alone: say so rather than guess a cause."
    )
    secondary_phases: list[Phase] = Field(description="Phases that only warned: context, not the cause.")
    excerpt: str = Field(description="Log lines from the failed phase, verbatim, secrets redacted.")
    truncated: bool = Field(description="Whether the token budget dropped lines from the excerpt.")
    matchers: list[FiredMatcher] = Field(description="The matchers that selected the excerpt, in log order.")
    same_failure_as: str | None = Field(
        default=None,
        description="The job_id of an earlier job that failed the same way (another matrix entry): its "
        "brief carries the excerpt, and this one's is empty to save space.",
    )


class Diagnosis(NamedTuple):
    """One diagnosed job: everything settled without a model.

    Attributes:
        job: The failed job, log and sections attached.
        attribution: The classifier's verdict. Owns the phase.
        bundle: The evidence behind the verdict. Not redacted.
        brief: What a model is shown of the three above, redacted. The one thing
            to hand on (invariant #5).
    """

    job: Job
    attribution: Attribution
    bundle: EvidenceBundle
    brief: Brief


def build_brief(
    job: Job,
    attr: Attribution,
    bundle: EvidenceBundle,
    cfg: Config,
    environ: Mapping[str, str] | None = None,
    run_jobs: Sequence[Job] = (),
) -> Brief:
    """Turn one diagnosed job into its brief, every text field redacted (invariant #5).

    Args:
        job: The failed job.
        attr: The classifier's verdict.
        bundle: The budgeted evidence.
        cfg: The effective config, for its redaction rules.
        environ: Environment to harvest secret literals from. Defaults to os.environ.
        run_jobs: Every job in the run, this one included; none for a replayed log.

    Returns:
        The brief.
    """

    def clean(text: str) -> str:
        """Scrub one field."""
        return redact_text(text, cfg.redaction, environ)

    return Brief(
        job_id=job.id,
        job_name=clean(job.name),
        stage=clean(job.stage) if job.stage else job.stage,
        web_url=job.web_url,
        duration=job.duration,
        needs=[clean(n) for n in job.needs],
        run_jobs=[clean(f"{j.name}: {j.status}") for j in run_jobs if j.id != job.id][:MAX_RUN_JOBS],
        failure_phase=attr.phase,
        reason=attr.reason,
        raw_reason=clean(job.raw_failure_reason),
        rule=attr.rule_id,
        confidence=attr.confidence,
        terminal_evidence=clean(attr.terminal_evidence) if attr.terminal_evidence else None,
        log_error=clean(job.log_error) if job.log_error else None,
        secondary_phases=attr.secondary_phases,
        excerpt=clean("\n".join(bundle.blamed_lines)),
        truncated=bundle.truncated,
        matchers=[
            FiredMatcher(id=m.id, role=m.role, description=clean(m.description or ""))
            for m in bundle.matchers
        ],
        instructions=instructions(attr),
    )


def instructions(attr: Attribution) -> str:
    """The analyst's standing orders for one job: the phase is settled, explain within it.

    Args:
        attr: The classifier's verdict, stated as *settled*.

    Returns:
        The filled system template.
    """
    return Template(_load("analyze.system.txt")).safe_substitute(
        phase=attr.phase,
        rule_id=attr.rule_id,
        confidence=attr.confidence,
    )


def agent_instructions(attr: Attribution) -> str:
    """The same orders for a coding agent: answer from the excerpt, then stop.

    Args:
        attr: The classifier's verdict, stated as *settled*.

    Returns:
        The filled agent template.
    """
    return Template(_load("brief.agent.txt")).safe_substitute(
        phase=attr.phase,
        rule_id=attr.rule_id,
        confidence=attr.confidence,
    )


def _load(name: str) -> str:
    """Read a packaged prompt template.

    Args:
        name: File name under `llm/prompts/`, e.g. "analyze.system.txt".

    Returns:
        The template text.
    """
    return resources.files("ci_doctor.llm.prompts").joinpath(name).read_text(encoding=ENCODING)
