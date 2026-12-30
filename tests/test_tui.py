"""The shared TUI pieces in `cli/_console/tui/`, answered with real keystrokes."""

import io
import re

import pytest

from ci_doctor.cli._console.tui import (
    Mark,
    Option,
    frame,
    pick_many,
    pick_one,
    prompts,
    text,
    theme,
    yes_no,
)

OPTIONS = [Option("a", "Alpha"), Option("b", "Beta", "detected"), Option("c", "Gamma")]
DOWN, SPACE, ENTER, CTRL_C = "\x1b[B", " ", "\r", "\x03"


def test_pick_many_starts_from_the_preselection(keys):
    """Enter keeps what is ticked; space on a row flips it."""
    keys.send_text(DOWN + DOWN + SPACE + ENTER)
    assert pick_many("Which?", OPTIONS, [1]) == ["b", "c"]


def test_pick_many_can_end_with_nothing(keys):
    """Unticking everything is an answer; the caller decides what it means."""
    keys.send_text(SPACE + ENTER)
    assert pick_many("Which?", OPTIONS, [0]) == []


def test_pick_one_starts_on_the_default(keys):
    """Enter picks the default; the arrows move off it."""
    keys.send_text(ENTER)
    assert pick_one("Where?", OPTIONS, default=1) == "b"
    keys.send_text(DOWN + ENTER)
    assert pick_one("Where?", OPTIONS) == "b"


@pytest.mark.parametrize(
    ("typed", "default", "expected"),
    [(ENTER, True, True), (ENTER, False, False), ("n", True, False), ("y", False, True)],
)
def test_yes_no(keys, typed, default, expected):
    """Enter takes the default; y and n answer at once."""
    keys.send_text(typed)
    assert yes_no("Go?", default=default) is expected


def test_text_starts_from_the_default_and_can_hide_the_answer(keys, capsys):
    """Enter takes what is typed in already; `show` decides what stays on screen."""
    keys.send_text(ENTER)
    assert text("Where?", default="here") == "here"
    keys.send_text("\x15 s3cret " + ENTER)
    assert text("Where?", lambda _answer: "***", default="here") == "s3cret"
    assert "s3cret" not in capsys.readouterr().out


@pytest.mark.parametrize(
    "ask", [lambda: pick_many("Which?", OPTIONS, [0]), lambda: yes_no("Go?"), lambda: text("Where?")]
)
def test_ctrl_c_cancels(keys, ask):
    """Ctrl-C is a cancel, never a silent default."""
    keys.send_text(CTRL_C)
    with pytest.raises(KeyboardInterrupt):
        ask()


def test_interactive_needs_a_terminal_on_both_ends(monkeypatch):
    """A pipe on either end means a script is running: no questions."""

    class Tty(io.StringIO):
        def __init__(self, tty):
            super().__init__()
            self.tty = tty

        def isatty(self):
            return self.tty

    monkeypatch.setattr("sys.stdin", Tty(True))
    monkeypatch.setattr("sys.stdout", Tty(True))
    assert prompts.interactive()
    monkeypatch.setattr("sys.stdout", Tty(False))
    assert not prompts.interactive()


def test_end_of_input_cancels(keys):
    """A closed terminal is a cancel too."""
    keys.close()
    with pytest.raises(KeyboardInterrupt):
        yes_no("Go?")


def test_the_frame_draws_marks_and_rails(capsys):
    """Each kind of line has its mark; a note keeps the rail on every line."""
    frame.intro("ci-doctor init")
    frame.step("Where", "just this project")
    frame.step("CI token", "not set", Mark.WARN)
    frame.note("line one\nline two")
    frame.outro("Done.")
    assert capsys.readouterr().out.splitlines() == [
        "┌  ci-doctor init",
        "│",
        "◇  Where · just this project",
        "▲  CI token · not set",
        "│  line one",
        "│  line two",
        "└  Done.",
    ]


def test_without_utf8_the_marks_are_ascii(monkeypatch, capsys):
    """A terminal that can't print the box characters gets plain ones, never mojibake."""
    monkeypatch.setattr(theme, "unicode", lambda _stream=None: False)
    frame.step("Where", "here")
    frame.step("Oops", "", Mark.CANCEL)
    assert capsys.readouterr().out.splitlines() == ["+  Where · here", "-  Oops"]


def test_no_color_prints_no_colour_codes(monkeypatch, capsys):
    """`--no-color` in a real terminal: bold and dim may stay, colours go."""
    monkeypatch.setattr("ci_doctor.cli._console.terminal.no_color", lambda: True)
    monkeypatch.setattr("rich.console.Console.is_terminal", property(lambda self: True))
    frame.step("Where", "here", Mark.WARN)
    codes = {c for seq in re.findall(r"\x1b\[([\d;]*)m", capsys.readouterr().out) for c in seq.split(";")}
    assert not codes & {str(n) for n in [*range(30, 39), *range(90, 98)]}


def test_the_spinner_leaves_nothing_behind(capsys):
    """The caller prints the settled step; the spinner itself is gone."""
    with frame.spinner("Looking at this repo"):
        pass
    assert capsys.readouterr().out == ""


def test_an_answer_collapses_into_one_step_line(keys, capsys):
    """Once answered, a question is one line: the question, then what was picked."""
    keys.send_text(DOWN + DOWN + SPACE + ENTER)
    pick_many("Which?", OPTIONS, [1])
    keys.send_text("n")
    yes_no("Go?")
    keys.send_text(DOWN + ENTER)
    pick_one("Where?", OPTIONS)
    keys.send_text(SPACE + ENTER)
    pick_many("Which?", OPTIONS, [0])
    assert capsys.readouterr().out.splitlines() == [
        "◇  Which? · Beta, Gamma",
        "◇  Go? · no",
        "◇  Where? · Beta",
        "◇  Which? · none",
    ]


def test_a_cancel_is_marked(keys, capsys):
    """A cancelled question stays on screen, marked, so the person sees where it stopped."""
    keys.send_text(CTRL_C)
    with pytest.raises(KeyboardInterrupt):
        yes_no("Go?")
    assert capsys.readouterr().out.splitlines() == ["■  Go? · cancelled"]


def test_a_detail_shows_while_asking_but_not_once_answered(keys, capsys):
    """The files a confirm names are read before answering; the answered line stays short."""
    keys.send_text("n")
    yes_no("Write 2 files?", detail="./a · ./b")
    assert capsys.readouterr().out.splitlines() == ["◇  Write 2 files? · no"]


def test_without_utf8_the_ticks_are_ascii(monkeypatch, keys):
    """Questionary's own ●/○ would print as `?`, hiding which agents are ticked."""
    from questionary.prompts import common

    monkeypatch.setattr(common, "INDICATOR_SELECTED", common.INDICATOR_SELECTED)
    monkeypatch.setattr(common, "INDICATOR_UNSELECTED", common.INDICATOR_UNSELECTED)
    monkeypatch.setattr(theme, "unicode", lambda _stream=None: False)
    keys.send_text(ENTER)
    pick_many("Which?", OPTIONS, [0])
    assert (common.INDICATOR_SELECTED, common.INDICATOR_UNSELECTED) == ("[x]", "[ ]")


def test_every_row_is_styled_alike_with_or_without_a_hint():
    """A ticked row: questionary greens a plain-text label when ticked but not a styled one: rows must not mix."""
    plain_row, hinted_row = prompts._choice(Option("a", "Alpha")), prompts._choice(Option("b", "Beta", "x"))
    assert isinstance(plain_row.title, list) and isinstance(hinted_row.title, list)
