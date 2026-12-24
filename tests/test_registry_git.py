"""`git+https://` registries: what is downloaded, from which commit, and who gets the token.

Offline: git's own `url.<base>.insteadOf` maps `https://git.test/` to a folder, so the
real git runs, and `git credential fill` shows what it would send without a server.
"""

import os
import subprocess
from pathlib import Path

import httpx
import pytest

from ci_doctor.config.schemas.matchers import MatchersConfig
from ci_doctor.errors import SetupError
from ci_doctor.matchers.registry.resolve import load, registry_dir
from ci_doctor.matchers.registry.transports import Unreachable, git, transport_for
from tests import support

URL = "git+https://git.test/acme/matchers"
TOKEN = "s3cret"  # noqa: S105 - a made-up token


def _git(where: Path, *args: str) -> str:
    who = ["-c", "user.name=t", "-c", "user.email=t@example.test", "-c", "commit.gpgsign=false"]
    return subprocess.run(
        ["git", "-C", where, *who, *args],  # noqa: S607
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()


@pytest.fixture(autouse=True)
def _environ(monkeypatch, tmp_path):
    """No git config or CI variables of the machine's, and `https://git.test/` served from `tmp_path`."""
    for name in (
        git.TOKEN_ENV,
        git.HOST_ENV,
        "CI_SERVER_URL",
        "CI_JOB_TOKEN",
        "GITHUB_SERVER_URL",
        "GIT_CONFIG_COUNT",
    ):
        monkeypatch.delenv(name, raising=False)
    config = tmp_path / "gitconfig"
    config.write_text(f'[url "{tmp_path.as_uri()}/"]\n\tinsteadOf = https://git.test/\n')
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(config))
    monkeypatch.setenv("GIT_CONFIG_NOSYSTEM", "1")


@pytest.fixture
def repo(tmp_path):
    """A registry at the root of a repository on `main`, tagged `v1` (annotated)."""
    root = support.py_registry(tmp_path / "acme" / "matchers")
    _git(root, "init", "--quiet", "--initial-branch=main")
    _git(root, "add", "-A")
    _git(root, "commit", "--quiet", "-m", "one")
    _git(root, "tag", "-a", "v1", "-m", "v1")
    return root


@pytest.fixture
def commands(monkeypatch):
    """The git subcommands ci-doctor runs."""
    seen, real = [], subprocess.run

    def run(cmd, **kw):
        seen.append(cmd[3] if cmd[1] == "-C" else cmd[1])
        return real(cmd, **kw)

    monkeypatch.setattr(git.subprocess, "run", run)
    return seen


def _cfg(tmp_path, location=URL) -> MatchersConfig:
    return MatchersConfig(registries={"fx": location}, include=["fx/all"], cache_dir=str(tmp_path / "cache"))


def _move(repo: Path) -> None:
    """A commit on `main` that breaks the registry, so reading it shows."""
    (repo / "index.yaml").write_text("matchers: 1\n")
    _git(repo, "commit", "--quiet", "-am", "two")


def test_a_run_downloads_once_and_a_warm_one_only_asks_for_the_commit(tmp_path, repo, commands):
    """An unmoved ref costs one `ls-remote`; every file comes from the cache."""
    cold = [m.id for m in load(_cfg(tmp_path))]
    assert len(cold) == 2
    assert commands.count("ls-remote") == commands.count("fetch") == 1
    commands.clear()
    assert [m.id for m in load(_cfg(tmp_path))] == cold
    assert commands == ["ls-remote"]


@pytest.mark.parametrize("ref", ["v1", "refs/tags/v1", "commit"])
def test_a_pinned_ref_ignores_later_commits(tmp_path, repo, ref):
    """An annotated tag, by either name, and a full commit hash."""
    ref = _git(repo, "rev-parse", "HEAD") if ref == "commit" else ref
    _move(repo)
    assert len(load(_cfg(tmp_path, f"{URL}@{ref}"))) == 2
    with pytest.raises(SetupError, match=r"index\.yaml"):
        load(_cfg(tmp_path, f"{URL}@main"))


