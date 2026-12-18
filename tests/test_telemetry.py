"""Telemetry (invariant #13): consent decides, the contract is closed, and the Worker agrees with it."""

import json
import platform
import re
import subprocess
import sys
import types
import typing
from enum import Enum
from pathlib import Path

import pytest
import yaml
from pydantic import BaseModel

from ci_doctor.config.files import ConfigFiles
from ci_doctor.errors import SetupError
from ci_doctor.lib.files import ENCODING
from ci_doctor.service import telemetry as service
from ci_doctor.telemetry import events
from ci_doctor.telemetry.consent import Answer, State, decide
from tests.support import invoke

WORKER = Path(__file__).parents[1] / "telemetry" / "worker" / "worker.ts"


@pytest.fixture(autouse=True)
def _not_in_ci(monkeypatch):
    """CI runners set `CI`, which turns telemetry off before anything else is read."""
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("DO_NOT_TRACK", raising=False)


YES = Answer("user", enabled=True, personal=True)


@pytest.mark.parametrize(
    ("answers", "environ", "state", "ask"),
    [
        ([], {}, State.OFF, True),
        ([YES], {}, State.ON, False),
        ([YES], {"DO_NOT_TRACK": "1"}, State.OFF, False),
        ([YES], {"DO_NOT_TRACK": "0"}, State.ON, False),
        ([YES], {"CI": "true"}, State.OFF, False),
        ([YES, Answer("repo", enabled=False)], {}, State.OFF, False),
        ([Answer("--no-telemetry", enabled=False), YES], {}, State.OFF, False),
        ([Answer("repo", enabled=True)], {}, State.OFF, True),
        ([Answer("repo", log=True)], {}, State.LOG, False),
        ([YES, Answer("repo", log=True)], {}, State.LOG, False),
        ([Answer("user", enabled=True, contract=events.CONTRACT - 1, personal=True)], {}, State.OFF, True),
    ],
    ids=[
        "never-asked",
        "personal-yes",
        "do-not-track",
        "do-not-track-0",
        "ci-beats-yes",
        "a-repo-no-beats-a-yes",
        "flag-beats-yes",
        "a-repo-yes-is-ignored",
        "log-needs-no-consent",
        "log-sends-nothing",
        "an-old-contract-asks-again",
    ],
)
def test_the_decision(answers, environ, state, ask):
    """Every rule of `decide`, in order: every no beats every yes, and only a personal yes counts."""
    decision = decide(answers, environ)
    assert (decision.state, decision.ask) == (state, ask), decision.reason


def _write(path, block):
    path.write_text(yaml.safe_dump({"telemetry": block}), encoding=ENCODING)


def test_only_the_user_config_and_env_can_say_yes(tmp_path, _user_config_dir):
    """A repo's yes is ignored; the user config's or the environment's turns it on."""
    repo = tmp_path / ".ci-doctor.yml"
    _write(repo, {"enabled": True})
    assert service.decision(ConfigFiles([repo]), {}).state is State.OFF
    _write(_user_config_dir / "config.yml", {"enabled": True})
    assert service.decision(ConfigFiles([repo]), {}).state is State.ON
    assert service.decision(ConfigFiles([]), {"CI_DOCTOR_TELEMETRY__ENABLED": "true"}).state is State.ON
    assert service.decision(ConfigFiles([]), {"CI_DOCTOR_TELEMETRY__ENABLED": "false"}).state is State.OFF


def test_a_repo_no_holds_for_everyone(tmp_path, _user_config_dir):
    """A repo can say no for everyone working in it, and status names it."""
    repo = tmp_path / ".ci-doctor.yml"
    _write(repo, {"enabled": False})
    _write(_user_config_dir / "config.yml", {"enabled": True})
    decision = service.decision(ConfigFiles([repo]), {})
    assert decision.state is State.OFF
    assert str(repo) in decision.reason


def test_an_invalid_block_is_a_setup_error(_user_config_dir):
    """A typo in `telemetry:` is reported, not read as an answer."""
    _write(_user_config_dir / "config.yml", {"enabled": "maybe"})
    with pytest.raises(SetupError, match="invalid telemetry config"):
        service.decision(ConfigFiles([]), {})


