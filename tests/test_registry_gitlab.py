"""`gitlab://` registries: private projects, the job's own token, and the one server that gets it.

Offline, like `test_registry_github.py`: `httpx.HTTPTransport` is a fake API under the
client a run really builds.
"""

from urllib.parse import unquote

import httpx
import pytest

from ci_doctor.config.schemas.matchers import MatchersConfig
from ci_doctor.errors import SetupError
from ci_doctor.matchers.registry.resolve import load, registry_dir
from tests import support

TOKEN = "glpat-s3cret"  # noqa: S105 - a made-up token
JOB = "job-s3cret"
SERVER = "https://git.corp.test"
ENV = ("CI_SERVER_URL", "CI_JOB_TOKEN", "CI_DOCTOR_MATCHERS_GITLAB_URL", "CI_DOCTOR_MATCHERS_GITLAB_TOKEN")


@pytest.fixture
def api(tmp_path, monkeypatch):
    """A private project behind the files API: 404 without a token. Returns the requests seen."""
    root, seen = support.py_registry(tmp_path / "reg"), []

    def handle(_transport, request):
        seen.append(request)
        if not {TOKEN, JOB} & {request.headers.get("private-token"), request.headers.get("job-token")}:
            return httpx.Response(404)
        rel = unquote(request.url.raw_path.decode().split("/repository/files/")[1].split("/raw?")[0])
        return httpx.Response(200, content=(root / rel).read_bytes())

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    for name in ENV:
        monkeypatch.delenv(name, raising=False)
    return seen


def _cfg(location="gitlab://acme/ci/matchers@main", **kw) -> MatchersConfig:
    return MatchersConfig(registries={"fx": location}, include=["fx/all"], cache=False, **kw)


def test_a_job_reads_a_private_project_with_its_own_token(api, monkeypatch):
    """No token to configure: the job's, sent to the server that runs it."""
    monkeypatch.setenv("CI_SERVER_URL", SERVER)
    monkeypatch.setenv("CI_JOB_TOKEN", JOB)
    assert len(load(_cfg())) == 2
    assert {r.headers["job-token"] for r in api} == {JOB}
    assert api[0].url.raw_path == (
        b"/api/v4/projects/acme%2Fci%2Fmatchers/repository/files/index.yaml/raw?ref=main"
    )
    assert {r.url.host for r in api} == {"git.corp.test"}


def test_a_configured_token_wins_over_the_jobs(api, monkeypatch, tmp_path):
    """From the variable, or a file; on gitlab.com outside CI."""
    monkeypatch.setenv("CI_DOCTOR_MATCHERS_GITLAB_TOKEN", TOKEN)
    assert len(load(_cfg())) == 2
    assert {r.url.host for r in api} == {"gitlab.com"}
    monkeypatch.setenv("CI_SERVER_URL", SERVER)
    monkeypatch.setenv("CI_JOB_TOKEN", JOB)
    monkeypatch.delenv("CI_DOCTOR_MATCHERS_GITLAB_TOKEN")
    path = tmp_path / "token"
    path.write_text(TOKEN + "\n")
    api.clear()
    assert len(load(_cfg(gitlab_token_file=str(path)))) == 2
    assert all(r.headers["private-token"] == TOKEN and "job-token" not in r.headers for r in api)


def test_the_job_token_stays_on_the_server_that_issued_it(api, monkeypatch):
    """Reading registries from another GitLab doesn't hand it this one's token."""
    monkeypatch.setenv("CI_SERVER_URL", SERVER)
    monkeypatch.setenv("CI_JOB_TOKEN", JOB)
    monkeypatch.setenv("CI_DOCTOR_MATCHERS_GITLAB_URL", "https://gitlab.com")
    with pytest.raises(SetupError, match="a private one needs a token"):
        load(_cfg())
    assert api[0].url.host == "gitlab.com"
    assert "job-token" not in api[0].headers


@pytest.mark.parametrize(
    "location",
    [
        "https://evil.test/",
        "https://git.corp.test.evil.test/api/v4/",
        "github://acme/matchers",
        "http://git.corp.test/api/v4/",
    ],
)
def test_no_other_host_gets_a_token(api, monkeypatch, location):
    """Re-pointing the registry in a merge request must not hand the token over."""
    monkeypatch.setenv("CI_SERVER_URL", SERVER)
    monkeypatch.setenv("CI_JOB_TOKEN", JOB)
    with pytest.raises(SetupError):
        load(_cfg(location))
    assert api
    assert JOB not in str(api[0].headers.raw)


def test_a_folder_the_default_branch_and_a_server_under_a_path(api, monkeypatch):
    """`//` starts the folder, no ref is the default branch, and a relative-URL install keeps its path."""
    monkeypatch.setenv("CI_DOCTOR_MATCHERS_GITLAB_URL", "https://corp.test:8443/gitlab/")
    with pytest.raises(SetupError):
        load(_cfg("gitlab://acme/tools//ci/matchers"))
    assert str(api[0].url) == (
        "https://corp.test:8443/gitlab/api/v4/projects/acme%2Ftools"
        "/repository/files/ci%2Fmatchers%2Findex.yaml/raw?ref=HEAD"
    )


def test_two_servers_are_two_locations(monkeypatch):
    """The cache is keyed by location, so the server is part of it."""
    monkeypatch.setenv("CI_DOCTOR_MATCHERS_GITLAB_URL", SERVER)
    assert registry_dir("r", "gitlab://acme/m@v1") == "gitlab://git.corp.test/acme/m@v1"


@pytest.mark.parametrize("server", ["http://git.corp.test", "git.corp.test", "https://u:p@git.corp.test"])
def test_a_server_that_is_not_plain_https_is_refused_only_for_gitlab_registries(api, monkeypatch, server):
    """A token must not travel unencrypted; other registries don't care."""
    monkeypatch.setenv("CI_SERVER_URL", server)
    with pytest.raises(SetupError, match="CI_SERVER_URL must be an https:// URL"):
        load(_cfg())
    assert api == []
    with pytest.raises(SetupError, match="HTTP 404"):
        load(_cfg("https://reg.test/"))


def test_a_refused_job_token_points_at_the_allowlist(monkeypatch, api):
    """The usual cause of a 404 in a job, and one GitLab doesn't name."""
    monkeypatch.setenv("CI_SERVER_URL", SERVER)
    monkeypatch.setenv("CI_JOB_TOKEN", "not-allowed")
    with pytest.raises(SetupError, match="allowlist") as err:
        load(_cfg())
    assert "not-allowed" not in str(err.value)


@pytest.mark.parametrize(
    "location",
    [
        "gitlab://acme",
        "gitlab://acme/../m",
        "gitlab://acme/m//../x",
        "gitlab://t0ken@acme/m",
        "gitlab://acme/m?ref=x",
    ],
)
def test_a_malformed_location_is_refused(location):
    """Anything but group/project[//folder][@ref]."""
    with pytest.raises(SetupError, match="gitlab://group/project") as err:
        registry_dir("r", location)
    assert "t0ken" not in str(err.value)
