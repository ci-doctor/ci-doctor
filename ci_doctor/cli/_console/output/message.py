"""One line of output: a mark for a person watching, `✓`/`·` lines in a pipe or a CI log, bare under `--plain`."""

import sys

import typer
from rich.text import Text

from ci_doctor.cli._console.terminal import console, plain, watched
from ci_doctor.cli._console.tui import Mark, step


def say(text: str, style: str = "", mark: Mark | None = None, bullet: str = "") -> None:
    """Print one line, styled unless `--plain`. Never read as rich markup.

    Args:
        text: The line; never read as rich markup.
        style: A rich style for the pretty output.
        mark: What the line is, shown instead of the style when a person watches.
        bullet: What stands in for the mark elsewhere.
    """
    if plain():
        typer.echo(text)
    elif mark and watched(sys.stdout):
        step(text.strip(), mark=mark)
    else:
        console(soft_wrap=watched(sys.stdout)).print(Text(bullet + text, style=style))


def done(text: str) -> None:
    """Report a change made.

    Args:
        text: What changed.
    """
    say(text, "green", Mark.DONE, "✓ ")


def skipped(text: str) -> None:
    """Report something left as it was.

    Args:
        text: What, and why.
    """
    say(text, "dim", Mark.MINOR, "· ")


def warn(text: str) -> None:
    """Point out something the person may need to act on; not a failure.

    Args:
        text: What, and what to do.
    """
    say(text, "yellow", Mark.WARN)
