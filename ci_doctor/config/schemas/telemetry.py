"""`telemetry:`: whether anonymous usage events may be sent (invariant #13)."""

from pydantic import Field

from ci_doctor.config.schemas._base import Strict


class TelemetryConfig(Strict):
    """Whether anonymous usage events may be sent. Only a yes in the user config or env counts."""

    enabled: bool | None = Field(
        default=None,
        description=(
            "true: you agree to send anonymous usage events. false: never send, which a repo's "
            ".ci-doctor.yml can say for everyone. Unset: never asked, so nothing is sent. "
            "Set it with `ci-doctor telemetry on|off`."
        ),
    )
    # A hand-written yes without a contract is taken as the first one, so it lapses (and is asked
    # again) when the contract grows.
    contract: int = Field(
        default=1,
        ge=1,
        description="The version of the event list the yes was given for. A newer list asks again.",
    )
    log: bool = Field(
        default=False,
        description="Print every event to stderr instead of sending it. Needs no consent; sends nothing.",
    )
