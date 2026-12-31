"""Config layering: defaults, file/env/flag precedence, the `matchers:` block, matcher fields."""

import tomllib
from pathlib import Path

import pytest
from pydantic import ValidationError

from ci_doctor.config.loader import _deep_merge, default_config, load_config
from ci_doctor.config.schemas import SCHEMA_ID, Config
from ci_doctor.errors import SetupError


def test_defaults_load_and_validate():
    """The shipped config loads and validates with no user input at all."""
    cfg = load_config(environ={})
    assert isinstance(cfg, Config)
    assert cfg.ci == "github"
    assert cfg.scm is None and cfg.scm_vendor == "github"  # the note follows the CI system
    assert cfg.phases["step_script"] == "script"  # from defaults.yml
    assert cfg.github.timeout_seconds == 30  # scalar default from schema
    assert cfg.github.base_url == "https://api.github.com"  # official default, overridable
    assert cfg.gitlab.base_url == "https://gitlab.com"


def test_defaults_select_every_official_matcher():
    """With no `include` anywhere, every official matcher runs."""
    cfg = load_config(environ={})
    assert cfg.matchers.registries == {"official": "https://matchers.cidoc.dev/"}
    assert cfg.matchers.include == ["official/all"]


def test_scm_defaults_to_the_ci_system(tmp_path):
    """Left unset, the git host is the CI system — right for GitLab and GitHub."""
    p = tmp_path / ".ci-doctor.yml"
    p.write_text("ci: github\n")
    cfg = load_config(repo_config=p, environ={})
    assert cfg.scm is None and cfg.scm_vendor == "github"


def test_scm_is_independent_of_ci(tmp_path):
    """The mixed case the split exists for: Jenkins building a GitLab repo."""
    p = tmp_path / ".ci-doctor.yml"
    p.write_text("ci: jenkins\nscm: gitlab\n")
    cfg = load_config(repo_config=p, environ={}, uses=())  # Jenkins can't be read yet
    assert (cfg.ci, cfg.scm_vendor) == ("jenkins", "gitlab")


def test_the_old_provider_key_is_an_unknown_key(tmp_path):
    """`provider:` was renamed `ci:`; before stable, the old spelling is a typo like any other."""
    p = tmp_path / ".ci-doctor.yml"
    p.write_text("provider: github\n")
    with pytest.raises(SetupError, match="provider"):
        load_config(repo_config=p, environ={})


def test_unknown_key_is_error(tmp_path):
    """A typo in a config file raises rather than being silently ignored."""
    p = tmp_path / ".ci-doctor.yml"
    p.write_text("gitlab:\n  nonsense_key: 1\n")
    with pytest.raises(SetupError):
        load_config(repo_config=p, environ={})


def test_repo_file_overrides_defaults(tmp_path):
    """The repo file wins over the shipped defaults, key by key."""
    p = tmp_path / ".ci-doctor.yml"
    p.write_text("gitlab:\n  base_url: https://gl.internal\n  timeout_seconds: 99\n")
    cfg = load_config(repo_config=p, environ={})
    assert cfg.gitlab.base_url == "https://gl.internal"
    assert cfg.gitlab.timeout_seconds == 99


def test_missing_repo_file_raises(tmp_path):
    """An explicitly named config file that does not exist is an error."""
    with pytest.raises(SetupError):
        load_config(repo_config=tmp_path / "nope.yml", environ={})


def test_env_overlay_nested_and_token_collision():
    """Nested env vars apply, and secret-looking ones are ignored, not rejected."""
    env = {
        "CI_DOCTOR_LLM__TEMPERATURE": "0.7",
        "CI_DOCTOR_GITLAB_TOKEN": "supersecret",  # secret, not a config key -> ignored
        "CI_DOCTOR_LLM_KEY": "k",  # ditto
    }
    cfg = load_config(environ=env)  # must not raise on the secret vars
    assert cfg.llm.temperature == 0.7


def test_deep_merge_list_replaces():
    """Ordinary lists replace wholesale rather than concatenating."""
    base = {"a": {"x": [1, 2]}, "b": 1}
    over = {"a": {"x": [9]}}
    assert _deep_merge(base, over) == {"a": {"x": [9]}, "b": 1}


