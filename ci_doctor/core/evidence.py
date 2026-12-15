"""Orchestrator: turn a classified job into a budgeted evidence bundle.

This is what the report step consumes, and all it consumes. It wires the
deterministic stages together and calls no model. Segmentation + attribution
happen upstream (they need a provider-specific segmenter); this takes the
already-segmented job plus its Attribution.
"""

import logging
from dataclasses import dataclass, field

from ci_doctor.config.schemas import Config
from ci_doctor.core.attribution import Attribution
from ci_doctor.core.denoise import denoise
from ci_doctor.core.models import SYNTHETIC_SECTIONS, Job, Phase, Section, walk_sections
from ci_doctor.core.redact import redact_text
from ci_doctor.engine import Output, Plan, estimate_tokens, fired, fit, run, select

log = logging.getLogger("ci_doctor.analyze")

#: Share of `llm.max_input_tokens` given to the blamed phase's excerpt; the rest is the prompt's.
EXCERPT_SHARE = 0.7


@dataclass
class EvidenceBundle:
    """Everything the report step gets to see — and all it gets to see.

    Attributes:
        blamed_phase: The phase attribution settled on.
        blamed_lines: Denoised, windowed, budget-fitted lines from that phase.
        secondary: One non-causal line per warning-only phase.
        metadata: Job facts and the attribution's own reasoning.
        token_estimate: Approximate prompt cost of the whole bundle.
        truncated: Whether the budget dropped lines. Always surfaced in the
            report — a silent truncation would be a lie about the evidence.
        matchers: The outputs whose anchors made it into `blamed_lines`, in log
            order — the model's only context for a tool it has never seen.
    """

    blamed_phase: Phase
    blamed_lines: list[str]
    secondary: list[str]  # one-liner context per secondary phase (non-causal)
    metadata: dict
    token_estimate: int
    truncated: bool = False
    matchers: list[Output] = field(default_factory=list)


def _blamed_section(sections: list[Section], phase: Phase) -> Section | None:
    """Find the step to draw evidence from.

    Args:
        sections: Top-level sections.
        phase: The phase attribution blamed.

    Returns:
        The first real top-level section carrying that phase that the runner reported
        failed (a later failed step - a notify-on-failure step that fails too - is a
        symptom), else the last one at all (later output is closer to the failure), or
        None when no section matches. A step after the failure (`if: always()`) is in
        the same phase and later, so "last" alone would pick it. A nested section is a
        candidate only when no top-level one carries the phase: a tool's own group
        inside a step is part of that step, not a step of its own.
    """
    top = [s for s in sections if s.name not in SYNTHETIC_SECTIONS and s.phase == phase]
    match = top or [
        s for s in walk_sections(sections) if s.name not in SYNTHETIC_SECTIONS and s.phase == phase
    ]
    failed = [s for s in match if s.failed]
    return failed[0] if failed else (match or [None])[-1]


def failed_step(job: Job, sections: list[Section], phase: Phase) -> str | None:
    """The name of the step the job failed in, so a reader need not look it up.

    Args:
        job: The job, with the CI system's step results when it has them.
        sections: Its top-level sections, phases assigned and step results applied.
        phase: The phase attribution blamed.

    Returns:
        The first step the CI system says failed; else the step the evidence comes from,
        when that is one of the job's own steps; else None.
    """
    if name := next((r.name for r in job.steps if r.failed), None):
        return name
    blamed = _blamed_section(sections, phase)
    return (blamed.header or blamed.name) if blamed is not None and blamed.step else None


def _section_lines(section: Section) -> list[str]:
    """A section's lines with its nested sections' lines, in log order.

    Args:
        section: The section to read.

    Returns:
        The text of every line inside it.
    """
    lines = [line for sec in walk_sections([section]) for line in sec.lines]
    return [line.text for line in sorted(lines, key=lambda line: line.number)]


