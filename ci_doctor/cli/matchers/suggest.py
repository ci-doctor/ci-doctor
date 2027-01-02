"""`ci-doctor matchers suggest`."""

from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

import typer
from typing_extensions import override

from ci_doctor.cli._console.output.json_output import JsonFlag, emit
from ci_doctor.cli._console.output.message import say, warn
from ci_doctor.cli._console.output.table import Row, table
from ci_doctor.cli._console.tui import spinner
from ci_doctor.cli._lib.command import Command
from ci_doctor.cli._lib.context import editable
from ci_doctor.matchers.detect import share
from ci_doctor.service.matchers import suggest


class SuggestCommand(Command):
    """Suggest the matcher bundles a repo needs, judged by its files. Writes nothing."""

    name = "suggest"
    examples = (
        "ci-doctor matchers suggest",
        "ci-doctor matchers suggest ../other-repo --json",
    )

    @dataclass(frozen=True)
    class _Suggestion(Row):
        bundle: str
        why: str

        def line(self) -> str:
            return f"{self.bundle}  {self.why}"

    @override
    def run(
        self,
        root: Annotated[Path, typer.Argument(help="The repo to look at.")] = Path("."),
        json_output: JsonFlag = False,
    ) -> None:
        with spinner("Looking at this repo's files"):
            found = suggest(editable().matchers, root)
        if json_output:
            emit(found)
            return
        if not found:
            warn(
                f"no suggestions: no registry has a rule that matches the files in {root.resolve()}. "
                "Find matchers with `ci-doctor matchers search <word>`."
            )
            return
        say(f"This repo: {share(found)}", "bold")
        table(self._Suggestion, [self._Suggestion(s.bundle, s.why) for s in found])
        say("To run only these (replaces the default official/all):", "bold")
        say(f"  ci-doctor matchers add {' '.join(s.bundle for s in found)}")
