"""Fit a whole run's briefs into one budget, for a reader that sees them all at once.

Each job's excerpt is budgeted on its own (`llm.max_input_tokens`). An agent gets every
failed job's brief in one tool result, so a run with several failed jobs can grow past
what the agent's harness shows inline (Claude Code saves a large result to a file, and
the agent then spends its turns parsing that file). Two steps keep the run small:

1. Collateral and matrix duplicates: a job cancelled after another one failed, and a job
   whose excerpt is mostly the same lines as an earlier job's (the same failure on
   another OS, version or runner), keep their verdict but not their excerpt; a visible
   line says why, and `same_failure_as` names the job that carries the excerpt.
2. The remaining excerpts share `budget` tokens: excerpts that fit their share keep
   everything, the rest are re-budgeted from their already segmented sections, so the
   matcher ranking still decides what stays (`fit` never cuts silently).
"""

import re
from collections.abc import Sequence
from typing import TYPE_CHECKING

from ci_doctor.config.schemas import Config
from ci_doctor.core.evidence import EXCERPT_SHARE, build_bundle
from ci_doctor.core.models import FailureReason, Job
from ci_doctor.engine import Plan, estimate_tokens
from ci_doctor.service.brief import build_brief

if TYPE_CHECKING:
    from ci_doctor.service.analyze import Diagnosis  # analyze imports this module

#: What a job cancelled after another one failed shows instead of its excerpt (invariant #6).
CANCELLED_EXCERPT = "… [excerpt left out: cancelled after another job of the run failed] …"
# Two excerpts are the same failure when this share of their distinct lines match. High on purpose:
# measured on 30 real runs, true matrix twins score 0.93-1.0, different failures stay under 0.8.
SAME_FAILURE = 0.9
# No job's excerpt is squeezed below this, whatever the run budget.
MIN_JOB_TOKENS = 600

_TIMESTAMP = re.compile(r"^\ufeff?\d{4}-\d\d-\d\dT[\d:.]+Z\s*")
# Standalone numbers, durations and addresses: they differ between twins; digits inside names don't.
_VOLATILE = re.compile(r"0x[0-9a-f]+|\b\d+(?:\.\d+)?(?:ms|s|m|h)?\b", re.IGNORECASE)


def _signature(excerpt: str) -> frozenset[str]:
    """The excerpt's distinct lines, with timestamps, standalone numbers and addresses blanked out."""
    lines = (_VOLATILE.sub("#", _TIMESTAMP.sub("", line)).strip() for line in excerpt.splitlines())
    return frozenset(line for line in lines if line)


def _similarity(a: frozenset[str], b: frozenset[str]) -> float:
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _shares(costs: Sequence[int], budget: int) -> list[int]:
    """Split `budget` so small excerpts keep all they need and the large ones split the rest equally."""
    shares = [0] * len(costs)
    left, open_ = budget, sorted(range(len(costs)), key=lambda i: costs[i])
    while open_:
        even = max(left // len(open_), MIN_JOB_TOKENS)
        i = open_[0]
        if costs[i] <= even:
            shares[i] = costs[i]
            left -= costs[i]
            open_.pop(0)
            continue
        for j in open_:
            shares[j] = even
        break
    return shares


def _collateral(diagnoses: Sequence["Diagnosis"]) -> set[int]:
    """The cancelled jobs that were stopped by another job's failure: cancelled after it ended.

    A job cancelled before any other job failed (by hand, or a timeout some CI systems
    report as a cancellation) may be the failure itself, so it keeps its excerpt. Without
    timestamps, every cancelled job of a run where another one failed counts.
    """
    failed_at = [d.job.finished_at for d in diagnoses if d.brief.reason != FailureReason.CANCELLED]
    if not failed_at:
        return set()
    first = None if None in failed_at else min(t for t in failed_at if t)
    return {
        i
        for i, d in enumerate(diagnoses)
        if d.brief.reason == FailureReason.CANCELLED
        and (first is None or d.job.finished_at is None or d.job.finished_at >= first)
    }


def fit_run(
    diagnoses: list["Diagnosis"], cfg: Config, plan: Plan, run_jobs: Sequence[Job], budget: int
) -> list["Diagnosis"]:
    """Drop collateral and matrix-duplicate excerpts, then fit the rest into `budget` tokens together.

    Args:
        diagnoses: One `Diagnosis` per failed job, in the order `diagnose_run` gives
            (pipeline order, cancelled jobs last).
        cfg: The effective config.
        plan: The run's compiled matchers.
        run_jobs: Every job in the run, for the rebuilt briefs.
        budget: Excerpt tokens for the whole run.

    Returns:
        The diagnoses in the same order: jobs cancelled because another one failed with
        `CANCELLED_EXCERPT` for an excerpt, duplicates with an empty excerpt and
        `same_failure_as` set, over-budget ones re-bundled to their share.
    """
    out = list(diagnoses)
    # A job cancelled after another one really failed was stopped by fail-fast or the
    # run's cancellation: its log ends mid-work and explains nothing. Its excerpt would
    # only take budget from the job that did fail (rust-lang/rust: 9 of 10 briefs).
    collateral = _collateral(out)
    kept: list[tuple[int, frozenset[str]]] = []  # (index, signature) of jobs that keep their excerpt
    for i, d in enumerate(out):
        if i in collateral:
            out[i] = d._replace(
                brief=d.brief.model_copy(update={"excerpt": CANCELLED_EXCERPT, "truncated": True})
            )
            continue
        sig = _signature(d.brief.excerpt)
        twin = next((k for k, s in kept if _similarity(sig, s) >= SAME_FAILURE), None)
        if twin is None:
            kept.append((i, sig))
            continue
        out[i] = d._replace(
            brief=d.brief.model_copy(
                update={
                    "excerpt": "",
                    "same_failure_as": out[twin].brief.job_id,
                }
            )
        )

    costs = [estimate_tokens(out[i].brief.excerpt) for i, _ in kept]
    if sum(costs) <= budget:
        return out
    for (i, _), cost, share in zip(kept, costs, _shares(costs, budget), strict=True):
        if cost <= share:
            continue
        d = out[i]
        job_cfg = cfg.model_copy(
            update={"llm": cfg.llm.model_copy(update={"max_input_tokens": int(share / EXCERPT_SHARE)})}
        )
        bundle = build_bundle(d.job, d.attribution, d.job.sections, job_cfg, plan)
        out[i] = d._replace(
            bundle=bundle, brief=build_brief(d.job, d.attribution, bundle, cfg, run_jobs=run_jobs)
        )
    return out
