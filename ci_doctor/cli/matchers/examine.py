"""`ci-doctor matchers examine`."""

from pathlib import Path
from typing import Annotated

import typer
from typing_extensions import override

from ci_doctor.cli._console.output.message import say, warn
from ci_doctor.cli._console.tui import spinner
from ci_doctor.cli._lib.command import Command
from ci_doctor.cli._lib.context import editable
from ci_doctor.engine import Spec
from ci_doctor.errors import SetupError
from ci_doctor.lib.files import ENCODING
from ci_doctor.matchers.examine import examine
from ci_doctor.matchers.logs import Framing, framing_of
from ci_doctor.matchers.registry.cache import Cache
from ci_doctor.matchers.registry.resolve import Resolved, check_ref, fetch_matcher, session
from ci_doctor.matchers.validate import load_matcher


class ExamineCommand(Command):
    """Run one matcher over one log and show what each output selects, exactly as verify would."""

    name = "examine"
    examples = (
        "ci-doctor matchers examine matchers/python/pytest/matcher.yaml failing.github.log",
        "ci-doctor matchers examine official/pytest job.log --framing gitlab",
    )

    @override
    def run(
        self,
        matcher: Annotated[str, typer.Argument(help="A matcher.yaml file, or `<registry>/<name>`.")],
        log: Annotated[
            Path, typer.Argument(help="The log. `.github.log` / `.gitlab.log` strip that runner's framing.")
        ],
        framing: Annotated[
            Framing | None,
            typer.Option(
                "--framing", help="The runner framing to strip; overrides the log's name. Default: plain."
            ),
        ] = None,
    ) -> None:
        try:
            raw = log.read_text(encoding=ENCODING, errors="replace")
        except OSError as err:
            raise SetupError(f"{log}: can't be read: {err.strerror}.") from None
        framing = framing or framing_of(log)
        results = examine(self._load(matcher), raw, framing)
        for e in results:
            variants = f" ({', '.join(e.variants)})" if e.variants else ""
            say(f"{e.output.id}{variants} [{e.output.role}]", "bold")
            if not e.lines:
                say("  no match", "dim")
            for line in e.lines:
                say(line)
        if not any(e.lines for e in results):
            how = (
                "the log was read as plain output. For a raw CI log, add --framing github or --framing gitlab"
                if framing == "plain"
                else f"only the failed part of a {framing} log is read"
            )
            warn(f"nothing matched: {how}.")

    @staticmethod
    def _load(matcher: str) -> Spec:
        """A matcher file on disk, or one a configured registry serves.

        Args:
            matcher: A path, or `<registry>/<name>`.

        Returns:
            The loaded matcher.
        """
        path = Path(matcher)
        if path.is_file():
            return load_matcher(path)
        if (path / "matcher.yaml").is_file():
            raise SetupError(f"{matcher} is a folder. Name its file: {path / 'matcher.yaml'}.")
        if matcher.endswith((".yaml", ".yml")) or matcher.count("/") > 1:
            raise SetupError(f"There is no file {matcher}.")
        cfg = editable().matchers
        seen = Resolved(cache=Cache.open(cfg))
        with spinner("Reading the matcher registries"), session(cfg) as http:
            ref = check_ref(matcher, cfg, http, seen)
            if ref.name in seen.indexes[ref.alias].bundles:
                raise SetupError(
                    f"{matcher} is a bundle. Name one matcher; `ci-doctor matchers info {matcher}` lists them."
                )
            return fetch_matcher(ref, seen, http)
