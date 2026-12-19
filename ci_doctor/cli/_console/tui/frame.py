"""What is drawn between questions: the rail on the left, and one marked line per step.

Output only, through the rich console, so `--no-color` holds. A question collapses into
a `step` once answered (see `prompts`).
"""

from collections.abc import Generator
from contextlib import contextmanager
from itertools import cycle

from rich.live import Live
from rich.text import Text

from ci_doctor.cli._console.terminal import console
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
def spinner(text: str) -> Generator[None]:
    """A spinning mark while the body runs; it leaves no line, so print the settled step after.

    Args:
        text: What is happening, e.g. "Writing".
    """
    frames = cycle(spinner_frames())

    def render() -> Text:
        return Text.assemble((next(frames), colour(Mark.ASK)), "  ", text)

    with Live(get_renderable=render, console=console(), refresh_per_second=8, transient=True):
        yield


def _mark(mark: Mark) -> Text:
    return Text(glyph(mark), colour(mark))


def _line(mark: Mark, text: Text) -> None:
    console(soft_wrap=True).print(Text.assemble(_mark(mark), "  ", text))
