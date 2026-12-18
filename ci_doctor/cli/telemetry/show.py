"""`ci-doctor telemetry show`."""

import json

from typing_extensions import override

from ci_doctor.cli._console.output.pager import page
from ci_doctor.cli._lib.command import Command
from ci_doctor.telemetry.events import examples


class ShowCommand(Command):
    """Print an example of each event ci-doctor sends with your consent, as it would leave.

    PostHog's own MCP events carry the tool's name, the call's duration and outcome, and
    your coding agent's name, version and model, but no arguments and no results.
    """

    name = "show"
    examples = ("ci-doctor telemetry show",)

    @override
    def run(self) -> None:
        page(json.dumps(examples(), indent=2), "json", force=False)
