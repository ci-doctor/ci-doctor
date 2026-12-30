"""The look of the terminal UI: marks, glyphs and colours, and the prompts' style.

Change how the UI looks here; `frame` and `prompts` only ask for a mark or the style.
"""

import sys
from enum import Enum
from typing import Any, TextIO

from ci_doctor.cli._console.terminal import no_color


class Mark(Enum):
    """What a line of the frame is: its glyph and colour say it at a glance.

    Each value is (unicode glyph, ASCII glyph, rich style).
    """

    OPEN = ("┌", "+", "dim")
    RAIL = ("│", "|", "dim")
    CLOSE = ("└", "+", "dim")
    ASK = ("◆", "*", "cyan")
    DONE = ("◇", "+", "green")
    WARN = ("▲", "!", "yellow")
    CANCEL = ("■", "-", "red")
    ERROR = ("■", "x", "red")
    MINOR = ("·", "-", "dim")


_POINTER = ("›", ">")
_TICKS = (("●", "○"), ("[x]", "[ ]"))
_SPINNER = ("◒◐◓◑", "|/-\\")


def unicode(stream: TextIO | None = None) -> bool:
    """Whether `stream`, or else stdout, can print the box glyphs: its encoding is UTF-8."""
    return ((stream or sys.stdout).encoding or "").lower().startswith("utf")


def glyph(mark: Mark, stream: TextIO | None = None) -> str:
    """The mark's glyph, ASCII when `stream`, or else stdout, isn't UTF-8."""
    return mark.value[0] if unicode(stream) else mark.value[1]


def colour(mark: Mark) -> str:
    """The mark's rich style."""
    return mark.value[2]


def pointer() -> str:
    """The cursor in a list of choices."""
    return _POINTER[0] if unicode() else _POINTER[1]


def ticks() -> tuple[str, str]:
    """A ticked and an unticked row in a list of checkboxes."""
    return _TICKS[0] if unicode() else _TICKS[1]


def spinner_frames() -> str:
    """The spinner's frames, one character each; it spins on stderr."""
    return _SPINNER[0] if unicode(sys.stderr) else _SPINNER[1]


def prompt_style() -> dict[str, Any]:
    """Keyword arguments that give a questionary prompt our look; monochrome under `--no-color`.

    Returns:
        `style`, plus `color_depth` when colour is off.
    """
    from prompt_toolkit.output import ColorDepth
    from questionary import Style

    style = Style(
        [
            ("qmark", "fg:ansicyan bold"),
            ("question", "bold"),
            ("pointer", "fg:ansicyan bold"),
            ("highlighted", "fg:ansicyan"),
            ("selected", "fg:ansigreen"),
            ("answer", "fg:ansigreen"),
            ("instruction", "fg:ansibrightblack"),
        ]
    )
    return {"style": style, "color_depth": ColorDepth.MONOCHROME} if no_color() else {"style": style}
