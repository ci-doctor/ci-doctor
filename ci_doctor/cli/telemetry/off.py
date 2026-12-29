"""`ci-doctor telemetry off`."""

from typing_extensions import override

from ci_doctor.cli._console.output.message import done
from ci_doctor.cli._lib.command import Command
from ci_doctor.cli._lib.context import files
from ci_doctor.service.telemetry import save


class OffCommand(Command):
    """Stop sending anonymous usage events. Written to `--write-to`'s file, it holds for everyone using it.

    In your user config, the default, it also deletes your random ID.
    A repo's `.ci-doctor.yml` can say no for everyone who works on it, but never yes.
    """

    name = "off"
    examples = (
        "ci-doctor telemetry off",
        "ci-doctor --write-to .ci-doctor.yml telemetry off   # for everyone working on this repo",
    )

    @override
    def run(self) -> None:
        path = save(False, files())
        done(f"Telemetry off, saved in {path}. Restart your agents to apply it.")