def evidence_lines(sections: list[Section], phase: Phase) -> list[str]:
    """The raw lines evidence is drawn from: the blamed section's, as `analyze` reads them.

    `matchers verify` and `examine` read fixtures through this too, so a relation or a
    window never sees context a real run would not.

    Args:
        sections: The job's sections, phases already assigned.
        phase: The phase attribution blamed.

    Returns:
        The blamed section's lines, its nested sections' included (a test runner's
        output often sits in its own groups); every line when no section carries
        `phase` (e.g. PROVISION with an empty log), so the report still has context.
    """
    blamed = _blamed_section(sections, phase)
    if blamed is not None:
        return _section_lines(blamed)
    return [line.text for sec in walk_sections(sections) for line in sec.lines]


def cut_line(line: str, max_chars: int | None) -> str:
    """Cut an over-long line in the middle, visibly (invariant #6).

    The head keeps what ran and the start of any message; the tail keeps how the
    line ended (an exit code, the last file).

    Args:
        line: One denoised log line.
        max_chars: The longest line kept whole; None keeps every line whole.

    Returns:
        The line, or its head and tail around a `… [N chars elided] …` marker.
    """
    if max_chars is None or len(line) <= max_chars:
        return line
    head, tail = max_chars * 2 // 3, max_chars // 4
    return f"{line[:head]} … [{len(line) - head - tail} chars elided] … {line[-tail:]}"


def build_bundle(
    job: Job, attr: Attribution, sections: list[Section], cfg: Config, plan: Plan
) -> EvidenceBundle:
    """Denoise, window and budget the blamed section into a bundle.

    Deterministic and offline: no model is called here. Only the blamed phase's
    lines are considered, which is what keeps fetch/prepare noise out of the
    evidence for a plain script failure.

    Args:
        job: The failed job.
        attr: The classifier's verdict.
        sections: The job's sections, phases already assigned.
        cfg: Config supplying the denoise, extraction and budget knobs.
        plan: The run's compiled matchers, `matchers.exclude` already applied.

    Returns:
        The bundle the report step consumes.
    """
    raw = evidence_lines(sections, attr.phase)
    clean = denoise(raw, cfg.denoise)
    blamed_budget = int(cfg.llm.max_input_tokens * EXCERPT_SHARE)
    # Budget the *selection* by matcher rank first; `fit` is the last resort
    # that cuts inside whatever survives.
    windows = run(plan, clean)
    # Matchers ran on whole lines; the excerpt shows over-long ones cut (same indices, so windows still line up).
    # An over-long line is redacted before the cut: a secret split by the cut no longer matches its rule (invariant #5).
    limit = cfg.extraction.max_line_chars
    shown = [
        cut_line(redact_text(line, cfg.redaction) if limit and len(line) > limit else line, limit)
        for line in clean
    ]
    excerpt = select(shown, windows, cfg.extraction.tail_lines, blamed_budget)
    evidence = fit(excerpt, blamed_budget)
    used = fired(plan, windows, evidence)
    log.debug(
        f"blamed phase {attr.phase}: denoise {len(raw)}->{len(clean)}, extract ->{len(excerpt.lines)}, fit ->{len(evidence.lines)} lines (truncated={evidence.truncated})",
    )
    log.info(
        f"job {job.name}: evidence kept {len(evidence.lines)} of {len(raw)} lines, {len(used)} matcher output(s) fired"
    )

    secondary = [f"{phase}: warnings present (non-causal)" for phase in attr.secondary_phases]
    metadata = {
        "job": job.name,
        "stage": job.stage,
        "status": job.status,
        "failure_reason": str(job.failure_reason),
        "raw_failure_reason": job.raw_failure_reason,
        "duration": job.duration,
        "allow_failure": job.allow_failure,
        "needs": job.needs,
        "web_url": job.web_url,
        "rule_id": attr.rule_id,
        "confidence": attr.confidence,
        "terminal_evidence": attr.terminal_evidence,
    }
    descriptions = "".join(m.description or "" for m in used)
    token_estimate = estimate_tokens(
        "\n".join(evidence.lines) + "\n".join(secondary) + str(metadata) + descriptions
    )
    return EvidenceBundle(
        attr.phase, evidence.lines, secondary, metadata, token_estimate, evidence.truncated, used
    )
