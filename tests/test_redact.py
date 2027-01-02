"""Secret scrubbing: known shapes, env literals, and the disable switch."""

from ci_doctor.config.schemas.redaction import RedactionConfig
from ci_doctor.core.redact import redact_text


def test_redacts_common_secrets():
    """Tokens, URL credentials, bearer headers and assignments are all scrubbed."""
    text = (
        "token glpat-ABCDEFGHIJKLMNOPQRSTUVWX\n"
        "clone https://user:hunter2@git.internal/repo.git\n"
        "Authorization: Bearer abcdef0123456789\n"
        "AWS_SECRET=supersecretvalue\n"
    )
    out = redact_text(text)
    assert "glpat-ABCDEFGHIJKLMNOPQRSTUVWX" not in out
    assert "hunter2" not in out
    assert "abcdef0123456789" not in out
    assert "supersecretvalue" not in out
    assert "[REDACTED:" in out
    assert "git.internal" in out  # host preserved, only credentials removed


def test_env_secret_literal_scrubbed():
    """A secret-named env var's value is scrubbed even with no matching pattern."""
    env = {"CI_JOB_SECRET": "s3cr3t-value-xyz", "PATH": "/usr/bin"}
    out = redact_text("deploying with s3cr3t-value-xyz now", environ=env)
    assert "s3cr3t-value-xyz" not in out
    assert "[REDACTED:env]" in out


def test_disabled_is_passthrough():
    """Disabling redaction returns the text untouched."""
    cfg = RedactionConfig(enabled=False)
    assert redact_text("glpat-ABCDEFGHIJKLMNOPQRSTUVWX", cfg) == "glpat-ABCDEFGHIJKLMNOPQRSTUVWX"


def test_a_lone_surrogate_does_not_crash_user_redaction():
    """RE2 matches UTF-8 bytes; a half surrogate from a model's JSON reply has none."""
    out = redact_text("x tok_abc \udcff", RedactionConfig(extra_patterns=[r"tok_\w+"]), environ={})
    assert "tok_abc" not in out
    assert "[REDACTED:custom0]" in out


def test_the_name_of_a_variable_is_not_a_secret():
    """A setting that says which variable holds the token may be shown; a token pasted there may not."""
    environ = {"CI_DOCTOR_GITHUB__TOKEN_ENV": "MY_CI_VAR", "MY_CI_VAR": "x"}
    assert redact_text("the token in MY_CI_VAR", environ=environ) == "the token in MY_CI_VAR"
    pasted = {"CI_DOCTOR_GITHUB__TOKEN_ENV": "hunter2hunter2"}
    assert "hunter2" not in redact_text("the value hunter2hunter2", environ=pasted)
