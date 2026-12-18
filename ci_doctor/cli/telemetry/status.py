"""`ci-doctor telemetry status`."""

from typing_extensions import override

from ci_doctor.cli._console.output.message import say
from ci_doctor.cli._lib.command import Command
from ci_doctor.cli._lib.context import files, no_telemetry
from ci_doctor.service.telemetry import decision


class StatusCommand(Command):
    """Say whether anonymous usage events are sent, and what decided it."""

    name = "status"
    examples = (
        "ci-doctor telemetry status",
        "ci-doctor --no-telemetry telemetry status   # what the flag does",
    )

    @override
    def run(self) -> None:
        verdict = decision(files(), flag_off=no_telemetry())
        say(f"Telemetry is {verdict.state}: {verdict.reason}.")
        if verdict.ask:
            say(
                "See what would be sent: `ci-doctor telemetry show`. Turn it on: `ci-doctor telemetry on`.",
                "dim",
            )