def test_a_cached_commit_needs_no_host_at_all(tmp_path, repo, commands):
    """A hash can't move, so a warm run doesn't even ask."""
    cfg = _cfg(tmp_path, f"{URL}@{_git(repo, 'rev-parse', 'HEAD')}")
    load(cfg)
    commands.clear()
    load(cfg)
    assert commands == []


def test_a_branch_with_a_slash_and_a_folder(tmp_path):
    """`#subdirectory=` picks the folder; the ref may contain slashes."""
    root = tmp_path / "acme" / "tools"
    support.py_registry(root / "ci" / "matchers")
    _git(root, "init", "--quiet", "--initial-branch=feat/x")
    _git(root, "add", "-A")
    _git(root, "commit", "--quiet", "-m", "one")
    location = "git+https://git.test/acme/tools@feat/x#subdirectory=ci/matchers"
    assert len(load(_cfg(tmp_path, location))) == 2


def test_an_unknown_ref_and_a_missing_file_are_named(tmp_path, repo):
    """Both are the setup's mistake."""
    with pytest.raises(SetupError, match="no branch or tag 'v9'"):
        load(_cfg(tmp_path, f"{URL}@v9"))
    with pytest.raises(SetupError, match=r"nope/index\.yaml is not a file"):
        load(_cfg(tmp_path, f"{URL}#subdirectory=nope"))


def test_the_config_of_the_checkout_it_runs_in_is_ignored(tmp_path, repo, monkeypatch):
    """`actions/checkout` leaves its own token there, which can't read another repository."""
    here = tmp_path / "here"
    here.mkdir()
    _git(here, "init", "--quiet")
    _git(here, "config", "url.file:///nowhere/.insteadOf", "https://git.test/acme/")
    monkeypatch.chdir(here)
    assert len(load(_cfg(tmp_path))) == 2


def test_a_file_over_the_cap_is_refused_unread(repo):
    """The size is asked for first."""
    transport = transport_for(URL)
    with httpx.Client() as client, pytest.raises(SetupError, match="over the 10-byte cap"):
        transport.read("fx", URL, "index.yaml", cap=10, client=client)


def test_the_download_goes_with_the_run(tmp_path, repo, monkeypatch):
    """Nothing is left in the temporary directory."""
    tmp = tmp_path / "tmp"
    tmp.mkdir()
    monkeypatch.setattr(git.tempfile, "tempdir", str(tmp))
    load(_cfg(tmp_path))
    assert list(tmp.iterdir()) == []


def _fails(monkeypatch, stderr: str) -> None:
    done = subprocess.CompletedProcess([], 128, b"", stderr.encode())
    monkeypatch.setattr(git.subprocess, "run", lambda *_a, **_kw: done)


def test_an_outage_falls_back_to_the_cached_index(tmp_path, repo, monkeypatch):
    """Like an http registry's."""
    warm = [m.id for m in load(_cfg(tmp_path))]
    _fails(monkeypatch, "fatal: unable to access 'https://git.test/': Could not resolve host: git.test")
    assert [m.id for m in load(_cfg(tmp_path))] == warm


@pytest.mark.parametrize(
    ("env", "why"),
    [
        ({}, "needs git credentials for git.test, or a token in CI_DOCTOR_MATCHERS_TOKEN"),
        ({git.TOKEN_ENV: TOKEN}, "was not sent to git.test: set CI_DOCTOR_MATCHERS_TOKEN_HOST=git.test"),
        ({git.TOKEN_ENV: TOKEN, git.HOST_ENV: "git.test"}, "CI_DOCTOR_MATCHERS_TOKEN can read"),
        ({"CI_JOB_TOKEN": TOKEN, "CI_SERVER_URL": "https://git.test"}, "allowlist"),
    ],
)
def test_a_refusal_says_what_to_check(tmp_path, monkeypatch, env, why):
    """Hosts present a private repository as a missing one, which alone explains nothing."""
    for name, value in env.items():
        monkeypatch.setenv(name, value)
    _fails(monkeypatch, "remote: Repository not found.\nfatal: Authentication failed for 'https://git.test/'")
    with pytest.raises(SetupError, match=why) as err:
        load(_cfg(tmp_path))
    assert not isinstance(err.value, Unreachable)
    assert TOKEN not in str(err.value)


