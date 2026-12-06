"""`extraction:`: how the causal lines are pulled out of a job log."""

from pydantic import Field

from ci_doctor.config.schemas._base import Strict


class ExtractionConfig(Strict):
    """How the causal lines are pulled out of a job log."""

    tail_lines: int = Field(
        default=120, description="Lines kept from the end of the blamed section as a fallback."
    )
    max_line_chars: int | None = Field(
        default=500,
        ge=80,
        description="Longer excerpt lines are cut in the middle, marked `… [N chars elided] …`. Matchers "
        "still see the whole line. null keeps every line whole.",
    )
    run_budget_tokens: int = Field(
        default=7000,
        ge=1000,
        description="Excerpt tokens for all of a run's briefs together in the MCP `analyze_run` tool, which "
        "returns them in one result: a coding agent saves a large result to a file instead of reading it.",
    )
