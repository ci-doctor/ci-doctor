"""Log lines on stderr: `ERROR  text` for a script or a CI job, our marks for a person."""

import logging
import os
import sys
from enum import StrEnum

from rich.logging import RichHandler
from rich.text import Text
from typing_extensions import override

from ci_doctor.cli._console.terminal import LOG_CONSOLE, watched
from ci_doctor.cli._console.tui.theme import Mark, colour, glyph


class LogLevel(StrEnum):
    """What `--log-level` accepts."""

    DEBUG = "debug"
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class _LogHandler(RichHandler):
    """Rich's log lines without its table, which folds a long command or address in the middle."""

    #: Marks in place of level names; the names stay under `debug`, where the level matters.
    marks = False

    @override
    def emit(self, record: logging.LogRecord) -> None:
        """Print the level, then the message with its own line breaks only."""
        try:
            line = self._mark(record.levelno) if self.marks else self.get_level_text(record).append(" ")
            text = self.format(record).replace("\n", "\n" + " " * len(line.plain))
            line.append(text, "dim" if self.marks and record.levelno < logging.WARNING else None)
            self.console.print(line, soft_wrap=True)
        except Exception:  # noqa: BLE001 - logging's own rule: a log line never breaks the program
            self.handleError(record)

    @staticmethod
    def _mark(level: int) -> Text:
        mark = Mark.MINOR
        if level >= logging.ERROR:
            mark = Mark.ERROR
        elif level >= logging.WARNING:
            mark = Mark.WARN
        return Text.assemble((glyph(mark, sys.stderr), colour(mark)), "  ")


def configure_logging(level: str | None, *, colour: bool = True) -> None:
    """Set ci_doctor's log level: `--log-level`, else `CI_DOCTOR_LOG_LEVEL`, else info.

    Args:
        level: The `--log-level` value, or None when it wasn't passed.
        colour: Colour the level names; off for `--plain` and `--no-color`.
    """
    handler = _LogHandler(console=LOG_CONSOLE)
    logging.basicConfig(level=logging.INFO, format="%(message)s", force=True, handlers=[handler])
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one INFO line per registry file fetched
    logging.getLogger("httpx2").setLevel(logging.WARNING)  # the model SDKs': the address can hold a password
    logging.getLogger("urllib3").setLevel(logging.WARNING)  # one INFO line per git redirect
    LOG_CONSOLE.no_color = not colour or "NO_COLOR" in os.environ
    name = (level or os.environ.get("CI_DOCTOR_LOG_LEVEL") or "info").upper()
    number = logging.getLevelNamesMapping().get(name)
    unknown = number is None
    number = logging.INFO if number is None else number
    logging.getLogger("ci_doctor").setLevel(number)
    handler.marks = watched(sys.stderr) and number > logging.DEBUG
    if unknown:
        logging.getLogger("ci_doctor.cli").warning(
            f"CI_DOCTOR_LOG_LEVEL={name.lower()} isn't a log level, so info is used. "
            "Use debug, info, warning or error."
        )