def test_a_yes_goes_to_the_user_config_whatever_write_to_says(tmp_path, _user_config_dir):
    """A yes written anywhere else would not count, so it always lands in the user config."""
    repo = tmp_path / ".ci-doctor.yml"
    assert service.save(True, ConfigFiles([], repo)) == _user_config_dir / "config.yml"
    assert not repo.exists()
    saved = yaml.safe_load((_user_config_dir / "config.yml").read_text(encoding=ENCODING))
    assert saved == {"telemetry": {"enabled": True, "contract": events.CONTRACT}}


def test_a_no_goes_where_edits_go(tmp_path):
    """`--write-to .ci-doctor.yml telemetry off` says no for the whole repo."""
    repo = tmp_path / ".ci-doctor.yml"
    assert service.save(False, ConfigFiles([], repo)) == repo
    assert yaml.safe_load(repo.read_text(encoding=ENCODING)) == {"telemetry": {"enabled": False}}


def _str_fields(model):
    for name, field in model.model_fields.items():
        for leaf in _leaves(field.annotation, field.metadata):
            yield f"{model.__name__}.{name}", leaf


def _leaves(annotation, metadata):
    """Each scalar type inside an annotation, with the constraints on it."""
    origin = typing.get_origin(annotation)
    if origin is typing.Annotated:
        inner, *extra = typing.get_args(annotation)
        yield from _leaves(inner, [*metadata, *extra])
    elif origin in (typing.Union, types.UnionType, list):
        for arg in typing.get_args(annotation):
            yield from _leaves(arg, metadata)
    else:
        yield annotation, metadata


def test_no_event_field_is_free_text():
    """A `str` must carry a pattern; anything else is a literal, an enum, a bool or a number."""
    free = []
    for model in (events.Common, *events.OURS):
        for where, (kind, metadata) in _str_fields(model):
            if kind is str and not any(getattr(m, "pattern", None) for m in metadata):
                free.append(where)
            elif not (
                kind in (str, int, bool, type(None))
                or typing.get_origin(kind) is typing.Literal
                or (isinstance(kind, type) and issubclass(kind, Enum))
            ):
                free.append(f"{where}: {kind}")
    assert free == []


def _worker_set(name):
    source = WORKER.read_text(encoding=ENCODING)
    body = re.search(rf"const {name} = new Set\(\[(.*?)\]\);", source, re.S).group(1)
    return set(re.findall(r'"([^"]+)"', body))


def test_the_worker_accepts_exactly_the_contract():
    """Client and Worker change in one PR: a field one side lacks is lost data or a leak."""
    assert _worker_set("EVENTS") == events.EVENTS
    assert _worker_set("PROPERTIES") == events.PROPERTIES


@pytest.mark.parametrize(
    ("n", "rounded"), [(0, 0), (7, 7), (99, 99), (6843, 6800), (155, 160), (1_234_567, 1_200_000)]
)
def test_counts_keep_two_significant_figures(n, rounded):
    """Counts are rounded so exact sizes don't leave, small ones kept as they are."""
    assert events.two_figures(n) == rounded


@pytest.mark.parametrize(
    ("value", "known"),
    [
        ("claude-opus-5-5", "claude-opus-5-5"),
        ("anthropic/Claude-Sonnet-5-5", "claude-sonnet-5-5"),
        ("qwen2.5-coder:32b", "qwen2.5-coder"),
        ("acme-internal-v2", "other"),
        ("/home/me/model.gguf", "other"),
        (None, "other"),
    ],
)
def test_an_unknown_model_is_other(value, known):
    """A model is named only when it is a known family, without provider or tag."""
    assert events.known_model(value) == known


def test_versions_and_clients_are_kept_only_when_known():
    """Anything that is not a version number, or a harness we know, is `other`."""
    assert events.known_version("2.1.0") == "2.1.0"
    assert events.known_version("2.1.0 (Claude Code)") == "other"
    assert events.known_client("claude-code", {"claude-code"}) == "claude-code"
    assert events.known_client("my-laptop-agent", {"claude-code"}) == "other"


