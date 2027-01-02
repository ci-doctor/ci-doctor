"""Telemetry (invariant #13): consent decides, and only the listed names leave."""

import hashlib
import json
import subprocess
import sys

import anyio
import pytest
import yaml
from mcp import Client

from ci_doctor.agent.server import build
from ci_doctor.config.files import ConfigFiles
from ci_doctor.errors import SetupError
from ci_doctor.lib.files import ENCODING
from ci_doctor.service import telemetry as service
from ci_doctor.telemetry import client
from tests.support import invoke

ID = "7d0c1c52-52a9-4c0e-9f0b-3a4b8f0f6f1e"
YES = {"enabled": True, "id": ID}


@pytest.fixture(autouse=True)
def _not_in_ci(monkeypatch):
    """CI runners set `CI`, which turns telemetry off before anything else is read."""
    monkeypatch.delenv("CI", raising=False)
    monkeypatch.delenv("DO_NOT_TRACK", raising=False)
    monkeypatch.setattr(client, "_analytics", None)  # `instrument` sets it; no test leaks it


def _write(path, block):
    path.write_text(yaml.safe_dump({"telemetry": block}), encoding=ENCODING)


@pytest.fixture
def _one_id(monkeypatch):
    """The next random ID is `ID`."""
    monkeypatch.setattr(service.uuid, "uuid4", lambda: ID)


def _saved(user_dir):
    path = user_dir / "config.yml"
    return yaml.safe_load(path.read_text(encoding=ENCODING))["telemetry"] if path.exists() else None


@pytest.mark.parametrize(
    ("user", "repo", "environ", "on", "ask"),
    [
        (None, None, {}, False, True),
        (YES, None, {}, True, False),
        ({"enabled": True}, None, {}, True, False),
        ({"enabled": True, "contract": 1}, None, {}, True, False),
        (None, None, {"CI_DOCTOR_TELEMETRY__ENABLED": "true"}, True, False),
        (YES, None, {"DO_NOT_TRACK": "1"}, False, False),
        (YES, None, {"DO_NOT_TRACK": "0"}, True, False),
        (YES, None, {"CI": "true"}, False, False),
        (YES, None, {"CI": "false"}, False, False),
        (YES, {"enabled": False}, {}, False, False),
        (None, {"enabled": True}, {}, False, True),
        (YES, False, {}, False, False),
        (YES, None, {"CI_DOCTOR_TELEMETRY": "no"}, False, False),
        (YES, None, {"CI_DOCTOR_TELEMETRY": "0"}, False, False),
    ],
    ids=[
        "never-asked",
        "personal-yes",
        "hand-written-yes",
        "a-yes-from-rc4",
        "env-yes",
        "do-not-track",
        "do-not-track-0",
        "ci-beats-yes",
        "ci-false-too",
        "a-repo-no-beats-a-yes",
        "a-repo-yes-is-ignored",
        "a-repo-short-no",
        "env-short-no",
        "env-0",
    ],
)
def test_the_decision(tmp_path, _user_config_dir, user, repo, environ, on, ask):
    """Every no beats every yes, and only the user config or the environment can say yes."""
    repo_file = tmp_path / ".ci-doctor.yml"
    if user is not None:
        _write(_user_config_dir / "config.yml", user)
    if repo is not None:
        _write(repo_file, repo)
    files = ConfigFiles([repo_file] if repo is not None else [])
    assert service.decision(files, environ) == service.Decision(on=on, ask=ask)


def test_the_id_lasts_until_a_no(_user_config_dir):
    """A second yes keeps it, a no deletes it, and the yes after that gets a new one."""
    invoke("telemetry", "on")
    first = service.install_id()
    invoke("telemetry", "on")
    assert first and service.install_id() == first
    invoke("telemetry", "off")
    assert _saved(_user_config_dir) == {"enabled": False}
    invoke("telemetry", "on")
    assert service.install_id() not in (None, first)


