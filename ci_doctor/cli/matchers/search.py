"""`ci-doctor matchers search`."""

from dataclasses import dataclass
from typing import Annotated

import typer
from typing_extensions import override

from ci_doctor.cli._console.output.json_output import JsonFlag, emit
from ci_doctor.cli._console.output.message import warn
from ci_doctor.cli._console.output.table import Row, table
from ci_doctor.cli._console.tui import spinner
from ci_doctor.cli._lib.command import Command
from ci_doctor.cli._lib.context import editable
from ci_doctor.service.matchers import search


class SearchCommand(Command):
    """Search matcher and bundle names, descriptions and tags."""

    name = "search"
    examples = (
        "ci-doctor matchers search pytest",
        "ci-doctor matchers search lint --registry official --json",
    )

    @dataclass(frozen=True)
    class _Hit(Row):
        name: str
        kind: str
        tags: str
        description: str

        def line(self) -> str:
            tags = f" [{self.tags}]" if self.tags else ""
            return f"{self.name}  ({self.kind}){tags}  {self.description}"

    @override
    def run(
        self,
        term: Annotated[str, typer.Argument(help="Case-insensitive text to find.")],
        registry: Annotated[str | None, typer.Option("--registry", help="Search only this registry.")] = None,
        json_output: JsonFlag = False,
    ) -> None:
        with spinner("Reading the matcher registries"):
            hits = search(editable().matchers, term, registry)
        if json_output:
            emit(hits)
            return
        if not hits:
            warn(f"no matchers match {term!r}. Try a shorter word, or a language such as python.")
            return
        table(self._Hit, [self._Hit(h.name, h.kind, ", ".join(h.tags), h.description) for h in hits])
