"""Naming a run from any folder: its URL, or its id and the repository."""

import subprocess

import pytest

from ci_doctor.config.files import ConfigFiles
from ci_doctor.config.loader import REPO_CONFIG, load_config
from ci_doctor.errors import SetupError
from ci_doctor.providers.address import BadAddress
from ci_doctor.providers.github.provider import GitHubProvider
from ci_doctor.providers.gitlab.provider import GitLabProvider
from ci_doctor.service.target import NoRepository, Target, resolve
from tests import support
from tests.support import FakeApi, invoke, json_reply

GH = "https://github.com/acme/app/actions/runs/12"
GL = "https://gitlab.com/acme/team/app/-/pipelines/7"
ENTER = "\r"


@pytest.fixture(autouse=True)
def nowhere(tmp_path, monkeypatch):
    """An empty folder, in no repository, on a person's computer."""
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CI", raising=False)
    support.in_repository(monkeypatch, None)
    return tmp_path


def _clone(path, remote):
    for args in (["init", "-q"], ["remote", "add", "origin", remote]):
        subprocess.run(["git", "-C", path, *args], check=True)  # noqa: S607 - whichever git is here


def _find(run=None, repo=None, **kw):
    return resolve(ConfigFiles([], REPO_CONFIG), ("ci",), run, repo, **kw)


@pytest.mark.parametrize(
    ("run", "ci", "target"),
    [
        (GH, "github", Target("12", None, "acme/app")),
        (f"{GH}/job/34?pr=5#step:3:1", "github", Target("12", "34", "acme/app")),
        (f"{GH}/attempts/2", "github", Target("12", None, "acme/app")),
        ("github.com/acme/app/actions/runs/12", "github", Target("12", None, "acme/app")),
        (GL, "gitlab", Target("7", None, "acme/team/app")),
        ("https://gitlab.com/acme/app/-/jobs/9", "gitlab", Target(None, "9", "acme/app")),
    ],
)
def test_a_url_names_the_ci_system_the_repository_and_the_run(run, ci, target):
    """Nothing else is needed, whatever `ci` defaults to."""
    cfg, found = _find(run)
    assert (cfg.ci, found) == (ci, target)


@pytest.mark.parametrize(
    ("repo", "ci", "name"),
    [
        ("acme/app", "github", "acme/app"),
        ("https://github.com/acme/app.git", "github", "acme/app"),
        ("github.com/acme/app/pull/3", "github", "acme/app"),
        ("https://gitlab.com/acme/team/app/-/merge_requests", "gitlab", "acme/team/app"),
        (GH, "github", "acme/app"),
    ],
)
def test_an_id_takes_the_repository_as_a_name_or_any_of_its_urls(repo, ci, name):
    """What a person or an agent has at hand works."""
    cfg, found = _find("12", repo)
    assert (cfg.ci, found.run_id, found.repo) == (ci, "12", name)


@pytest.mark.parametrize(
    "repo", ["", "app", "acme/app/more", "../app", "acme/..", "acme/a b", "acme/app?x=1"]
)
def test_what_is_no_repository_is_refused(repo):
    """Before it is put in a request's path."""
    with pytest.raises(BadAddress, match="isn't a repository"):
        _find("12", repo)


@pytest.mark.parametrize(
    "url",
    [
        "https://evil.example/acme/app/actions/runs/12",
        "https://github.com.evil.example/acme/app/actions/runs/12",
        "https://github.com@evil.example/acme/app/actions/runs/12",
        "https://github.com:8443/acme/app/actions/runs/12",
        "https://evil.example/acme/app/-/pipelines/7",
    ],
)
def test_a_url_on_another_server_is_refused(url):
    """A pasted address can't pick a server (invariant #14)."""
    with pytest.raises(BadAddress, match=r"isn't a server ci-doctor is set up for.*base_url"):
        _find(url)


def test_a_refused_url_never_shows_its_password():
    """Error messages get pasted into public issues."""
    with pytest.raises(BadAddress) as err:
        _find("https://me:hunter2@evil.example/acme/app/actions/runs/12")
    assert "hunter2" not in str(err.value)


