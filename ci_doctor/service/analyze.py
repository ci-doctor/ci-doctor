"""The analysis itself, in two stages: diagnose, then explain.

Diagnose is `segment -> attribute -> evidence -> brief`: deterministic, and it
calls no model. Explain turns a diagnosis into the report, through the configured
LLM or without one. `ci-doctor analyze` runs both, over a live run or a log file;
the MCP server runs only the first and hands the brief to the agent, which is the
model there (invariant #12).

Not in `core/`: choosing an adapter and reading a run is I/O, and `core/` stays
pure and provider-neutral (invariant #2). This is the layer that knows both.
"""

import logging
from collections.abc import Callable, Iterable, Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import NamedTuple, TypeVar

from ci_doctor.config.schemas import Config
from ci_doctor.core.attribution import Attribution
from ci_doctor.core.evidence import EvidenceBundle, build_bundle
from ci_doctor.core.models import FailureReason, Job, Run, apply_step_results
from ci_doctor.core.ports import CIProvider, LLMClient, LogSegmenter
from ci_doctor.engine import Plan, Spec, compile_plan
from ci_doctor.errors import CiUnavailable, LogUnavailable
from ci_doctor.lib.files import ENCODING
from ci_doctor.llm.schema import Report
from ci_doctor.providers.api_client import ApiError
from ci_doctor.providers.registry import make_ci_provider, make_segmenter, segmenter_for_log
from ci_doctor.service.brief import Brief, build_brief
from ci_doctor.service.fit import fit_run
from ci_doctor.service.logs import WHOLE_LOG_BYTES, read_job_log
from ci_doctor.service.setup import why_failed, why_no_log

log = logging.getLogger("ci_doctor.service.analyze")

_R = TypeVar("_R")

#: Takes one line about the step under way, for a reader who is waiting. Not redacted: the receiver
#: scrubs it before showing it (invariant #5). Always called from the caller's own thread.
Tell = Callable[[str], None]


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


class JobResult(NamedTuple):
    """One analyzed job: what failed, where, and what to tell the reader.

    Attributes:
        job: The failed job, log and sections attached.
        attribution: The classifier's verdict. Owns the phase; the LLM may not.
        report: The final report, validated and redacted.
        bundle: The evidence the report was written from. Not redacted: whoever
            hands it on scrubs it first (invariant #5).
    """

    job: Job
    attribution: Attribution
    report: Report
    bundle: EvidenceBundle


def diagnose_job(
    job: Job, cfg: Config, plan: Plan, segmenter: LogSegmenter | None = None, run_jobs: Sequence[Job] = ()
) -> Diagnosis:
    """Segment, classify and assemble the evidence and the brief for one job. No model is called.

    Args:
        job: The failed job, log already attached.
        cfg: The effective config.
        plan: The run's compiled matchers.
        segmenter: Parser for this log's format. Defaults to the one `config.ci`
            names, which is right for a live run — the provider that produced the
            log is the one we just read it from.
        run_jobs: Every job in the run, for the brief; none for a replayed log.

    Returns:
        The job, its verdict, its evidence and its brief.
    """
    from ci_doctor.core.attribution import attribute
    from ci_doctor.core.phases import assign_phases

    job.sections = (segmenter or make_segmenter(cfg)).segment(job.log or "")
    if apply_step_results(job.sections, job.steps, tail=job.log_is_tail):
        log.debug(f"job {job.name}: step results from the CI system applied")
    log.debug(f"job {job.name}: {len(job.sections)} top-level sections")
    assign_phases(job.sections, cfg.phases)
    attr = attribute(job, job.sections)
    log.info(
        f"job {job.name}: blamed the {attr.phase} phase"
        f" (reason {attr.reason}, rule {attr.rule_id}, confidence {attr.confidence})"
    )
    bundle = build_bundle(job, attr, job.sections, cfg, plan)
    return Diagnosis(job, attr, bundle, build_brief(job, attr, bundle, cfg, run_jobs=run_jobs))


def explain(diagnosis: Diagnosis, cfg: Config, client: LLMClient | None = None) -> JobResult:
    """Produce the report for one diagnosed job.

    Deterministic when the LLM is disabled or unconfigured; one LLM call otherwise,
    its prompt rendered from the diagnosis's brief.

    Args:
        diagnosis: The diagnosed job.
        cfg: The effective config.
        client: The run's shared LLM client, from `llm.report.client_for_run`.
            None lets `produce_report` build its own, which is what a single-job
            caller wants.

    Returns:
        The job, its verdict, and its report.
    """
    from ci_doctor.llm.report import produce_report

    job, attr, bundle, brief = diagnosis
    report = produce_report(job, attr, bundle, cfg, brief, client=client)
    log.debug(
        f"job {job.name}: report category={report.category} confidence={report.confidence} infra={report.is_infra_not_code}",
    )
    return JobResult(job, attr, report, bundle)


