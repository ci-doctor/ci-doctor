"""`telemetry:`: whether anonymous usage events may be sent (invariant #13)."""

from pydantic import Field

from ci_doctor.config.schemas._base import Strict

ID = r"^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$"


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
    id: str | None = Field(
        default=None,
        pattern=ID,
        description=(
            "A random ID, not derived from you or your machine, that links events from the same install. "
            "`telemetry on` writes it and `telemetry off` deletes it. Read only from the user config."
        ),
    )
    contract: int | None = Field(
        default=None, description="No longer used; still accepted, so older configs load."
    )
