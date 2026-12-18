"""`ci-doctor telemetry …`: whether anonymous usage events are sent (invariant #13)."""

from collections.abc import Sequence

import typer

from ci_doctor.cli._lib.command import Command, register
from ci_doctor.cli.telemetry.off import OffCommand
from ci_doctor.cli.telemetry.on import OnCommand
from ci_doctor.cli.telemetry.schema import SchemaCommand
from ci_doctor.cli.telemetry.show import ShowCommand
from ci_doctor.cli.telemetry.status import StatusCommand

COMMANDS: Sequence[Command] = [StatusCommand(), OnCommand(), OffCommand(), ShowCommand(), SchemaCommand()]

app = typer.Typer(
    no_args_is_help=True,
    help="Anonymous usage events: off until you say yes, never logs, code or names.",
)
register(app, COMMANDS)
