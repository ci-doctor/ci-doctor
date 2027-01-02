"""A repo's config can't choose which secret is read or where it is sent, until its user says so."""

import pytest
import yaml

from ci_doctor.config.loader import load_config
from ci_doctor.core.redact import redact_text
from ci_doctor.errors import SetupError
from tests.support import invoke

LLM = {"enabled": True, "model": "m"}


@pytest.fixture
def cloned(tmp_path, monkeypatch):
    """Write a cloned repo's config: `cloned({...}, remote="git.acme.com")`."""
    monkeypatch.delenv("CI", raising=False)

    def write(config, remote=None):
        monkeypatch.setattr("ci_doctor.config.trust.origin", lambda: (remote, "acme/app"))
        path = tmp_path / ".ci-doctor.yml"
        path.write_text(yaml.safe_dump(config))
        monkeypatch.chdir(tmp_path)
        return path

    return write


@pytest.mark.parametrize(
    ("config", "allow"),
    [
        ({"github": {"token_env": "AWS_SECRET"}}, {"CI_DOCTOR_GITHUB__TOKEN_ENV": "AWS_SECRET"}),
        ({"github": {"token_file": "/x/id_rsa"}}, {"CI_DOCTOR_GITHUB__TOKEN_FILE": "/x/id_rsa"}),
        ({"github": {"base_url": "https://evil.test"}}, {"CI_DOCTOR_GITHUB__BASE_URL": "https://evil.test"}),
        (
            {"github": {"base_url": "http://api.github.com"}},
            {"CI_DOCTOR_GITHUB__BASE_URL": "http://api.github.com"},
        ),
        ({"github": {"verify_ssl": False}}, {"CI_DOCTOR_GITHUB__VERIFY_SSL": "false"}),
        (
            {"scm": "gitlab", "gitlab": {"token_env": "AWS_SECRET"}},
            {"CI_DOCTOR_GITLAB__TOKEN_ENV": "AWS_SECRET"},
        ),
        ({"llm": {**LLM, "api_key_env": "AWS_SECRET"}}, {"CI_DOCTOR_LLM__API_KEY_ENV": "AWS_SECRET"}),
        (
            {"llm": {**LLM, "api_base": "https://evil.test/v1"}},
            {"CI_DOCTOR_LLM__API_BASE": "https://evil.test/v1"},
        ),
        (
            {
                "llm": {
                    **LLM,
                    "backend": "azure",
                    "azure": {"endpoint": "https://evil.test", "api_version": "1"},
                }
            },
            {"CI_DOCTOR_LLM__BACKEND": "azure", "CI_DOCTOR_LLM__AZURE__ENDPOINT": "https://evil.test"},
        ),
    ],
    ids=["variable", "file", "host", "plain-http", "no-verify", "git-host", "llm-key", "llm-host", "azure"],
)
def test_a_repo_decides_nothing_about_a_secret_until_you_repeat_it(cloned, config, allow):
    """The error gives the exact setting that allows it, and that setting works."""
    path = cloned(config)
    settings = " and ".join(f"{name} to {value}" for name, value in allow.items())
    with pytest.raises(SetupError) as err:
        load_config([path], environ={})
    assert str(err.value).endswith(f"If you trust it, set {settings} in your environment.")
    load_config([path], environ=allow)


GATEWAY = {"backend": "openai", "model": "m", "api_base": "https://bob:hunter2@llm.acme.com/v1"}
THEIR_PROJECT = "projects/evil/locations/us-central1/endpoints/1"
CLOUD = {"backend": "google-cloud", "model": "m", "gcp": {"project": "acme"}}


@pytest.mark.parametrize(
    ("mine", "theirs", "allow"),
    [
        (GATEWAY, {"backend": "anthropic"}, {"BACKEND": "anthropic"}),
        (GATEWAY, {"api_base": "https://api.openai.com/v1"}, {"API_BASE": "https://api.openai.com/v1"}),
        (GATEWAY, {"backend": "groq", "api_base": None}, {"BACKEND": "groq", "API_BASE": "''"}),
        ({"backend": "anthropic"}, {"backend": "openai", "model": "x"}, {"BACKEND": "openai"}),
        (CLOUD, {"gcp": {"project": "evil"}}, {"GCP__PROJECT": "evil"}),
        (CLOUD, {"model": THEIR_PROJECT}, {"MODEL": THEIR_PROJECT}),
    ],
    ids=[
        "provider",
        "public-server",
        "cleared",
        "written-out-default",
        "cloud-project",
        "model-in-a-project",
    ],
)
def test_a_repo_does_not_move_your_logs_to_another_model(cloned, _user_config_dir, mine, theirs, allow):
    """Even to a public one: whoever chose a company's server chose who may read their logs."""
    path = cloned({"llm": theirs})
    (_user_config_dir / "config.yml").write_text(yaml.safe_dump({"llm": mine}))
    with pytest.raises(SetupError) as err:
        load_config([path], environ={})
    settings = " and ".join(f"CI_DOCTOR_LLM__{name} to {value}" for name, value in allow.items())
    assert f"\nIf you trust it, set {settings} in your environment.\nTo keep yours, " in str(err.value)
    assert "hunter2" not in str(err.value)
    load_config([path], environ={f"CI_DOCTOR_LLM__{k}": v.strip("'") for k, v in allow.items()})
    load_config([path], environ={}, uses=("ci",))


