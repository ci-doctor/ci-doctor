"""Whether telemetry is on: one pure decision over every place that can answer (invariant #13).

A repo's `.ci-doctor.yml` is shared, so it may say no for everyone but never yes for
anyone: only a person's own config or environment can consent.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum

from ci_doctor.telemetry.events import CONTRACT

#: What a person reads before answering; the question itself defaults to no.
EXPLAINED = f"""\
ci-doctor can send anonymous usage events, to learn which failures it misses.
  Sent: which tools and matchers ran, how much evidence your agent got, timings, your
  coding agent with its version and model, and the ci-doctor, Python and OS names.
  Never sent: logs, code, file or repo names, IDs, or anything about you.
  Change it any time: `ci-doctor telemetry off`. Event list {CONTRACT}: https://docs.cidoc.dev/reference/telemetry/"""
QUESTION = "Send anonymous usage events?"


class State(StrEnum):
    """Off, on, or printing what it would send."""

    OFF = "off"
    ON = "on"
    LOG = "log"


@dataclass(frozen=True)
class Answer:
    """What one config layer says.

    Attributes:
        source: Where it was said, for `telemetry status`.
        enabled: Yes, no, or unset.
        contract: The event list a yes was given for.
        log: Print events instead of sending them.
        personal: Whether a yes here counts: the person's own config or environment.
    """

    source: str
    enabled: bool | None = None
    contract: int = 1
    log: bool = False
    personal: bool = False


@dataclass(frozen=True)
class Decision:
    """The answer, and why.

    Attributes:
        state: Off, on or log.
        reason: What decided it, in words.
        ask: Whether a person may be asked now: nobody said no, and no yes counts.
    """

    state: State
    reason: str
    ask: bool = False


def decide(answers: Sequence[Answer], environ: Mapping[str, str]) -> Decision:
    """Decide; the first rule that applies wins, and every no beats every yes.

    Args:
        answers: Every layer that can answer, flags included.
        environ: The environment, for `DO_NOT_TRACK` and `CI`.

    Returns:
        The decision.
    """
    if environ.get("DO_NOT_TRACK", "").strip().lower() not in ("", "0", "false"):
        return Decision(State.OFF, "DO_NOT_TRACK is set")
    if environ.get("CI"):
        return Decision(State.OFF, "CI is set: a pipeline never sends telemetry")
    if no := next((a for a in answers if a.enabled is False), None):
        return Decision(State.OFF, f"turned off by {no.source}")
    if logged := next((a for a in answers if a.log), None):
        return Decision(State.LOG, f"telemetry.log is true in {logged.source}: events are printed, not sent")
    return _consent(answers)


def _consent(answers: Sequence[Answer]) -> Decision:
    """On only for a personal yes to this event list; anything else may be asked."""
    yes = next((a for a in answers if a.enabled and a.personal), None)
    if yes is None:
        shared = next((a for a in answers if a.enabled), None)
        reason = f"{shared.source} says yes, but only you can" if shared else "never asked"
        return Decision(State.OFF, reason, ask=True)
    if yes.contract < CONTRACT:
        reason = f"your yes in {yes.source} was for event list {yes.contract}; it is now {CONTRACT}"
        return Decision(State.OFF, reason, ask=True)
    return Decision(State.ON, f"you said yes in {yes.source}")