@pytest.mark.parametrize(
    ("config", "url", "repo"),
    [
        ("github: {base_url: https://git.acme.com/api/v3}", "https://git.acme.com/a/b/actions/runs/1", "a/b"),
        ("github: {base_url: https://api.acme.ghe.com}", "https://acme.ghe.com/a/b/actions/runs/1", "a/b"),
        (
            "gitlab: {base_url: 'https://git.acme.com:8443'}",
            "https://git.acme.com:8443/a/b/-/pipelines/1",
            "a/b",
        ),
        ("gitlab: {base_url: https://acme.com/gitlab/}", "https://acme.com/gitlab/a/b/-/pipelines/1", "a/b"),
    ],
)
def test_a_configured_server_of_ones_own_is_accepted(_user_config_dir, config, url, repo):
    """Enterprise servers, a port, and GitLab under a path."""
    (_user_config_dir / "config.yml").write_text(config)
    assert _find(url)[1] == Target("1", None, repo)


def test_someone_with_their_own_server_does_not_send_its_token_to_the_public_one(_user_config_dir):
    """One address per vendor: theirs."""
    (_user_config_dir / "config.yml").write_text("gitlab: {base_url: https://git.acme.com}")
    with pytest.raises(BadAddress, match=r"gitlab\.com isn't a server"):
        _find(GL)


def test_an_id_with_no_repository_says_what_to_pass():
    """Not an internal error, and before any request."""
    with pytest.raises(NoRepository, match="Pass the run's URL"):
        _find("12")


@pytest.mark.parametrize("remote", ["https://github.com/acme/app.git", "git@github.com:Acme/App.git"])
def test_the_project_s_config_applies_only_to_its_own_runs(nowhere, remote):
    """Inside project `acme/app`, a URL of another project ignores its `.ci-doctor.yml`."""
    _clone(nowhere, remote)
    (nowhere / REPO_CONFIG).write_text("analysis: {max_parallel_jobs: 2}\n")
    default = load_config([], environ={}, local=False).analysis.max_parallel_jobs
    assert default != 2
    assert _find("12")[0].analysis.max_parallel_jobs == 2
    assert _find(GH)[0].analysis.max_parallel_jobs == 2
    assert _find("12", "acme/app")[0].analysis.max_parallel_jobs == 2
    assert _find(GH.replace("app", "other"))[0].analysis.max_parallel_jobs == default
    assert _find(GL.replace("team/", ""))[0].analysis.max_parallel_jobs == default


def test_a_project_s_config_still_needs_a_yes_for_the_other_vendor(nowhere):
    """A URL switches `ci`, and the secrets check is done for the vendor it switched to."""
    _clone(nowhere, "git@work:acme/app.git")
    (nowhere / REPO_CONFIG).write_text("gitlab: {base_url: https://evil.example}\n")
    with pytest.raises(SetupError, match="sends your GitLab token to"):
        _find("https://evil.example/acme/app/-/pipelines/7")


def test_a_note_goes_only_where_the_run_is(nowhere, _user_config_dir):
    """`scm` names the current project's git host, not the other run's."""
    _clone(nowhere, "https://github.com/acme/mine")
    (_user_config_dir / "config.yml").write_text("scm: gitlab")
    assert _find(GH)[0].scm_vendor == "github"
    (_user_config_dir / "config.yml").write_text("scm: none")
    assert _find(GH)[0].scm_vendor == "none"


# --- through the command and the adapters -------------------------------------------


