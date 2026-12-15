"""`ci-doctor matchers remove`."""

from typing import Annotated

import typer
from typing_extensions import override

from ci_doctor.analytics import get_client
from ci_doctor.cli._console.output.message import done
from ci_doctor.cli._lib.command import Command
from ci_doctor.cli._lib.context import files
from ci_doctor.service.matchers import remove


class RemoveCommand(Command):
    """Remove matchers or bundles from `matchers.include`."""

    name = "remove"
    examples = ("ci-doctor matchers remove official/ruff",)

    @override
    def run(
        self,
        refs: Annotated[
            list[str], typer.Argument(metavar="ALIAS/NAME...", help="Entries to drop from include.")
        ],
    ) -> None:
        removed = list(remove(files(), refs))
        for ref in removed:
            done(f"removed {ref}")
        client = get_client()
        if client and removed:
            client.capture("matchers_removed", properties={"removed_count": len(removed)})
