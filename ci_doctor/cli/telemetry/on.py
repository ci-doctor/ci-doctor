"""`ci-doctor telemetry on`, and the same question asked once after another command."""

import logging

from typing_extensions import override

from ci_doctor.cli._console.output.message import done, say
from ci_doctor.cli._console.tui import Cancelled, interactive, yes_no
from ci_doctor.cli._lib.command import Command, succeeded
from ci_doctor.cli._lib.context import files, no_telemetry
from ci_doctor.config.files import ConfigFiles
from ci_doctor.service.telemetry import decision, save
from ci_doctor.telemetry.consent import EXPLAINED, QUESTION, State

log = logging.getLogger(__name__)


class OnCommand(Command):
    """Send anonymous usage events: which tools and matchers ran, sizes and timings; never logs or code.

    Running it is your yes to the event list it prints. It is saved in your user config,
    the only file where a yes counts; `ci-doctor telemetry off` takes it back.
    """

    name = "on"
    examples = (
        "ci-doctor telemetry show   # first, to see what is sent",
        "ci-doctor telemetry on",
    )

    @override
    def run(self) -> None:
        say(EXPLAINED)
        self.apply(True)

    @staticmethod
    def ask() -> bool:
        """Explain, then ask; Enter is no. Writes nothing.

        Returns:
            The answer.

        Raises:
            Cancelled: On Ctrl-C or end of input.
        """
        say(EXPLAINED)
        return yes_no(QUESTION, default=False)

    @staticmethod
    def apply(yes: bool) -> None:
        """Save the answer in the user config, and say whether it holds here.

        Args:
            yes: The answer.
        """
        path = save(yes, ConfigFiles([]))
        done(f"Telemetry {'on' if yes else 'off'}, saved in {path}. Restart your agents to apply it.")
        verdict = decision(files(), flag_off=no_telemetry())
        if yes and verdict.state is not State.ON:
            say(f"It stays off here: {verdict.reason}.", "yellow")


def offer() -> None:
    """After a command a person ran, ask once if nobody has answered (invariant #13).

    Never raises, so it never changes the command's exit code; Ctrl-C writes nothing.
    """
    if not (succeeded() and interactive()):
        return
    try:
        if decision(files(), flag_off=no_telemetry()).ask:
            say("")
            OnCommand.apply(OnCommand.ask())
    except Cancelled:
        say("Not answered; nothing written.", "dim")
    except Exception as err:  # noqa: BLE001 - telemetry never changes a command's outcome
        log.debug(f"telemetry question skipped: {err}")
