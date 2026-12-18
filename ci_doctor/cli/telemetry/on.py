"""`ci-doctor telemetry on`, and the same question asked once after another command."""

import logging

from typing_extensions import override

from ci_doctor.cli._console.output.message import done, say
from ci_doctor.cli._console.tui import Cancelled, interactive, yes_no
from ci_doctor.cli._lib.command import Command
from ci_doctor.cli._lib.context import files
from ci_doctor.config.files import ConfigFiles
from ci_doctor.service.telemetry import decision, save

log = logging.getLogger(__name__)

#: What a person reads before answering; the question itself defaults to no.
EXPLAINED = """\
ci-doctor's MCP server can send anonymous usage events, to learn how agents use it.
  Sent: which tool ran, how long it took and whether it failed, your coding agent's name,
  version and model, and the ci-doctor, Python and OS versions. For each failed job
  analyzed: its CI system, the failure's category, which official matchers recognised it,
  and the excerpt's size.
  Never sent: arguments, results, logs, code, file or repo names, or anything about you.
  Change it any time: `ci-doctor telemetry off`. Every field: `ci-doctor telemetry schema`."""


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
        _apply(True)


def offer() -> None:
    """After a command a person ran, ask once if nobody has answered (invariant #13).

    Never raises, so it never changes the command's exit code; Ctrl-C writes nothing.
    """
    try:
        if interactive() and decision(files()).ask:
            say("")
            say(EXPLAINED)
            _apply(yes_no("Send anonymous usage events?", default=False))
    except Cancelled:
        say("Not answered; nothing written.", "dim")
    except Exception as err:  # noqa: BLE001 - telemetry never changes a command's outcome
        log.debug(f"telemetry question skipped: {err}")


def _apply(yes: bool) -> None:
    """Save the answer in the user config, and say if something else keeps it off here."""
    path = save(yes, ConfigFiles([]))
    done(f"Telemetry {'on' if yes else 'off'}, saved in {path}. Restart your agents to apply it.")
    if yes and not decision(files()).on:
        say("It stays off here: DO_NOT_TRACK, CI or a config file says no.", "yellow")
