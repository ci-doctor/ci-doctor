"""`ci-doctor init`: one guided setup, made of the commands that do each part."""

from pathlib import Path

from typing_extensions import override

from ci_doctor.cli._console.output.message import done, say
from ci_doctor.cli._console.tui import Cancelled, Option, interactive, pick_one
from ci_doctor.cli._lib.command import Command
from ci_doctor.cli._lib.context import editable, files
from ci_doctor.cli.agent.install import InstallCommand
from ci_doctor.config.files import ConfigFiles
from ci_doctor.config.loader import REPO_CONFIG
from ci_doctor.errors import SetupError
from ci_doctor.service.matchers import add, suggest
from ci_doctor.service.setup import token_status

DEFAULT_INCLUDE = ["official/all"]
KEPT = "Matchers: every official matcher runs (official/all)."
SCRIPTED = (
    "init asks questions, so it needs a terminal. From a script, run the steps it would: "
    "`ci-doctor agent install --target ...`, `ci-doctor matchers suggest`, "
    "`ci-doctor matchers add ...`, `ci-doctor telemetry on|off`."
)


class InitCommand(Command):
    """Set up ci-doctor here: connect your coding agents, check the CI token, and pick matchers.

    Asks before each change. Matchers picked here go in `./.ci-doctor.yml` unless
    `--write-to` names another file. Every step is also its own command, for scripts:
    `agent install`, `matchers suggest` and `matchers add`. In a terminal only.
    """

    name = "init"
    examples = ("ci-doctor init",)

    @override
    def run(self) -> None:
        if not interactive():
            raise SetupError(SCRIPTED)
        InstallCommand().ask()
        cfg = editable()
        if status := token_status(cfg):
            say(f"CI: {cfg.ci}. {status}", "green" if status.endswith("set.") else "yellow")
        try:
            self._matchers()
        except Cancelled:
            say("Cancelled; matchers unchanged.")

    @staticmethod
    def _matchers() -> None:
        """Keep every official matcher, or run only the bundles this repo's files call for."""
        cfg = editable().matchers
        if cfg.include != DEFAULT_INCLUDE:
            say(f"Matchers: keeping your include list ({', '.join(cfg.include) or 'empty'}).")
            return
        found = suggest(cfg, Path())
        bundles = [s.bundle for s in found]
        if not bundles:
            say(KEPT)
            return
        options = [
            Option(False, "Every official matcher", "the default, official/all"),
            Option(True, "Only the bundles for this repo", ", ".join(bundles)),
        ]
        if not pick_one("Which matchers should run?", options):
            say(KEPT)
            return
        # The bundles fit this repo, so they go in its file, not the user config CLI edits default to.
        repo = ConfigFiles(files().files, files().write_to or REPO_CONFIG)
        result = add(repo, bundles)
        done(f"Matchers: only {', '.join(result.added)} run, saved in {repo.target()}.")
