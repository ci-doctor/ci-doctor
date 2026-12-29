"""The terminal UI: framed, inline questions a command asks a person.

Three layers, each importing only the ones before it:

- `theme`: the look (marks, glyphs, colours, the prompts' style);
- `frame`: what is drawn between questions (intro, step, note, outro, spinner);
- `prompts`: the questions, each collapsing into a `step` once answered.

Generic only: no command's flow lives here. A command builds its flow from these
pieces in its own private members (`agent install` is the example).
"""

from ci_doctor.cli._console.tui.frame import gap, intro, note, outro, spinner, step
from ci_doctor.cli._console.tui.prompts import (
    Cancelled,
    Option,
    interactive,
    pick_many,
    pick_one,
    text,
    yes_no,
)
from ci_doctor.cli._console.tui.theme import Mark

__all__ = [
    "Cancelled",
    "Mark",
    "Option",
    "gap",
    "interactive",
    "intro",
    "note",
    "outro",
    "pick_many",
    "pick_one",
    "spinner",
    "step",
    "text",
    "yes_no",
]
