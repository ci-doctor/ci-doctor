"""`ci-doctor telemetry schema`."""

import json

from typing_extensions import override

from ci_doctor.cli._console.output.pager import page
from ci_doctor.cli._lib.command import Command
from ci_doctor.telemetry.events import schema


class SchemaCommand(Command):
    """Print the full event list as JSON Schema: every event, every field, and PostHog's fields we keep."""

    name = "schema"
    examples = ("ci-doctor telemetry schema > telemetry.schema.json",)

    @override
    def run(self) -> None:
        page(json.dumps(schema(), indent=2), "json", force=False)
