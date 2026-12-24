"""`github://` registries: private repositories, and a token that goes to GitHub alone.

Offline: `httpx.HTTPTransport` is swapped for a fake API, so the client and its token hook
are the ones a run really builds.
"""

import httpx
import pytest

from ci_doctor.config.schemas.matchers import MatchersConfig
from ci_doctor.errors import SetupError
from ci_doctor.matchers.registry.resolve import load, registry_dir
from tests import support

TOKEN = "ghp_s3cret"  # noqa: S105 - a made-up token
ENV = "CI_DOCTOR_MATCHERS_TOKEN"
CONTENTS = "/repos/acme/matchers/contents/"


class Api:
    """A private repository behind the contents API: 404 without the token, as GitHub answers."""

    def __init__(self, root):
        """Serve `root` as `acme/matchers`."""
        self.root = root
        self.requests: list[httpx.Request] = []
        self.reply = self.serve

    def handle(self, _transport, request: httpx.Request) -> httpx.Response:
        """Record a request and answer it with `reply`."""
        self.requests.append(request)
        return self.reply(request)

    def serve(self, request: httpx.Request) -> httpx.Response:
        """The file asked for, to a caller with the token."""
        if request.headers.get("authorization") != f"Bearer {TOKEN}":
            return httpx.Response(404)
        return httpx.Response(200, content=(self.root / request.url.path.removeprefix(CONTENTS)).read_bytes())


@pytest.fixture
def api(tmp_path, monkeypatch):
    """The fake API, with the token in the default variable."""
    fake = Api(support.py_registry(tmp_path / "reg"))
    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", lambda t, r: fake.handle(t, r))
    monkeypatch.setenv(ENV, TOKEN)
    return fake


def _cfg(location="github://acme/matchers", **kw) -> MatchersConfig:
    return MatchersConfig(registries={"fx": location}, include=["fx/all"], cache=False, **kw)


def test_a_private_repository_loads_with_the_token(api):
    """Every file comes from the contents API, raw, at the ref the location names."""
    assert len(load(_cfg("github://acme/matchers@feat/x"))) == 2
    assert {r.url.host for r in api.requests} == {"api.github.com"}
    assert {r.url.query for r in api.requests} == {b"ref=feat%2Fx"}
    assert {r.headers["accept"] for r in api.requests} == {"application/vnd.github.raw+json"}


def test_a_folder_and_the_default_branch(api):
    """A folder goes in the path; no ref means GitHub picks the default branch."""
    api.reply = lambda _: httpx.Response(404)
    with pytest.raises(SetupError):
        load(_cfg("github://acme/tools/ci/matchers/"))
    assert str(api.requests[0].url) == (
        "https://api.github.com/repos/acme/tools/contents/ci/matchers/index.yaml"
    )


def test_the_token_can_come_from_a_file_or_another_variable(api, tmp_path, monkeypatch):
    """`github_token_file` and `github_token_env` say where the token is."""
    monkeypatch.delenv(ENV)
    path = tmp_path / "token"
    path.write_text(TOKEN + "\n")
    assert len(load(_cfg(github_token_file=str(path)))) == 2
    monkeypatch.setenv("OTHER", TOKEN)
    assert len(load(_cfg(github_token_env="OTHER"))) == 2  # noqa: S106 - a variable name


@pytest.mark.parametrize(
    "location", ["https://evil.test/", "http://api.github.com/", "https://api.github.com.evil.test/"]
)
def test_the_token_goes_to_no_other_host(api, location):
    """Re-pointing the registry in a pull request must not hand its token over."""
    api.reply = lambda _: httpx.Response(404)
    with pytest.raises(SetupError):
        load(_cfg(location))
    assert api.requests
    assert "authorization" not in api.requests[0].headers


def test_a_redirect_to_another_host_does_not_carry_the_token(api):
    """The host is checked on every hop, not once per registry."""

    def reply(request):
        if request.url.host == "api.github.com":
            return httpx.Response(302, headers={"location": "https://evil.test/index.yaml"})
        return httpx.Response(404)

    api.reply = reply
    with pytest.raises(SetupError):
        load(_cfg())
    first, second = api.requests
    assert "authorization" in first.headers
    assert "authorization" not in second.headers


def test_a_url_with_its_own_credentials_still_works(api):
    """The hook leaves an `https://user:token@host` registry's basic auth alone."""
    api.reply = lambda _: httpx.Response(404)
    with pytest.raises(SetupError):
        load(_cfg("https://user:pw@reg.test/"))
    assert api.requests[0].headers["authorization"].startswith("Basic ")


@pytest.mark.parametrize(
    ("status", "headers", "token", "why"),
    [
        (404, {}, "", "a private one needs a token"),
        (404, {}, TOKEN, "the token has read access"),
        (401, {}, TOKEN, "rejected the token"),
        (403, {}, TOKEN, "the token has read access"),
        (403, {"x-ratelimit-remaining": "0"}, "", "rate limit is used up; a token raises"),
        (429, {}, TOKEN, "rate limit is used up"),
        (502, {}, TOKEN, "HTTP 502"),
    ],
)
def test_a_refusal_says_what_to_check_and_never_the_token(api, monkeypatch, status, headers, token, why):
    """GitHub answers 404 for a private repository, which alone explains nothing."""
    monkeypatch.setenv(ENV, token)
    api.reply = lambda _: httpx.Response(status, headers=headers)
    with pytest.raises(SetupError, match=why) as err:
        load(_cfg())
    assert TOKEN not in str(err.value)


def test_a_used_up_rate_limit_falls_back_to_the_cached_index(api, tmp_path):
    """Like an outage: a run that has everything cached goes on."""
    cfg = _cfg().model_copy(update={"cache": True, "cache_dir": str(tmp_path / "cache")})
    warm = [m.id for m in load(cfg)]
    api.reply = lambda _: httpx.Response(429)
    assert [m.id for m in load(cfg)] == warm


@pytest.mark.parametrize(
    "location",
    [
        "github://acme",
        "github://acme/matchers/../other",
        "github://../matchers",
        "github://acme/..@main",
        "github://acme/matchers?ref=x",
        "github://acme/matchers@",
        "github://t0ken@acme/matchers",
    ],
)
def test_a_malformed_location_is_refused(location):
    """Anything but owner/repo[/folder][@ref], a token in the URL included, which is redacted."""
    with pytest.raises(SetupError, match="github://owner/repo") as err:
        registry_dir("r", location)
    assert "t0ken" not in str(err.value)
