"""Provider-neutral domain model.

Everything downstream of acquisition speaks *only* this model. No provider types
leak past an adapter boundary. Invariant #2: a case-insensitive grep for any
provider name over core/ must return nothing (keep this file free of them too).
"""

from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Literal

#: Output before the first section marker, and after the last one. Every segmenter
#: emits both so no line is lost; part of the :class:`Section` contract, which is why
#: they live here and not in a provider.
PREAMBLE = "__preamble__"
TRAILER = "__trailer__"

#: The two names above as a set, for the "real sections only" test that
#: attribution, phase assignment and evidence selection each need.
SYNTHETIC_SECTIONS = frozenset({PREAMBLE, TRAILER})

#: How much to trust a verdict. A Literal rather than a StrEnum because it is
#: serialised straight into the report schema, where the enum would change the
#: emitted JSON Schema for no gain.
Confidence = Literal["high", "medium", "low"]


class Phase(StrEnum):
    """Where in a job's lifecycle the failure happened.

    Ordered as a job executes. The distinction that matters is SCRIPT (the user's
    own commands — their bug) versus everything else (infrastructure — not their
    bug). The phase is always decided deterministically; the LLM never picks it.
    """

    PROVISION = "provision"  # waiting for / assigning a runner; job never started
    PREPARE = "prepare"  # executor setup, secrets, image pull
    FETCH = "fetch"  # clone, cache restore, artifact download
    SCRIPT = "script"  # the user's actual commands  <- primary suspect
    POST = "post"  # after_script, cache archive, artifact upload
    UNKNOWN = "unknown"


class FailureReason(StrEnum):
    """The provider's own verdict, normalised across providers.

    Distinct from :class:`Phase`: this is what the CI system *reported*, while the
    phase is what the classifier *concluded* from the log. UNKNOWN is a normal
    value — offline replay has no provider metadata at all.
    """

    SCRIPT_FAILURE = "script_failure"
    NO_RUNNER = "no_runner"  # stuck / never scheduled
    TIMEOUT = "timeout"
    RUNNER_SYSTEM = "runner_system"  # executor / infra died
    MISSING_DEPENDENCY = "missing_dependency"  # upstream job's artifact absent
    UNMET_PREREQUISITES = "unmet_prerequisites"
    API_FAILURE = "api_failure"
    CANCELLED = "cancelled"
    UNKNOWN = "unknown"


@dataclass
class LogLine:
    """One line of a job log.

    Attributes:
        number: 1-based position among the log's *content* lines. The section
            markers a segmenter consumes are not counted, so this tracks the
            trace a reader sees rather than byte-for-byte file lines.
        text: The line, ANSI already stripped by the segmenter.
    """

    number: int
    text: str


@dataclass
class RunnerInfo:
    """The machine that executed the job.

    Attributes:
        id: Provider's runner id.
        description: Human-readable runner name.
        tags: Runner tags, the usual explanation for "why did this land here".
    """

    id: str | None = None
    description: str | None = None
    tags: list[str] = field(default_factory=list)


@dataclass
class MergeRequestRef:
    """The merge/pull request a run belongs to, for posting the report back.

    Attributes:
        iid: Project-scoped MR/PR number (not the global id).
        project_id: Owning project, when the provider needs it to resolve `iid`.
        title: MR/PR title.
        description: MR/PR body.
        web_url: Browser URL.
    """

    iid: str
    project_id: str | None = None
    title: str | None = None
    description: str | None = None
    web_url: str | None = None


@dataclass
class Section:
    """A named, possibly nested block of a job log.

    Sections are what makes attribution possible: they turn a flat trace into a
    structure the classifier can blame a *part* of.

    Attributes:
        name: Raw provider name, e.g. "step_script". Two synthetic names exist,
            "__preamble__" and "__trailer__", for output outside any marker.
        phase: Filled in by :func:`~ci_doctor.core.phases.assign_phases`.
        header: Human-readable header line, when the provider emits one.
        start_ts: Epoch seconds from the opening marker.
        end_ts: Epoch seconds from the closing marker.
        closed: Whether an explicit end marker was seen. False is a signal in
            itself — an unclosed section usually means the job died inside it.
        failed: The runner said this section exited non-zero. Of several sections in
            one phase, it is the one that broke the job.
        lines: The section's own lines, excluding its children's.
        children: Nested sections; nesting is legal and providers do use it.
    """

    name: str  # raw provider name, e.g. "step_script"
    phase: Phase = Phase.UNKNOWN  # mapped via config
    header: str | None = None  # human-readable header line
    start_ts: int | None = None
    end_ts: int | None = None
    closed: bool = False  # saw an explicit end marker
    failed: bool = False  # the log (or the CI system's API) shows this step failed
    step: bool = False  # one of the job's own steps (not set-up, post-job or a tool's sub-group)
    cut: bool = False  # began before the log does: a log read from its end starts inside it
    lines: list[LogLine] = field(default_factory=list)
    children: list["Section"] = field(default_factory=list)  # nesting is legal


