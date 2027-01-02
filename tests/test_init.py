"""`ci-doctor init`: the agent, token and matcher steps in one terminal session."""

import json
from pathlib import Path

import httpx
import pytest
import yaml

from ci_doctor.errors import SetupError
from ci_doctor.lib.outage import outage
from ci_doctor.matchers.registry.transports import Fetched, Unreachable, git
from ci_doctor.matchers.registry.transports.http import HttpTransport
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
    monkeypatch.setenv("CI_DOCTOR_CI", "github")  # already chosen, so not asked; see test_init_ci.py
    monkeypatch.setattr("ci_doctor.cli.init.check_ci", lambda _cfg: (False, "set CI_DOCTOR_GITHUB_TOKEN"))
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
    assert "▲  CI · GitHub: set CI_DOCTOR_GITHUB_TOKEN" in result.stdout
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


# --- the official registry can't be read ----------------------------------------


@pytest.fixture
def offline(project, _user_config_dir, monkeypatch):
    """The same repo with no config, and `official` at an address that doesn't answer."""
    (project / ".ci-doctor.yml").unlink()
    monkeypatch.chdir(project)
    monkeypatch.setattr("ci_doctor.cli.init.InstallCommand.ask", lambda _self: False)
    served = {"https://up.test/": project.parent / "registry"}
    real = HttpTransport.read

    def read(_self, _alias, location, rel, **_kwargs):
        if ":abc" in location:  # malformed: the real transport refuses it before connecting
            return real(_self, _alias, location, rel, **_kwargs)
        if location not in served:
            raise Unreachable(f"GET {rel}: [Errno 101] Network is unreachable")
        if not (path := served[location] / rel).is_file():
            raise SetupError(f"GET {rel}: 404")
        return Fetched(path.read_bytes())

    monkeypatch.setattr("ci_doctor.matchers.registry.transports.http.HttpTransport.read", read)
    return project


def _matchers(path):
    return yaml.safe_load(path.read_text()).get("matchers") if path.exists() else None


def test_offline_a_registry_url_is_saved_for_the_team(offline, monkeypatch, keys, _user_config_dir):
    """A URL goes in the repo's file, and the setup carries on with that registry's bundles."""
    result = _init(monkeypatch, keys, "https://up.test/" + ENTER + ENTER + ENTER)
    assert result.exit_code == 0, result.output
    assert (
        "▲  Matchers · can't read https://matchers.cidoc.dev/: "
        "GET index.yaml: [Errno 101] Network is unreachable" in result.stdout
    )
    assert _matchers(offline / ".ci-doctor.yml") == {
        "registries": {"official": "https://up.test/"},
        "include": ["official/python"],
    }
    assert _matchers(_user_config_dir / "config.yml") is None


