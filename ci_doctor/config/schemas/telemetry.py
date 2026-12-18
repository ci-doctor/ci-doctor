"""`telemetry:`: whether anonymous usage events may be sent (invariant #13)."""

from pydantic import Field

from ci_doctor.config.schemas._base import Strict
from ci_doctor.telemetry import TELEMETRY_CONTRACT_VERSION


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
    contract: int = Field(
        default=TELEMETRY_CONTRACT_VERSION,
        ge=1,
        description="The event list version the yes was given for; `telemetry on` writes it. A newer list asks again.",
    )
