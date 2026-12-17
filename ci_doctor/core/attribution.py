"""The blame classifier. Pure function: (Job, sections) -> Attribution.

No I/O, no network, no clock (invariant #7). This decides *where* the job failed;
the LLM never does. The precedence ladder below is first-match-wins and every rule
records a ``rule_id`` so the report can say exactly why it decided.

The load-bearing anti-noise rule: a line the *runner* marked as a warning is
non-fatal by definition (missing cache, missing artifact, failed cache extract all
warn and the job continues). A section whose only negative evidence is warning-level
cannot be selected as the blamed phase — see ``_is_warning_line`` for which prefixes
count, and ``_last_error_section`` for where it bites.
"""

import re
from dataclasses import dataclass, field

from ci_doctor.core.models import (
    SYNTHETIC_SECTIONS,
    TRAILER,
    Confidence,
    FailureReason,
    Job,
    Phase,
    Section,
    walk_sections,
)
from ci_doctor.lib.regex import pattern_set

#: "Did anything in this *section* fail?" — which *lines* are the evidence is the
#: matchers' job (registry matchers). Stays runner-level, no vendor tokens:
#: GUIDELINES §5.2 has the table, and a test pins it. One RE2 set, one pass per line.
_ERROR_RE = pattern_set([r"^##\[error\]", r"\b(?:ERROR|FATAL)\b", r"exit code \d+"])

#: How a runner marks its *own* line as a warning — not a tool printing the word.
#: Case-sensitive, and warnings only, both deliberately: GUIDELINES §7 has the two
#: bugs that wrote this line.
_WARNING_RE = re.compile(r"^(WARNING:|##\[warning\])")

#: Fallback reason when the phase was concluded from log structure rather than
#: reported by the provider. Keeps a structurally-derived verdict self-consistent.
_PHASE_REASON = {
    Phase.PROVISION: FailureReason.NO_RUNNER,
    Phase.PREPARE: FailureReason.RUNNER_SYSTEM,
    Phase.FETCH: FailureReason.MISSING_DEPENDENCY,
    Phase.SCRIPT: FailureReason.SCRIPT_FAILURE,
    Phase.POST: FailureReason.SCRIPT_FAILURE,
    Phase.UNKNOWN: FailureReason.UNKNOWN,
}

#: Rule 2 — the provider's reason is authoritative for everything but script_failure:
#: reason -> (phase, confidence, rule_id, follow_open). `follow_open` blames whatever
#: section was still running when it stopped, falling back to `phase`.
_PROVIDER_REASON: dict[FailureReason, tuple[Phase, Confidence, str, bool]] = {
    FailureReason.NO_RUNNER: (Phase.PROVISION, "high", "reason_no_runner", False),
    FailureReason.RUNNER_SYSTEM: (Phase.PREPARE, "high", "reason_runner_system", False),
    FailureReason.MISSING_DEPENDENCY: (Phase.FETCH, "high", "reason_missing_dependency", False),
    FailureReason.UNMET_PREREQUISITES: (Phase.PREPARE, "medium", "reason_unmet_prerequisites", False),
    FailureReason.CANCELLED: (Phase.UNKNOWN, "high", "reason_cancelled", True),
    FailureReason.TIMEOUT: (Phase.PROVISION, "high", "reason_timeout_open_section", True),
    FailureReason.API_FAILURE: (Phase.UNKNOWN, "medium", "reason_api_failure", False),
}


@dataclass
class Attribution:
    """The classifier's verdict on where and why a job failed.

    Attributes:
        phase: The blamed phase. Decided here and only here — never by the LLM.
        reason: The normalised failure reason backing that phase.
        confidence: "high", "medium" or "low". High means the provider told us or
            the trailer said so outright; low means we guessed from structure.
        terminal_evidence: The single most telling line, when one exists.
        rule_id: Which rung of the ladder fired, so the report can say *why* it
            decided rather than only what it decided.
        secondary_phases: Phases that emitted runner warnings but were not blamed.
            Surfaced as contributing factors — noise worth mentioning, not blaming.
    """

    phase: Phase
    reason: FailureReason
    confidence: Confidence
    terminal_evidence: str | None
    rule_id: str
    secondary_phases: list[Phase] = field(default_factory=list)


def attribute(job: Job, sections: list[Section]) -> Attribution:
    """Decide which phase a job failed in, and how far to trust it.

    A job whose log could not be read has no evidence to check the verdict against,
    so it is never better than low confidence: the provider's own reason may still
    name the phase, but nothing here confirms it.

    Args:
        job: The failed job, with its raw log attached.
        sections: The job's segmented sections, phases already assigned.

    Returns:
        The verdict, tagged with the `rule_id` that produced it.
    """
    verdict = _ladder(job, sections)
    if job.log_error is not None:
        verdict.confidence = "low"  # the ladder built this one; it is ours to cap
    return verdict