def _write(tmp_path, body):
    """Write a `.ci-doctor.yml` into tmp_path and return its path."""
    path = tmp_path / ".ci-doctor.yml"
    path.write_text(body)
    return path


def test_registries_merge_and_include_replaces(tmp_path):
    """A repo adds a registry without losing `official`, and its include is the whole selection."""
    acme = (tmp_path / "matchers").as_posix()  # absolute on every OS, so it isn't anchored
    body = f"matchers:\n  registries:\n    acme: {acme}\n  include: [acme/deploy, official/python]\n"
    cfg = load_config(repo_config=_write(tmp_path, body), environ={})
    assert cfg.matchers.registries == {"official": "https://matchers.cidoc.dev/", "acme": acme}
    assert cfg.matchers.include == ["acme/deploy", "official/python"]


def test_an_unqualified_include_says_how_to_qualify_it(tmp_path):
    """`python` alone names no registry; the error shows the qualified form."""
    with pytest.raises(SetupError, match="official/python"):
        load_config(repo_config=_write(tmp_path, "matchers:\n  include: [python]\n"), environ={})


@pytest.mark.parametrize(
    "matchers", [{"include": ["official/pytest\n"]}, {"registries": {"acme\n": "/srv/reg"}}]
)
def test_a_trailing_newline_does_not_pass_as_an_alias_or_reference(matchers):
    """`re.match` with `$` accepts one; the whole string must match."""
    with pytest.raises(ValidationError):
        Config(matchers=matchers)


def test_default_config_ignores_the_repo_file(tmp_path, monkeypatch):
    """`default_config()` is the diff baseline, so it must ignore user layers."""
    monkeypatch.chdir(tmp_path)
    _write(tmp_path, "llm:\n  enabled: false\n")
    assert load_config(environ={}).llm.enabled is False  # picked up as the repo layer
    assert default_config().llm.enabled is True  # baseline ignores it


def test_json_schema_documents_every_field():
    """Every config field carries a description — the schema is a published asset."""
    # The schema is a published release asset; an undescribed field ships an
    # undocumented knob, so require a description on all of them.
    schema = Config.model_json_schema()
    undocumented = [
        f"{name}.{prop}"
        for name, model in ({"Config": schema} | schema["$defs"]).items()
        for prop, spec in model.get("properties", {}).items()
        if not spec.get("description")
    ]
    assert not undocumented, f"config fields missing a description: {undocumented}"


def test_latency_knobs_have_defaults():
    """The two knobs that bound LLM latency ship with working defaults."""
    cfg = load_config(environ={})
    assert cfg.llm.max_retries == 1  # HTTP-level retries; the SDK default of 2 amplifies
    assert cfg.analysis.max_parallel_jobs == 4


def test_latency_knobs_reject_nonsense():
    """Neither knob accepts a value that would stall or disable the run."""
    with pytest.raises(SetupError):
        load_config(environ={}, overrides={"llm": {"max_retries": -1}})
    with pytest.raises(SetupError):
        load_config(environ={}, overrides={"analysis": {"max_parallel_jobs": 0}})


@pytest.mark.parametrize(
    "body",
    [
        "denoise:\n  noise_patterns: ['(?<=x)y']\n",
        "redaction:\n  extra_patterns: ['tok\\Z']\n",
    ],
)
def test_a_pattern_re2_cannot_compile_is_a_config_error(tmp_path, body):
    """Every user-regex surface is RE2, and a bad one fails the load, not the run."""
    with pytest.raises(SetupError, match="is not valid RE2"):
        load_config(repo_config=_write(tmp_path, body), environ={})


@pytest.mark.parametrize(
    "body",
    [
        "denoise:\n  noise_patterns: ['']\n",  # drops every non-anchor line
        "redaction:\n  extra_patterns: ['']\n",  # a marker between every character
    ],
)
def test_an_empty_regex_is_a_config_error(tmp_path, body):
    """`''` compiles in RE2, and is a silent bug on every regex surface."""
    with pytest.raises(SetupError, match="at least 1 character"):
        load_config(repo_config=_write(tmp_path, body), environ={})


