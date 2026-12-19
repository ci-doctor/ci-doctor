"""`ci-doctor init`: the agent, token and matcher steps in one terminal session."""

import json

import pytest
import yaml

from tests.support import PY_BUNDLES, PY_MATCHERS, invoke, write_registry

DOWN, SPACE, ENTER = "\x1b[B", " ", "\r"


@pytest.fixture
def project(tmp_path, monkeypatch):
    """A Python repo as the cwd, with `official` served from a local registry that publishes `detect.yaml`."""
    for var, value in (("HOME", tmp_path / "home"), ("USERPROFILE", tmp_path / "home"), ("PATH", "")):
        monkeypatch.setenv(var, str(value))
    for var in (
        "XDG_CONFIG_HOME",
        "HERMES_HOME",
        "CODEX_HOME",
        "PI_CODING_AGENT_DIR",
        "CI_DOCTOR_GITHUB_TOKEN",
        "CI",
        "DO_NOT_TRACK",
    ):
        monkeypatch.delenv(var, raising=False)
    # `tests` is served but not suggested: the list shows it unticked.
    registry = write_registry(tmp_path / "registry", PY_MATCHERS, {**PY_BUNDLES, "tests": ["pytest"]})
    (registry / "detect.yaml").write_text(
        yaml.safe_dump({"schema": 1, "bundles": {"python": {"extensions": [".py"]}}})
    )
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "main.py").write_text("")
    config = repo / ".ci-doctor.yml"
    config.write_text(yaml.safe_dump({"matchers": {"registries": {"official": str(registry)}}}))
    monkeypatch.chdir(repo)
    return repo


def _init(monkeypatch, keys, typed):
    """Run `init` in a terminal, typing `typed`; the telemetry question is asked too."""
    monkeypatch.setattr("ci_doctor.cli.init.interactive", lambda: True)
    monkeypatch.setattr("ci_doctor.cli.telemetry.on.interactive", lambda: True)
    keys.send_text(typed)
    keys.close()
    return invoke("--no-color", "init")


def test_init_connects_the_agent_checks_the_token_and_trims_the_matchers(project, monkeypatch, keys):
    """Enter through `agent install`, then Enter keeps the suggested bundle ticked: both land here."""
    result = _init(monkeypatch, keys, ENTER * 4 + ENTER + ENTER)
    assert result.exit_code == 0, result.output
    assert "ci-doctor" in json.loads((project / ".mcp.json").read_text())["mcpServers"]
    assert "▲  CI token · github: No API token: set CI_DOCTOR_GITHUB_TOKEN" in result.stdout
    assert "◇  Saved official/python in" in result.stdout
    assert yaml.safe_load((project / ".ci-doctor.yml").read_text())["matchers"]["include"] == [
        "official/python"
    ]


def test_unticking_every_bundle_keeps_every_official_matcher(project, monkeypatch, keys):
    """An empty pick writes no `include`, so official/all keeps running."""
    result = _init(monkeypatch, keys, ENTER * 4 + SPACE + ENTER + ENTER)
    assert result.exit_code == 0, result.output
    assert "include" not in yaml.safe_load((project / ".ci-doctor.yml").read_text())["matchers"]
    assert "◇  Matchers · every official matcher runs (official/all)" in result.stdout


def test_a_bundle_not_suggested_can_be_ticked_too(project, monkeypatch, keys):
    """Suggested bundles come first and ticked, the rest follow unticked; `all` is not a row."""
    result = _init(monkeypatch, keys, ENTER * 4 + DOWN + SPACE + ENTER + ENTER)
    assert "◇  Which matchers should run? · python, tests" in result.stdout
    assert yaml.safe_load((project / ".ci-doctor.yml").read_text())["matchers"]["include"] == [
        "official/python",
        "official/tests",
    ]


def test_an_include_already_chosen_is_kept_without_asking(project, monkeypatch, keys):
    """A repo that picked its matchers isn't asked again."""
    config = project / ".ci-doctor.yml"
    config.write_text(config.read_text() + "  include: [official/pytest]\n")
    result = _init(monkeypatch, keys, ENTER * 5)
    assert "◇  Matchers · keeping your include list (official/pytest)" in result.stdout
    assert "Which matchers" not in result.stdout


def test_init_is_one_frame_with_the_share_and_consent(project, monkeypatch, keys):
    """Intro, the steps, the language share, the consent question asked once, then the outro."""
    out = _init(monkeypatch, keys, ENTER * 6).stdout
    assert out.startswith("┌  ci-doctor")
    assert "│  This repo: python 100%" in out
    assert out.count("Send anonymous usage events?") == 1
    assert "◇  Send anonymous usage events? · no" in out
    assert "apply it" not in out  # a no needs no restart
    assert out.rstrip().endswith("└  Done. Restart your agents to load ci-doctor.")


def test_ctrl_c_on_the_consent_question_saves_nothing(project, monkeypatch, keys, _user_config_dir):
    """Leaving the last question: init still exits 0, nothing is saved, and it isn't asked again."""
    result = _init(monkeypatch, keys, ENTER * 5)
    assert result.exit_code == 0
    assert "■  Send anonymous usage events? · cancelled" in result.stdout
    assert result.stdout.count("Send anonymous usage events?") == 1
    assert not (_user_config_dir / "config.yml").exists()


def test_without_a_terminal_it_names_the_commands_to_script():
    """`init` only asks; a script runs the steps it is made of."""
    result = invoke("init")
    assert result.exit_code == 1
    assert "ci-doctor agent install" in result.output


def test_ctrl_c_at_any_question_ends_init(project, monkeypatch, keys):
    """Leaving the first question stops the run: no more questions, nothing written, exit 0."""
    result = _init(monkeypatch, keys, "")
    assert result.exit_code == 0
    assert result.stdout.rstrip().endswith("└  Stopped. What was saved above stays.")
    assert "Which matchers" not in result.stdout and "Send anonymous" not in result.stdout
    assert not (project / ".mcp.json").exists()
