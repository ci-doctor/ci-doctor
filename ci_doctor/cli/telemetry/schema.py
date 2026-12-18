"""`ci-doctor telemetry schema`."""

import json

from typing_extensions import override

from ci_doctor.cli._console.output.pager import page
from ci_doctor.cli._lib.command import Command
from ci_doctor.telemetry import TELEMETRY_CONTRACT_VERSION
from ci_doctor.telemetry.client import EVENTS, PROPERTIES


class SchemaCommand(Command):
    """Print every event and field that can be sent, as JSON: the list the endpoint accepts."""

    name = "schema"
    examples = ("ci-doctor telemetry schema > contract.json",)

    @override
    def run(self) -> None:
        doc = {
            "version": TELEMETRY_CONTRACT_VERSION,
            "events": sorted(EVENTS),
            "properties": sorted(PROPERTIES),
        }
        page(json.dumps(doc, indent=2), "json", force=False)
