"""The text fields of a matcher file: tags and the prompt-bound description."""

from typing import Annotated

from pydantic import AfterValidator, StringConstraints

from ci_doctor.engine.spec.limits import DESCRIPTION_CHARS


def _description(text: str) -> str:
    """Collapse to one line, then hold it to what is safe to put in a prompt.

    A newline could forge a prompt section; a non-ASCII character could hide text
    from a reviewer (zero-width, bidi) without hiding it from the model.

    Args:
        text: The description as written.

    Returns:
        The text on one line.

    Raises:
        ValueError: On a length outside the range, or a non-printable-ASCII character.
    """
    text = " ".join(text.split())
    low, high = DESCRIPTION_CHARS
    if not low <= len(text) <= high:
        raise ValueError(
            f"{len(text)} characters, outside {low}-{high}. Say what the tool is and what its failure means"
        )
    if not (text.isascii() and text.isprintable()):
        bad = next(c for c in text if not (c.isascii() and c.isprintable()))
        raise ValueError(f"{bad!a} isn't printable ASCII. Use plain English letters, digits and punctuation")
    return text


#: A tag: lowercase, digits and dashes.
Tag = Annotated[str, StringConstraints(pattern=r"^[a-z0-9-]+$")]
#: A description: one line of printable ASCII, safe to put in a prompt.
Description = Annotated[str, AfterValidator(_description)]