def _ladder(job: Job, sections: list[Section]) -> Attribution:
    """Walk the rules, first match wins.

    A pure function — no I/O, no network, no clock (invariant #7) — so the same
    log always yields the same verdict. The rules are a first-match-wins ladder:
    an empty log, then the provider's own reason, then `script_failure` short-
    circuiting straight to SCRIPT, then structural fallbacks for an UNKNOWN reason.

    Args:
        job: The failed job, with its raw log attached.
        sections: The job's segmented sections, phases already assigned.

    Returns:
        The verdict, tagged with the `rule_id` that produced it.
    """
    trailer = _find(sections, TRAILER)

    # Rule 1 — no / empty log => the job never really ran. A log that could not be
    # *read* is not an empty one: it says nothing, so the ladder carries on without it.
    # Nor is a cancelled job's: it was stopped (a sibling failed under fail-fast, a newer
    # commit), and Rule 2 says so; it may well have had a runner.
    if (
        job.log_error is None
        and job.failure_reason != FailureReason.CANCELLED
        and (not job.log or not job.log.strip())
    ):
        return Attribution(Phase.PROVISION, FailureReason.NO_RUNNER, "high", None, "empty_log_no_runner")

    reason = job.failure_reason

    # Rule 2 — provider failure_reason is authoritative (see _PROVIDER_REASON).
    if (rule := _PROVIDER_REASON.get(reason)) is not None:
        phase, confidence, rule_id, follow_open = rule
        if follow_open:
            phase = _open_phase(sections) or phase
        return Attribution(phase, reason, confidence, _terminal(trailer), rule_id)

    # Rule 3 — script_failure is SCRIPT, full stop. This is the rule that kills the
    # "blamed the cache" bug: the noisy fetch/prepare warnings are never consulted.
    if reason == FailureReason.SCRIPT_FAILURE:
        return Attribution(
            Phase.SCRIPT,
            reason,
            "high",
            _terminal_command(sections),
            "script_failure_is_script",
            _warning_phases(sections, Phase.SCRIPT),
        )

    # --- reason is UNKNOWN: fall back to log structure ---

    # Rule 4 — an unclosed section is where execution died (hard abort).
    open_sec = _last_open_section(sections)
    if open_sec is not None:
        return Attribution(
            open_sec.phase,
            _PHASE_REASON[open_sec.phase],
            "medium",
            _last_line(open_sec),
            "unclosed_section",
            _warning_phases(sections, open_sec.phase),
        )

    # Rule 5 — parse the terminal trailer line.
    parsed = _parse_trailer(trailer)
    if parsed is not None:
        phase, rsn, rule_id, evidence = parsed
        return Attribution(phase, rsn, "high", evidence, rule_id, _warning_phases(sections, phase))

    # Rule 6 — last section with a real (non-warning) error line.
    sec = _last_error_section(sections)
    if sec is not None:
        return Attribution(
            sec.phase,
            _PHASE_REASON[sec.phase],
            "low",
            _first_error_line(sec),
            "last_error_section",
            _warning_phases(sections, sec.phase),
        )

    return Attribution(Phase.UNKNOWN, reason or FailureReason.UNKNOWN, "low", None, "no_signal")


# --- helpers ----------------------------------------------------------------


def _find(sections: list[Section], name: str) -> Section | None:
    """Find the first section with a given name.

    Args:
        sections: Top-level sections.
        name: Section name to look for, e.g. `TRAILER`.

    Returns:
        The section, or None when absent.
    """
    return next((s for s in walk_sections(sections) if s.name == name), None)


def _last_open_section(sections: list[Section]) -> Section | None:
    """Find the last section that never saw its end marker.

    An unclosed section means execution died inside it — the strongest structural
    signal available when the provider reported no reason.

    Args:
        sections: Top-level sections.

    Returns:
        The innermost/latest unclosed real section, or None when all are closed.
    """
    result = None
    for sec in walk_sections(sections):
        if sec.name not in SYNTHETIC_SECTIONS and not sec.closed:
            result = sec
    return result


def _open_phase(sections: list[Section]) -> Phase | None:
    """Phase of whatever section was still running.

    Args:
        sections: Top-level sections.

    Returns:
        The unclosed section's phase, or None when nothing was left open. Used
        for cancellations and timeouts, where "what was it doing" is the answer.
    """
    sec = _last_open_section(sections)
    return sec.phase if sec is not None else None


def _is_warning_line(text: str) -> bool:
    """Whether a line is the runner flagging something advisory.

    Args:
        text: One log line.

    Returns:
        True for a runner's own warning prefix — not for a tool that merely
        printed the word. Shared by the two rules that care — one to refuse to
        blame such a line, one to surface its phase as a contributing factor —
        so a form that fools one cannot fool the other.
    """
    return bool(_WARNING_RE.match(text.lstrip()))


