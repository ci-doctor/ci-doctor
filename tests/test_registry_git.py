"""`git+https://` registries, against dulwich's own git server on loopback, standing in for `https://git.test`."""

import base64
import threading
from wsgiref.simple_server import WSGIRequestHandler, make_server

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


class _Quiet(WSGIRequestHandler):
    def log_message(self, *args):
        """Keep the test output clean."""


class Host:
    """A git server that records each request's credentials, and can ask for some or redirect."""

    def __init__(self, repo):
        """Serve `repo` at `/repo`."""
        self.repo, self.private, self.redirect, self.seen = repo, False, None, []
        self._git = make_wsgi_chain(DictBackend({"/repo": repo}))
        self._server = make_server("127.0.0.1", 0, self._app, handler_class=_Quiet)
        self.url = f"http://127.0.0.1:{self._server.server_port}"
        threading.Thread(target=self._server.serve_forever, args=(0.01,), daemon=True).start()

    def _app(self, environ, start_response):
        auth = environ.get("HTTP_AUTHORIZATION")
        self.seen.append(auth and base64.b64decode(auth.removeprefix("Basic ")).decode())
        if self.redirect:
            start_response(
                "302 Found",
                [("Location", f"{self.redirect}{environ['PATH_INFO']}?{environ['QUERY_STRING']}")],
            )
            return []
        if self.private and not auth:
            start_response("401 Unauthorized", [("WWW-Authenticate", "Basic")])
            return []
        return self._git(environ, start_response)

    def close(self):
        """Stop serving."""
        self._server.shutdown()
        self._server.server_close()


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
def hosts(repo, monkeypatch, tmp_path):
    """Two hosts of the same repository; `https://git.test` is the first."""
    pair = Host(repo), Host(repo)
    monkeypatch.setattr(
        git,
        "HttpGitClient",
        lambda url, **kwargs: HttpGitClient(url.replace("https://git.test", pair[0].url), **kwargs),
    )
    monkeypatch.setattr(git, "_SNAPSHOTS", {})
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(tmp_path / "none"))
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    monkeypatch.setenv("no_proxy", "127.0.0.1")
    for name in ("CI_SERVER_URL", "GITHUB_SERVER_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv(git.TOKEN_ENV, TOKEN)
    yield pair
    for host in pair:
        host.close()


def _load(location=REGISTRY):
    return load(MatchersConfig(registries={"fx": location}, include=["fx/all"]))


@pytest.mark.parametrize("ref", ["feat/x", "v1", "commit"])
def test_a_registry_loads_from_a_folder_at_a_ref(repo, hosts, ref):
    """A branch, slashes included, a tag, or a commit hash."""
    ref = repo.refs[b"refs/tags/v1"].decode() if ref == "commit" else ref
    assert len(_load(f"git+https://git.test/repo@{ref}#subdirectory=reg")) == 2


def test_only_yaml_files_are_downloaded(repo, hosts):
    """A registry's logs and fixtures stay on the server."""
    commit = repo.refs[b"refs/tags/v1"].decode()
    files = git._download(HttpGitClient(hosts[0].url), "/repo", commit, "reg")
    assert "index.yaml" in files
    assert "big.log" not in files


def test_an_unchanged_registry_is_read_from_the_cache(hosts, monkeypatch):
    """A later run asks for the branch's commit and downloads nothing."""
    _load()
    monkeypatch.setattr(git, "_SNAPSHOTS", {})
    monkeypatch.setattr(git, "_download", lambda *_: pytest.fail("downloaded again"))
    assert len(_load()) == 2


@pytest.mark.parametrize(
    ("location", "why"),
    [
        ("git+https://git.test/repo@nope", "no branch or tag 'nope'"),
        ("git+https://git.test/none@v1", "no such repository"),
        ("git+https://git.test/repo@v1", "index.yaml is not in the repository"),
        ("git+https://user:s3cret@git.test/repo", "without credentials"),
    ],
)
def test_a_bad_location_says_why(hosts, location, why):
    """And never repeats credentials."""
    with pytest.raises(SetupError, match=why) as err:
        _load(location)
    assert TOKEN not in str(err.value)


def test_an_oversized_repository_is_refused(hosts, monkeypatch):
    """While it downloads, not after."""
    monkeypatch.setattr(git, "DOWNLOAD_CAP", 100)
    with pytest.raises(SetupError, match="over the 100-byte cap"):
        _load()


@pytest.mark.parametrize("server", ["CI_SERVER_URL", "GITHUB_SERVER_URL"])
def test_a_private_registry_is_read_with_the_token(hosts, monkeypatch, server):
    """When it is on the server running the job."""
    hosts[0].private = True
    monkeypatch.setenv(server, hosts[0].url)
    assert len(_load()) == 2
    assert f"gitlab-ci-token:{TOKEN}" in hosts[0].seen


def test_the_token_never_goes_to_another_host(hosts, monkeypatch):
    """Re-pointing the registry in a pull request must not hand the token over."""
    hosts[0].private = True
    monkeypatch.setenv("CI_SERVER_URL", hosts[1].url)
    with pytest.raises(SetupError, match="private"):
        _load()
    assert set(hosts[0].seen) == {None}


def test_a_redirect_does_not_carry_the_token_away(hosts, monkeypatch):
    """The job's server may redirect; the other host gets no credentials."""
    hosts[0].redirect, hosts[1].private = hosts[1].url, True
    monkeypatch.setenv("CI_SERVER_URL", hosts[0].url)
    with pytest.raises(SetupError, match="private"):
        _load()
    assert f"gitlab-ci-token:{TOKEN}" in hosts[0].seen
    assert hosts[1].seen
    assert set(hosts[1].seen) == {None}


def test_the_users_own_git_credentials_are_used(hosts, monkeypatch, tmp_path):
    """On a laptop: what `git credential` has for the host."""
    hosts[0].private = True
    (tmp_path / "none").write_text(
        '[credential]\n\thelper = "!f() { echo username=me; echo password=mine; }; f"\n'
    )
    assert len(_load()) == 2
    assert "me:mine" in hosts[0].seen
