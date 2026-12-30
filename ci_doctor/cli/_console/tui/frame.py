"""What is drawn between questions: the rail on the left, and one marked line per step.

Output only, through the rich console, so `--no-color` holds. A question collapses into
a `step` once answered (see `prompts`).
"""

import sys
from collections.abc import Callable, Generator
from contextlib import contextmanager
from itertools import cycle

from rich.live import Live
from rich.text import Text

from ci_doctor.cli._console.terminal import LOG_CONSOLE, console, watched
from ci_doctor.cli._console.tui.theme import Mark, colour, glyph, spinner_frames


def intro(title: str) -> None:
    """Open the frame: `┌  title`, then a rail."""
    _line(Mark.OPEN, Text(title, "bold"))
    gap()


def gap() -> None:
    """A bare rail, to space out groups of steps."""
    console(soft_wrap=True).print(_mark(Mark.RAIL))


def step(label: str, value: str = "", mark: Mark = Mark.DONE) -> None:
    """One settled line: `◇  label · value`.

    Args:
        label: What the step is, e.g. the question asked.
        value: Its answer or result; nothing after the label when empty.
        mark: DONE, or WARN, CANCEL or ASK.
    """
    text = Text(label)
    if value:
        text.append(" · ", "dim").append(value, "dim")
    _line(mark, text)


def note(text: str) -> None:
    """Dim lines on the rail, for something to read before the next question."""
    for line in text.splitlines():
        _line(Mark.RAIL, Text(line, "dim"))


def outro(text: str) -> None:
    """Close the frame: `└  text`."""
    _line(Mark.CLOSE, Text(text))


@contextmanager
def spinner(text: str) -> Generator[Callable[[str], None]]:
    """A spinning mark while the body runs. It leaves no line, so print what came of it after.

    On stderr, with the log lines above it, so stdout stays clean for a pipe. Nothing without a
    person watching.

    Args:
        text: What is happening, e.g. "Reading the registry".

    Yields:
        Call it with a new text when the work moves on.
    """
    now = text

    def tell(text: str) -> None:
        nonlocal now
        now = text

    if not watched(sys.stderr):
        yield tell
        return
    frames = cycle(spinner_frames())

    def render() -> Text:
        return Text.assemble((next(frames), colour(Mark.ASK)), "  ", now)

    # Not redirected: rich's stand-in for `sys.stderr` hides its encoding, and the log's marks turn ASCII.
    with Live(
        get_renderable=render,
        console=LOG_CONSOLE,
        refresh_per_second=8,
        transient=True,
        redirect_stdout=False,
        redirect_stderr=False,
    ):
        yield tell


def _mark(mark: Mark) -> Text:
    return Text(glyph(mark), colour(mark))


def _line(mark: Mark, text: Text) -> None:
    console(soft_wrap=True).print(Text.assemble(_mark(mark), "  ", text))