def _is_error_line(text: str) -> bool:
    """Whether a line is evidence of an actual failure.

    The load-bearing anti-noise rule: a warning-prefixed runner line is non-fatal
    by definition — a missing cache, a missing artifact and a failed cache extract
    all warn and the job carries on. Treating those as errors is exactly the
    "blamed the cache" bug.

    Args:
        text: One log line.

    Returns:
        True if the line looks fatal.
    """
    if _is_warning_line(text):
        return False  # non-fatal by definition
    return bool(_ERROR_RE(text.lstrip()))


def _last_error_section(sections: list[Section]) -> Section | None:
    """Find the last section containing a genuinely fatal line.

    Args:
        sections: Top-level sections.

    Returns:
        The section, or None when only warnings were found. A section whose sole
        negative evidence is warning-level can never be selected here.
    """
    result = None
    for sec in walk_sections(sections):
        if sec.name in SYNTHETIC_SECTIONS:
            continue
        if any(_is_error_line(line.text) for line in sec.lines):
            result = sec
    return result


def _first_error_line(sec: Section) -> str | None:
    """The earliest fatal line in a section — the cause, not its cascade.

    Args:
        sec: The blamed section.

    Returns:
        The line text, or None when the section has no fatal line.
    """
    return next((line.text for line in sec.lines if _is_error_line(line.text)), None)


def _last_line(sec: Section) -> str | None:
    """The section's last non-blank line.

    Args:
        sec: Any section.

    Returns:
        The line text, or None when the section is empty or all blank.
    """
    return next((line.text for line in reversed(sec.lines) if line.text.strip()), None)


def _terminal(trailer: Section | None) -> str | None:
    """The job's final line — usually the runner's verdict.

    Args:
        trailer: The synthetic `TRAILER` section, or None when absent.

    Returns:
        The last non-blank line, or None.
    """
    return _last_line(trailer) if trailer is not None else None


def _terminal_command(sections: list[Section]) -> str | None:
    """The last command the user's script ran before it failed.

    Args:
        sections: Top-level sections.

    Returns:
        The last `$ `-prefixed echoed command, falling back to the script
        section's last line, or None when there is no script section.
    """
    step = _find(sections, "step_script")
    if step is None:
        return None
    cmds = [line.text for line in step.lines if line.text.lstrip().startswith("$ ")]
    return cmds[-1] if cmds else _last_line(step)


def _matching_line(sec: Section, pattern: str) -> str | None:
    """First line in a section matching a pattern.

    Args:
        sec: The section to search.
        pattern: Case-insensitive regex.

    Returns:
        The matching line, falling back to the section's last line so the
        evidence field is never empty when we know the section is at fault.
    """
    rx = re.compile(pattern, re.IGNORECASE)
    hit = next((line.text for line in sec.lines if rx.search(line.text)), None)
    return hit if hit is not None else _last_line(sec)


def _parse_trailer(trailer: Section | None) -> tuple[Phase, FailureReason, str, str | None] | None:
    """Read the runner's closing verdict.

    Args:
        trailer: The synthetic `TRAILER` section, or None.

    Returns:
        A ``(phase, reason, rule_id, evidence)`` tuple, or None when the trailer
        says nothing recognisable. Exit code 137 is special-cased: SIGKILL is the
        OOM killer, so it is infrastructure rather than a script bug.
    """
    if trailer is None:
        return None
    text = "\n".join(line.text for line in trailer.lines)
    m = re.search(r"exit code (\d+)", text)
    if m:
        line = _matching_line(trailer, r"exit code")
        if int(m.group(1)) == 137:  # SIGKILL, typically the OOM killer
            return (Phase.SCRIPT, FailureReason.RUNNER_SYSTEM, "oom_137", line)
        return (Phase.SCRIPT, FailureReason.SCRIPT_FAILURE, "trailer_exit_code", line)
    if re.search(r"system failure|prepare environment", text):
        return (
            Phase.PREPARE,
            FailureReason.RUNNER_SYSTEM,
            "trailer_system_failure",
            _matching_line(trailer, r"system failure|prepare environment"),
        )
    if re.search(r"execution took longer than|timeout", text, re.IGNORECASE):
        return (
            Phase.PROVISION,
            FailureReason.TIMEOUT,
            "trailer_timeout",
            _matching_line(trailer, r"took longer|timeout"),
        )
    return None


def _warning_phases(sections: list[Section], exclude: Phase) -> list[Phase]:
    """Phases that warned but were not blamed.

    Args:
        sections: Top-level sections.
        exclude: The blamed phase, left out of the result.

    Returns:
        Distinct phases carrying warning lines, in log order. These become
        contributing factors — worth mentioning to the reader, never the verdict.
    """
    out: list[Phase] = []
    for sec in walk_sections(sections):
        if sec.name in SYNTHETIC_SECTIONS or sec.phase == exclude:
            continue
        if any(_is_warning_line(line.text) for line in sec.lines) and sec.phase not in out:
            out.append(sec.phase)
    return out
