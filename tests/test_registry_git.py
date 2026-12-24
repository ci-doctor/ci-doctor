"""`git+https://` registries: the real git, with `https://git.test/` mapped to a folder."""

import os
import subprocess

import pytest

from ci_doctor.config.schemas.matchers import MatchersConfig
from ci_doctor.errors import SetupError
from ci_doctor.matchers.registry.resolve import load, registry_dir
from ci_doctor.matchers.registry.transports import git
from tests import support

TOKEN = "s3cret"  # noqa: S105 - a made-up token


@pytest.fixture
def repo(tmp_path, monkeypatch):
    """`https://git.test/repo`: a registry in `reg/` on branch `feat/x`, tagged `v1`; `main` has none."""
    config = tmp_path / "gitconfig"
    config.write_text(
        f'[url "{tmp_path.as_uri()}/"]\n\tinsteadOf = https://git.test/\n'
        "[user]\n\tname = t\n\temail = t@example.test\n"
        "[core]\n\tautocrlf = true\n"  # Git for Windows' default; the clone must not follow it
    )
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    root = tmp_path / "repo"
    support.py_registry(root / "reg")
    for args in (
        ["init", "--quiet", "--initial-branch=main"],
        ["commit", "--quiet", "--allow-empty", "--message=empty"],
        ["checkout", "--quiet", "-b", "feat/x"],
        ["add", "."],
        ["commit", "--quiet", "--message=registry"],
        ["tag", "v1"],
        ["checkout", "--quiet", "main"],
    ):
        subprocess.run(["git", "-c", "core.autocrlf=false", *args], cwd=root, check=True)  # noqa: S607


@pytest.mark.parametrize("ref", ["feat/x", "v1"])
def test_a_registry_loads_from_a_folder_at_a_ref(repo, ref):
    """A branch, slashes included, or a tag."""
    location = f"git+https://git.test/repo@{ref}#subdirectory=reg"
    cfg = MatchersConfig(registries={"fx": location}, include=["fx/all"])
    assert len(load(cfg)) == 2


@pytest.mark.parametrize(
    ("location", "why"),
    [
        ("git+https://git.test/repo@nope", "Remote branch nope not found"),
        ("git+https://git.test/repo#subdirectory=../..", "outside the registry"),
        ("git+https://user:s3cret@git.test/repo", "keep credentials out"),
    ],
)
def test_a_bad_location_says_why(repo, location, why):
    """Git's own message, or ours; never the credentials."""
    with pytest.raises(SetupError, match=why) as err:
        registry_dir("r", location)
    assert TOKEN not in str(err.value)


@pytest.mark.parametrize("server", ["CI_SERVER_URL", "GITHUB_SERVER_URL"])
@pytest.mark.parametrize(
    ("host", "sent"), [("git.test", True), ("evil.test", False), ("git.test.evil.test", False)]
)
def test_the_token_goes_to_the_server_running_the_job_only(monkeypatch, tmp_path, server, host, sent):
    """Re-pointing the registry in a pull request must not hand the token over."""
    options = git._config({server: "https://git.test", "CI_DOCTOR_MATCHERS_TOKEN": TOKEN})
    assert TOKEN not in str(options)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "none"))
    asked = subprocess.run(
        ["git", *options, "credential", "fill"],  # noqa: S607
        env={**os.environ, "CI_DOCTOR_MATCHERS_TOKEN": TOKEN, "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": ""},
        input=f"protocol=https\nhost={host}\n\n",
        capture_output=True,
        text=True,
        check=False,
    )
    assert (f"password={TOKEN}" in asked.stdout) is sent
