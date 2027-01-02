"""`ci-doctor agent install` and `uninstall`, for every agent, in a throwaway home and project.

`HOME` and the agents' own variables point into `tmp_path`, and `PATH` is empty so no
real agent is detected. Nothing here touches the developer's own configs.
"""

import json
import sys
import tomllib

import anyio
import pytest
import yaml
from mcp import Client

from ci_doctor.agent.harness.entry import READ_ONLY_TOOLS, SERVER
from ci_doctor.agent.harness.install import install, paths, uninstall
from ci_doctor.agent.harness.registry import TARGETS, found, select
from ci_doctor.agent.harness.targets.base import Location
from ci_doctor.agent.server import build
from ci_doctor.config.files import ConfigFiles
from ci_doctor.errors import SetupError
from tests.support import invoke

CASES = [(t.id, loc) for t in TARGETS.values() for loc in sorted(t.locations)]


@pytest.fixture
def home(tmp_path, monkeypatch):
    """A fake home and an empty project as the cwd; returns the home."""
    home, project = tmp_path / "home", tmp_path / "project"
    home.mkdir()
    project.mkdir()
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("USERPROFILE", str(home))  # Path.home() on Windows
    monkeypatch.setenv("PATH", "")
    for var in ("XDG_CONFIG_HOME", "HERMES_HOME", "CODEX_HOME", "PI_CODING_AGENT_DIR"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.chdir(project)
    return home


def _seed(path):
    """Put unrelated content in a file the agent target will edit, the way a user's file looks."""
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.suffix in (".json", ".jsonc"):
        path.write_text(
            json.dumps({"theme": "dark", "mcpServers": {"other": {"command": "x"}}}, indent=2) + "\n"
        )
    elif path.suffix == ".toml":
        path.write_text('# my settings\nmodel = "o3"\n\n[mcp_servers.other]\ncommand = "x"\n')
    elif path.suffix == ".yaml":
        path.write_text(
            yaml.safe_dump({"model": "x", "mcp_servers": {"other": {"command": "x"}}}, sort_keys=False)
        )
    else:
        path.write_text("# Team notes\n\nRun the tests with uv.\n")


def _owned(path):
    """Files the target owns outright (Kiro's steering file) have nothing of the user's to keep."""
    return path.name == "ci-doctor.md"


@pytest.mark.parametrize(("agent", "location"), CASES)
def test_install_is_repeatable_and_uninstall_restores_every_file(home, agent, location):
    """Install, install again (no change), uninstall: a file in the agent's own style is back byte for byte."""
    target = TARGETS[agent]
    seeded = {p: _seed(p) or p.read_text() for p in target.paths(location) if not _owned(p)}

    first = target.install(location, permissions=True)
    assert all(c.action in ("created", "updated") for c in first), first
    assert target.configured(location)
    assert all(c.action == "unchanged" for c in target.install(location, permissions=True))

    target.uninstall(location)
    assert not target.configured(location)
    assert {p: p.read_text() for p in seeded} == seeded
    assert not any(_owned(p) and p.exists() for p in target.paths(location))
    assert all(c.action == "absent" for c in target.uninstall(location))


@pytest.mark.parametrize(("agent", "location"), CASES)
def test_install_into_nothing_creates_files_that_parse(home, agent, location):
    """A first install on a clean machine writes config the agent can read."""
    target = TARGETS[agent]
    target.install(location, permissions=True)
    for path in target.paths(location):
        text = path.read_text()
        if path.suffix in (".json", ".jsonc"):
            json.loads(text)
        elif path.suffix == ".toml":
            tomllib.loads(text)
        elif path.suffix == ".yaml":
            yaml.safe_load(text)
        else:
            assert "analyze_run" in text
    assert target.configured(location)


@pytest.mark.parametrize(("agent", "location"), CASES)
def test_a_snippet_writes_nothing(home, agent, location):
    """The snippet names its file and holds the server, and no file is created."""
    snippet = TARGETS[agent].snippet(location)
    assert snippet.startswith("# Add to ") and SERVER in snippet
    assert not any(home.rglob("*")) and not any(home.parent.joinpath("project").rglob("*"))


def test_claude_allows_only_the_read_only_tools(home):
    """The tools that edit `.ci-doctor.yml` still ask; the user's own allow entries stay."""
    settings = home.parent / "project" / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text(json.dumps({"permissions": {"allow": ["Bash(ls)"]}}))
    TARGETS["claude"].install("local", permissions=True)
    allow = json.loads(settings.read_text())["permissions"]["allow"]
    assert allow == ["Bash(ls)", *(f"mcp__{SERVER}__{tool}" for tool in READ_ONLY_TOOLS)]

    TARGETS["claude"].uninstall("local")
    assert json.loads(settings.read_text())["permissions"]["allow"] == ["Bash(ls)"]


def test_no_permissions_writes_no_allow_list(home):
    """`--no-permissions` leaves Claude's settings alone."""
    TARGETS["claude"].install("local", permissions=False)
    assert not (home.parent / "project" / ".claude" / "settings.json").exists()


def test_the_allow_list_matches_the_servers_read_only_tools():
    """The tools ci-doctor auto-allows are exactly the ones the server marks read-only."""

    async def tools():
        async with Client(build(ConfigFiles([]))) as client:
            return (await client.list_tools()).tools

    read_only = {t.name for t in anyio.run(tools) if t.annotations.read_only_hint}
    assert read_only == set(READ_ONLY_TOOLS)


def test_cursor_is_told_which_project_to_serve(home):
    """Cursor starts servers outside the project, so both configs name it, with no path from this machine.

    A project's `.cursor/mcp.json` is committed: a teammate's Cursor must not get `/home/<you>/...`.
    """
    cursor = TARGETS["cursor"]
    for location in ("local", "global"):
        assert cursor.entry(location)["args"] == ["mcp", "--project", "${workspaceFolder}"]
    cursor.install("local", permissions=True)
    assert str(home) not in (home.parent / "project" / ".cursor" / "mcp.json").read_text()


def test_codex_keeps_the_users_env_table_across_reinstalls(home):
    """A token the user put in `[mcp_servers.ci-doctor.env]` survives install; uninstall removes it with ours."""
    config = home / ".codex" / "config.toml"
    TARGETS["codex"].install("global", permissions=True)
    config.write_text(config.read_text() + '\n[mcp_servers.ci-doctor.env]\nCI_DOCTOR_GITHUB_TOKEN = "t"\n')
    TARGETS["codex"].install("global", permissions=True)
    assert tomllib.loads(config.read_text())["mcp_servers"][SERVER]["env"] == {"CI_DOCTOR_GITHUB_TOKEN": "t"}

    TARGETS["codex"].uninstall("global")
    assert not config.exists()  # it held only ci-doctor's tables


def test_hermes_joins_a_cli_toolset_list_when_there_is_one(home):
    """A Hermes profile that lists its toolsets would hide ours, so it is added there and removed later."""
    config = home / ".hermes" / "config.yaml"
    config.parent.mkdir()
    config.write_text(yaml.safe_dump({"platform_toolsets": {"cli": ["hermes-cli"]}}))
    TARGETS["hermes"].install("global", permissions=True)
    assert yaml.safe_load(config.read_text())["platform_toolsets"]["cli"] == ["hermes-cli", "mcp-ci-doctor"]
    TARGETS["hermes"].uninstall("global")
    assert yaml.safe_load(config.read_text()) == {"platform_toolsets": {"cli": ["hermes-cli"]}}


@pytest.mark.parametrize(
    ("agent", "location", "file", "text", "reason"),
    [
        ("claude", "local", ".mcp.json", "{not json", "is not plain JSON"),
        ("opencode", "local", "opencode.jsonc", '{\n  // mine\n  "theme": "x"\n}\n', "files with comments"),
        (
            "hermes",
            "global",
            "~/.hermes/config.yaml",
            "mcp_servers: {other: {command: x}}\n",
            "written inline",
        ),
        ("codex", "global", "~/.codex/config.toml", "model = \n", "is not valid TOML on line 1"),
        (
            "codex",
            "global",
            "~/.codex/config.toml",
            'mcp_servers = {other = {command = "x"}}\n',
            "is written in a form",
        ),
        ("hermes", "global", "~/.hermes/config.yaml", "platform_toolsets: [a]\n", "written inline"),
        ("hermes", "global", "~/.hermes/config.yaml", "key: [s3cret\n", "is not valid YAML on line 2"),
    ],
)
def test_a_file_that_cannot_be_edited_safely_is_left_alone(home, agent, location, file, text, reason):
    """Unparseable, or with comments a rewrite would lose: skipped and reported, never clobbered."""
    path = home / file[2:] if file.startswith("~/") else home.parent / "project" / file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    [outcome] = install([TARGETS[agent]], location, permissions=True)
    [change] = [c for c in outcome.changes if c.path == path]
    assert change.action == "skipped" and reason in change.note and "s3cret" not in change.note
    assert path.read_text() == text


def test_a_global_only_agent_is_skipped_for_local(home):
    """Codex has no project config; asking for one says so instead of writing somewhere wrong."""
    [outcome] = install([TARGETS["codex"]], "local", permissions=True)
    assert outcome.changes == [] and "use --location global" in outcome.skipped
    assert uninstall([TARGETS["codex"]], "local")[0].skipped


def test_found_is_the_agents_on_this_machine_or_claude_code(home):
    """Detection looks for each agent's folder (its command is hidden by the empty PATH); none means Claude Code."""
    assert [t.id for t in found()] == ["claude"]
    (home / ".cursor").mkdir()
    (home / ".codex").mkdir()
    assert [t.id for t in found()] == ["cursor", "codex"]


def test_target_takes_auto_all_or_ids(home):
    """As CodeGraph: `auto` is what is found here (Claude Code if nothing), `all` every agent, else ids."""
    assert [t.id for t in select("auto")] == ["claude"]
    (home / ".cursor").mkdir()
    assert [t.id for t in select("auto")] == ["cursor"]
    assert len(select("all")) == len(TARGETS)
    assert [t.id for t in select("codex, claude")] == ["claude", "codex"]
    with pytest.raises(SetupError, match=r"Unknown agent 'vscode'\. Choose from: claude, .*, auto, all\.$"):
        select("vscode")
    with pytest.raises(SetupError, match="Did you mean claude"):
        select("cluade")


def test_from_a_script_with_no_target_install_writes_claude_code_when_nothing_is_found(home):
    """No terminal and no --target: the agents found here, Claude Code when none is."""
    code, _, _ = _run("install")
    assert code == 0 and (home.parent / "project" / ".mcp.json").exists()


# --- the commands -------------------------------------------------------------


def _run(*argv):
    """Run `ci-doctor --plain agent argv`; returns (exit code, stdout, stderr)."""
    result = invoke("--plain", "agent", *argv)
    return result.exit_code, result.stdout, result.stderr


def test_install_writes_the_project_config_and_says_what_it_did(home):
    """`agent install --target claude` writes `.mcp.json` here and lists every file."""
    code, out, _ = _run("install", "--target", "claude")
    assert code == 0
    assert json.loads((home.parent / "project" / ".mcp.json").read_text())["mcpServers"][SERVER]["args"] == [
        "mcp"
    ]
    assert "created ./.mcp.json" in out and "Restart your agents" in out

    code, out, _ = _run("uninstall", "--target", "claude")
    assert code == 0 and "removed ./.mcp.json" in out


def test_dry_run_shows_the_files_and_config_and_writes_nothing(home):
    """`--dry-run` names each file and prints the config to add; no file appears."""
    code, out, _ = _run("install", "--target", "codex,claude", "--location", "global", "--dry-run")
    assert code == 0 and "Dry run, nothing is written" in out
    assert "~/.codex/config.toml" in out and "[mcp_servers.ci-doctor]" in out
    assert "~/.claude.json" in out and '"mcpServers"' in out
    assert not any(home.rglob("*")) and not any(home.parent.joinpath("project").rglob("*"))


def test_dry_run_says_which_agents_have_no_config_there(home):
    """A global-only agent asked for a project install is shown as skipped, with the fix."""
    code, out, _ = _run("install", "--target", "codex", "--dry-run")
    assert code == 0 and "no per-project config; use --location global" in out
    assert not any(home.parent.joinpath("project").rglob("*"))


def test_an_unknown_target_is_a_usage_error(home):
    """A typo in `--target` names the choices instead of crashing."""
    code, _, err = _run("install", "--target", "vscode", "--dry-run")
    assert code == 1 and "claude" in err and "internal error" not in err


def test_from_a_script_install_writes_what_its_flags_name(home):
    """No terminal to ask in: the flags are the decision, so the files are listed and written."""
    code, out, _ = _run("install", "--target", "claude")
    assert code == 0 and "This will add ci-doctor to" in out
    assert (home.parent / "project" / ".mcp.json").exists()


def test_a_skipped_file_prints_the_snippet_and_exits_1(home):
    """The rest is done; the file left alone gets the config to add by hand, and the exit says so."""
    (home.parent / "project" / ".mcp.json").write_text("{not json")
    code, out, err = _run("install", "--target", "claude")
    assert code == 1 and "couldn't edit ./.mcp.json" in err and "--target claude" in err
    assert "Add this by hand" in out and '"ci-doctor"' in out
    assert (home.parent / "project" / ".claude" / "CLAUDE.md").exists()  # the rest was still done


def test_a_settings_file_left_alone_says_what_to_add_to_it(home):
    """The server config was written, so it is not shown; the allow list is what is missing."""
    settings = home.parent / "project" / ".claude" / "settings.json"
    settings.parent.mkdir()
    settings.write_text('{"permissions": {"allow": "x"}}')
    code, out, err = _run("install", "--target", "claude")
    assert code == 1 and "couldn't edit ./.claude/settings.json" in err
    assert "Add this by hand" not in out and f"mcp__{SERVER}__analyze_run" in out


def test_a_file_that_cannot_be_read_does_not_stop_the_others(home):
    """Not UTF-8, or a file where a folder should be: each is reported, and the next agent is still set up."""
    project = home.parent / "project"
    (project / ".mcp.json").write_bytes(b"\xff\xfe{}")
    (project / ".claude").write_text("")
    code, out, err = _run("install", "--target", "claude,cursor")
    assert code == 1 and "isn't UTF-8 text" in out and "internal error" not in err
    assert "./.mcp.json, ./.claude/CLAUDE.md, ./.claude/settings.json" in err
    assert (project / ".cursor" / "mcp.json").exists()


def test_a_file_that_cannot_be_written_does_not_stop_the_others(home, monkeypatch):
    """`atomic_write` refuses with a `SetupError`; the other files still get theirs."""

    def refuse(path, _text):
        raise SetupError(f"{path}: cannot write")

    monkeypatch.setattr("ci_doctor.lib.edit.atomic_write", refuse)
    assert [c.action for c in TARGETS["claude"].install("local", permissions=True)] == ["skipped"] * 3


@pytest.mark.parametrize(
    ("agent", "location", "file", "text"),
    [
        ("claude", "local", ".mcp.json", '{\n  // mine\n  "mcpServers": {"ci-doctor": {}}\n}\n'),
        ("codex", "global", "~/.codex/config.toml", 'mcp_servers = {ci-doctor = {command = "x"}}\n'),
        ("hermes", "global", "~/.hermes/config.yaml", "mcp_servers:\n  ci-doctor: {command: x}\na: [\n"),
    ],
)
def test_uninstall_never_calls_a_file_it_cannot_edit_clean(home, agent, location, file, text):
    """ci-doctor is still in there: say where, exit 1, and don't tell them to add it."""
    path = home / file[2:] if file.startswith("~/") else home.parent / "project" / file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    code, out, err = _run("uninstall", "--location", location)
    assert code == 1 and f"may still be in {file if file[0] == '~' else './' + file}" in err
    assert "Add this by hand" not in out and path.read_text() == text


@pytest.mark.parametrize(
    ("agent", "file", "text"),
    [
        ("codex", "config.toml", "mcp_servers = 3\n"),
        ("hermes", "config.yaml", "mcp_servers: 3\n"),
        ("cursor", "mcp.json", '{"mcpServers": null}\n'),
    ],
)
def test_servers_of_another_shape_are_not_ours(home, agent, file, text):
    """A config the agent itself would refuse doesn't crash the search for ci-doctor in it."""
    path = home / f".{agent}" / file
    path.parent.mkdir()
    path.write_text(text)
    assert not TARGETS[agent].present("global")


def test_an_empty_servers_key_is_filled_in(home):
    """`mcpServers: null` and a bare `mcp_servers:` hold nothing to lose."""
    for agent, file, text in (
        ("cursor", "mcp.json", '{"mcpServers": null}'),
        ("hermes", "config.yaml", "mcp_servers:\n"),
    ):
        path = home / f".{agent}" / file
        path.parent.mkdir()
        path.write_text(text)
        [change] = TARGETS[agent].install("global", permissions=True)
        assert change.action == "updated" and TARGETS[agent].configured("global")


def test_installing_nothing_is_a_failure(home):
    """A global-only agent without `--location global`, or an empty `--target`: exit 1, and how to fix it."""
    code, out, err = _run("install", "--target", "codex")
    assert code == 1 and "`ci-doctor agent install --target codex --location global`" in err
    assert "Restart your agents" not in out
    for command in ("install", "uninstall"):
        code, _, err = _run(command, "--target", "")
        assert code == 1 and "--target is empty" in err
    assert not any(home.parent.joinpath("project").rglob("*"))


def test_uninstall_points_at_the_other_location(home):
    """Nothing in the project, but the user's own config has it."""
    _run("install", "--target", "codex", "--location", "global")
    code, out, _ = _run("uninstall")
    assert code == 0 and "nothing to remove" in out and "agent uninstall --location global" in out


def test_serving_a_project_that_does_not_exist_fails(home):
    """`ci-doctor mcp --project` must name a folder."""
    result = invoke("--plain", "mcp", "--project", "nowhere")
    assert result.exit_code == 1 and "isn't a folder" in result.stderr


HERMES_WITH_COMMENTS = """\
# Hermes settings
model: gpt-x  # the default model

mcp_servers:
    # code search
    other:
        command: x

# toolsets for the CLI
platform_toolsets:
    cli:
    - hermes-cli
"""


def test_hermes_keeps_comments_and_its_own_indent(home):
    """Edited as text: comments and 4-space indent stay, and uninstall gives back the same bytes."""
    config = home / ".hermes" / "config.yaml"
    config.parent.mkdir()
    config.write_text(HERMES_WITH_COMMENTS)
    [change] = TARGETS["hermes"].install("global", permissions=True)
    assert change.action == "updated"
    text = config.read_text()
    assert "# code search" in text and "# toolsets for the CLI" in text and "    ci-doctor:" in text
    data = yaml.safe_load(text)
    assert data["mcp_servers"][SERVER]["args"] == ["mcp"]
    assert data["platform_toolsets"]["cli"] == ["hermes-cli", "mcp-ci-doctor"]

    TARGETS["hermes"].uninstall("global")
    assert config.read_text() == HERMES_WITH_COMMENTS


@pytest.mark.parametrize(("agent", "location"), CASES)
def test_a_clean_machine_keeps_nothing_of_ci_doctor_after_uninstall(home, agent, location):
    """Instructions, TOML and YAML files left empty are deleted; a JSON config stays, holding nothing of ours."""
    TARGETS[agent].install(location, permissions=True)
    TARGETS[agent].uninstall(location)
    for path in (p for p in home.parent.rglob("*") if p.is_file()):
        assert path.suffix in (".json", ".jsonc"), path
        text = path.read_text()
        assert SERVER not in text, path
        assert json.loads(text) in ({}, {"$schema": "https://opencode.ai/config.json"}), path


def test_uninstall_lists_only_the_agents_that_have_ci_doctor(home):
    """With nothing installed it says so; after one install it names only that agent."""
    code, out, _ = _run("uninstall")
    assert code == 0 and "nothing to remove" in out

    _run("install", "--target", "gemini")
    code, out, _ = _run("uninstall")
    assert code == 0 and "Gemini CLI" in out and "Claude Code" not in out and "Cursor" not in out


def test_leftover_instructions_alone_still_count_as_installed(home):
    """An instructions block whose server entry was removed by hand is still found and removed."""
    TARGETS["gemini"].install("local", permissions=True)
    (home.parent / "project" / ".gemini" / "settings.json").unlink()
    assert TARGETS["gemini"].present("local")
    TARGETS["gemini"].uninstall("local")
    assert not TARGETS["gemini"].present("local")


@pytest.mark.parametrize(
    ("agent", "location", "file", "text", "after"),
    [
        ("antigravity", "global", "~/.gemini/antigravity/mcp_config.json", '{\n  "mcpServers": {}\n}\n', {}),
        ("antigravity", "global", "~/.gemini/antigravity/mcp_config.json", '{\n  "mcpServers": {}\n}', {}),
        ("claude", "local", ".claude/settings.json", "{}\n", {}),
        ("cursor", "local", ".cursor/mcp.json", "{}\n", {}),
        ("gemini", "global", "~/.gemini/settings.json", '{\n    "theme": "dark"\n}\n', {"theme": "dark"}),
        ("cursor", "global", "~/.cursor/mcp.json", '{\n\t"mcpServers": {}\n}\n', {}),
        ("cursor", "global", "~/.cursor/mcp.json", '{"mcpServers":{}}', {}),
        (
            "gemini",
            "global",
            "~/.gemini/settings.json",
            '{"theme": "dark", "mcpServers": {}}\n',
            {"theme": "dark"},
        ),
    ],
)
def test_a_users_nearly_empty_json_file_survives_uninstall(home, agent, location, file, text, after):
    """Found on a real machine: Antigravity's own `{"mcpServers": {}}` was deleted.

    A JSON config is never deleted, since the agent manages it. Uninstall keeps the
    user's data and drops only the containers it leaves empty.
    """
    path = home / file[2:] if file.startswith("~/") else home.parent / "project" / file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    TARGETS[agent].install(location, permissions=True)
    TARGETS[agent].uninstall(location)
    assert json.loads(path.read_text()) == after


def test_an_instructions_file_left_empty_is_deleted(home):
    """A GEMINI.md that held only ci-doctor's block has nothing of the user's left to keep."""
    notes = home / ".gemini" / "GEMINI.md"
    notes.parent.mkdir(parents=True)
    notes.write_text("")
    TARGETS["gemini"].install("global", permissions=True)
    TARGETS["gemini"].uninstall("global")
    assert not notes.exists()


def test_uninstall_keeps_the_users_own_entries_in_a_container(home):
    """Only ci-doctor's entry goes: `mcpServers` stays while the user's server is in it."""
    mcp = home.parent / "project" / ".mcp.json"
    mcp.write_text(json.dumps({"mcpServers": {"other": {"command": "x"}}}) + "\n")
    TARGETS["claude"].install("local", permissions=True)
    TARGETS["claude"].uninstall("local")
    assert json.loads(mcp.read_text()) == {"mcpServers": {"other": {"command": "x"}}}


def test_install_warns_when_agents_cannot_find_ci_doctor(home, monkeypatch):
    """Agents start the server by name; if `ci-doctor` is not on PATH, say so and how to fix it."""
    code, out, _ = _run("install", "--target", "claude")
    assert code == 0 and "`ci-doctor` is not on your PATH" in out and "uv tool install ci-doctorr" in out

    bin_dir = home / "bin"
    bin_dir.mkdir()
    binary = bin_dir / ("ci-doctor.exe" if sys.platform == "win32" else "ci-doctor")
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    monkeypatch.setenv("PATH", str(bin_dir))
    code, out, _ = _run("install", "--target", "claude")
    assert code == 0 and "not on your PATH" not in out


def test_antigravity_uninstall_finds_an_entry_left_in_its_old_config(home):
    """Install, then Antigravity moves to its new config: uninstall must still find the old entry."""
    (home / ".gemini" / "antigravity").mkdir(parents=True)
    TARGETS["antigravity"].install("global", permissions=True)
    (home / ".gemini" / "config").mkdir()
    (home / ".gemini" / "config" / ".migrated").touch()
    assert TARGETS["antigravity"].present("global")

    code, out, _ = _run("uninstall", "--location", "global")
    assert code == 0 and "Antigravity" in out
    assert not TARGETS["antigravity"].present("global")


def test_pi_install_names_the_extension_it_needs(home):
    """Pi has no MCP of its own: the server goes in its `mcp.json`, and install says to add the adapter."""
    code, out, _ = _run("install", "--target", "pi", "--location", "global")
    config = json.loads((home / ".pi" / "agent" / "mcp.json").read_text())
    assert code == 0 and config["mcpServers"][SERVER] == {"command": "ci-doctor", "args": ["mcp"]}
    assert "analyze_run" in (home / ".pi" / "agent" / "AGENTS.md").read_text()
    assert "pi install npm:pi-mcp-adapter" in out


def test_pi_follows_its_agent_dir(home, monkeypatch):
    """`PI_CODING_AGENT_DIR` moves pi's whole agent folder, and the config moves with it."""
    monkeypatch.setenv("PI_CODING_AGENT_DIR", str(home / "elsewhere"))
    TARGETS["pi"].install("global", permissions=True)
    assert (home / "elsewhere" / "mcp.json").exists() and not (home / ".pi").exists()


DOWN, SPACE, ENTER = "\x1b[B", " ", "\r"


def _answer(monkeypatch, keys, typed, *argv):
    """Run `ci-doctor agent <argv>` (`install` by default) in a terminal, typing `typed` then ending input.

    Returns:
        The exit code and stdout.
    """
    argv = argv or ("install",)
    monkeypatch.setattr(f"ci_doctor.cli.agent.{argv[0]}.interactive", lambda: True)
    keys.send_text(typed)
    keys.close()
    result = invoke("--no-color", "agent", *argv)
    return result.exit_code, result.stdout


def test_with_no_flags_it_asks_and_enter_takes_every_default(home, monkeypatch, keys):
    """Nothing found here, so Claude Code is ticked; Enter four times installs it in this project."""
    code, _ = _answer(monkeypatch, keys, ENTER * 4)
    project = home.parent / "project"
    assert code == 0
    assert SERVER in json.loads((project / ".mcp.json").read_text())["mcpServers"]
    allow = json.loads((project / ".claude" / "settings.json").read_text())["permissions"]["allow"]
    assert allow == [f"mcp__{SERVER}__{tool}" for tool in READ_ONLY_TOOLS]


def test_the_answers_choose_the_agents_and_the_location(home, monkeypatch, keys):
    """Untick Claude, tick Cursor, pick "All my projects": no allow-list question, Cursor's own file."""
    code, _ = _answer(monkeypatch, keys, SPACE + DOWN + SPACE + ENTER + DOWN + ENTER + ENTER)
    assert code == 0
    assert SERVER in json.loads((home / ".cursor" / "mcp.json").read_text())["mcpServers"]
    assert not (home.parent / "project" / ".mcp.json").exists()


def test_a_global_only_pick_is_not_asked_where(home, monkeypatch, keys):
    """Codex has no project config, so the location question is skipped with a note."""
    code, out = _answer(monkeypatch, keys, SPACE + DOWN + DOWN + SPACE + ENTER + ENTER)
    assert code == 0 and "no project config" in out
    assert "[mcp_servers.ci-doctor]" in (home / ".codex" / "config.toml").read_text()


@pytest.mark.parametrize(
    ("typed", "message"),
    [
        (
            ENTER * 3 + "n",
            "◇  Write 3 files? · no",
        ),
        (SPACE + ENTER, "◇  Which agents should ci-doctor configure? · none"),
        (ENTER, "■  Where? · cancelled"),
    ],
)
def test_saying_no_picking_nothing_or_cancelling_writes_nothing(home, monkeypatch, keys, typed, message):
    """No at the end, an empty pick, or end of input: exit 0 and no file anywhere."""
    code, out = _answer(monkeypatch, keys, typed)
    assert code == 0 and message in out and out.rstrip().endswith(("└  Nothing written.", "└  Stopped."))
    assert not [p for p in home.parent.rglob("*") if p.is_file()]


def test_the_answers_end_in_one_line_per_action(home, monkeypatch, keys):
    """One frame: the answers, one line for what was created, then the outro."""
    code, out = _answer(monkeypatch, keys, ENTER * 4)
    assert code == 0 and out.startswith("┌  ci-doctor")
    assert "◇  Created ./.mcp.json · ./.claude/CLAUDE.md · ./.claude/settings.json" in out
    assert out.rstrip().endswith("└  Done. Restart your agents to load ci-doctor.")


def test_running_it_again_is_already_set_up(home, monkeypatch, keys):
    """Unchanged files fold into one line naming the agents."""
    TARGETS["claude"].install("local", permissions=True)
    _, out = _answer(monkeypatch, keys, ENTER * 4)
    assert "◇  Already set up · Claude Code" in out and "Created" not in out


def test_a_file_it_cannot_edit_still_shows_the_snippet(home, monkeypatch, keys):
    """A config it can't parse is left alone, flagged, with the snippet to add by hand; exit 1."""
    (home.parent / "project" / ".mcp.json").write_text("{ not json")
    code, out = _answer(monkeypatch, keys, ENTER * 4)
    assert code == 1 and "▲  left ./.mcp.json as it was" in out and "Add this by hand" in out
    assert '\n{\n  "mcpServers"' in out, "the snippet is pasted as is: no rail in front of it"


def test_any_flag_skips_the_questions(home, monkeypatch, keys):
    """A flag means a script or a decision already made: nothing is read from the terminal."""
    code, _ = _answer(monkeypatch, keys, "", "install", "--target", "cursor")
    assert code == 0
    assert (home.parent / "project" / ".cursor" / "mcp.json").exists()


@pytest.mark.parametrize(("typed", "kept"), [("n", True), (ENTER, False)])
def test_uninstall_with_no_flags_asks_before_removing(home, monkeypatch, keys, typed, kept):
    """In a terminal, "n" leaves the files alone and Enter removes ci-doctor."""
    TARGETS["claude"].install("local", permissions=True)
    code, out = _answer(monkeypatch, keys, typed, "uninstall")
    config = home.parent / "project" / ".mcp.json"
    assert code == 0 and "Remove ci-doctor from" in out
    assert (SERVER in json.loads(config.read_text()).get("mcpServers", {})) is kept


def test_paths_lists_each_file_once_and_skips_agents_without_that_config(home):
    """What a confirm names: every file the agents write at a location, shared ones once."""
    claude, codex = TARGETS["claude"], TARGETS["codex"]
    assert paths([claude, codex, claude], Location.LOCAL) == claude.paths(Location.LOCAL)