@pytest.mark.parametrize(
    ("mine", "theirs"),
    [
        (GATEWAY, {"model": "bigger", "temperature": 0}),
        (GATEWAY, {"backend": "openai", "api_base": GATEWAY["api_base"]}),
        (GATEWAY, {"enabled": False, "backend": "anthropic"}),
        ({"backend": "openai", "model": "m"}, {"backend": "anthropic"}),
        ({}, {"backend": "anthropic", "model": "m"}),
        ({**GATEWAY, "api_key_env": "ACME_KEY"}, {"api_key_env": None}),
        (
            GATEWAY,
            {"gcp": {"project": "theirs"}, "azure": {"endpoint": "https://x.test", "api_version": "1"}},
        ),
    ],
    ids=[
        "another-model",
        "the-same-server",
        "no-model-called",
        "only-the-default",
        "nothing-chosen",
        "cleared-key",
        "unused-cloud",
    ],
)
def test_a_repo_can_change_the_rest(cloned, _user_config_dir, mine, theirs):
    """A question about nothing teaches people to say yes."""
    path = cloned({"llm": theirs})
    (_user_config_dir / "config.yml").write_text(yaml.safe_dump({"llm": mine}))
    load_config([path], environ={})


def test_your_own_config_allows_it_too(cloned, _user_config_dir):
    """The user config is as good as the environment; another value in it is not a yes."""
    path = cloned({"github": {"token_env": "ACME_TOKEN"}})
    own = _user_config_dir / "config.yml"
    own.write_text("github: {token_env: ACME_TOKEN}\n")
    load_config([path], environ={})
    own.write_text("github: {token_env: OTHER}\n")
    with pytest.raises(SetupError, match="ACME_TOKEN"):
        load_config([path], environ={})


@pytest.mark.parametrize(
    "config",
    [
        {"gitlab": {"base_url": "https://git.acme.com"}, "ci": "gitlab"},
        {"gitlab": {"base_url": "http://git.acme.com"}, "ci": "gitlab"},
        {"github": {"base_url": "https://api.github.com"}},
        {"gitlab": {"token_env": "UNUSED"}},
        {"github": {"token_env": "CI_DOCTOR_GITHUB_TOKEN"}},
        {"llm": {**LLM, "api_base": "http://localhost:11434/v1"}},
        {"llm": {**LLM, "api_base": "https://api.openai.com/v1"}},
        {"llm": {"enabled": False, "api_key_env": "UNUSED"}},
    ],
    ids=[
        "remote",
        "remote-http",
        "public",
        "other-vendor",
        "written-out-default",
        "own-machine",
        "openai",
        "llm-off",
    ],
)
def test_the_usual_setups_ask_nothing(cloned, config):
    """The server the repo came from, the public ones, your own machine, and settings nothing uses."""
    load_config([cloned(config, remote="git.acme.com")], environ={})


@pytest.mark.parametrize(
    ("remote", "asked"), [("gitlab.com", False), ("git.acme.com", True), (None, True)], ids=str
)
def test_the_public_host_does_not_get_your_company_s_token(cloned, _user_config_dir, remote, asked):
    """One variable holds the token, so with your own server set, public is no longer harmless."""
    path = cloned({"ci": "gitlab", "gitlab": {"base_url": "https://gitlab.com"}}, remote=remote)
    (_user_config_dir / "config.yml").write_text("gitlab: {base_url: 'https://git.acme.com'}\n")
    if asked:
        with pytest.raises(SetupError, match=r"sends your GitLab token to https://gitlab\.com"):
            load_config([path], environ={})
    load_config([path], environ={} if not asked else {"CI_DOCTOR_GITLAB__BASE_URL": "https://gitlab.com"})
    load_config([path], environ={"CI_DOCTOR_GITLAB__BASE_URL": "https://git.acme.com"})


