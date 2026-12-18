"""The telemetry contract: every event and field ci-doctor may send, and nothing else (invariant #13).

Every value is closed: a literal, an enum, a bool, a rounded count, or a short word that
matches a pattern, never free text; `tests/test_telemetry.py` fails on a free-text field.
The endpoint (ci-doctor/infra, `cloudflare/workers/telemetry`) accepts exactly the names
`schema()` lists, from a copy of `ci-doctor telemetry schema`.
"""

import re
from collections.abc import Collection
from typing import Annotated, ClassVar, Literal

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, StringConstraints

from ci_doctor.core.models import Confidence, FailureReason, Phase

#: The version of this list. Raise it when a new *kind* of data is added: everyone is asked again.
CONTRACT = 1


def two_figures(n: int) -> int:
    """`n` to two significant figures (6,843 -> 6,800): p50 and p95 still work, exact sizes don't leave.

    Args:
        n: A count or a size.

    Returns:
        The rounded value.
    """
    return round(n, 2 - len(str(abs(n)))) if abs(n) >= 100 else n


Count = Annotated[int, Field(ge=0), AfterValidator(two_figures)]
Millis = Annotated[
    int, Field(ge=0, description="Milliseconds, unrounded: PostHog's latency views need them.")
]
#: A class, rule or harness name from code: letters, digits and `_`.
Name = Annotated[str, StringConstraints(pattern=r"^[A-Za-z_][A-Za-z0-9_]{0,59}$")]
Version = Annotated[str, StringConstraints(pattern=r"^(dev|other|\d+(\.\d+){0,3}([.+-]?[a-z0-9]+){0,4})$")]
#: A matcher or bundle of the official registry: custom ones are counted, never named.
OfficialRef = Annotated[str, StringConstraints(pattern=r"^official/[a-z0-9][a-z0-9_.-]{0,59}$")]
CommandPath = Annotated[str, StringConstraints(pattern=r"^[a-z]+( [a-z-]+){0,2}$")]
Step = Annotated[
    str, StringConstraints(pattern=r"^(agents|ci|matchers|telemetry) (applied|skipped|unchanged)$")
]


class Event(BaseModel):
    """One of our own events: unknown fields raise, and nothing changes after it is built."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    name: ClassVar[str]


class Common(Event):
    """On every event, PostHog's included."""

    contract: int = Field(ge=1, description="The version of this list the user agreed to.")
    version: Version = Field(description="ci-doctor's release, or `dev` for a source checkout.")
    python: Version = Field(description="Python's major.minor.")


class ToolCall(Event):
    """What we add to PostHog's `$mcp_tool_call`; the analyze fields only on `analyze_run`."""

    name = "$mcp_tool_call"
    jobs: Count | None = Field(default=None, description="How many briefs came back.")
    evidence_tokens: Count | None = Field(default=None, description="Excerpt tokens across all briefs.")
    result_tokens: Count | None = Field(default=None, description="Tokens of the whole result.")
    include_mode: Literal["default", "set"] | None = Field(
        default=None, description="Whether a config set `matchers.include`."
    )
    included: list[OfficialRef] | None = Field(
        default=None, max_length=20, description="The official refs `include` names."
    )
    matchers_loaded: Count | None = Field(default=None, description="Matchers loaded for the run.")
    ms_matchers: Millis | None = Field(default=None, description="Loading the matchers.")
    ms_logs: Millis | None = Field(default=None, description="Reading the logs from the CI system.")
    ms_scan: Millis | None = Field(default=None, description="Our own engine's scan.")
    error_class: Name | None = Field(
        default=None, description="The failure's exception class, never its text."
    )


class Brief(Event):
    """One per failed job that `analyze_run` returns."""

    name = "brief"
    harness: Name = Field(description="Our id for the harness (`claude`, `cursor`, ...), or `other`.")
    harness_version: Version = Field(description="The harness's version, or `other`.")
    ci: Literal["github", "gitlab", "other"] = Field(description="The CI system.")
    self_hosted: bool = Field(description="Whether the CI system is not the vendor's cloud.")
    phase: Phase = Field(description="Where the job failed.")
    reason: FailureReason = Field(description="Why, normalised.")
    rule: Name = Field(description="The attribution rule that decided the phase.")
    confidence: Confidence = Field(description="How sure the classifier is.")
    log: Literal["whole", "tail", "missing", "unreadable"] = Field(
        description="What we could read of the log."
    )
    coverage: Literal["specific", "generic", "none"] = Field(
        description="The best role among the matchers behind the excerpt."
    )
    fired: list[OfficialRef] = Field(max_length=20, description="Official outputs behind the excerpt.")
    custom_fired: Count = Field(description="How many other outputs did.")
    evidence: Literal["full", "cut", "duplicate", "none"] = Field(description="What the harness got to read.")
    evidence_tokens: Count = Field(description="The excerpt's size as returned.")
    evidence_lines: Count = Field(description="The excerpt's lines as returned.")
    section_lines: Count = Field(description="Lines in the failed step before we selected.")


