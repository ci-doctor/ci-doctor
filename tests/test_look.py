"""One look for every command when a person watches, and the bare lines everywhere else."""

import io
import json
import logging
import re
import shlex
import subprocess
import sys
from contextlib import contextmanager

import pytest

from ci_doctor.cli._console import logs, terminal
from ci_doctor.cli._console.tui import frame, theme
from tests import support
from tests.support import invoke

ENTER, ERASE, CTRL_C = "\r", "\x15", "\x03"


@pytest.fixture
def project(tmp_path, monkeypatch, fx_registry):
    """A repo whose config selects one matcher of the test registry."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    (tmp_path / ".ci-doctor.yml").write_text(
        f"matchers:\n  registries: {{fx: {fx_registry}}}\n  include: [fx/pytest]\n"
    )
    return tmp_path


class _Tty(io.StringIO):
    def isatty(self):
        return True


@pytest.mark.parametrize(
    ("stream", "plain", "ci", "expected"),
    [
        (_Tty(), False, "", True),
        (io.StringIO(), False, "", False),
        (_Tty(), True, "", False),
        (_Tty(), False, "true", False),
        (_Tty(), False, "false", True),
        (None, False, "", False),
    ],
    ids=["terminal", "pipe", "plain", "ci-with-a-terminal", "ci-said-no", "closed"],
)
def test_who_is_watching(monkeypatch, stream, plain, ci, expected):
    """Some CI systems give a job a terminal; its log is still read later, by a browser."""
    monkeypatch.setenv("CI", ci)
    monkeypatch.setattr(terminal, "plain", lambda: plain)
    assert terminal.watched(stream) is expected


def test_results_and_problems_share_the_marks(watching, project):
    """Done, left alone, look out, failed: the marks `init` uses."""
    edit = ("--write-to", ".ci-doctor.yml", "matchers")
    added = invoke(*edit, "add", "fx/python_traceback", "fx/pytest")
    assert "◇  added fx/python_traceback" in added.stdout
    assert "·  fx/pytest: already in include" in added.stdout
    assert "▲  no matchers match 'zzz'" in invoke("matchers", "search", "zzz", "--registry", "fx").stdout
    failed = invoke(*edit, "add", "fx/pytst")
    assert failed.exit_code == 1 and failed.stderr.startswith("■  ")
    assert "◇  config ok" in invoke("config", "--validate").stdout


def test_a_pipe_gets_what_it_always_got(project):
    """Scripts read these lines."""
    edit = ("--write-to", ".ci-doctor.yml", "matchers")
    result = invoke(*edit, "add", "fx/python_traceback", "fx/pytest")
    assert result.stdout.splitlines() == ["· fx/pytest: already in include", "✓ added fx/python_traceback"]
    assert invoke(*edit, "add", "fx/pytst").stderr.startswith("ERROR    ")
    assert invoke("config", "--validate").stdout.startswith("config ok")


def test_a_long_result_is_not_folded(watching, monkeypatch, capsys):
    """A folded path can't be copied."""
    from ci_doctor.cli._console.output.message import done

    monkeypatch.setenv("COLUMNS", "40")
    done("saved in /" + "x" * 80)
    assert capsys.readouterr().out == "◇  saved in /" + "x" * 80 + "\n"


def test_log_lines_take_the_marks_but_debug_keeps_the_levels(watching, capsys):
    """Further lines align under the first; at debug, which level a line has is the point."""
    log = logging.getLogger("ci_doctor.cli")
    logs.configure_logging("info", colour=False)
    log.info("a")
    log.warning("b")
    log.error("c\nd")
    assert capsys.readouterr().err.splitlines() == ["·  a", "▲  b", "■  c", "   d"]
    logs.configure_logging("debug", colour=False)
    log.error("c")
    assert capsys.readouterr().err == "ERROR    c\n"


def test_the_spinner_and_the_log_share_stderr(watching, monkeypatch, capsys):
    """Stdout stays clean for a pipe, the text can move on, and a log line keeps its own mark."""
    monkeypatch.setattr(terminal.LOG_CONSOLE, "_force_terminal", True)
    monkeypatch.setattr(terminal.LOG_CONSOLE, "is_interactive", True)  # settled when it was created
    monkeypatch.setenv("TERM", "xterm")
    logs.configure_logging("info", colour=False)
    with frame.spinner("Reading") as tell:
        logging.getLogger("ci_doctor.cli").info("a line")
        tell("Asking")
    out, err = capsys.readouterr()
    err = re.sub(r"\x1b\[[\d;?]*[A-Za-z]", "", err)
    assert out == ""
    assert "·  a line" in err and "Asking" in err


def test_analyze_as_json_is_still_json_while_someone_watches(watching, project):
    """`analyze --format json | jq` in a terminal: only stderr moves."""
    (project / "job.log").write_text(support.script_log("github", support.FAIL))
    assert json.loads(invoke("analyze", "job.log", "--format", "json").stdout)


def test_ci_doctor_alone_shows_the_help_and_where_to_start(watching, tmp_path, monkeypatch):
    """The pointer goes away once the repo has a config."""
    monkeypatch.chdir(tmp_path)
    result = invoke()
    assert result.exit_code == 0 and "Commands" in result.stdout
    assert "◆  Not set up here yet? Run `ci-doctor init`." in result.stdout
    (tmp_path / ".ci-doctor.yml").write_text("ci: github\n")
    assert "Not set up" not in invoke().stdout
    assert "Not set up" not in invoke("-f", "missing.yml").stdout