def process_job(
    job: Job,
    cfg: Config,
    plan: Plan,
    segmenter: LogSegmenter | None = None,
    client: LLMClient | None = None,
    run_jobs: Sequence[Job] = (),
) -> JobResult:
    """Diagnose one job, then explain it: `diagnose_job` and `explain` in one call.

    Args:
        job: The failed job, log already attached.
        cfg: The effective config.
        plan: The run's compiled matchers.
        segmenter: Parser for this log's format; see `diagnose_job`.
        client: The run's shared LLM client; see `explain`.
        run_jobs: Every job in the run; see `diagnose_job`.

    Returns:
        The job, its verdict, and its report.
    """
    return explain(diagnose_job(job, cfg, plan, segmenter, run_jobs), cfg, client)


def _ordered(jobs: list[Job]) -> list[Job]:
    """Put failed jobs in the order the pipeline ran them, the cancelled ones last.

    The provider returns jobs in API order, which is not pipeline order — GitLab
    hands back the newest first, so a report would recap `deploy` before `build`.
    Sort by `started_at` instead, which is the order a reader watched them run.
    A job that never started (no runner) has no timestamp and sorts first, where
    it belongs in the lifecycle; the sort is stable, so same-instant ties keep
    API order rather than shuffling.

    Cancelled jobs go after the ones that failed: under fail-fast a failure cancels its
    matrix siblings, which say nothing of their own, and a reader (and the
    `max_jobs_analyzed` cap, and the run's excerpt budget) should meet the failure first.

    Args:
        jobs: The selected failed jobs.

    Returns:
        The same jobs, chronological.
    """
    return sorted(jobs, key=lambda j: (j.status == "cancelled", j.started_at is not None, j.started_at or ""))


def _silent(_: str) -> None:
    """The default `Tell`: nobody is waiting for steps."""


def _fetch(
    run_id: str | None, cfg: Config, job_id: str | None, tell: Tell = _silent, repo: str | None = None
) -> tuple[Run, CIProvider, list[Job]]:
    """Fetch a run and the logs of its failed jobs.

    Args:
        run_id: The provider's run/pipeline id; None to find it from `job_id`.
        cfg: The effective config.
        job_id: Restrict to a single job id, or None for all failed ones.
        tell: Told each step as it starts or ends.
        repo: The repository the run is in; None for the current one.

    Returns:
        A ``(run, provider, jobs)`` tuple, the jobs in pipeline order with logs attached.

    Raises:
        CiUnavailable: If the run can't be read, or `job_id` isn't one of its failed jobs.
    """
    from ci_doctor.core.select import select_failed_jobs

    segmenter = make_segmenter(cfg)
    named = f"run {run_id}" if run_id else f"the run of job {job_id}"
    tell(f"Fetching {named}")
    try:
        provider = make_ci_provider(cfg, repo)
        run_id = run_id or provider.run_of_job(job_id or "")
        run = provider.fetch_run(run_id)
    except ApiError as err:
        raise CiUnavailable(f"could not read {named}: {why_failed(err, cfg, run_id, repo)}") from None
    except ValueError as err:  # a setting the provider can't use, such as an unreadable certificate file
        raise CiUnavailable(f"could not read {named}: {err}") from None
    jobs = select_failed_jobs(run.jobs, cfg.analysis.include_allowed_failures)
    if job_id is not None:
        failed, jobs = jobs, [j for j in jobs if j.id == job_id]
        if not jobs:
            raise CiUnavailable(_not_failed(run, job_id, failed))
    selected = _ordered(jobs)[: cfg.analysis.max_jobs_analyzed]
    log.info(f"run {run_id}: {len(run.jobs)} jobs, {len(jobs)} failed; analyzing {len(selected)}")
    if left := jobs[len(selected) :]:
        log.warning(
            f"Analyzing {len(selected)} of {len(jobs)} failed jobs. Left out: {_listed(left)}. "
            "Ask for one by its job id, or raise analysis.max_jobs_analyzed."
        )
    if selected:
        tell(f"{len(jobs)} of {len(run.jobs)} jobs to explain; reading {len(selected)} log(s)")
    # One download for every log the CI system can serve together (optional on the port); worth it
    # for two jobs or more. A log too big to hold whole is left to `read_job_log`, which reads its tail.
    together = provider.fetch_run_logs(run, selected, WHOLE_LOG_BYTES) if len(selected) > 1 else {}
    if together:
        log.info(f"run {run_id}: {len(together)} of {len(selected)} logs read in one download")

    def read(job: Job) -> None:
        """Attach one job's log, or why it could not be read."""
        if job.id in together:
            job.log = together[job.id]
            return
        try:
            job.log = read_job_log(provider, job, segmenter)
        except LogUnavailable as exc:
            # Say so on the job: attribution must not read an unreadable log as an empty one.
            job.log_error = why_no_log(exc, cfg)
            log.warning(f"could not read the log of {job.name} (job {job.id}): {job.log_error}")

    # The rest one per job, `analysis.max_parallel_jobs` at a time: the client is thread-safe.
    _each(
        selected,
        cfg,
        read,
        lambda job, _: tell(f"{job.name}: log {'unavailable' if job.log_error else 'read'}"),
    )
    return run, provider, selected