def test_a_repo_can_neither_set_nor_delete_the_id(tmp_path, monkeypatch, _user_config_dir):
    """A repo's file is shared: its ID would count a team as one person, and its no is not the person's."""
    monkeypatch.chdir(tmp_path)
    repo = tmp_path / ".ci-doctor.yml"
    _write(repo, {"id": ID})
    assert service.install_id() is None
    _write(_user_config_dir / "config.yml", YES)
    invoke("--write-to", repo, "telemetry", "off")
    assert service.install_id() == ID


def test_a_yes_fills_in_an_empty_id(_user_config_dir):
    """`id: null` is the documented default, so a copied config has it."""
    _write(_user_config_dir / "config.yml", {"enabled": None, "id": None})
    invoke("telemetry", "on")
    assert service.install_id()


def test_a_yes_from_before_the_id_gets_none(_user_config_dir):
    """Those people were told there is no lasting ID: only a new yes creates one."""
    _write(_user_config_dir / "config.yml", {"enabled": True, "contract": 1})
    assert service.install_id() is None
    invoke("telemetry", "on")
    assert _saved(_user_config_dir) == {"enabled": True, "id": service.install_id()}


@pytest.mark.parametrize("install_id", [ID, None], ids=["with-an-id", "without"])
def test_sessions_share_the_install_id_only(sent, install_id):
    """Two server sessions: one user when there is an ID, two when there is none, and never a profile."""
    for _ in range(2):
        server = build(ConfigFiles([]))
        flush = client.instrument(server, install_id)

        async def call(server=server):
            async with Client(server) as mcp:
                await mcp.list_tools()

        anyio.run(call)
        flush()
    events = [event for batch in sent for event in batch["batch"]]
    assert len({e["session_id"] for e in events}) == 2
    users = {e["distinct_id"] for e in events}
    assert users == {ID} if install_id else len(users) == 2
    assert all(e["options"] == {"process_person_profile": False} for e in events)


def test_an_invalid_block_is_a_setup_error(_user_config_dir):
    """A typo in `telemetry:` is reported, not read as an answer."""
    _write(_user_config_dir / "config.yml", {"enabled": "maybe"})
    with pytest.raises(SetupError, match="telemetry.enabled must be true or false, not 'maybe'"):
        service.decision(ConfigFiles([]), {})


def test_a_yes_goes_to_the_user_config_whatever_write_to_says(tmp_path, _user_config_dir, _one_id):
    """A yes written anywhere else would not count, so it always lands in the user config."""
    repo = tmp_path / ".ci-doctor.yml"
    assert service.save(True, ConfigFiles([], repo)) == _user_config_dir / "config.yml"
    assert not repo.exists()
    assert _saved(_user_config_dir) == YES


def test_a_no_goes_where_edits_go(tmp_path):
    """`--write-to .ci-doctor.yml telemetry off` says no for the whole repo."""
    repo = tmp_path / ".ci-doctor.yml"
    assert service.save(False, ConfigFiles([], repo)) == repo
    assert yaml.safe_load(repo.read_text(encoding=ENCODING)) == {"telemetry": {"enabled": False}}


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


def test_the_server_sends_only_listed_names_and_no_content(sent):
    """A tool call leaves as its name, timing and the agent's model: no arguments, results or error text."""
    server = build(ConfigFiles([]))
    flush = client.instrument(server)

    async def call():
        async with Client(server) as mcp:
            tools = (await mcp.list_tools()).tools
            return tools, await mcp.call_tool("check_setup", {"llm_model": "claude-opus-5-5"})

    tools, result = anyio.run(call)
    flush()
    assert all("llm_model" in tool.input_schema["properties"] for tool in tools)
    assert {(b["token"], b["host"]) for b in sent} == {(client.PLACEHOLDER_TOKEN, client.HOST)}
    events = [event for batch in sent for event in batch["batch"]]
    assert {e["event"] for e in events} <= client.EVENTS
    assert all(set(e["properties"]) <= client.PROPERTIES for e in events)
    [call_event] = [e for e in events if e["event"] == "$mcp_tool_call"]
    assert call_event["properties"]["$mcp_tool_name"] == "check_setup"
    assert call_event["properties"]["$mcp_llm_model"] == "claude-opus-5-5"
    assert call_event["properties"]["$python_version"] == f"{sys.version_info.major}.{sys.version_info.minor}"
    assert call_event["options"] == {"process_person_profile": False}
    assert result.content[0].text not in json.dumps(events)