def test_offline_a_private_git_registry_is_read_with_the_token(offline, monkeypatch, keys):
    """On a laptop nothing but git's remote says which host the token is for."""
    sent = []

    def refresh(location, _timeout, _since):
        sent.append(git._token("git.test"))
        files = {p.name: p.read_bytes() for p in (offline.parent / "registry").glob("*.yaml")}
        git._SNAPSHOTS[location] = ("c0", files)
        return git._SNAPSHOTS[location]

    for name in ("CI_SERVER_URL", "GITHUB_SERVER_URL", git.TOKEN_HOST_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(git.TOKEN_ENV, "s3cret")
    monkeypatch.setattr(git, "origin", lambda: ("git.test", "acme/app"))
    monkeypatch.setattr(git, "_SNAPSHOTS", {})
    monkeypatch.setattr(git, "_refresh", refresh)
    result = _init(monkeypatch, keys, "git+https://git.test/acme/matchers" + ENTER * 3)
    assert result.exit_code == 0, result.output
    assert set(sent) == {"s3cret"}
    saved = (offline / ".ci-doctor.yml").read_text()
    assert "git+https://git.test/acme/matchers" in saved and "s3cret" not in saved


def test_offline_a_folder_is_saved_for_this_person(offline, monkeypatch, keys, _user_config_dir):
    """Teammates don't have the folder, so it goes in the user config, as an absolute path."""
    result = _init(monkeypatch, keys, "../registry" + ENTER + ENTER + ENTER)
    assert result.exit_code == 0, result.output
    saved = _matchers(_user_config_dir / "config.yml")["registries"]["official"]
    assert Path(saved).is_absolute() and Path(saved).resolve() == offline.parent / "registry"
    assert _matchers(offline / ".ci-doctor.yml") == {"include": ["official/python"]}


def test_offline_a_wrong_address_or_a_secret_is_asked_again(offline, monkeypatch, keys):
    """The reason is shown and the question comes back; a token never reaches the file."""
    typed = ["https://down.test/", "https://me:s3cret@up.test/", "./nope", "https://up.test/"]
    result = _init(monkeypatch, keys, ENTER.join(typed) + ENTER * 3)
    assert result.stdout.count("▲  Can't read it · ") == 2
    assert "Leave the password or token out" in result.stdout
    assert "s3cret" not in (offline / ".ci-doctor.yml").read_text()


def test_offline_without_a_registry_init_still_finishes(offline, monkeypatch, keys):
    """An empty answer writes nothing, names the commands, and closes the frame."""
    result = _init(monkeypatch, keys, ENTER * 2)
    assert result.exit_code == 0, result.output
    assert "ci-doctor registry mirror official matchers" in result.stdout
    assert not (offline / ".ci-doctor.yml").exists()
    assert result.stdout.rstrip().endswith("└  Done.")


def test_a_registry_the_repo_chose_is_not_replaced(offline, monkeypatch, keys):
    """A teammate picked that address: say what's wrong and how to change it, and ask nothing."""
    config = offline / ".ci-doctor.yml"
    config.write_text(yaml.safe_dump({"matchers": {"registries": {"official": "https://down.test/"}}}))
    before = config.read_text()
    result = _init(monkeypatch, keys, ENTER)
    assert result.exit_code == 0 and "can't read https://down.test/" in result.stdout
    assert "ci-doctor --write-to .ci-doctor.yml registry add official=" in result.stdout
    assert "Your matcher registry" not in result.stdout and config.read_text() == before


def test_a_registry_without_bundles_lists_its_matchers(offline, monkeypatch, keys, tmp_path):
    """Not a copy of the official one: what it offers is listed, and picking nothing leaves no matchers."""
    write_registry(tmp_path / "own", PY_MATCHERS)
    result = _init(monkeypatch, keys, str(tmp_path / "own") + ENTER + ENTER + ENTER)
    assert result.exit_code == 0, result.output
    assert "Which matchers should run? · none" in result.stdout
    assert "this registry has no `all` bundle" in result.stdout


def test_a_certificate_error_says_which_variables_to_set(offline, monkeypatch, keys):
    """The registry is there; the company's certificate isn't trusted."""

    def untrusted(*_args, **_kwargs):
        err = httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed")
        raise Unreachable.after(outage(err, "matchers.cidoc.dev"))

    monkeypatch.setattr("ci_doctor.matchers.registry.transports.http.HttpTransport.read", untrusted)
    assert "REQUESTS_CA_BUNDLE" in _init(monkeypatch, keys, ENTER * 2).stdout


def test_offline_with_the_index_cached_the_matchers_are_still_listed(offline, monkeypatch, keys):
    """The cache is enough to work with: nothing is suggested, and no other registry is asked for."""
    index = (offline.parent / "registry" / "index.yaml").read_bytes()

    def read(_self, _alias, _location, rel, **_kwargs):
        if rel == "index.yaml":
            return Fetched(index)
        raise Unreachable(f"GET {rel}: [Errno 101] Network is unreachable")

    monkeypatch.setattr("ci_doctor.matchers.registry.transports.http.HttpTransport.read", read)
    result = _init(monkeypatch, keys, ENTER * 2)
    assert "Which matchers should run? · none" in result.stdout
    assert "every official matcher runs" in result.stdout and "Your matcher registry" not in result.stdout


@pytest.mark.parametrize(
    "typed",
    [
        "https://host:abc/",
        "https://[bad/",
        "git+https://[x/y/z",
        "~nosuchuser/reg",
        "x" * 5000,
        "ftp://up.test/",
    ],
)
def test_offline_any_answer_that_is_no_registry_is_asked_again(offline, monkeypatch, keys, typed):
    """No answer may crash `init`: the reason is shown, the question comes back, the frame closes."""
    result = _init(monkeypatch, keys, typed + ENTER * 3)
    assert result.exit_code == 0, result.output
    assert result.stdout.count("▲  Can't read it · ") == 1
    assert result.stdout.rstrip().endswith("└  Done.")


def test_offline_an_include_from_a_teammate_still_asks_for_a_registry(
    offline, monkeypatch, keys, _user_config_dir
):
    """They picked matchers with a folder only they have: this machine needs its own address."""
    config = offline / ".ci-doctor.yml"
    config.write_text(yaml.safe_dump({"matchers": {"include": ["official/python"]}}))
    result = _init(monkeypatch, keys, "../registry" + ENTER * 2)
    assert "keeping your include list (official/python)" in result.stdout
    assert _matchers(_user_config_dir / "config.yml")["registries"]["official"]
    assert _matchers(config) == {"include": ["official/python"]}


def test_a_refused_secret_does_not_stay_on_screen(offline, monkeypatch, keys):
    """The answered line outlives the question, in scrollback and recordings."""
    result = _init(monkeypatch, keys, "https://me:s3cret@up.test/" + ENTER * 3)
    assert "· https://***@up.test/" in result.stdout


def test_offline_an_address_the_environment_overrides_is_said(offline, monkeypatch, keys):
    """Saved, but not what runs: the variable wins over every file."""
    monkeypatch.setenv("CI_DOCTOR_MATCHERS__REGISTRIES__OFFICIAL", "https://down.test/")
    result = _init(monkeypatch, keys, "https://up.test/" + ENTER * 2)
    assert "an environment variable or another config file still sets the old address" in result.stdout


def test_offline_a_file_that_cannot_be_written_closes_the_frame(offline, monkeypatch, keys):
    """The cause is a step of the setup, not a crash in the middle of it."""

    def refuse(*_args):
        raise SetupError(".ci-doctor.yml: cannot write: Permission denied")

    monkeypatch.setattr("ci_doctor.config.files.ConfigFiles.edit", refuse)
    result = _init(monkeypatch, keys, "https://up.test/" + ENTER * 2)
    assert result.exit_code == 0 and "cannot write: Permission denied" in result.stdout
    assert result.stdout.rstrip().endswith("└  Done.")


def test_an_error_halfway_closes_the_frame(offline, monkeypatch, keys):
    """The frame must not stay open, and what was saved is said."""

    def broken(_self):
        raise SetupError("no")

    monkeypatch.setattr("ci_doctor.cli.init.InitCommand._ci", broken)
    result = _init(monkeypatch, keys, ENTER * 2)
    assert result.exit_code == 1
    assert "└  Stopped by an error. What was saved above stays." in result.stdout