def _not_failed(run: Run, job_id: str, failed: list[Job]) -> str:
    """Why a job asked for isn't analyzed: an empty answer would read as a run that passed."""
    job = next((j for j in run.jobs if j.id == job_id), None)
    if job is None:
        said = f"run {run.id} has no job {job_id}."
    elif job.status in ("failed", "cancelled"):
        said = f"job {job_id} ({job.name}) is allowed to fail. Set analysis.include_allowed_failures to true to analyze it."
    else:
        said = f"job {job_id} ({job.name}) of run {run.id} didn't fail: its status is {job.status}."
    return f"{said} Failed jobs in this run: {_listed(failed) or 'none'}."


def _listed(jobs: list[Job]) -> str:
    """The first few jobs, by id and name."""
    more = f" and {len(jobs) - 5} more" if len(jobs) > 5 else ""
    return ", ".join(f"{j.id} ({j.name})" for j in jobs[:5]) + more


def diagnose_run(
    run_id: str | None,
    cfg: Config,
    matchers: list[Spec],
    job_id: str | None = None,
    run_budget: int | None = None,
    tell: Tell = _silent,
    repo: str | None = None,
) -> list[Diagnosis]:
    """Fetch a run from the provider and diagnose its failed jobs. No model is called.

    Args:
        run_id: The provider's run/pipeline id; None to find it from `job_id`.
        cfg: The effective config.
        matchers: The evidence matchers, loaded from the configured registries.
        job_id: Restrict to a single job id, or None for all failed ones.
        run_budget: Excerpt tokens for all the jobs together, for a reader that sees every
            brief at once; matrix duplicates lose their excerpt first (see `fit.fit_run`).
            None budgets each job on its own.
        tell: Told each step as it starts or ends.
        repo: The repository the run is in; None for the current one.

    Returns:
        One diagnosis per failed job, in pipeline order; empty when none failed.
    """
    run, _, jobs = _fetch(run_id, cfg, job_id, tell, repo)
    plan = compile_plan(matchers, cfg.matchers.exclude)
    diagnoses = _each(
        jobs,
        cfg,
        lambda job: diagnose_job(job, cfg, plan, run_jobs=run.jobs),
        lambda job, d: tell(
            f"{job.name}: {'cancelled' if job.status == 'cancelled' else 'failed'}"
            f" in the {d.attribution.phase} phase"
        ),
    )
    if run_budget is None:
        return diagnoses
    return fit_run(diagnoses, cfg, plan, run.jobs, run_budget)


def analyze_run(
    run_id: str | None,
    cfg: Config,
    matchers: list[Spec],
    job_id: str | None = None,
    tell: Tell = _silent,
    repo: str | None = None,
) -> tuple[Run, CIProvider, list[JobResult]]:
    """Fetch a run from the provider and analyze its failed jobs.

    Args:
        run_id: The provider's run/pipeline id; None to find it from `job_id`.
        cfg: The effective config.
        matchers: The evidence matchers, loaded from the configured registries.
        job_id: Restrict to a single job id, or None for all failed ones.
        tell: Told each step as it starts or ends.
        repo: The repository the run is in; None for the current one.

    Returns:
        A ``(run, provider, results)`` tuple. The provider is returned so the
        caller can post an MR note without reconnecting.
    """
    run, provider, jobs = _fetch(run_id, cfg, job_id, tell, repo)
    return run, provider, _analyze(jobs, cfg, matchers, run_jobs=run.jobs, tell=tell)