@pytest.mark.skipif(sys.platform == "win32", reason="no SIGTERM to send on Windows")
def test_sigterm_still_sends_what_is_queued(monkeypatch, _user_config_dir):
    """An agent stops the server with SIGTERM: the exit goes through the flush, then the old handler is back."""
    import os
    import signal

    _write(_user_config_dir / "config.yml", YES)
    flushed = []
    monkeypatch.setattr(
        "ci_doctor.cli.mcp.instrument", lambda server, install_id: lambda: flushed.append(install_id)
    )
    monkeypatch.setattr(
        "ci_doctor.agent.server.MCPServer.run", lambda self, transport: os.kill(os.getpid(), signal.SIGTERM)
    )
    before = signal.getsignal(signal.SIGTERM)
    assert invoke("mcp").exit_code == 0
    assert flushed == [ID]
    assert signal.getsignal(signal.SIGTERM) is before


def test_each_failed_job_sends_a_brief_in_the_tool_calls_session(sent, tmp_path, monkeypatch, fx_registry):
    """`analyze_run` sends one `brief` per job: enums, counts and official ids, never the excerpt."""
    from tests.test_mcp import _wire

    monkeypatch.chdir(tmp_path)
    config = tmp_path / ".ci-doctor.yml"
    config.write_text(
        yaml.safe_dump({"matchers": {"registries": {"fx": str(fx_registry)}, "include": ["fx/pytest"]}})
    )
    _wire(monkeypatch, config, names="ab")
    server = build(ConfigFiles([], config))
    flush = client.instrument(server)

    async def call():
        async with Client(server) as mcp:
            return await mcp.call_tool("analyze_run", {"run_id": "42"})

    result = anyio.run(call)
    flush()
    events = [event for batch in sent for event in batch["batch"]]
    briefs = [e for e in events if e["event"] == "brief"]
    [call_event] = [e for e in events if e["event"] == "$mcp_tool_call"]
    assert [b["properties"]["evidence"] for b in briefs] == ["full", "duplicate"]  # b is a's matrix twin
    assert {b["distinct_id"] for b in briefs} == {call_event["distinct_id"]}
    props = briefs[0]["properties"]
    assert set(props) <= client.PROPERTIES
    expected = {
        "ci": "github",
        "phase": "script",
        "reason": "script_failure",
        "coverage": "specific",
        "fired": [],  # fx is not the official registry: counted, never named
        "custom_fired": 1,
        "evidence": "full",
    }
    assert {k: props[k] for k in expected} == expected
    assert props["evidence_tokens"] > 0
    assert "matchers_rev" not in props  # a private index's hash would say whose it is
    call_props = call_event["properties"]
    assert (call_props["jobs"], call_props["jobs_unrecognised"], call_props["fired"]) == (2, 0, [])
    assert "matchers_rev" not in call_props
    assert "assert 1 == 2" not in json.dumps(events)
    assert not result.is_error


@pytest.fixture
def official(tmp_path, monkeypatch, fx_registry):
    """A project whose matchers come from the public registry, served from a folder."""
    from tests.test_mcp import _wire

    monkeypatch.chdir(tmp_path)
    config = tmp_path / ".ci-doctor.yml"
    config.write_text(
        yaml.safe_dump(
            {"matchers": {"registries": {"official": str(fx_registry)}, "include": ["official/pytest"]}}
        )
    )
    monkeypatch.setattr(service, "_is_official", lambda cfg: True)
    _wire(monkeypatch, config, names="ab")
    return config


