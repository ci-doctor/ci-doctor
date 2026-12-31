"""The global `--plain` (implies `--no-color`) and `--no-color`, and the consoles to print on."""

from collections.abc import Callable
from contextvars import ContextVar
from typing import TextIO

from rich.console import Console
from rich.style import Style
from rich.theme import Theme

from ci_doctor.lib.environ import switched_on

# Ours, not click's context: typer 0.26+ runs on its own copy of click (see cli/_lib/context.py).
_PLAIN: ContextVar[bool] = ContextVar("ci_doctor_plain", default=False)
_NO_COLOR: ContextVar[bool] = ContextVar("ci_doctor_no_color", default=False)

_LEVEL_COLORS = Theme(
    {
        "logging.level.debug": Style(color="blue"),
        "logging.level.info": Style(color="green"),
        "logging.level.warning": Style(color="yellow"),
        "logging.level.error": Style(color="red"),
        "logging.level.critical": Style(color="red", bold=True),
    }
)
# stderr: stdout carries the report or JSON meant to be piped.
LOG_CONSOLE = Console(theme=_LEVEL_COLORS, stderr=True)


def use(*, plain: bool, no_color: bool) -> Callable[[], None]:
    """Record the global `--plain` and `--no-color` for one invocation; the root callback calls it.

    Args:
        plain: `--plain`, which implies `no_color`.
        no_color: `--no-color`.

    Returns:
        What undoes it, for when the invocation ends.
    """
    tokens = _PLAIN.set(plain), _NO_COLOR.set(no_color or plain)

    def undo() -> None:
        _PLAIN.reset(tokens[0])
        _NO_COLOR.reset(tokens[1])

    return undo


def plain() -> bool:
    """Whether `--plain` was passed.

    Returns:
        True for bare-text output.
    """
    return _PLAIN.get()


def no_color() -> bool:
    """Whether colour is off (`--no-color` or `--plain`).

    Returns:
        True for uncoloured output.
    """
    return _NO_COLOR.get()


def watched(stream: TextIO | None) -> bool:
    """Whether a person is looking at `stream`: a terminal, not `--plain`, not a CI job's log.

    Our marks and the spinner are for them; a pipe or a CI log gets the bare lines.

    Args:
        stream: `sys.stdout` or `sys.stderr`; Python makes it None when the process started with it closed.
    """
    return stream is not None and stream.isatty() and not plain() and not switched_on("CI")


def console(*, soft_wrap: bool = False) -> Console:
    """A stdout console honouring `--no-color`. No highlighting: it colours data at random.

    Args:
        soft_wrap: Never fold long lines (the config's regexes).

    Returns:
        The console.
    """
    return Console(highlight=False, no_color=no_color(), soft_wrap=soft_wrap)
