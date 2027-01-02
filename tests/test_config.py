"""Config layering: defaults, file/env/flag precedence, the `matchers:` block, matcher fields."""

import tomllib
from pathlib import Path

import pytest
from pydantic import ValidationError

from ci_doctor.config.loader import _deep_merge, default_config, load_config
from ci_doctor.config.schemas import SCHEMA_ID, Config
from ci_doctor.config.schemas._base import PHASE
from ci_doctor.core.models import Phase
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
    with pytest.raises(SetupError, match="is empty"):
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
        ("github: 3", "github must be a block of `key: value` lines, not 3."),
        ("llm: {backend: gpt}", "llm.backend must be 'openai', "),
        ("llm: {backend: azure}", "llm: backend 'azure' needs its settings too, such as `azure: {endpoint: "),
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
        ("- a", "it must be `key: value` lines"),
        ("llm:\n\tmodel: x", "not valid YAML on line 2. Indent with spaces, not tabs"),
        ("llm: {model: 2024-13-45}", "a date or number in it can't be read. Put quotes around it"),
        ("1: a", "the file has a key that YAML doesn't read as text"),
        ("phases: {on: script}", "phases has a key that YAML doesn't read as text"),
        ("llm: {model: 2024-01-01}", "llm.model must be text. Put quotes around its value."),
        ("github: {token: s3cret}", "put it in a variable, and that variable's name in token_env."),
        ("github: {timeout_seconds: s3cret-of-20-chars-or-more}", "a whole number, not the text there."),
        ("github: {timeout_seconds: 0}", "github.timeout_seconds must be greater than 0, not 0."),
        ("github: {base_url: 'https://a b'}", "github.base_url: not a web address"),
        ("analysis: {max_jobs_analyzed: 0}", "analysis.max_jobs_analyzed must be greater than or equal to 1"),
        ("phases: {test: testing}", "phases.test must be provision, prepare, "),
        ("llm: {backend: opena}", "not 'opena'. Did you mean openai?"),
        (
            "redaction: {extra_patterns: ['(s3cret']}",
            "redaction.extra_patterns.0 is not valid RE2: missing ).",
        ),
        ("redaction: {extra_patterns: ['(?=s3cret)']}", "is not valid RE2: invalid perl operator"),
        ("telemetry: {id: me}", "telemetry.id isn't an ID ci-doctor made."),
        ("matchers: {registries: {My: ./x}}", "'My' can't be a registry name."),
        ("matchers: {include: [official/ruff.format]}", "Use the whole matcher, `official/ruff`."),
        ("ci: s3cret-of-20-chars-or-more", "ci: this value isn't supported yet."),
        ("ci: gitlba", "ci: gitlba isn't supported. Did you mean gitlab?"),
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


def test_the_phases_are_the_ones_attribution_knows():
    """`config/` can't import `core/`, so the list is written twice."""
    assert PHASE == f"^({'|'.join(Phase)})$"


def test_a_mistake_names_the_layer_it_came_from(tmp_path):
    """A file is not blamed for what the environment set."""
    path = _write(tmp_path, "github: {timeout_seconds: 5}\n")
    with pytest.raises(SetupError, match=r"^CI_DOCTOR_GITHUB__TIMEOUT_SECONDS must be a whole number"):
        load_config(repo_config=path, environ={"CI_DOCTOR_GITHUB__TIMEOUT_SECONDS": "soon"})


@pytest.mark.parametrize(
    ("environ", "said"),
    [
        (
            {"CI_DOCTOR_LLM__MODLE": "x"},
            "unknown variable CI_DOCTOR_LLM__MODLE. Did you mean CI_DOCTOR_LLM__MODEL?",
        ),
        ({"CI_DOCTOR_LLM": "s3cret"}, "CI_DOCTOR_LLM can't be one value. Set CI_DOCTOR_LLM__<setting>"),
        (
            {"CI_DOCTOR_LLM": "s3cret", "CI_DOCTOR_LLM__MODEL": "x"},
            "CI_DOCTOR_LLM and CI_DOCTOR_LLM__MODEL can't",
        ),
        ({"CI_DOCTOR_LLM__BACKEND": "azure"}, "llm: backend 'azure' needs its settings too"),
    ],
)
def test_a_mistake_in_the_environment_names_the_variable(environ, said):
    """Never its value, which may be a token."""
    with pytest.raises(SetupError) as err:
        load_config(environ=environ)
    assert said in str(err.value) and "s3cret" not in str(err.value)


def test_a_model_named_like_a_date_that_does_not_exist_is_text():
    """YAML would fail on it."""
    assert load_config(environ={"CI_DOCTOR_LLM__MODEL": "2024-13-45"}).llm.model == "2024-13-45"


def test_a_variable_with_one_underscore_too_few_is_pointed_out(caplog):
    """It does nothing, and the reader thinks it does. A token's variable is not one."""
    load_config(environ={"CI_DOCTOR_LLM_MODEL": "x", "CI_DOCTOR_GITHUB_TOKEN": "t"})
    assert [r.getMessage() for r in caplog.records if r.levelname == "WARNING"] == [
        "CI_DOCTOR_LLM_MODEL is ignored. Write it with two underscores: CI_DOCTOR_LLM__MODEL."
    ]


def test_an_address_python_cannot_split_is_left_for_the_registry_to_refuse(tmp_path):
    """Not a crash while the config loads."""
    body = "matchers: {registries: {r: 'https://[bad/'}}\n"
    cfg = load_config(repo_config=_write(tmp_path, body), environ={})
    assert cfg.matchers.registries["r"] == "https://[bad/"


def test_every_mistake_is_listed(tmp_path):
    """Fixing one at a time would take a run each."""
    with pytest.raises(SetupError) as err:
        load_config(repo_config=_write(tmp_path, "nope: 1\ngithub: {timeout_seconds: x}\n"), environ={})
    assert len(str(err.value).splitlines()) == 2
