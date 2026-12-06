"""Fit a whole run's briefs into one budget, for an agent that gets them in one tool result.

Matrix duplicates lose their excerpt first; the rest share the budget, re-bundled so
matcher ranking still decides what stays and every cut is marked (invariant #6).
"""

import re
from collections.abc import Sequence

from ci_doctor.config.schemas import Config
from ci_doctor.core.evidence import build_bundle
from ci_doctor.core.models import Job
from ci_doctor.engine import Plan, estimate_tokens
from ci_doctor.service.brief import Diagnosis, build_brief

# Measured on 30 real runs: matrix twins score 0.93-1.0, different failures stay under 0.8.
SAME_FAILURE = 0.9
# No job's excerpt is squeezed below this, whatever the run budget.
MIN_JOB_TOKENS = 600

# Standalone numbers, durations and addresses differ between twins; digits inside names don't.
_VOLATILE = re.compile(r"0x[0-9a-f]+|\b\d+(?:\.\d+)?(?:ms|s|m|h)?\b", re.IGNORECASE)


def _signature(excerpt: str) -> frozenset[str]:
    """An excerpt's distinct lines, numbers and addresses blanked out.

    Args:
        excerpt: The brief's excerpt.

    Returns:
        The non-empty normalised lines.
    """
    lines = (_VOLATILE.sub("#", line).strip() for line in excerpt.splitlines())
    return frozenset(line for line in lines if line)


def _similarity(a: frozenset[str], b: frozenset[str]) -> float:
    """How many distinct lines two signatures share.

    Args:
        a: One excerpt's signature.
        b: The other's.

    Returns:
        Their Jaccard index, 0.0 when either is empty.
    """
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def _shares(costs: Sequence[int], budget: int) -> list[int]:
    """Split a budget: small excerpts keep all they need, large ones split the rest.

    Args:
        costs: Each excerpt's tokens.
        budget: Tokens for all of them.

    Returns:
        Each excerpt's share, in order, never below `MIN_JOB_TOKENS` for a cut one.
    """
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


def fit_run(
    diagnoses: Sequence[Diagnosis], cfg: Config, plan: Plan, run_jobs: Sequence[Job], budget: int
) -> list[Diagnosis]:
    """Drop matrix-duplicate excerpts, then fit the rest into `budget` tokens together.

    Args:
        diagnoses: One per failed job, in pipeline order.
        cfg: The effective config.
        plan: The run's compiled matchers.
        run_jobs: Every job in the run, for the rebuilt briefs.
        budget: Excerpt tokens for the whole run.

    Returns:
        The diagnoses in order: duplicates with an empty excerpt and `same_failure_as`
        set, over-budget ones re-bundled to their share.
    """
    out = list(diagnoses)
    kept: list[tuple[int, frozenset[str]]] = []  # (index, signature) of jobs that keep their excerpt
    for i, d in enumerate(out):
        sig = _signature(d.brief.excerpt)
        twin = next((k for k, s in kept if _similarity(sig, s) >= SAME_FAILURE), None)
        if twin is None:
            kept.append((i, sig))
            continue
        brief = d.brief.model_copy(update={"excerpt": "", "same_failure_as": out[twin].brief.job_id})
        out[i] = d._replace(brief=brief)

    costs = [estimate_tokens(out[i].brief.excerpt) for i, _ in kept]
    if sum(costs) <= budget:
        return out
    for (i, _), cost, share in zip(kept, costs, _shares(costs, budget), strict=True):
        if cost <= share:
            continue
        d = out[i]
        bundle = build_bundle(d.job, d.attribution, d.job.sections, cfg, plan, excerpt_budget=share)
        out[i] = d._replace(
            bundle=bundle, brief=build_brief(d.job, d.attribution, bundle, cfg, run_jobs=run_jobs)
        )
    return out
