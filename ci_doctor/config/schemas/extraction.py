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
        description="Longer excerpt lines are cut in the middle, marked `… [N chars elided] …`: a compiler "
        "or linker command line is mostly flags and can be thousands of characters. Matchers still see the "
        "whole line. null keeps every line whole.",
    )
