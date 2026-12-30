"""Asking the user: pick several, pick one, yes or no, a line of text. Inline `questionary` prompts, no full-screen UI.

questionary is imported on first use: it costs ~150ms, and most commands never ask.
Once answered, a question is erased and redrawn as one `frame.step` line. Every question
raises `KeyboardInterrupt` on Ctrl-C or end of input, like Ctrl-C between questions, so a
command catches both at once and decides what stopping means
(for an edit: nothing written, exit 0).
"""

import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, Generic, TypeVar

from ci_doctor.cli._console.terminal import plain
from ci_doctor.cli._console.tui import frame
from ci_doctor.cli._console.tui.theme import Mark, glyph, pointer, prompt_style, ticks

if TYPE_CHECKING:
    from questionary import Choice, Question

T = TypeVar("T")


@dataclass(frozen=True)
class Option(Generic[T]):
    """One choice in a list.

    Attributes:
        value: What picking it returns.
        label: Its name in the list.
        hint: A dim note after the label, e.g. "detected".
    """

    value: T
    label: str
    hint: str = ""


def interactive() -> bool:
    """Whether a person can answer: a terminal on both ends, and not `--plain` (meant for scripts)."""
    return sys.stdin.isatty() and sys.stdout.isatty() and not plain()


def pick_many(question: str, options: Sequence[Option[T]], selected: Sequence[int]) -> list[T]:
    """Let the user tick any number of options: arrows to move, space to tick, Enter to go on.

    Args:
        question: The heading above the list.
        options: The choices, in this order.
        selected: Indexes ticked to begin with.

    Returns:
        The picked values, in list order; empty when the user unticks everything.

    Raises:
        KeyboardInterrupt: On Ctrl-C or end of input.
    """
    import questionary
    from questionary.prompts import common

    # questionary takes no argument for its ticks; it reads these module globals on every redraw.
    ticked, unticked = ticks()
    vars(common).update(INDICATOR_SELECTED=ticked, INDICATOR_UNSELECTED=unticked)
    choices = [_choice(o, checked=i in selected) for i, o in enumerate(options)]
    prompt = questionary.checkbox(
        question, choices, pointer=pointer(), instruction="(space to tick, enter to go on)", **_look()
    )
    return _ask(question, prompt, lambda picked: ", ".join(_labels(options, picked)) or "none")


def pick_one(question: str, options: Sequence[Option[T]], default: int = 0) -> T:
    """Let the user pick exactly one option with the arrows and Enter.

    Args:
        question: The heading above the list.
        options: The choices, in this order.
        default: The index the cursor starts on.

    Returns:
        The picked value.

    Raises:
        KeyboardInterrupt: On Ctrl-C or end of input.
    """
    import questionary

    choices = [_choice(o) for o in options]
    prompt = questionary.select(
        question,
        choices,
        default=choices[default],
        pointer=pointer(),
        instruction="(arrows to move, enter to pick)",
        **_look(),
    )
    return _ask(question, prompt, lambda picked: _labels(options, [picked])[0])


def yes_no(question: str, *, default: bool = True, detail: str = "") -> bool:
    """Ask a yes-or-no question; `y` or `n` answers at once, Enter takes the default.

    Args:
        question: The question.
        default: What Enter answers.
        detail: Shown after the question while it is asked, dropped from the answered line.

    Returns:
        The answer.

    Raises:
        KeyboardInterrupt: On Ctrl-C or end of input.
    """
    import questionary

    prompt = questionary.confirm(f"{question} {detail}".rstrip(), default=default, **_look())
    return _ask(question, prompt, lambda yes: "yes" if yes else "no")


def text(question: str, show: Callable[[str], str] = str, *, default: str = "") -> str:
    """Ask for one line of text; Enter alone takes the default.

    Args:
        question: The question.
        show: Turns the answer into what stays on screen, e.g. to hide a secret in it.
        default: Typed in already, to edit or accept.

    Returns:
        The answer, without spaces around it.

    Raises:
        KeyboardInterrupt: On Ctrl-C or end of input.
    """
    import questionary

    return _ask(
        question,
        questionary.text(question, default, **_look()),
        lambda answer: show(answer.strip()) or "none",
    ).strip()


def _choice(option: Option, *, checked: bool = False) -> "Choice":
    from questionary import Choice

    # Always styled pieces: questionary greens a plain-string label when ticked, a styled one never.
    title = [("", option.label)] + ([("class:instruction", f"  {option.hint}")] if option.hint else [])
    return Choice(title, value=option.value, checked=checked)


def _labels(options: Sequence[Option[T]], values: Sequence[T]) -> list[str]:
    return [o.label for o in options if o.value in values]


def _look() -> dict[str, Any]:
    # questionary adds one space after the mark; the frame's lines have two.
    return {"qmark": f"{glyph(Mark.ASK)} ", **prompt_style()}


def _ask(question: str, prompt: "Question", render: Callable[[Any], str]) -> Any:  # noqa: ANN401 - the prompt's own answer type
    """Ask, then replace the prompt with one step line: `render` turns the answer into its value."""
    prompt.application.erase_when_done = True
    try:
        answer = prompt.unsafe_ask()
    except (KeyboardInterrupt, EOFError):
        answer = None
    if answer is None:
        frame.step(question, "cancelled", Mark.CANCEL)
        raise KeyboardInterrupt
    frame.step(question, render(answer))
    return answer