def walk_sections(sections: Iterable[Section]) -> Iterator[Section]:
    """Yield every section depth-first, parents before their children.

    Nesting is legal and providers do use it, so every consumer of the tree —
    the classifier, phase assignment, evidence selection — needs this same walk.

    Args:
        sections: Top-level sections.

    Yields:
        Each section in the tree, in log order.
    """
    for sec in sections:
        yield sec
        yield from walk_sections(sec.children)


class SectionTree:
    """The top-level sections a segmenter is building.

    Owns what every segmenter would otherwise repeat: the synthetic preamble and
    trailer, created only once output lands outside a section, and line numbers that
    run across the whole log so evidence always points back at the original trace.
    """

    def __init__(self) -> None:
        """Start an empty tree."""
        self.top: list[Section] = []
        self._outside: dict[str, Section] = {}
        self._count = 0

    def outside(self, after_first_section: bool) -> Section:
        """The synthetic section for output that no real section owns.

        Args:
            after_first_section: Whether any section has opened yet.

        Returns:
            The trailer once a section has opened, the preamble before; created and
            appended to `top` on first use.
        """
        name = TRAILER if after_first_section else PREAMBLE
        if name not in self._outside:
            self._outside[name] = Section(name=name, closed=True)
            self.top.append(self._outside[name])
        return self._outside[name]

    def add_line(self, target: Section, text: str) -> None:
        """Append one line to `target`, numbered after every line before it.

        Args:
            target: The section receiving the line. Mutated.
            text: The line, already stripped of provider markup.
        """
        self._count += 1
        target.lines.append(LogLine(number=self._count, text=text))


@dataclass
class Job:
    """One unit of work in a run — the thing that actually fails.

    Attributes:
        id: Provider's job id.
        name: Job name as configured in the pipeline.
        status: Normalised status. Adapters must map their vendor's spelling onto
            these tokens — "failed", "cancelled", "success", "running" — because
            :mod:`ci_doctor.core.select` decides what to analyze from this field
            and cannot know that one CI writes "canceled" with one l.
        stage: Pipeline stage, when the provider has stages.
        failure_reason: The provider's verdict, normalised.
        raw_failure_reason: The provider's original string, kept so an unmapped
            reason is still visible rather than flattened into UNKNOWN.
        allow_failure: Whether the pipeline tolerates this job failing. These are
            noise by default (`analysis.include_allowed_failures`).
        started_at: ISO timestamp.
        finished_at: ISO timestamp.
        duration: Wall-clock seconds.
        runner: The executing machine, when known.
        needs: Upstream job names, used to spot cascade failures.
        web_url: Browser URL for the job.
        log: Raw trace. None means there genuinely is no log — itself the answer
            in the "never got a runner" case, not an error.
        log_error: Why the log could not be read, when it could not (a refusal, an
            outage). Then `log` is None too, but that says nothing about the job.
        log_is_tail: `log` is only the log's end (see `LOG_TAIL_MARK`).
        sections: Filled by the provider's segmenter.
    """

    id: str
    name: str
    status: str
    stage: str | None = None
    failure_reason: FailureReason = FailureReason.UNKNOWN
    raw_failure_reason: str = ""  # keep the provider's original string
    allow_failure: bool = False
    started_at: str | None = None
    finished_at: str | None = None
    duration: float | None = None
    runner: RunnerInfo | None = None
    needs: list[str] = field(default_factory=list)  # for cascade detection
    web_url: str = ""
    log: str | None = None  # None when there is genuinely no log
    log_error: str | None = None  # set instead when the log could not be read
    log_is_tail: bool = False  # the log was read from its end only
    sections: list[Section] = field(default_factory=list)  # filled by the segmenter
    steps: list["StepResult"] = field(
        default_factory=list
    )  # the CI system's per-step verdicts; empty if it has none