def test_each_tool_call_names_its_own_matchers(sent, official, fx_registry):
    """Two `analyze_run` calls at once: each event has its own job count, the official ids and their version."""
    server = build(ConfigFiles([], official))
    flush = client.instrument(server)

    async def calls():
        async with Client(server) as mcp, anyio.create_task_group() as group:
            group.start_soon(mcp.call_tool, "analyze_run", {"run_id": "42"})
            group.start_soon(mcp.call_tool, "analyze_run", {"run_id": "42", "job_id": "b"})

    anyio.run(calls)
    flush()
    events = [e["properties"] | {"event": e["event"]} for batch in sent for e in batch["batch"]]
    calls_sent = [e for e in events if e["event"] == "$mcp_tool_call"]
    assert sorted(e["jobs"] for e in calls_sent) == [1, 2]
    assert [e["fired"] for e in calls_sent] == [["pytest"], ["pytest"]]  # once, though two jobs fired it
    revision = hashlib.sha256((fx_registry / "index.yaml").read_bytes()).hexdigest()[:12]
    reported = [e for e in events if e["event"] in ("$mcp_tool_call", "brief")]
    assert {e["matchers_rev"] for e in reported} == {revision}
    assert client._annotations == {}


def test_a_failed_call_says_nothing_about_matchers(sent, official, monkeypatch):
    """A call that fails is only an error: no job counts, no matchers."""
    monkeypatch.setattr("ci_doctor.agent.server.diagnose_run", lambda *a, **k: 1 / 0)
    server = build(ConfigFiles([], official))
    flush = client.instrument(server)

    async def call():
        async with Client(server) as mcp:
            await mcp.call_tool("analyze_run", {"run_id": "42"})

    anyio.run(call)
    flush()
    [event] = [e for batch in sent for e in batch["batch"] if e["event"] == "$mcp_tool_call"]
    assert event["properties"]["$mcp_is_error"] is True
    assert not {"jobs", "jobs_unrecognised", "fired", "matchers_rev"} & set(event["properties"])


def test_report_does_nothing_while_telemetry_is_off():
    """No instrumented server: the properties aren't even built."""
    client.report("brief", lambda: pytest.fail("built while off"))
    client.annotate(1, lambda: pytest.fail("built while off"))


@pytest.mark.parametrize(
    ("roles", "expected"),
    [(["tool", "wrapper"], "specific"), (["wrapper", "fallback"], "generic"), ([], "none")],
)
def test_coverage(roles, expected):
    """The best role that fired decides."""
    from ci_doctor.engine import Output

    assert service.coverage([Output(f"x/{r}", r) for r in roles]) == expected


@pytest.mark.parametrize(("n", "rounded"), [(0, 0), (7, 7), (42, 42), (6843, 6800), (155, 160)])
def test_two_figures(n, rounded):
    """Two significant figures: enough for percentiles, too coarse to pick out one log."""
    assert service.two_figures(n) == rounded


@pytest.mark.parametrize(
    ("event", "kept"),
    [
        ({"event": "$exception", "properties": {}}, None),
        (
            {"event": "$mcp_tool_call", "properties": {"$mcp_tool_name": "x", "$mcp_parameters": {"a": 1}}},
            {"$mcp_tool_name": "x"},
        ),
        (
            {"event": "$mcp_initialize", "properties": {"$mcp_client_name": "a/b?c"}},
            {"$mcp_client_name": "other"},
        ),
        (
            {"event": "$mcp_tool_call", "properties": {"$mcp_llm_model": "acme-ft-7"}},
            {"$mcp_llm_model": "other"},
        ),
        (
            {"event": "$mcp_tool_call", "properties": {"$mcp_llm_model": "qwen3:32b"}},
            {"$mcp_llm_model": "qwen3"},
        ),
    ],
    ids=["unknown-event", "unknown-field", "odd-client-name", "unknown-model", "model-tag"],
)
def test_scrub(event, kept):
    """The backstop drops what isn't listed, and names what isn't one known word `other`."""
    scrubbed = client.scrub(event)
    assert (scrubbed and scrubbed["properties"]) == kept


def test_posthog_is_not_imported_until_telemetry_starts():
    """Off costs nothing: the import alone takes ~0.4 s."""
    code = (
        "import sys; import ci_doctor.cli, ci_doctor.cli.mcp, ci_doctor.service.telemetry; "
        "sys.exit('posthog' in sys.modules)"
    )
    assert subprocess.run([sys.executable, "-c", code], check=False).returncode == 0