def test_every_model_in_the_contract_is_an_event():
    """Each of our models names an event the Worker accepts."""
    assert all(issubclass(m, BaseModel) and m.name in events.EVENTS for m in events.OURS)


@pytest.fixture
def sent(monkeypatch):
    """The batches the SDK posts, recorded instead of sent."""
    import posthog.capture_send

    batches = []

    class Ok:
        status_code, text, headers = 200, "{}", {}

        def json(self):
            return {}

    def post(api_key, host, body, **kwargs):
        batches.append({"token": api_key, "host": host, **body})
        return Ok()

    monkeypatch.setattr(posthog.capture_send, "_post_v1", post)
    return batches


def test_an_event_leaves_with_the_contract_fields_only(sent):
    """The SDK's own extras (OS version, distro, ...) never leave; the placeholder token goes to our Worker."""
    from ci_doctor.telemetry import client

    tel = client.start(State.ON)
    tel.capture(events.Command(command="matchers add", ok=True, ms=1234))
    tel.close()
    [batch] = sent
    [event] = batch["batch"]
    assert (batch["token"], batch["host"]) == (client.PLACEHOLDER_TOKEN, client.HOST)
    assert set(event["properties"]) <= events.PROPERTIES
    assert event["properties"] | {"$lib_version": "-"} == {
        "command": "matchers add",
        "ok": True,
        "ms": 1234,
        "contract": events.CONTRACT,
        "version": "dev",
        "python": "{}.{}".format(*sys.version_info),
        "$os": platform.system(),
        "$geoip_disable": True,
        "$lib": "posthog-python",
        "$lib_version": "-",
    }


def test_log_mode_prints_and_sends_nothing(sent, capsys):
    """`telemetry.log` shows the exact event on stderr, so stdout stays the MCP protocol."""
    from ci_doctor.telemetry import client

    tel = client.start(State.LOG)
    tel.capture(events.Command(command="config", ok=False, error_class="SetupError", ms=5))
    tel.close()
    out = capsys.readouterr()
    assert sent == [] and out.out == ""
    assert '"error_class": "SetupError"' in out.err


def test_scrub_drops_what_the_contract_does_not_name():
    """An unknown event goes; unknown fields go; an unknown harness or model becomes `other`."""
    from ci_doctor.telemetry.client import scrub

    assert scrub({"event": "$exception", "properties": {}}, ()) is None
    props = {
        "$mcp_tool_name": "analyze_run",
        "$mcp_parameters": {"run_id": "123"},
        "$mcp_response": "log text",
        "$os_version": "6.1",
        "$mcp_client_name": "acme-agent",
        "$mcp_client_version": "1.4.2",
        "$mcp_llm_model": "acme-finetune",
    }
    assert scrub({"event": "$mcp_tool_call", "properties": props}, {"claude-code"})["properties"] == {
        "$mcp_tool_name": "analyze_run",
        "$mcp_client_name": "other",
        "$mcp_client_version": "1.4.2",
        "$mcp_llm_model": "other",
    }


def test_posthog_is_not_imported_until_telemetry_starts():
    """Off costs nothing: the import alone takes ~0.4 s."""
    code = (
        "import sys; import ci_doctor.cli, ci_doctor.service.telemetry, ci_doctor.telemetry.client; "
        "sys.exit('posthog' in sys.modules)"
    )
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


def _saved(user_dir):
    path = user_dir / "config.yml"
    return yaml.safe_load(path.read_text(encoding=ENCODING))["telemetry"] if path.exists() else None


def test_on_is_a_yes_and_status_says_what_decided(_user_config_dir):
    """`telemetry on` prints what is sent, saves the yes, and status then says who said it."""
    result = invoke("telemetry", "on")
    assert result.exit_code == 0 and "Never sent" in result.stdout
    assert _saved(_user_config_dir) == {"enabled": True, "contract": events.CONTRACT}
    assert "Telemetry is on: you said yes in" in invoke("telemetry", "status").stdout