def test_schema_url_lives_in_the_canonical_repo():
    """Editors fetch the schema by this URL; it must name the repo releases are published from."""
    root = Path(__file__).resolve().parent.parent
    repo = tomllib.loads((root / "pyproject.toml").read_text())["project"]["urls"]["Repository"]
    header = (root / "ci_doctor/config/defaults.yml").read_text().splitlines()[0]
    assert repo == "https://github.com/ci-doctor/ci-doctor"
    assert SCHEMA_ID == f"{repo}/releases/latest/download/ci-doctor.schema.json"
    assert header == f"# yaml-language-server: $schema={SCHEMA_ID}"


def test_the_user_config_sits_between_the_defaults_and_the_repo_file(tmp_path, _user_config_dir):
    """The user file applies everywhere; a repo file still overrides it."""
    (_user_config_dir / "config.yml").write_text("ci: github\nllm:\n  model: mine\n")
    repo = tmp_path / ".ci-doctor.yml"
    repo.write_text("llm:\n  model: the-repo's\n")
    cfg = load_config(repo, environ={})
    assert (cfg.ci, cfg.llm.model) == ("github", "the-repo's")


@pytest.mark.parametrize(
    ("body", "said"),
    [
        ("gitlab: {base_ur: s3cret}", "unknown key gitlab.base_ur. Did you mean base_url?"),
        ("matchers: {includes: []}", "unknown key matchers.includes. Did you mean include?"),
        ("nonsense: 1", "unknown key nonsense."),
        ("github: {timeout_seconds: soon}", "github.timeout_seconds must be a whole number, not 'soon'"),
        ("github: {verify_ssl: [1]}", "github.verify_ssl must be true or false, not a list"),
        ("github: 3", "github must be a mapping, not 3"),
        ("llm: {backend: gpt}", "llm.backend must be 'openai', "),
        ("llm: {backend: azure}", "llm: llm.backend 'azure' requires an `llm.azure:` block"),
        (
            "gitlab: {base_url: 'bot:s3cret@git.acme.com'}",
            "gitlab.base_url must start with https:// or http://",
        ),
        (
            "gitlab: {base_url: 'https://bot:s3cret@git.acme.com:99999'}",
            "gitlab.base_url: not a web address, such as https://git.example.com",
        ),
        ("github: {base_url: 'https://[::1'}", "github.base_url: not a web address"),
        ('github: {base_url: "https://git\\u200b.acme.com"}', "github.base_url: not a web address"),
        (
            "llm: {gcp: {location: evil.test/}}",
            "llm.gcp.location must be lowercase letters, digits and dashes",
        ),
        ("llm: {aws: {region: evil.test/}}", "llm.aws.region must be lowercase letters, digits and dashes"),
        ("ci: [", "not valid YAML on line 2"),
        ("- a", "the top level must be a mapping"),
        ("ci: jenkins", "ci: jenkins isn't supported yet. Use github or gitlab."),
    ],
)
def test_a_mistake_is_one_sentence(tmp_path, body, said):
    """It names the file and the key, and never links to a library's website."""
    path = _write(tmp_path, body + "\n")
    with pytest.raises(SetupError) as err:
        load_config(repo_config=path, environ={})
    text = str(err.value)
    assert said in text and "pydantic" not in text and "s3cret" not in text and "\n" not in text
    # Windows keeps its temp folder under the home folder, which is shown as `~`.
    assert text.startswith((str(path), "~/")) or "isn't supported" in text


def test_a_mistake_names_the_layer_it_came_from(tmp_path):
    """A file is not blamed for what the environment set."""
    path = _write(tmp_path, "github: {timeout_seconds: 5}\n")
    with pytest.raises(SetupError, match=r"^CI_DOCTOR_\* environment variables: github.timeout_seconds"):
        load_config(repo_config=path, environ={"CI_DOCTOR_GITHUB__TIMEOUT_SECONDS": "soon"})


def test_every_mistake_is_listed(tmp_path):
    """Fixing one at a time would take a run each."""
    with pytest.raises(SetupError) as err:
        load_config(repo_config=_write(tmp_path, "nope: 1\ngithub: {timeout_seconds: x}\n"), environ={})
    assert len(str(err.value).splitlines()) == 2
