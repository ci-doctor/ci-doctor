"""Generate the draft ci-doctor logo marks and a comparison sheet.

Run from this directory: ``python3 mark.py``. Writes one light and one
dark SVG per variant, plus ``sheet.html`` showing every variant as an
icon, a round avatar, at favicon sizes, and beside the wordmark.
"""

from pathlib import Path

HERE = Path(__file__).parent

BLUE_LIGHT = "#2563EB"
BLUE_DARK = "#6098FF"
RED_LIGHT = "#E5484D"
RED_DARK = "#FF6369"
INK_LIGHT = "#10151C"
INK_DARK = "#E6EDF3"
BG_LIGHT = "#FFFFFF"
BG_DARK = "#0B0F14"

STROKE = 'fill="none" stroke-width="8.5" stroke-linecap="round" stroke-linejoin="round"'
# Flat line, one spike, back to baseline, short flat, then a checkmark.
PULSE = "M12 56 H30 L39 28 L48 56 H53 L61 66 L86 38"
BASELINE = "M12 56 H30"
SPIKE = "M30 56 L39 28 L48 56"
CHECK = "M48 56 H53 L61 66 L86 38"

VARIANTS = (
    ("A", "A · blue line, coral dot on the spike"),
    ("B", "B · the failure spike itself is coral"),
    ("C", "C · no red at all"),
)


def path(d: str, color: str) -> str:
    """Return one stroked SVG path."""
    return f'<path d="{d}" stroke="{color}" {STROKE}/>'


def mark(variant: str, blue: str, red: str, dy: int = 3) -> str:
    """Return the mark's SVG group for a variant in the given colours."""
    if variant == "A":
        body = path(PULSE, blue) + f'<circle cx="39" cy="28" r="6" fill="{red}"/>'
    elif variant == "B":
        body = path(BASELINE, blue) + path(CHECK, blue) + path(SPIKE, red)
    else:
        body = path(PULSE, blue)
    return f'<g transform="translate(1 {dy})">{body}</g>'


def svg(
    inner: str,
    size: int = 100,
    bg: str | None = None,
    circle: str | None = None,
) -> str:
    """Wrap SVG content in a 100x100 viewBox, with an optional backdrop."""
    head = f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 100 100" width="{size}" height="{size}">'
    if bg:
        head += f'<rect width="100" height="100" fill="{bg}"/>'
    if circle:
        head += f'<circle cx="50" cy="50" r="50" fill="{circle}"/>'
    return head + inner + "</svg>"


def lockup(variant: str, *, dark: bool) -> str:
    """Return the mark beside the "ci doctor" wordmark as HTML."""
    if dark:
        blue, red, ink, bg = BLUE_DARK, RED_DARK, INK_DARK, BG_DARK
    else:
        blue, red, ink, bg = BLUE_LIGHT, RED_LIGHT, INK_LIGHT, BG_LIGHT
    icon = svg(mark(variant, blue, red), size=88)
    return (
        f'<div class="lock" style="background:{bg}">{icon}'
        f'<span style="color:{blue};font-weight:800">ci</span>'
        f'<span style="color:{ink};font-weight:500">&nbsp;doctor</span></div>'
    )


def row(variant: str, title: str) -> str:
    """Return the comparison-sheet section for one variant."""
    light = mark(variant, BLUE_LIGHT, RED_LIGHT)
    tiles = svg(light, 160, bg=BG_LIGHT) + svg(mark(variant, BLUE_DARK, RED_DARK), 160, bg=BG_DARK)
    scaled = (
        '<g transform="translate(50 50) scale(.62) translate(-50 -50)">'
        + mark(variant, "#FFFFFF", RED_DARK)
        + "</g>"
    )
    avatar = svg(scaled, 160, circle=BLUE_LIGHT)
    small = "".join(svg(light, s, bg=BG_LIGHT) for s in (48, 32, 16))
    return (
        f'<h2>{title}</h2><div class="row">{tiles}{avatar}'
        f'<div class="small">{small}</div></div>'
        f'<div class="row">{lockup(variant, dark=False)}'
        f"{lockup(variant, dark=True)}</div>"
    )


SHEET_CSS = """
body{font-family:Inter,ui-sans-serif,system-ui,sans-serif;
  background:#eef1f5;margin:0;padding:28px 36px;color:#10151c}
h2{font-size:20px;margin:26px 0 10px}
.row{display:flex;gap:18px;align-items:center;margin-bottom:14px}
svg{border-radius:16px;box-shadow:0 1px 3px #0002}
.small{display:flex;gap:14px;align-items:end}
.small svg{border-radius:4px}
.lock{display:flex;align-items:center;font-size:56px;letter-spacing:-1.5px;
  padding:18px 36px 18px 20px;border-radius:16px;box-shadow:0 1px 3px #0002}
.lock svg{box-shadow:none;margin-right:6px}
"""


def main() -> None:
    """Write the per-variant SVGs and the comparison sheet."""
    for variant, _ in VARIANTS:
        for suffix, blue, red in (
            ("", BLUE_LIGHT, RED_LIGHT),
            ("-dark", BLUE_DARK, RED_DARK),
        ):
            out = HERE / f"icon-{variant}{suffix}.svg"
            out.write_text(svg(mark(variant, blue, red), 512), encoding="utf-8")
    body = "".join(row(v, t) for v, t in VARIANTS)
    sheet = f"<!doctype html><meta charset=utf-8><style>{SHEET_CSS}</style>{body}"
    (HERE / "sheet.html").write_text(sheet, encoding="utf-8")


if __name__ == "__main__":
    main()
