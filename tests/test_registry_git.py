"""`git+https://` registries, against dulwich's own git server, reached through `httpx.WSGITransport`."""

import base64
import io

import httpx
import pytest
from dulwich.client import HttpGitClient
from dulwich.index import commit_tree
from dulwich.objects import Blob, Commit
from dulwich.repo import MemoryRepo
from dulwich.server import DictBackend
from dulwich.web import make_wsgi_chain

from ci_doctor.config.schemas.matchers import MatchersConfig
from ci_doctor.errors import SetupError
from ci_doctor.matchers.registry.resolve import load
from ci_doctor.matchers.registry.transports import git
from tests import support

TOKEN = "s3cret"  # noqa: S105 - a made-up token
REGISTRY = "git+https://git.test/repo@feat/x#subdirectory=reg"


class Host:
    """Answers for every host, recording the credentials each got; some can ask for them or redirect."""

    def __init__(self, repo):
        """Serve `repo` at `/repo`."""
        self.private, self.redirects, self.seen = False, {}, {}
        self._git = make_wsgi_chain(DictBackend({"/repo": repo}))
        self.client = httpx.Client(transport=httpx.WSGITransport(self._app))

    def _app(self, environ, start_response):
        host, auth = environ["HTTP_HOST"], environ.get("HTTP_AUTHORIZATION")
        self.seen.setdefault(host, []).append(auth and base64.b64decode(auth.removeprefix("Basic ")).decode())
        if self.private and not auth:
            start_response("401 Unauthorized", [("WWW-Authenticate", "Basic")])
            return []
        if host in self.redirects:
            location = f"{self.redirects[host]}/repo/info/refs?service=git-upload-pack"
            start_response("302 Found", [("Location", location)])
            return []
        body = io.BytesIO()  # dulwich writes its answer, which `httpx.WSGITransport` drops
        rest = self._git(environ, lambda *args: (start_response(*args), body.write)[1])
        body.writelines(rest)
        return [body.getvalue()]


@pytest.fixture
def repo(tmp_path):
    """A registry in `reg/` on branch `feat/x`, tagged `v1`, beside a file no run needs."""
    support.py_registry(tmp_path / "reg")
    (tmp_path / "reg" / "big.log").write_text("noise\n")
    repo = MemoryRepo()
    entries = []
    for file in (path for path in tmp_path.rglob("*") if path.is_file()):
        blob = Blob.from_string(file.read_bytes())
        repo.object_store.add_object(blob)
        entries.append((file.relative_to(tmp_path).as_posix().encode(), blob.id, 0o100644))
    commit = Commit()
    commit.tree = commit_tree(repo.object_store, entries)
    commit.author = commit.committer = b"t <t@example.test>"
    commit.author_time = commit.commit_time = commit.author_timezone = commit.commit_timezone = 0
    commit.message = b"registry"
    repo.object_store.add_object(commit)
    repo.refs[b"refs/heads/feat/x"] = repo.refs[b"refs/tags/v1"] = commit.id
    return repo


