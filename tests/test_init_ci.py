"""`init`'s CI step: which system, at which address, and whether this repo's runs can be read there."""

import httpx
import pytest
import yaml

from ci_doctor.config.loader import load_config
from ci_doctor.providers import git_origin
from ci_doctor.providers.hosts import HOSTS, base_url, likely
from ci_doctor.providers.registry import SEGMENTERS
from ci_doctor.service.setup import WrongAddress, check_ci
from tests.support import invoke

DOWN, ENTER, ERASE = "\x1b[B", "\r", "\x15"
RUNS = {"workflow_runs": []}


@pytest.fixture
def origin(monkeypatch):
    """Sets the git remote: `origin("git.acme.com")`. None at first."""

    def point(host, repo="acme/app"):
        for module in ("providers.git_origin", "config.trust", "service.setup", "cli.init"):
            monkeypatch.setattr(f"ci_doctor.{module}.origin", lambda: (host, repo))
        git_origin.origin_repo.cache_clear()

    point(None, None)
    yield point
    git_origin.origin_repo.cache_clear()


@pytest.fixture
def api(monkeypatch):
    """The network: `api.answer` handles every request, `api.seen` lists them."""

    class Api:
        seen: list[httpx.Request] = []  # noqa: RUF012 - one per test

        @staticmethod
        def answer(_request):
            return httpx.Response(200, json=RUNS)

    Api.seen = []

    def handle(_self, request):
        Api.seen.append(request)
        response = Api.answer(request)
        response.request = request
        return response

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    return Api