@dataclass(frozen=True)
class StepResult:
    """The CI system's own verdict on one of a job's steps, from its API rather than the log.

    Attributes:
        name: The step's name as the CI system shows it.
        failed: Whether the CI system concluded the step failed.
        passed: Whether the CI system concluded the step succeeded (a `continue-on-error`
            step that failed included); neither for a step it gave no verdict on.
    """

    name: str
    failed: bool
    passed: bool = False


#: How a log fetched from its tail starts: the steps before the tail's first one are missing.
LOG_TAIL_MARK = "… [first"


def apply_step_results(sections: list[Section], steps: list[StepResult], *, tail: bool = False) -> bool:
    """Mark the step sections the CI system says failed, when the log's steps line up with its list.

    An action can fail without printing anything the log parser recognises (no error
    annotation, no exit code), and only the API's per-step result says which step it
    was. Steps are matched by order, so only when both lists have the same length;
    otherwise nothing changes. When the CI system names a failed step, a step it says
    passed is cleared: an error annotation from a step that went on, or exited 0, did
    not fail the job.

    Args:
        sections: Top-level sections, as the segmenter returned them.
        steps: The job's executed steps, in run order, from the CI system's API.
        tail: The log is only its end (see `LOG_TAIL_MARK`): its steps are the last ones.

    Returns:
        Whether the step results were applied.
    """
    logged = [s for s in sections if s.step]
    if tail and 0 < len(logged) <= len(steps):
        steps = steps[len(steps) - len(logged) :]
    if not steps or len(logged) != len(steps):
        return False
    named = any(r.failed for r in steps)
    for section, result in zip(logged, steps, strict=True):
        section.failed = result.failed or (section.failed and not (named and result.passed))
    return True


@dataclass
class Run:
    """A whole CI execution — a "pipeline" on one provider, a "workflow run" on another.

    Attributes:
        id: Provider's run id.
        ref: Branch or tag.
        sha: Commit analyzed.
        web_url: Browser URL for the run.
        mr: The MR/PR this run belongs to, when there is one.
        jobs: Every job in the run, not only the failed ones — selection happens
            later, in :mod:`ci_doctor.core.select`.
    """

    id: str
    ref: str = ""
    sha: str = ""
    web_url: str = ""
    mr: MergeRequestRef | None = None
    jobs: list[Job] = field(default_factory=list)


class RunStatus(StrEnum):
    """Where a run is, in words every CI system maps onto; filters and summaries use only these."""

    FAILED = "failed"
    SUCCESS = "success"
    RUNNING = "running"
    PENDING = "pending"  # queued, waiting for a runner, an approval or a schedule
    CANCELLED = "cancelled"
    SKIPPED = "skipped"
    UNKNOWN = "unknown"  # a status the adapter does not know; never a filter


class RunEvent(StrEnum):
    """What started a run, in words every CI system maps onto."""

    PUSH = "push"
    PULL_REQUEST = "pull_request"  # a merge request, on CI systems that call it that
    SCHEDULE = "schedule"
    MANUAL = "manual"  # started by hand, from the UI or the API
    OTHER = "other"  # anything else; never a filter


@dataclass(frozen=True)
class RunFilter:
    """Which runs to list. Every field is optional; set ones must all match.

    Attributes:
        status: Only runs in this state.
        branch: Only runs on this branch or tag.
        sha: Only runs of this commit.
        actor: Only runs this user started.
        event: Only runs started this way.
        since: Only runs created at or after this ISO 8601 date or time.
        until: Only runs created at or before this ISO 8601 date or time.
        limit: The most runs to return, newest first.
    """

    status: RunStatus | None = None
    branch: str | None = None
    sha: str | None = None
    actor: str | None = None
    event: RunEvent | None = None
    since: str | None = None
    until: str | None = None
    limit: int = 10


@dataclass(frozen=True)
class RunSummary:
    """One run in a listing: enough to pick it, not its jobs (that is :class:`Run`).

    Attributes:
        id: The run id `analyze_run` takes.
        status: Its normalised state.
        branch: Branch or tag.
        sha: The commit.
        event: What started it.
        created_at: ISO timestamp.
        web_url: Browser URL for the run.
        title: The commit message's first line or the run's name, when the CI system gives one.
        actor: Who started it, when the CI system says.
        raw_status: The CI system's own word for the state, kept so an unmapped one stays visible.
    """

    id: str
    status: RunStatus
    branch: str
    sha: str
    event: str
    created_at: str
    web_url: str
    title: str | None = None
    actor: str | None = None
    raw_status: str = ""