def _each(
    jobs: list[Job],
    cfg: Config,
    step: Callable[[Job], _R],
    done: Callable[[Job, _R], None] = lambda job, result: None,
) -> list[_R]:
    """Run one step over every job, concurrently when the config allows it.

    Order is preserved regardless of which job finishes first — the reader expects
    pipeline order, not completion order.

    Args:
        jobs: The selected jobs, logs already attached.
        cfg: The effective config; `analysis.max_parallel_jobs` sets the width.
        step: What to do with one job.
        done: Called with each job and its result, in order, from the calling thread.

    Returns:
        One result per job, in the order given.
    """
    workers = min(cfg.analysis.max_parallel_jobs, len(jobs))

    def collect(finished: Iterable[_R]) -> list[_R]:
        """Report each result as it arrives."""
        results = []
        for job, result in zip(jobs, finished, strict=True):
            done(job, result)
            results.append(result)
        return results

    if workers <= 1:
        return collect(map(step, jobs))
    log.debug(f"analyzing {len(jobs)} job(s) across {workers} workers")
    with ThreadPoolExecutor(max_workers=workers, thread_name_prefix="ci-doctor") as pool:
        # `map` yields in submission order, so the report reads chronologically even
        # though the jobs finished in whatever order the endpoint answered them.
        return collect(pool.map(step, jobs))


def _analyze(
    jobs: list[Job],
    cfg: Config,
    matchers: list[Spec],
    segmenter: LogSegmenter | None = None,
    run_jobs: Sequence[Job] = (),
    tell: Tell = _silent,
) -> list[JobResult]:
    """Diagnose and explain every job, sharing one LLM client.

    The jobs are independent and the LLM call dominates each one, so this is where
    a run's wall-clock time actually goes.

    Args:
        jobs: The selected jobs, logs already attached.
        cfg: The effective config.
        matchers: The evidence matchers, loaded from the configured registries.
        segmenter: Parser for the log format, or None to derive it per job.
        run_jobs: Every job in the run; none for a replayed log.
        tell: Told when the model is asked.

    Returns:
        One result per job, in the order given.
    """
    from ci_doctor.llm.report import client_for_run

    plan = compile_plan(matchers, cfg.matchers.exclude)
    client = client_for_run(cfg)
    if client is not None and jobs:
        tell(f"Asking {cfg.llm.model} about {len(jobs)} job(s)")
    try:
        return _each(jobs, cfg, lambda job: process_job(job, cfg, plan, segmenter, client, run_jobs))
    finally:
        if client is not None:
            client.close()


def analyze_log(path: Path, cfg: Config, matchers: list[Spec], tell: Tell = _silent) -> list[JobResult]:
    """Analyze a captured job log offline.

    Args:
        path: The log file.
        cfg: The effective config.
        matchers: The evidence matchers, loaded from the configured registries.
        tell: Told when the model is asked.

    Returns:
        One result per job in the synthetic run — today always exactly one.

    Raises:
        OSError: If the file cannot be read.
    """
    jobs = run_from_file(path).jobs
    log.info(f"analyzing {len(jobs)} job(s) from {path}")
    # The format comes from the log, not from `config.ci`: a replayed file has no
    # run metadata, so `ci` here is whatever the config defaults to.
    segmenter = segmenter_for_log(jobs[0].log or "", cfg.ci)
    return _analyze(jobs, cfg, matchers, segmenter, tell=tell)


def run_from_file(path: Path) -> Run:
    """Load a raw job log into the domain model for offline replay.

    Args:
        path: The log file.

    Returns:
        A synthetic single-job run. The failure reason is UNKNOWN — a bare log
        carries no provider metadata — which sends attribution down its
        structural fallback rules.

    Raises:
        OSError: If the file cannot be read.
    """
    # "replace": one non-UTF-8 byte from a tool must not cost the whole analysis, and it
    # keeps lone surrogates (which RE2 cannot encode) out of the pipeline entirely.
    raw = path.read_text(encoding=ENCODING, errors="replace")
    job = Job(id="local", name=path.stem, status="failed", failure_reason=FailureReason.UNKNOWN, log=raw)
    return Run(id="local", jobs=[job])