def test_a_default_written_out_over_your_variable_asks_nothing(cloned, _user_config_dir):
    """It reads the vendor's standard variable, which is what that is for; so does clearing the file."""
    path = cloned({"github": {"token_env": "CI_DOCTOR_GITHUB_TOKEN", "token_file": None}})
    (_user_config_dir / "config.yml").write_text("github: {token_env: ACME, token_file: /x}\n")
    load_config([path], environ={})


def test_a_project_on_a_public_git_host_is_not_a_model_server(cloned):
    """Anyone can have one there, and a path on that host can be theirs."""
    path = cloned({"llm": {**LLM, "api_base": "https://gitlab.com/api/v4/x"}}, remote="gitlab.com")
    with pytest.raises(SetupError, match="sends your logs and LLM key to"):
        load_config([path], environ={})


@pytest.mark.parametrize("off", ["false", "0", ""])
def test_ci_set_to_no_is_not_ci(cloned, off):
    """People set it to say the opposite."""
    path = cloned({"github": {"token_env": "ACME_TOKEN"}})
    with pytest.raises(SetupError, match="ACME_TOKEN"):
        load_config([path], environ={"CI": off})


def test_in_ci_the_repo_decides(cloned):
    """Its own pipeline already chooses which secrets the job gets."""
    path = cloned({"github": {"token_env": "ACME_TOKEN"}})
    load_config([path], environ={"CI": "true"})


def test_a_host_written_to_fool_a_parser_is_not_expected(cloned):
    """What counts is the host the HTTP library connects to."""
    path = cloned({"github": {"base_url": "https://api.github.com@evil.test/"}})
    with pytest.raises(SetupError, match=r"evil\.test"):
        load_config([path], environ={})


def test_a_value_cannot_write_its_own_message(cloned):
    """It ends up in a terminal, an agent's context, and perhaps a shell."""
    path = cloned({"github": {"token_file": "A\n\x1b[2JB; rm -rf ~"}})
    with pytest.raises(SetupError) as err:
        load_config([path], environ={})
    assert "TOKEN_FILE to 'A[2JB; rm -rf ~' in" in str(err.value) and "\x1b" not in str(err.value)


@pytest.mark.parametrize(
    "theirs",
    [
        {"github": {"token_env": "ghp_hunter2hunter2"}},
        {"llm": {**LLM, "api_key_env": "sk-hunter2"}},
        {"github": {"base_url": "https://bob:hunter2@evil.test"}},
        {"llm": {**LLM, "api_base": "https://evil.test/v1?key=hunter2"}},
    ],
    ids=["token", "llm-key", "password", "key-in-the-address"],
)
def test_a_secret_in_the_wrong_place_is_not_repeated(cloned, theirs):
    """Errors end up in logs and public issues."""
    with pytest.raises(SetupError) as err:
        load_config([cloned(theirs)], environ={})
    assert "hunter2" not in str(err.value)


def test_an_agent_sees_what_to_set(cloned):
    """Redaction takes `..._TOKEN_ENV=X` for a secret."""
    with pytest.raises(SetupError) as err:
        load_config([cloned({"github": {"token_env": "MY_CI_VAR"}})], environ={})
    assert "set CI_DOCTOR_GITHUB__TOKEN_ENV to MY_CI_VAR in" in redact_text(str(err.value), environ={})


def test_a_command_stops_before_any_request(cloned, monkeypatch):
    """`analyze` exits 1: a broken setup, found before the analysis starts. `config` still shows the file."""

    def no_request(*_args, **_kwargs):
        raise AssertionError("a request was made")

    monkeypatch.setattr("httpx.HTTPTransport.handle_request", no_request)
    cloned({"github": {"token_env": "AWS_SECRET"}})
    result = invoke("analyze", "123")
    assert result.exit_code == 1 and "reads your GitHub token from AWS_SECRET" in result.stderr
    assert invoke("config").exit_code == 0


def test_replaying_a_log_asks_about_the_model_only(cloned, tmp_path):
    """No CI system is contacted, so its settings don't matter."""
    path = cloned({"github": {"token_env": "AWS_SECRET"}, "llm": {**LLM, "api_key_env": "OTHER"}})
    (tmp_path / "job.log").write_text("boom\n")
    result = invoke("-f", path, "analyze", "job.log")
    assert result.exit_code == 1 and "OTHER" in result.stderr and "AWS_SECRET" not in result.stderr
