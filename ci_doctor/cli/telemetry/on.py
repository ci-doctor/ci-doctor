"""`ci-doctor telemetry on`, and the same question asked once after another command."""

import logging
from collections.abc import Generator
from contextlib import contextmanager
from contextvars import ContextVar

from typing_extensions import override

from ci_doctor.cli._console.output.message import done, say, warn
from ci_doctor.cli._console.tui import Mark, interactive, note, step, yes_no
from ci_doctor.cli._lib.command import Command
from ci_doctor.cli._lib.context import files
from ci_doctor.config.files import ConfigFiles
from ci_doctor.errors import SetupError
from ci_doctor.service.telemetry import decision, save

log = logging.getLogger(__name__)

#: What a person reads before answering; the question itself defaults to no.
EXPLAINED = """\
ci-doctor's MCP server can send anonymous usage events, to learn how agents use it.
  Sent: which tool ran, how long it took and whether it failed, your coding agent's name,
  version and model, and the ci-doctor, Python and OS versions. For each failed job
  analyzed: its CI system, the failure's category, which official matchers recognised it
  and their version, and the excerpt's size.
  A random ID, not derived from you or your machine, lets us count users; it links events
  from the same install. `ci-doctor telemetry off` deletes it.
  Never sent: arguments, results, logs, code, file or repo names, or anything about you.
  Change it any time: `ci-doctor telemetry off`. Every field: `ci-doctor telemetry schema`."""

#: The same, in three lines, for the question asked inside another command's frame.
IN_SHORT = """\
ci-doctor's MCP server can send anonymous usage events: which tools ran, how long, your agent and model, and each failed job's category, official matchers and evidence size.
A random ID, not derived from you or your machine, lets us count users; it links events from the same install.
Never sent: logs, code, arguments, file or repo names, or anything about you. Every field: `ci-doctor telemetry schema`."""

OVERRIDDEN = "It stays off here: DO_NOT_TRACK, CI or a config file says no."

# Settled once the question is asked or skipped in this command run; `once` scopes it to the run.
_SETTLED: ContextVar[bool] = ContextVar("ci_doctor_consent_settled", default=False)


class OnCommand(Command):
    """Send anonymous usage events from the MCP server: which tools ran and how long; never logs or code.

    Running it is your yes, saved in your user config, the only file where a yes counts.
    `ci-doctor telemetry off` takes it back.
    """

    name = "on"
    examples = ("ci-doctor telemetry on",)

    @override
    def run(self) -> None:
        say(EXPLAINED)
        path = save(True, ConfigFiles([]))
        done(f"Telemetry on, saved in {path}. Restart your agents to apply it.")
        try:
            on = decision(files()).on
        except SetupError as err:  # the yes is saved all the same
            warn(f"Nothing is sent here until this is fixed: {err}")
            return
        if not on:
            warn(OVERRIDDEN)


@contextmanager
def once() -> Generator[None]:
    """One command run: inside it, the question is asked or skipped at most once."""
    token = _SETTLED.set(False)
    try:
        yield
    finally:
        _SETTLED.reset(token)


def skip() -> None:
    """Don't ask in this run: the person just left one of the command's questions."""
    _SETTLED.set(True)


def offer() -> None:
    """Ask once, if nobody has answered (invariant #13).

    A framed command calls it before its closing line; every command runs it after, where it
    does nothing once settled. Never raises, so it never changes the exit code; Ctrl-C writes nothing.
    """
    if _SETTLED.get():
        return
    _SETTLED.set(True)
    try:
        if interactive() and decision(files()).ask:
            note(IN_SHORT)
            yes = yes_no("Send anonymous usage events?", default=False)
            restart = " Restart your agents to apply it." if yes else ""
            note(f"Saved in {save(yes, ConfigFiles([]))}.{restart}")
            if yes and not decision(files()).on:
                step(OVERRIDDEN, mark=Mark.WARN)
    except KeyboardInterrupt:
        pass
    except Exception as err:  # noqa: BLE001 - telemetry never changes a command's outcome
        log.debug(f"telemetry question skipped: {err}")