def test_a_machine_without_git_says_so(tmp_path, monkeypatch):
    """The slim Python images have none."""

    def missing(*_a, **_kw):
        raise FileNotFoundError("git")

    monkeypatch.setattr(git.subprocess, "run", missing)
    with pytest.raises(SetupError, match="needs git, which is not installed"):
        load(_cfg(tmp_path))


def _offered(url: str, asked: str | None = None, **environ: str) -> str:
    """What git would send `asked` (by default `url`'s host) in the environment ci-doctor gives it for `url`."""
    host = asked or url.split("/")[2]
    proc = subprocess.run(
        ["git", "credential", "fill"],  # noqa: S607
        input=f"protocol=https\nhost={host}\n\n",
        env=git._environment(url, 10, {**os.environ, **environ}),
        capture_output=True,
        text=True,
        check=False,
    )
    return proc.stdout


GITLAB = {"CI_SERVER_URL": "https://git.corp.test:8443", "CI_JOB_TOKEN": "job"}
GITHUB = {"GITHUB_SERVER_URL": "https://github.com", git.TOKEN_ENV: TOKEN}


def test_a_gitlab_job_offers_its_own_token_to_its_own_server():
    """Nothing to configure; a token set on purpose wins."""
    url = "https://git.corp.test:8443/a/b"
    out = _offered(url, **GITLAB)
    assert "username=gitlab-ci-token\npassword=job\n" in out
    assert f"password={TOKEN}\n" in _offered(url, **GITLAB, **{git.TOKEN_ENV: TOKEN})


def test_the_token_goes_to_the_jobs_server_or_the_host_named():
    """By default the server running the job; `CI_DOCTOR_MATCHERS_TOKEN_HOST` names another."""
    assert f"password={TOKEN}\n" in _offered("https://github.com/a/b", **GITHUB)
    assert f"password={TOKEN}\n" in _offered(
        "https://gitlab.com/a/b", **GITHUB, **{git.HOST_ENV: "gitlab.com"}
    )


@pytest.mark.parametrize(
    "env", [GITLAB, GITHUB, {git.TOKEN_ENV: TOKEN}, GITHUB | {git.HOST_ENV: "gitlab.com"}]
)
@pytest.mark.parametrize("host", ["evil.test", "github.com.evil.test", "git.corp.test"])
def test_no_other_host_is_offered_a_token(env, host):
    """Re-pointing the registry in a pull request must not hand the token over."""
    assert "password" not in _offered(f"https://{host}/a/b", **env)


def test_a_redirect_is_not_offered_the_token():
    """The helper answers for its host alone, whatever repository git was started for."""
    assert "password" not in _offered("https://github.com/a/b", asked="evil.test", **GITHUB)


def test_the_token_is_never_an_argument_or_a_config_value():
    """Arguments show in `ps`; the helper names the variable instead."""
    env = git._environment("https://github.com/a/b", 10, GITHUB)
    assert [k for k, v in env.items() if TOKEN in v] == [git.TOKEN_ENV]


def test_the_users_own_git_config_from_the_environment_is_kept():
    """`GIT_CONFIG_COUNT` entries are added after theirs."""
    theirs = {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "http.proxy", "GIT_CONFIG_VALUE_0": "http://p"}
    env = git._environment("https://github.com/a/b", 10, theirs)
    assert env["GIT_CONFIG_KEY_0"] == "http.proxy"
    assert int(env["GIT_CONFIG_COUNT"]) > 1


@pytest.mark.parametrize(
    ("location", "why"),
    [
        ("git+https://git.test", "write it as"),
        ("git+https://git.test/a/../b", "write it as"),
        ("git+https://git.test/a/b@-x", "write it as"),
        ("git+https://git.test/a/b#subdirectory=../x", "write it as"),
        ("git+https://git.test/a/b?x=1", "write it as"),
        ("git+https://user:s3cret@git.test/a/b", "keep credentials out"),
    ],
)
def test_a_malformed_location_is_refused(location, why):
    """Anything but the pip form, credentials included, which are redacted."""
    with pytest.raises(SetupError, match=why) as err:
        registry_dir("r", location)
    assert TOKEN not in str(err.value)