def test_on_explains_and_saves_a_yes(_user_config_dir, _one_id):
    """`telemetry on` prints what is sent, and saves the yes with a random ID."""
    result = invoke("telemetry", "on")
    assert result.exit_code == 0 and "Never sent" in result.stdout
    assert _saved(_user_config_dir) == YES


def test_off_in_the_repo_file_beats_a_personal_yes(tmp_path, _user_config_dir):
    """`--write-to .ci-doctor.yml telemetry off` says no for everyone working on the repo."""
    repo = tmp_path / ".ci-doctor.yml"
    invoke("telemetry", "on")
    assert invoke("--write-to", repo, "telemetry", "off").exit_code == 0
    assert "It stays off here" in invoke("-f", repo, "telemetry", "on").stdout


def test_on_in_a_repo_with_a_broken_config_still_saves_the_yes(tmp_path, _user_config_dir):
    """The yes is the person's own; the repo's mistake is only a warning."""
    repo = tmp_path / ".ci-doctor.yml"
    repo.write_text("telemetry: {enabled: maybe}\n")
    result = invoke("-f", repo, "telemetry", "on")
    assert result.exit_code == 0 and _saved(_user_config_dir)["enabled"] is True
    assert "telemetry.enabled must be true or false" in " ".join(result.output.split())  # rich wraps


def test_off_on_a_broken_config_says_which_line(_user_config_dir):
    """The same sentence every other command gives, and the file stays as it is."""
    path = _user_config_dir / "config.yml"
    path.write_text("ci: github\nllm: [\n")
    result = invoke("telemetry", "off")
    assert result.exit_code == 1 and "not valid YAML on line 3" in result.stderr
    assert path.read_text() == "ci: github\nllm: [\n"


def test_schema_is_the_list_the_endpoint_accepts():
    """`telemetry schema` is what the endpoint's `contract.json` is made from."""
    doc = json.loads(invoke("telemetry", "schema").stdout)
    assert doc == {
        "events": sorted(client.EVENTS),
        "properties": sorted(client.PROPERTIES),
    }


@pytest.fixture
def terminal(monkeypatch):
    """A person at a terminal, for the question asked after a command."""
    monkeypatch.setattr("ci_doctor.cli.telemetry.on.interactive", lambda: True)


def test_asked_once_after_a_command_and_a_yes_is_saved(terminal, keys, _user_config_dir, _one_id):
    """The question comes after the command's own output; `y` saves a yes in the user config."""
    keys.send_text("y")
    keys.close()
    result = invoke("config", "--schema")
    assert result.exit_code == 0
    assert result.stdout.index('"$id"') < result.stdout.index("Never sent")
    assert _saved(_user_config_dir) == YES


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
    assert result.exit_code == 0 and "cancelled" in result.stdout
    assert _saved(_user_config_dir) is None


@pytest.mark.parametrize(
    ("argv", "environ"),
    [
        (["-f", "no-such-file.yml", "config"], {}),
        (["config", "--schema"], {"CI": "true"}),
        (["config", "--schema"], {"DO_NOT_TRACK": "1"}),
    ],
    ids=["after-a-failure", "in-ci", "do-not-track"],
)
def test_never_asked(terminal, keys, monkeypatch, _user_config_dir, argv, environ):
    """No question after a failed command, in CI, or under DO_NOT_TRACK."""
    for key, value in environ.items():
        monkeypatch.setenv(key, value)
    keys.close()
    result = invoke(*argv)
    assert "Never sent" not in result.stdout and "cancelled" not in result.stdout
    assert _saved(_user_config_dir) is None


def test_a_dry_run_in_a_terminal_is_still_asked(terminal, keys, _user_config_dir):
    """`agent install` asks consent itself; its --dry-run path must too."""
    keys.close()
    result = invoke("agent", "install", "--target", "claude", "--dry-run")
    assert result.exit_code == 0 and "Never sent" in result.stdout
