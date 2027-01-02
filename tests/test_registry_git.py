"""`git+https://` registries, against dulwich's own git server behind a fake urllib3 connection."""

import base64
import io
from urllib.parse import urlsplit

import httpx
import pytest
import urllib3
from dulwich.index import commit_tree
from dulwich.objects import Blob, Commit
from dulwich.repo import MemoryRepo
from dulwich.server import DictBackend
from dulwich.web import make_wsgi_chain

from ci_doctor.config.schemas.matchers import MatchersConfig
from ci_doctor.errors import SetupError
from ci_doctor.matchers.registry.resolve import load
from ci_doctor.matchers.registry.transports import Unreachable, git
from tests import support

TOKEN = "s3cret"  # noqa: S105 - a made-up token
REGISTRY = "git+https://git.test/repo@feat/x#subdirectory=reg"


class Hosts:
    """Every host on the network: each serves `/repo`, and records the credentials it was sent."""

    def __init__(self, repo):
        """Serve `repo`, public and up."""
        self.app = make_wsgi_chain(DictBackend({"/repo": repo}))
        self.private, self.redirects = False, {}
        self.status, self.failing = 200, "GET"  # what a request of that method is answered with
        self.seen: dict[str, list[str | None]] = {}

    def answer(self, host, method, url, body, headers):
        """One response: a redirect, a refusal, an outage, or git's own."""
        headers = {name.lower(): value for name, value in headers.items()}
        auth = headers.get("authorization")
        self.seen.setdefault(host, []).append(auth and base64.b64decode(auth.split()[1]).decode())
        if host in self.redirects:
            return urllib3.HTTPResponse(status=302, headers={"Location": self.redirects[host] + url})
        if self.status != 200 and method == self.failing:
            return urllib3.HTTPResponse(status=self.status)
        if self.private and not auth:
            return urllib3.HTTPResponse(status=401)
        parts, out, started = urlsplit(url), io.BytesIO(), {}
        body = body if isinstance(body, bytes) else b"".join(body or ())
        environ = {
            "REQUEST_METHOD": method,
            "PATH_INFO": parts.path,
            "QUERY_STRING": parts.query,
            "CONTENT_TYPE": headers.get("content-type", ""),
            "CONTENT_LENGTH": str(len(body)),
            "HTTP_GIT_PROTOCOL": headers.get("git-protocol", ""),
            "wsgi.input": io.BytesIO(body),
        }

        def start_response(status, sent, _exc=None):
            started.update(status=int(status.split()[0]), headers=dict(sent))
            return out.write

        out.writelines(self.app(environ, start_response))
        out.seek(0)
        return urllib3.HTTPResponse(body=out, preload_content=False, **started)


@pytest.fixture
def repo(tmp_path):
    """A registry in `reg/` on branch `feat/x`, tagged `v1`, beside a log no run needs."""
    support.py_registry(tmp_path / "reg")
    (tmp_path / "reg" / "big.log").write_text("noise\n")
    repo, entries = MemoryRepo(), []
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
def hosts(repo, monkeypatch):
    """The network, reached through urllib3's own pools, redirects and retries."""
    hosts = Hosts(repo)

    class Connection(urllib3.connection.HTTPSConnection):
        def connect(self):
            self.is_verified = True

        def request(self, method, url, body=None, headers=None, **_kwargs):
            self._sent = (self.host, method, url, body, headers)

        def getresponse(self):
            return hosts.answer(*self._sent)

    monkeypatch.setattr(urllib3.HTTPSConnectionPool, "ConnectionCls", Connection)
    monkeypatch.setattr(git, "getproxies", dict)
    for name in ("CI_SERVER_URL", "GITHUB_SERVER_URL", git.TOKEN_HOST_ENV):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(git, "origin", lambda: (None, None))
    monkeypatch.setenv(git.TOKEN_ENV, TOKEN)
    monkeypatch.setattr(git, "_SNAPSHOTS", {})
    return hosts


def _load(location=REGISTRY):
    with httpx.Client() as client:
        return load(MatchersConfig(registries={"fx": location}, include=["fx/all"]), client=client)


@pytest.mark.parametrize("ref", ["feat/x", "v1", "commit"])
def test_a_registry_loads_from_a_folder_at_a_ref(repo, hosts, ref):
    """A branch, slashes included, a tag, or a commit hash."""
    ref = repo.refs[b"refs/tags/v1"].decode() if ref == "commit" else ref
    assert len(_load(f"git+https://git.test/repo@{ref}#subdirectory=reg")) == 2


def test_only_yaml_files_are_kept(hosts):
    """A registry's logs and fixtures are not matchers."""
    _load()
    _, files = git._SNAPSHOTS[REGISTRY]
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
    monkeypatch.setattr(git, "PACK_CAP", 100)
    with pytest.raises(SetupError, match="over the 100-byte cap"):
        _load()


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("CI_SERVER_URL", "https://git.test"),
        ("GITHUB_SERVER_URL", "https://git.test"),
        (git.TOKEN_HOST_ENV, "git.test"),
    ],
)
def test_a_private_registry_is_read_with_the_token(hosts, monkeypatch, name, value):
    """When it is on the server running the job, or on the host the environment names."""
    hosts.private = True
    monkeypatch.setenv(name, value)
    assert len(_load()) == 2
    assert set(hosts.seen["git.test"]) == {f"gitlab-ci-token:{TOKEN}"}