@pytest.fixture
def host(repo, monkeypatch, tmp_path):
    """The network: a public `https://git.test/repo`, and no saved credentials."""
    monkeypatch.setattr(git, "_SNAPSHOTS", {})
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "gitconfig"))
    for name in ("CI_SERVER_URL", "GITHUB_SERVER_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(git.TOKEN_ENV, TOKEN)
    return Host(repo)


def _load(client, location=REGISTRY):
    return load(MatchersConfig(registries={"fx": location}, include=["fx/all"]), client=client)


@pytest.mark.parametrize("ref", ["feat/x", "v1", "commit"])
def test_a_registry_loads_from_a_folder_at_a_ref(repo, host, ref):
    """A branch, slashes included, a tag, or a commit hash."""
    ref = repo.refs[b"refs/tags/v1"].decode() if ref == "commit" else ref
    assert len(_load(host.client, f"git+https://git.test/repo@{ref}#subdirectory=reg")) == 2


def test_only_yaml_files_are_downloaded(repo, host):
    """A registry's logs and fixtures stay on the server."""
    commit = repo.refs[b"refs/tags/v1"].decode()
    files = git._download(
        HttpGitClient("https://git.test", pool_manager=git._Http("fx", host.client)), "/repo", commit, "reg"
    )
    assert "index.yaml" in files
    assert "big.log" not in files


def test_an_unchanged_registry_is_read_from_the_cache(host, monkeypatch):
    """A later run asks for the branch's commit and downloads nothing."""
    _load(host.client)
    monkeypatch.setattr(git, "_SNAPSHOTS", {})
    monkeypatch.setattr(git, "_download", lambda *_: pytest.fail("downloaded again"))
    assert len(_load(host.client)) == 2


@pytest.mark.parametrize(
    ("location", "why"),
    [
        ("git+https://git.test/repo@nope", "no branch or tag 'nope'"),
        ("git+https://git.test/none@v1", "no such repository"),
        ("git+https://git.test/repo@v1", "index.yaml is not in the repository"),
        ("git+https://user:s3cret@git.test/repo", "without credentials"),
    ],
)
def test_a_bad_location_says_why(host, location, why):
    """And never repeats credentials."""
    with pytest.raises(SetupError, match=why) as err:
        _load(host.client, location)
    assert TOKEN not in str(err.value)


def test_an_oversized_repository_is_refused(host, monkeypatch):
    """While it downloads, not after."""
    monkeypatch.setattr(git, "DOWNLOAD_CAP", 100)
    with pytest.raises(SetupError, match="over the 100-byte cap"):
        _load(host.client)


@pytest.mark.parametrize("server", ["CI_SERVER_URL", "GITHUB_SERVER_URL"])
def test_a_private_registry_is_read_with_the_token(host, monkeypatch, server):
    """When it is on the server running the job."""
    host.private = True
    monkeypatch.setenv(server, "https://git.test")
    assert len(_load(host.client)) == 2
    assert f"gitlab-ci-token:{TOKEN}" in host.seen["git.test"]


@pytest.mark.parametrize("server", ["https://ci.test", "https://git.tes", "https://git.test.ci.test"])
def test_the_token_never_goes_to_another_host(host, monkeypatch, server):
    """Re-pointing the registry in a pull request must not hand the token over."""
    host.private = True
    monkeypatch.setenv("CI_SERVER_URL", server)
    with pytest.raises(SetupError, match="private"):
        _load(host.client)
    assert set(host.seen["git.test"]) == {None}


def test_a_redirect_does_not_carry_the_token_away(host, monkeypatch, caplog):
    """The job's server may redirect; the other host gets no credentials, and is named."""
    host.private, host.redirects = True, {"git.test": "https://evil.test"}
    monkeypatch.setenv("CI_SERVER_URL", "https://git.test")
    with pytest.raises(SetupError, match="private"):
        _load(host.client)
    assert f"gitlab-ci-token:{TOKEN}" in host.seen["git.test"]
    assert set(host.seen["evil.test"]) == {None}
    assert "redirects to another host" in caplog.text


def test_a_redirect_to_http_is_refused(host):
    """As for an `https://` registry."""
    host.redirects = {"git.test": "http://git.test"}
    with pytest.raises(SetupError, match="from https to http"):
        _load(host.client)


def test_the_users_own_git_credentials_are_used(host, tmp_path):
    """On a laptop: what `git credential` has for the repository, looked up by its path."""
    host.private = True
    (tmp_path / "gitconfig").write_text(
        "[credential]\n\tuseHttpPath = true\n"
        '[credential "https://git.test/repo"]\n'
        '\thelper = "!f() { echo username=me; echo password=mine; }; f"\n'
    )
    assert len(_load(host.client)) == 2
    assert "me:mine" in host.seen["git.test"]


def _stall(_request):
    raise httpx.ReadTimeout("slow")


@pytest.mark.parametrize(
    ("answer", "outage"),
    [
        (_stall, True),
        (lambda _: httpx.Response(503), True),
        (lambda _: httpx.Response(403), False),
        (lambda _: httpx.Response(200, text="<html>"), False),
    ],
)
def test_only_an_outage_falls_back_to_the_cached_index(host, answer, outage):
    """A host that refuses or answers nonsense is a setup error, not an old copy read quietly."""
    _load(host.client)
    client = httpx.Client(transport=httpx.MockTransport(answer))
    if outage:
        assert len(_load(client)) == 2
    else:
        with pytest.raises(SetupError):
            _load(client)