def test_a_script_that_forgot_the_command_still_fails():
    """An empty variable in a pipeline must not go green."""
    result = invoke()
    assert result.exit_code != 0 and "Missing command" in result.stderr


@pytest.fixture
def adding(tmp_path, monkeypatch, _user_config_dir):
    """Run `registry add` in a terminal, typing `typed`; returns its result and the user config."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    monkeypatch.setattr("ci_doctor.cli.registry.add.interactive", lambda: True)

    def run(keys, *typed):
        keys.send_text("".join(typed))
        keys.close()
        config = _user_config_dir / "config.yml"
        return invoke("registry", "add"), config.read_text() if config.exists() else ""

    return run


def test_registry_add_asks_until_name_and_address_work(adding, keys, fx_registry):
    """A bad name and a wrong folder are asked again; only what works is saved."""
    result, saved = adding(
        keys, "_acme", ENTER, "fx", ENTER, "./nowhere", ENTER, ERASE, str(fx_registry), ENTER
    )
    assert result.exit_code == 0, result.output
    assert "▲  Start with a lowercase letter or digit" in result.stdout
    assert "▲  Can't read it · index.yaml: No such file" in result.stdout
    assert "◇  Saved fx in " in result.stdout and f"fx: {fx_registry}" in saved


@pytest.mark.parametrize("typed", [CTRL_C, ENTER, "fx" + ENTER + ENTER, "fx" + ENTER + CTRL_C])
def test_registry_add_left_early_writes_nothing(adding, keys, typed):
    """Ctrl-C or an empty answer, at either question."""
    result, saved = adding(keys, typed)
    assert (result.exit_code, saved) == (0, "") and "└  Nothing written." in result.stdout


@pytest.mark.parametrize(
    ("argv", "slow", "typed", "said"),
    [
        (
            ["registry", "add"],
            "registry.add.check_registry",
            "fx" + ENTER + "./x" + ENTER,
            "Nothing written.",
        ),
        (["matchers", "add"], "matchers.add.suggest", "", "Nothing written."),
        (["init"], "init.InstallCommand.ask", "", "Stopped. What was saved above stays."),
    ],
    ids=["registry-add", "matchers-add", "init"],
)
def test_ctrl_c_while_it_works_closes_the_frame(adding, keys, monkeypatch, argv, slow, typed, said):
    """An address that never answers is where people press it; it ends like Ctrl-C at a question."""

    def interrupted(*_args, **_kwargs):
        raise KeyboardInterrupt

    module = "init" if argv == ["init"] else ".".join(argv)
    monkeypatch.setattr(f"ci_doctor.cli.{module}.interactive", lambda: True)
    monkeypatch.setattr(f"ci_doctor.cli.{slow}", interrupted)
    keys.send_text(typed)
    result = invoke(*argv)
    assert result.exit_code == 0 and result.stdout.endswith(f"└  {said}\n")


def test_registry_add_from_a_script_says_what_to_pass():
    """No terminal, nothing to ask."""
    result = invoke("registry", "add")
    assert result.exit_code == 1 and "NAME=LOCATION" in result.stderr


def test_ping_does_not_repeat_the_registry_in_its_error(watching, project, monkeypatch):
    """The table names it already; `--json` keeps the whole error."""
    monkeypatch.setenv("COLUMNS", "300")
    (project / ".ci-doctor.yml").write_text("matchers: {registries: {official: ./gone}}\n")
    assert "registry 'official'" not in invoke("registry", "ping").stdout
    [row] = json.loads(invoke("registry", "ping", "--json").stdout)
    assert row["error"].startswith("registry 'official'")


def test_closed_output_streams_do_not_break_a_command(project):
    """`2>&-`, and some supervisors: `analyze` in a pipeline must still exit 0."""
    (project / "job.log").write_text(support.script_log("github", support.FAIL))
    command = f"{shlex.quote(sys.executable)} -m ci_doctor.cli"
    for argv in ("analyze job.log 2>&-", "config --validate >&-"):
        assert subprocess.run(["sh", "-c", f"{command} {argv}"], check=False, timeout=60).returncode == 0  # noqa: S603, S607


def test_analyze_scrubs_what_the_spinner_says(watching, project, monkeypatch):
    """Invariant 5: a job's name is the CI system's text, and can hold a secret."""
    shown = []

    @contextmanager
    def spinner(text):
        yield shown.append

    def analyze_log(_path, _cfg, _matchers, tell):
        tell("Reading job --password=hunter2hunter2")
        return []

    monkeypatch.setattr("ci_doctor.cli.analyze.spinner", spinner)
    monkeypatch.setattr("ci_doctor.cli.analyze.analyze_log", analyze_log)
    (project / "job.log").write_text("x")
    assert invoke("analyze", "job.log").exit_code == 0
    assert len(shown) == 2 and "hunter2" not in shown[1]


def test_an_ascii_terminal_gets_ascii_marks(watching, monkeypatch, capsys):
    """Never mojibake, on stderr either."""
    monkeypatch.setattr(theme, "unicode", lambda _stream=None: False)
    logs.configure_logging("info", colour=False)
    logging.getLogger("ci_doctor.cli").error("no")
    assert capsys.readouterr().err == "x  no\n"