def test_off_in_the_repo_file_beats_a_personal_yes(tmp_path, _user_config_dir):
    """`--write-to .ci-doctor.yml telemetry off` says no for everyone working on the repo."""
    repo = tmp_path / ".ci-doctor.yml"
    invoke("telemetry", "on")
    assert invoke("--write-to", repo, "telemetry", "off").exit_code == 0
    assert f"turned off by {repo}" in invoke("--plain", "-f", repo, "telemetry", "status").stdout
    assert "It stays off here" in invoke("-f", repo, "telemetry", "on").stdout


@pytest.mark.parametrize(
    ("argv", "environ", "reason"),
    [
        (["--no-telemetry"], {}, "turned off by --no-telemetry"),
        ([], {"CI": "true"}, "CI is set"),
        ([], {"DO_NOT_TRACK": "1"}, "DO_NOT_TRACK is set"),
    ],
)
def test_the_flag_and_the_environment_turn_it_off(monkeypatch, argv, environ, reason):
    """Each switch named in the docs wins over a yes, and status says which one did."""
    invoke("telemetry", "on")
    for key, value in environ.items():
        monkeypatch.setenv(key, value)
    assert reason in invoke(*argv, "telemetry", "status").stdout


def test_show_prints_only_what_the_contract_allows():
    """The example payload is built from the same models, so it can't drift from what is sent."""
    shown = json.loads(invoke("telemetry", "show").stdout)
    assert {e["event"] for e in shown} == {m.name for m in events.OURS}
    assert all(set(e["properties"]) <= events.PROPERTIES for e in shown)


def test_schema_covers_every_event():
    """`telemetry schema` documents each of our events and PostHog's fields we keep."""
    doc = json.loads(invoke("telemetry", "schema").stdout)
    assert doc["contract"] == events.CONTRACT
    assert set(doc["events"]) == {m.name for m in events.OURS}
    assert set(doc["posthog"]) == events.POSTHOG


@pytest.fixture
def terminal(monkeypatch):
    """A person at a terminal, for the question asked after a command."""
    monkeypatch.setattr("ci_doctor.cli.telemetry.on.interactive", lambda: True)


def test_asked_once_after_a_command_and_a_yes_is_saved(terminal, keys, _user_config_dir):
    """The question comes after the command's own output; `y` saves a yes in the user config."""
    keys.send_text("y")
    keys.close()
    result = invoke("config", "--schema")
    assert result.exit_code == 0
    assert result.stdout.index('"$id"') < result.stdout.index("Never sent")
    assert _saved(_user_config_dir) == {"enabled": True, "contract": events.CONTRACT}


def test_enter_is_no_and_an_answer_is_not_asked_again(terminal, keys, _user_config_dir):
    """The default is no; once answered, the next command asks nothing."""
    keys.send_text("\r")
    keys.close()
    invoke("config", "--schema")
    assert _saved(_user_config_dir) == {"enabled": False}
    assert "Never sent" not in invoke("config", "--schema").stdout


def test_ctrl_c_writes_nothing_and_keeps_the_exit_code(terminal, keys, _user_config_dir):
    """Leaving the question counts as no for this run, writes nothing, and the command still exits 0."""
    keys.close()
    result = invoke("config", "--schema")
    assert result.exit_code == 0 and "nothing written" in result.stdout
    assert _saved(_user_config_dir) is None


@pytest.mark.parametrize(
    ("argv", "environ"),
    [
        (["-f", "no-such-file.yml", "config"], {}),
        (["config", "--schema"], {"CI": "true"}),
        (["config", "--schema"], {"DO_NOT_TRACK": "1"}),
        (["--no-telemetry", "config", "--schema"], {}),
        (["telemetry", "status"], {}),
    ],
    ids=["after-a-failure", "in-ci", "do-not-track", "flag", "telemetry-commands"],
)
def test_never_asked(terminal, keys, monkeypatch, _user_config_dir, argv, environ):
    """No question after a failed command, in CI, under DO_NOT_TRACK or the flag, or under `telemetry`."""
    for key, value in environ.items():
        monkeypatch.setenv(key, value)
    keys.close()
    result = invoke(*argv)
    assert "Never sent" not in result.stdout and "nothing written" not in result.stdout
    assert _saved(_user_config_dir) is None