@pytest.fixture
def repo(tmp_path, monkeypatch, origin, api):
    """An empty repo as the cwd, with every other step of `init` left out."""
    for var in (
        "CI",
        "CI_DOCTOR_CI",
        "CI_DOCTOR_GITHUB_TOKEN",
        "CI_DOCTOR_GITLAB_TOKEN",
        "GITHUB_REPOSITORY",
    ):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.delenv("CI_PROJECT_ID", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr("ci_doctor.cli.init.interactive", lambda: True)
    monkeypatch.setattr("ci_doctor.cli.init.InstallCommand.ask", lambda _self: False)
    monkeypatch.setattr("ci_doctor.cli.init.InitCommand._matchers", lambda _self: None)
    monkeypatch.setattr("ci_doctor.cli.init.offer", lambda: None)
    return tmp_path


def _init(keys, typed):
    keys.send_text(typed)
    keys.close()
    result = invoke("--no-color", "init")
    assert result.exit_code == 0, result.output
    return result.stdout


def _saved(repo):
    path = repo / ".ci-doctor.yml"
    return yaml.safe_load(path.read_text()) if path.exists() else None


def test_on_the_public_host_the_address_is_not_asked(repo, origin, keys):
    """The git remote tells it already: one Enter, and the missing token is named."""
    origin("github.com")
    out = _init(keys, ENTER)
    assert "Which CI system runs your jobs? · GitHub" in out and "address" not in out
    assert _saved(repo) == {"ci": "github"}
    assert "▲  CI · GitHub: No API token: set CI_DOCTOR_GITHUB_TOKEN" in out


def test_a_company_gitlab_is_two_enters(repo, origin, api, monkeypatch, keys):
    """The marker file picks the system, the remote fills in the address, and the token goes there."""
    origin("git.acme.com", "platform/api")
    (repo / ".gitlab-ci.yml").write_text("")
    monkeypatch.setenv("CI_DOCTOR_GITLAB_TOKEN", "t0ken")
    api.answer = lambda r: httpx.Response(200, json={} if r.url.path.endswith("version") else [])
    out = _init(keys, ENTER * 2)
    assert "Your GitLab's address · https://git.acme.com" in out
    assert _saved(repo) == {"ci": "gitlab", "gitlab": {"base_url": "https://git.acme.com"}}
    assert "◇  CI · GitLab: can read this repo's runs" in out
    assert "t0ken" not in out + (repo / ".ci-doctor.yml").read_text()
    assert api.seen[-1].url.path == "/api/v4/projects/platform/api/pipelines"


def test_a_wrong_address_is_asked_again(repo, origin, api, monkeypatch, keys):
    """No answer, then another server's page, then the right one: only that one is saved."""
    origin("github-alias")
    monkeypatch.setenv("CI_DOCTOR_GITHUB_TOKEN", "t")

    def answer(request):
        if request.url.host == "typo.acme.com":
            raise httpx.ConnectError("Name or service not known")
        if request.url.host == "wiki.acme.com":
            return httpx.Response(404, html="<h1>Not here</h1>")
        return httpx.Response(200, json=RUNS)

    api.answer = answer
    typed = ["typo.acme.com", "https://wiki.acme.com", "https://ghe.acme.com"]
    out = _init(keys, ENTER + "".join(ERASE + address + ENTER for address in typed))
    assert "That address doesn't work yet · Can't reach typo.acme.com. Check the address, your VPN" in out
    assert "something other than GitHub answers there (HTTP 404: Not Found)" in out
    assert _saved(repo) == {"ci": "github", "github": {"base_url": "https://ghe.acme.com/api/v3"}}
    # It isn't the git remote's host, so the next command would stop: say now what allows it.
    assert "set CI_DOCTOR_GITHUB__BASE_URL to https://ghe.acme.com/api/v3 in your environment" in out


def test_enter_again_keeps_an_address_that_does_not_answer(repo, origin, api, keys):
    """The VPN is off: the address is right, so the setup goes on with a warning."""
    origin("git.acme.com")

    def down(_request):
        raise httpx.ConnectTimeout("timed out")

    api.answer = down
    out = _init(keys, DOWN + ENTER * 3)
    assert out.count("That address doesn't work yet") == 1
    assert "▲  CI · GitLab: kept https://git.acme.com. git.acme.com isn't answering." in out
    assert _saved(repo)["gitlab"] == {"base_url": "https://git.acme.com"}


def test_a_secret_in_the_address_is_refused(repo, origin, keys):
    """It would land in a file teammates read; it doesn't stay on screen either."""
    origin("git.acme.com")
    out = _init(keys, ENTER + ERASE + "https://me:s3cret@git.acme.com" + ENTER * 2)
    assert "leave the password or token out" in out and "s3cret" not in out
    assert "s3cret" not in (repo / ".ci-doctor.yml").read_text()


def test_ctrl_c_at_the_address_saves_nothing(repo, origin, keys):
    """Half an answer is no answer."""
    origin("git.acme.com")
    out = _init(keys, ENTER)
    assert _saved(repo) is None and "Stopped." in out


def test_a_repo_that_chose_is_only_checked(repo, origin, keys):
    """A teammate answered: nothing is asked and the file stays as it is."""
    origin("gitlab.com")
    (repo / ".ci-doctor.yml").write_text("ci: gitlab  # ours\n")
    out = _init(keys, "")
    assert "Which CI system" not in out and "CI · GitLab: " in out
    assert (repo / ".ci-doctor.yml").read_text() == "ci: gitlab  # ours\n"


def test_an_unsupported_system_in_the_config_is_said(repo, keys):
    """The schema takes any name, but only two can be read."""
    (repo / ".ci-doctor.yml").write_text("ci: jenkins\n")
    assert "your config says jenkins, but ci-doctor reads github or gitlab" in _init(keys, "")


@pytest.mark.parametrize(
    "config",
    [
        {"ci": "gitlab", "gitlab": {"base_url": "https://evil.test"}},
        {"ci": "gitlab", "gitlab": {"token_env": "AWS_SECRET_ACCESS_KEY"}},
        {"ci": "gitlab", "gitlab": {"token_file": "/home/me/.ssh/id_rsa"}},
    ],
    ids=["host", "variable", "file"],
)
@pytest.mark.parametrize("asked", [False, True], ids=["ci-set", "ci-asked"])
def test_a_cloned_repo_cannot_have_a_secret_sent(repo, origin, api, monkeypatch, keys, config, asked):
    """`init` in a stranger's repo makes no request their config chose the target or the token of."""
    origin("gitlab.com")
    monkeypatch.setenv("CI_DOCTOR_GITLAB_TOKEN", "t")
    if asked:
        config = {"gitlab": config["gitlab"]}
    (repo / ".ci-doctor.yml").write_text(yaml.safe_dump(config))
    assert "not checked" in _init(keys, ENTER * 3)
    assert _saved(repo) == {"ci": "gitlab"} | config
    assert api.seen == []


def test_the_remote_s_host_in_the_repo_config_is_expected(repo, origin):
    """The usual company setup: the config names the server the repo was cloned from."""
    origin("git.acme.com")
    path = repo / ".ci-doctor.yml"
    path.write_text(yaml.safe_dump({"ci": "gitlab", "gitlab": {"base_url": "https://git.acme.com"}}))
    assert load_config([path]).gitlab.base_url == "https://git.acme.com"


@pytest.mark.parametrize(
    ("token", "response", "said"),
    [
        (
            "t",
            httpx.Response(401, json={"message": "Bad credentials"}),
            "was refused: it is wrong or expired",
        ),
        ("t", httpx.Response(404, json={"message": "Not Found"}), "can't see this repo's runs"),
        ("", httpx.Response(404, json={"message": "Not Found"}), "isn't visible without an API token"),
        ("", httpx.Response(503, html="<h1>Down</h1>"), "GitHub has a problem right now (HTTP 503"),
    ],
    ids=["refused", "no-access", "private", "server-error"],
)
def test_each_failure_says_what_to_do(repo, origin, api, monkeypatch, token, response, said):
    """The address is right, so none of these asks for it again."""
    origin("github.com")
    monkeypatch.setenv("CI_DOCTOR_GITHUB_TOKEN", token)
    api.answer = lambda _request: response
    ok, text = check_ci(load_config([]))
    assert not ok and said in text


def test_a_token_with_a_stray_character_is_not_a_wrong_address(repo, origin, api, monkeypatch):
    """Copied from a page that shortened it: asking for the address again wouldn't help."""
    origin("github.com")
    monkeypatch.setenv("CI_DOCTOR_GITHUB_TOKEN", "ghp_abc\u2026")
    ok, text = check_ci(load_config([]))
    assert not ok and "Check the token for stray characters" in text and "ghp_abc" not in text


def test_an_untrusted_certificate_is_not_a_wrong_address(repo, origin, api):
    """The server is there; the company's certificate isn't trusted yet."""
    origin("github.com")

    def untrusted(_request):
        raise httpx.ConnectError("[SSL: CERTIFICATE_VERIFY_FAILED] certificate verify failed: self-signed")

    api.answer = untrusted
    assert "REQUESTS_CA_BUNDLE" in check_ci(load_config([]))[1]


def test_json_from_another_service_is_a_wrong_address(repo, origin, api):
    """A 200 that isn't a list of runs."""
    origin("github.com")
    api.answer = lambda _request: httpx.Response(200, json={"status": "up"})
    with pytest.raises(WrongAddress):
        check_ci(load_config([]))


def test_a_repo_without_a_remote_is_not_checked(repo):
    """Nothing says which project to ask for."""
    assert check_ci(load_config([])) == (
        False,
        "not checked: GITHUB_REPOSITORY is not set and git origin gave no repository",
    )


@pytest.mark.parametrize(
    ("vendor", "typed", "saved"),
    [
        ("github", "github.com", "https://api.github.com"),
        ("github", "https://api.github.com/", "https://api.github.com"),
        ("github", "https://GHE.acme.com", "https://ghe.acme.com/api/v3"),
        ("github", "https://ghe.acme.com/api/v3/", "https://ghe.acme.com/api/v3"),
        ("github", "https://acme.ghe.com", "https://api.acme.ghe.com"),
        ("gitlab", "git.acme.com:8443/gitlab/", "https://git.acme.com:8443/gitlab"),
    ],
)
def test_an_address_is_saved_as_the_api_s(vendor, typed, saved):
    """People type what their browser shows; the API may live elsewhere."""
    assert base_url(vendor, typed) == saved


@pytest.mark.parametrize(
    "typed", ["", "ftp://x.test", "https://", "https://x.test:abc", "https://[x", "x.test?a=1"]
)
def test_what_is_no_address_is_refused(typed):
    """Every one of these reaches the user as a sentence, not a crash."""
    with pytest.raises(ValueError, match="not a web address"):
        base_url("gitlab", typed)


@pytest.mark.parametrize(
    ("files", "host", "expected"),
    [
        ([], None, "github"),
        ([], "gitlab.acme.com", "gitlab"),
        ([".gitlab-ci.yml"], "github.com", "gitlab"),
        ([".github/workflows/"], "gitlab.com", "github"),
        ([".gitlab-ci.yml", ".github/workflows/"], "gitlab.com", "gitlab"),
        ([".gitlab-ci.yml", ".github/workflows/"], "git.acme.com", "github"),
    ],
)
def test_the_likely_system(tmp_path, files, host, expected):
    """The CI's own files say more than the host; with both, the host decides."""
    for name in files:
        (tmp_path / name).mkdir(parents=True) if name.endswith("/") else (tmp_path / name).touch()
    assert likely(tmp_path, host) == expected


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("git@git.acme.com:group/sub/app.git", ("git.acme.com", "group/sub/app")),
        ("ssh://git@git.acme.com:2222/acme/app.git", ("git.acme.com", "acme/app")),
        ("https://me:t0ken@git.acme.com/acme/app", ("git.acme.com", "acme/app")),
        ("https://git.acme.com:8443/acme/app", ("git.acme.com:8443", "acme/app")),
        ("https://gitlab.com:443/acme/app", ("gitlab.com", "acme/app")),
        ("https://git.acme.com:99999/acme/app", (None, None)),
        ("work:acme/app.git", (None, "acme/app")),
        ("/srv/git/app.git", (None, None)),
        ("", (None, None)),
    ],
    ids=["scp", "ssh", "https", "https-port", "default-port", "bad-port", "ssh-alias", "folder", "none"],
)
def test_the_host_in_a_git_remote(monkeypatch, url, expected):
    """Only the host and the path: a token in the remote stays there."""
    from types import SimpleNamespace

    monkeypatch.setattr(git_origin.subprocess, "run", lambda *_a, **_k: SimpleNamespace(stdout=url + "\n"))
    assert git_origin.origin() == expected