@pytest.mark.parametrize("server", ["", "https://ci.test", "https://git.test.ci.test"])
def test_the_token_never_goes_to_another_host(hosts, monkeypatch, server):
    """Re-pointing the registry in a pull request must not hand the token over."""
    hosts.private = True
    monkeypatch.setenv("CI_SERVER_URL", server)
    with pytest.raises(SetupError, match=f"not sent to git.test.*{git.TOKEN_HOST_ENV}=git.test"):
        _load()
    assert set(hosts.seen["git.test"]) == {None}


def test_on_a_laptop_the_token_goes_to_the_host_the_repo_was_cloned_from(hosts, monkeypatch):
    """No CI variable says which server this is, but git does."""
    hosts.private = True
    monkeypatch.setattr(git, "origin", lambda: ("git.test", "acme/app"))
    assert len(_load()) == 2
    assert set(hosts.seen["git.test"]) == {f"gitlab-ci-token:{TOKEN}"}


@pytest.mark.parametrize("name", ["CI_SERVER_URL", git.TOKEN_HOST_ENV])
def test_the_environment_beats_where_the_repo_was_cloned_from(hosts, monkeypatch, name):
    """Someone who named another host, or a CI job, decides alone."""
    hosts.private = True
    monkeypatch.setattr(git, "origin", lambda: ("git.test", "acme/app"))
    monkeypatch.setenv(name, "https://ci.test" if name == "CI_SERVER_URL" else "ci.test")
    with pytest.raises(SetupError, match="not sent to git.test"):
        _load()
    assert set(hosts.seen["git.test"]) == {None}


def test_a_private_registry_without_a_token_says_to_set_one(hosts, monkeypatch):
    """Not that one was refused."""
    hosts.private = True
    monkeypatch.delenv(git.TOKEN_ENV)
    with pytest.raises(SetupError, match=f"set {git.TOKEN_ENV} to a token"):
        _load()


def test_a_refused_token_is_said_to_be_refused(hosts, monkeypatch):
    """It was sent, so naming its host again would not help."""
    hosts.status = 401
    monkeypatch.setenv(git.TOKEN_HOST_ENV, "git.test")
    with pytest.raises(SetupError, match=f"git.test did not accept {git.TOKEN_ENV}") as err:
        _load()
    assert TOKEN not in str(err.value)


def test_a_redirect_does_not_carry_the_token_away(hosts, monkeypatch):
    """The trusted host may redirect; the other host gets no credentials."""
    hosts.redirects = {"git.test": "https://evil.test"}
    monkeypatch.setenv(git.TOKEN_HOST_ENV, "git.test")
    assert len(_load()) == 2
    assert set(hosts.seen["git.test"]) == {f"gitlab-ci-token:{TOKEN}"}
    assert set(hosts.seen["evil.test"]) == {None}


def test_a_redirect_to_http_is_refused(hosts):
    """As for an `https://` registry: an error, not an outage the cached index covers."""
    _load()
    hosts.redirects = {"git.test": "http://git.test"}
    with pytest.raises(SetupError, match="scheme http"):
        _load()


def test_a_host_that_only_serves_files_is_refused(hosts, repo, monkeypatch):
    """Reading one means downloading the whole history."""
    monkeypatch.setattr(hosts, "app", make_wsgi_chain(DictBackend({"/repo": repo}), dumb=True))
    with pytest.raises(SetupError, match="plain files"):
        _load()


@pytest.mark.parametrize(
    ("address", "auth"),
    [("http://me:p%40ss@proxy.test:3128", "me:p@ss"), ("proxy.test:3128", None)],
)
def test_the_proxy_is_read_as_httpx_reads_it(monkeypatch, address, auth):
    """With its credentials, and with or without a scheme."""
    monkeypatch.setattr(git, "getproxies", lambda: {"https": address})
    pool = git._connect("git.test", 5).pool_manager
    assert pool.proxy.url == "http://proxy.test:3128"
    assert pool.proxy_headers == (urllib3.make_headers(proxy_basic_auth=auth) if auth else {})


@pytest.mark.parametrize("method", ["GET", "POST"])
def test_a_5xx_is_an_outage(hosts, method):
    """Whichever of git's requests it answers."""
    hosts.failing, hosts.status = method, 503
    with httpx.Client() as client, pytest.raises(Unreachable):
        git.GitTransport().read("fx", REGISTRY, "index.yaml", cap=1, client=client)


def test_only_an_outage_falls_back_to_the_cached_index(hosts):
    """A host that refuses is a setup error, not an old copy read quietly."""
    _load()
    hosts.status = 503
    assert len(_load()) == 2
    hosts.status = 403
    with pytest.raises(SetupError, match="403"):
        _load()
