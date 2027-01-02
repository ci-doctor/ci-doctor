"""`ci-doctor cache pull`."""

from typing import Annotated

import typer
from pydantic import ValidationError
from typing_extensions import override

from ci_doctor.cli._console.output.message import done
from ci_doctor.cli._console.tui import spinner
from ci_doctor.cli._lib.command import Command
from ci_doctor.cli._lib.context import editable
from ci_doctor.config.explain import explain
from ci_doctor.config.schemas.matchers import MatchersConfig
from ci_doctor.errors import SetupError
from ci_doctor.matchers.registry.cache import root_for
from ci_doctor.matchers.registry.resolve import load


class PullCommand(Command):
    """Fetch matchers into the cache without analysing: warm a CI cache step, or go offline."""

    name = "pull"
    examples = (
        "ci-doctor cache pull   # everything in matchers.include",
        "ci-doctor cache pull official/all   # ahead of an offline run",
    )

    @override
    def run(
        self,
        refs: Annotated[
            list[str] | None,
            typer.Argument(metavar="[ALIAS/NAME...]", help="What to fetch; matchers.include when omitted."),
        ] = None,
    ) -> None:
        cfg = editable().matchers
        if not cfg.cache:
            raise SetupError(
                "the cache is off, so there is nothing to pull into. Set `matchers.cache` to true."
            )
        # Validated as config, so a bare name gets the same hint `include` does; `exclude` is the run's, not this.
        try:
            wanted = MatchersConfig.model_validate(
                cfg.model_dump() | {"include": refs or cfg.include, "exclude": []}
            )
        except ValidationError as err:
            raise SetupError(explain(err)) from None
        with spinner("Fetching matchers"):
            specs = load(wanted)
        registries = len({spec.id.split("/", 1)[0] for spec in specs})
        done(
            f"cached {len(specs)} matchers from {registries} registr{'y' if registries == 1 else 'ies'} in {root_for(cfg)}"
        )
