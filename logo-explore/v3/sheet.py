"""Build the round-3 comparison sheet (sheet.html) from the SVGs here."""

from pathlib import Path

HERE = Path(__file__).parent


def inline(name: str, size: int) -> str:
    """Return an SVG file's markup resized to the given height."""
    s = (HERE / name).read_text(encoding="utf-8")
    s = s.replace('width="256" height="256"', f'width="{size}" height="{size}"', 1)
    return s.replace('width="900" height="256"', f'width="{size * 900 // 256}" height="{size}"', 1)


def avatar(name: str) -> str:
    """Return the mark in white (coral kept) on a blue circle, GitHub-avatar style."""
    s = (HERE / name).read_text(encoding="utf-8")
    inner = s.split("</title>")[1].removesuffix("</svg>")
    inner = inner.replace('"#2563EB"', '"#FFFFFF"').replace('"#6098FF"', '"#BFD3FF"')
    return (
        '<svg viewBox="0 0 256 256" width="150" height="150"><circle cx="128" cy="128" r="128" fill="#2563EB"/>'
        f'<g transform="translate(128 128) scale(.6) translate(-128 -128)">{inner}</g></svg>'
    )


def section(title: str, big: str, small: str, note: str) -> str:
    """Return one concept: light, dark, avatar, small sizes, both lockups."""
    smalls = f'<div class="l s">{inline(big + "-light.svg", 48)}</div>' + "".join(
        f'<div class="l s">{inline(small + "-light.svg", z)}</div>' for z in (32, 16)
    )
    return (
        f"<h2>{title}</h2><p>{note}</p><div class=row>"
        f'<div class="tile l">{inline(big + "-light.svg", 150)}</div>'
        f'<div class="tile d">{inline(big + "-dark.svg", 150)}</div>'
        f'<div class=tile style="background:none;box-shadow:none">{avatar(big + "-light.svg")}</div>'
        f"<div class=small>{smalls}</div></div><div class=row>"
        f'<div class="lock l">{inline(big + "-lockup-light.svg", 80)}</div>'
        f'<div class="lock d">{inline(big + "-lockup-dark.svg", 80)}</div></div>'
    )


CSS = """body{font-family:Inter,sans-serif;background:#eef1f5;margin:0;padding:24px 36px;color:#10151c}
h2{font-size:19px;margin:24px 0 2px}p{margin:0 0 10px;color:#59636e;font-size:14px}
.row{display:flex;gap:16px;align-items:center;margin-bottom:12px}
.tile,.lock{border-radius:16px;padding:14px;box-shadow:0 1px 3px #0002;display:flex}
.l{background:#fff}.d{background:#0b0f14}.small{display:flex;gap:12px;align-items:end}
.s{padding:6px;border-radius:6px;display:flex}.lock{padding:14px 28px 14px 10px}"""

body = (
    "<h2>Live: the log prints in, then the failing line blinks</h2>"
    "<p>Big version and small-size version, light and dark. Stops for people who turn off motion.</p><div class=row>"
    + "".join(
        f'<div class="tile {m[0]}">{inline(f"{b}-animated-{m}.svg", 150)}</div>'
        for b in ("b2-fine", "b1-chunky")
        for m in ("light", "dark")
    )
    + "</div>"
    + section(
        "B · Log cross, lively",
        "b2-fine",
        "b1-chunky",
        "Ragged line ends like real output, two blues for depth, the failing line in coral. "
        "At 32px and 16px it switches to the chunky five-line cut.",
    )
    + section(
        "B small-size cut · chunky",
        "b1-chunky",
        "b1-chunky",
        "The same idea with five fat lines: the favicon version, or the main mark if you prefer it bolder.",
    )
    + section(
        "C · ci, rounded",
        "c-live",
        "c-live",
        "Round, friendly strokes with the coral diamond as the one bright accent.",
    )
)
(HERE / "sheet.html").write_text(
    f"<!doctype html><meta charset=utf-8><title>ci doctor · round 3</title><style>{CSS}</style>{body}",
    encoding="utf-8",
)