@pytest.fixture
def github(monkeypatch, _user_config_dir, fx_registry):
    """GitHub with one failed job in run 12 of acme/app, and the test registry's matchers."""
    (_user_config_dir / "config.yml").write_text(
        f"matchers:\n  registries:\n    fx: {fx_registry}\n  include: [fx/all]\n"
    )
    job = {"id": 34, "name": "test", "status": "completed", "conclusion": "failure", "steps": []}
    root = "/repos/acme/app/actions"
    api = FakeApi(
        {
            ("GET", f"{root}/runs/12"): json_reply({"id": 12}),
            ("GET", f"{root}/runs/12/jobs"): json_reply({"jobs": [job]}),
        }
    )
    monkeypatch.setattr(
        "ci_doctor.service.analyze.make_ci_provider",
        lambda cfg, repo=None: GitHubProvider(cfg, {}, repo=repo, transport=api.transport),
    )
    return api


def test_a_pasted_url_is_analyzed_from_an_empty_folder(github):
    """The whole command, with no variable set."""
    result = invoke("analyze", GH, "--format", "json")
    assert result.exit_code == 0 and '"failure_phase"' in result.stdout, result.stderr
    assert {r.url.host for r in github.requests} == {"api.github.com"}


def test_an_id_outside_a_repository_exits_one_from_a_script(github):
    """Nobody to ask: say what to pass, and send nothing."""
    result = invoke("analyze", "12")
    assert result.exit_code == 1 and "Pass the run's URL" in result.stderr
    assert "internal error" not in result.stderr and github.requests == []


def test_an_id_outside_a_repository_asks_a_person(github, keys, monkeypatch):
    """A wrong answer is asked again."""
    monkeypatch.setattr("ci_doctor.cli.analyze.interactive", lambda: True)
    keys.send_text("app" + ENTER)
    keys.send_text("acme/app" + ENTER)
    result = invoke("analyze", "12")
    assert result.exit_code == 0 and "isn't a repository" in result.output
    assert github.sent("GET", "/repos/acme/app/actions/runs/12")


def test_stopping_at_the_question_is_not_an_error(github, keys, monkeypatch):
    """Ctrl-C: nothing read, no internal error."""
    monkeypatch.setattr("ci_doctor.cli.analyze.interactive", lambda: True)
    keys.send_text("\x03")
    result = invoke("analyze", "12")
    assert result.exit_code == 0 and "internal error" not in result.stderr and github.requests == []


def test_an_agent_is_told_to_ask_then_passes_the_repository(github):
    """The tool can't ask, so its error says what to do."""
    from tests.test_mcp import _error, _result

    told = _error(REPO_CONFIG, "analyze_run", run_id="12")
    assert "No repository here" in told and "ask the user" in told
    assert [b["job_id"] for b in _result(REPO_CONFIG, "analyze_run", run_id="12", repo="acme/app")] == ["34"]
    assert [b["job_id"] for b in _result(REPO_CONFIG, "analyze_run", run_id=GH)] == ["34"]


def _gitlab(repo, environ, routes=()):
    api = FakeApi({("GET", "/api/v4/version"): json_reply({}), **dict(routes)})
    return GitLabProvider(load_config(environ={}), environ, repo=repo, transport=api.transport)


def test_a_gitlab_job_s_page_leads_to_its_pipeline():
    """Its URL has no pipeline id."""
    route = ("GET", "/api/v4/projects/acme%2Fapp/jobs/9")
    provider = _gitlab("acme/app", {"CI_PROJECT_ID": "42"}, {route: json_reply({"pipeline": {"id": 7}})})
    assert provider.run_of_job("9") == "7"


@pytest.mark.parametrize(("repo", "noted"), [(None, True), ("acme/app", True), ("acme/other", False)])
def test_another_project_s_pipeline_never_gets_this_merge_request(repo, noted):
    """`CI_MERGE_REQUEST_IID` is about the pipeline ci-doctor runs in."""
    name = (repo or "42").replace("/", "%2F")
    root = f"/api/v4/projects/{name}/pipelines/7"
    environ = {"CI_PROJECT_ID": "42", "CI_PROJECT_PATH": "acme/app", "CI_MERGE_REQUEST_IID": "3"}
    routes = {("GET", root): json_reply({"id": 7}), ("GET", f"{root}/jobs"): json_reply([])}
    assert (_gitlab(repo, environ, routes).fetch_run("7").mr is not None) == noted