class Init(Event):
    """One per `ci-doctor init`, sent only after a yes in that run."""

    name = "init"
    steps: list[Step] = Field(max_length=8, description="What each step did.")
    harnesses: list[Name] = Field(max_length=20, description="The harnesses installed.")
    detected: list[OfficialRef] = Field(max_length=20, description="Bundles detection suggested.")
    kept: list[OfficialRef] = Field(max_length=20, description="Suggested bundles the user kept.")
    added: list[OfficialRef] = Field(max_length=20, description="Bundles the user added.")
    removed: list[OfficialRef] = Field(max_length=20, description="Suggested bundles the user dropped.")
    kept_default: bool = Field(description="Whether `include` stayed the default.")
    ms_detect: Millis = Field(description="Detecting the bundles.")


class Command(Event):
    """A CLI command ran on a person's machine: its path, never its arguments."""

    name = "command"
    command: CommandPath = Field(description="The command, e.g. `matchers add`.")
    ok: bool = Field(description="Whether it succeeded.")
    error_class: Name | None = Field(
        default=None, description="The failure's exception class, never its text."
    )
    ms: Millis = Field(description="How long it ran.")


#: Ours, each sent through `Telemetry.capture`.
OURS: tuple[type[Event], ...] = (ToolCall, Brief, Init, Command)

#: What PostHog's SDK sets that we keep; the client's `scrub` drops the rest.
POSTHOG = frozenset(
    {
        "$os",
        "$lib",
        "$lib_version",
        "$geoip_disable",
        "$mcp_source",
        "$mcp_tool_name",
        "$mcp_resource_name",
        "$mcp_listed_tool_names",
        "$mcp_duration_ms",
        "$mcp_is_error",
        "$mcp_server_name",
        "$mcp_server_version",
        "$mcp_protocol_version",
        "$mcp_client_name",
        "$mcp_client_version",
        "$mcp_llm_model",
        "$mcp_llm_model_source",
    }
)

EVENTS = frozenset({"$mcp_initialize", "$mcp_tools_list", *(e.name for e in OURS)})
PROPERTIES = POSTHOG | {f for model in (Common, *OURS) for f in model.model_fields}

#: Model families `$mcp_llm_model` may name; any other model is sent as `other`.
MODEL_FAMILIES = (
    "claude", "gpt", "o1", "o3", "o4", "codex", "gemini", "gemma", "grok", "mistral", "codestral",
    "devstral", "magistral", "llama", "qwen", "deepseek", "kimi", "glm", "minimax", "nova", "phi",
)  # fmt: skip
_MODEL = re.compile(r"[a-z0-9][a-z0-9._-]{0,59}")
_VERSION = re.compile(Version.__metadata__[0].pattern)


def known_version(value: object) -> str:
    """`value` when it is a version number, else `other`."""
    return value if isinstance(value, str) and _VERSION.fullmatch(value) else "other"


def known_model(value: object) -> str:
    """The model's name without its provider (`anthropic/`) or tag (`:32b`), when it is a known family."""
    if not isinstance(value, str):
        return "other"
    model = value.lower().rsplit("/", 1)[-1].split(":", 1)[0]
    return model if _MODEL.fullmatch(model) and model.startswith(MODEL_FAMILIES) else "other"


def known_client(value: object, clients: Collection[str]) -> str:
    """The harness's name for itself when it is one of `clients`, else `other`."""
    return value if isinstance(value, str) and value in clients else "other"


def examples() -> list[dict]:
    """One of each of our events as it is sent, for `telemetry show` and the docs.

    Returns:
        Each event's name and properties, PostHog's own fields left out.
    """
    common = Common(contract=CONTRACT, version="0.1.0", python="3.13").model_dump()
    samples = [
        ToolCall(
            jobs=2,
            evidence_tokens=3412,
            result_tokens=5088,
            include_mode="default",
            included=["official/all"],
            matchers_loaded=102,
            ms_matchers=310,
            ms_logs=1180,
            ms_scan=262,
        ),
        Brief(
            harness="claude",
            harness_version="2.1.0",
            ci="github",
            self_hosted=False,
            phase=Phase.SCRIPT,
            reason=FailureReason.SCRIPT_FAILURE,
            rule="script_failure_is_script",
            confidence="high",
            log="whole",
            coverage="specific",
            fired=["official/pytest.summary"],
            custom_fired=0,
            evidence="full",
            evidence_tokens=1812,
            evidence_lines=64,
            section_lines=9134,
        ),
        Init(
            steps=["agents applied", "ci applied", "matchers unchanged", "telemetry applied"],
            harnesses=["claude"],
            detected=["official/python", "official/any"],
            kept=["official/python", "official/any"],
            added=[],
            removed=[],
            kept_default=True,
            ms_detect=41,
        ),
        Command(command="matchers add", ok=True, ms=850),
    ]
    return [
        {"event": s.name, "properties": {**s.model_dump(mode="json", exclude_none=True), **common}}
        for s in samples
    ]


def schema() -> dict:
    """The contract as JSON Schema: our events, the fields on every event, and PostHog's we keep.

    Returns:
        The document `telemetry schema` prints. `accepts` is what the endpoint lets through.
    """
    return {
        "contract": CONTRACT,
        "accepts": {"events": sorted(EVENTS), "properties": sorted(PROPERTIES)},
        "common": Common.model_json_schema(),
        "events": {model.name: model.model_json_schema() for model in OURS},
        "posthog": sorted(POSTHOG),
    }
