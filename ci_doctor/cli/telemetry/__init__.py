"""`ci-doctor telemetry …`: whether anonymous usage events are sent (invariant #13)."""

from collections.abc import Sequence

import typer

from ci_doctor.cli._lib.command import Command, register
from ci_doctor.cli.telemetry.off import OffCommand
from ci_doctor.cli.telemetry.on import OnCommand
from ci_doctor.cli.telemetry.schema import SchemaCommand

COMMANDS: Sequence[Command] = [OnCommand(), OffCommand(), SchemaCommand()]

app = typer.Typer(
    no_args_is_help=True,
    help="Anonymous usage events from the MCP server: off until you say yes, never logs, code or names.",
)
register(app, COMMANDS)