def test_every_ci_system_that_can_be_read_is_offered():
    """In one table only, `init` would refuse a system that works, or offer one that doesn't."""
    assert set(HOSTS) == set(SEGMENTERS)


def test_an_address_from_my_own_config_reaches_the_team(repo, origin, api, monkeypatch, keys):
    """Only `ci: gitlab` in the shared file would send every teammate to gitlab.com."""
    origin("git.acme.com")
    monkeypatch.setenv("CI_DOCTOR_GITLAB__BASE_URL", "https://git.acme.com")
    api.answer = lambda r: httpx.Response(200, json={} if r.url.path.endswith("version") else [])
    _init(keys, DOWN + ENTER * 2)
    assert _saved(repo) == {"ci": "gitlab", "gitlab": {"base_url": "https://git.acme.com"}}


def test_a_certificate_for_another_name_is_a_wrong_address(repo, origin, api):
    """SSH on one host, the web on another: no certificate setting fixes that."""
    origin("github.com")

    def mismatch(_request):
        raise httpx.ConnectError(
            "certificate verify failed: Hostname mismatch, certificate is not valid for 'x'"
        )

    api.answer = mismatch
    with pytest.raises(WrongAddress, match="another name"):
        check_ci(load_config([]))


def test_a_token_that_cannot_be_sent_is_not_quoted(repo, origin, api, monkeypatch):
    """The HTTP library's message holds the whole header."""
    origin("github.com")
    monkeypatch.setenv("CI_DOCTOR_GITHUB_TOKEN", "s3cret\r\n")

    def illegal(request):
        assert request.headers["authorization"] == "Bearer s3cret"  # the pasted newline is gone
        raise httpx.LocalProtocolError("Illegal header value b'Bearer s3cret'")

    api.answer = illegal
    ok, said = check_ci(load_config([]))
    assert not ok and "Check the token for stray characters" in said and "s3cret" not in said
