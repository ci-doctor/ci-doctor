"""`ci-doctor mcp`: serve ci-doctor to a coding agent. Connecting agents to it is `ci-doctor agent`."""

import logging
import os
import signal
import sys
from pathlib import Path
from typing import Annotated

import typer
from typing_extensions import override

from ci_doctor.cli._lib.command import Command
from ci_doctor.cli._lib.context import files
from ci_doctor.config.files import ConfigFiles
from ci_doctor.config.loader import REPO_CONFIG
from ci_doctor.errors import SetupError
from ci_doctor.service.telemetry import decision, install_id
from ci_doctor.telemetry.client import instrument

log = logging.getLogger("ci_doctor.cli")

PROJECT_HELP = "The project to serve. Default: the current directory, where most agents start the server."


class McpCommand(Command):
    """Serve ci-doctor to a coding agent over MCP, on stdio.

    The agent is the model: it gets each failed job's evidence and explains it, and
    can pick matchers for the project. Matcher edits go to `./.ci-doctor.yml` unless
    `--write-to` names another file. To add it to an agent's config, run
    `ci-doctor agent install`.
    """

    name = "mcp"
    examples = (
        "ci-doctor mcp   # what agents run",
        "ci-doctor mcp --project ~/src/app",
    )

    @override
    def run(
        self, project: Annotated[Path | None, typer.Option("--project", help=PROJECT_HELP)] = None
    ) -> None:
        from ci_doctor.agent.server import build  # the SDK is only worth importing for this command

        if sys.stdin is not None and sys.stdin.isatty():  # typed by a person, who would see nothing
            log.info(
                "Waiting for a coding agent: agents start this server themselves. "
                "Connect one with `ci-doctor agent install`. Ctrl-D stops it."
            )
        given = files()
        # `-f` and `--write-to` are relative to where the agent started us, so fix them first.
        read = [p.resolve() for p in given.files]
        write = given.write_to.resolve() if given.write_to else REPO_CONFIG  # REPO_CONFIG: the project's
        if project is not None:
            if not project.is_dir():
                raise SetupError(f"--project {project} isn't a folder. Pass your project's folder.")
            os.chdir(project)
        served = ConfigFiles(read, write)
        server = build(served)
        if not decision(served).on:
            server.run("stdio")
            return
        flush = instrument(server, install_id())
        # Agents stop their servers with SIGTERM; exiting through `finally` still sends what's queued.
        previous = signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
        try:
            server.run("stdio")
        finally:
            signal.signal(signal.SIGTERM, previous)
            flush()
