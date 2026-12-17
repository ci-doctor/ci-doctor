"""Renders assets/flow.gif: how ci-doctor turns a huge CI log into a small, cheap brief.

    uv run --no-project --with pillow python assets/flow.py   # needs ffmpeg + rsvg-convert; fetches fonts once

Drawn in the logo's language: log lines are rounded pills, the failure is the red line with a dot.
Story (30 s): 1. a real failed numpy job, 59,594 lines, scrolls past while an agent alone pages
through it; 2. ci-doctor finds the failing phase, the pytest matcher lights up the failing lines,
everything else falls away and the red lines open into the real evidence; 3. the agent answers
from that brief; then the logo prints itself. Evidence lines are real lines from that job (GitHub
Actions run 44946379365); the numbers are medians from the 74-case A/B eval (296 agent runs).
"""

import io
import re
import subprocess
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H, FPS, SECONDS, S = 960, 540, 25, 30, 2  # S: supersampling, so pills and motion stay smooth
HERE = Path(__file__).parent
OUT = HERE / "flow.gif"

# The logo's palette (assets/ci-doctor-logo.svg, ci-doctor-social.svg).
BG, INK, MUTED, HAIR, PANEL = "#FFFFFF", "#10151C", "#59636E", "#E6EAEF", "#F6F8FA"
BLUE, BLUE_L, RED, RED_T = "#2563EB", "#6098FF", "#E5484D", "#FDECEC"
GREYS, ALONE, TRACK = ("#C9D3DF", "#B5C1D0", "#D7DFE8"), "#9AA4B1", "#EEF1F5"

FONT_DIR = Path.home() / ".cache" / "ci-doctor-flow-fonts"
FONTS = {"Inter.ttf": "inter/Inter%5Bopsz%2Cwght%5D.ttf", "JetBrainsMono.ttf": "jetbrainsmono/JetBrainsMono%5Bwght%5D.ttf"}


def font(name, size, weight):
    path = FONT_DIR / name
    if not path.exists():
        FONT_DIR.mkdir(parents=True, exist_ok=True)
        urllib.request.urlretrieve("https://raw.githubusercontent.com/google/fonts/main/ofl/" + FONTS[name], path)
    f = ImageFont.truetype(str(path), size * S)
    f.set_variation_by_axes([min(max(size, 14), 32), weight] if name == "Inter.ttf" else [weight])
    return f


CAP, SUB = font("Inter.ttf", 26, 640), font("Inter.ttf", 17, 400)
LABEL, BODY, NOTE = font("Inter.ttf", 15, 600), font("Inter.ttf", 15, 400), font("Inter.ttf", 13, 400)
MONO, NUM, NUM_B = font("JetBrainsMono.ttf", 13, 400), font("JetBrainsMono.ttf", 15, 400), font("JetBrainsMono.ttf", 15, 600)
TAG, CMD = font("Inter.ttf", 22, 600), font("JetBrainsMono.ttf", 16, 400)

SIGNAL = [
    "=================== FAILURES ===================",
    "___ TestGradient.test_x_decreasing_unsigned[uint8] ___",
    "x = np.array([3, 2, 1], dtype=x_dtype)",
    "dfdx = gradient(f, x)",
    ">   assert_array_equal(dfdx, [-2] * len(x))",
    "E   ACTUAL: array([-1.084202e-19, -1.084202e-19, ...",
    "E   DESIRED: array([-2, -2, -2])",
    "FAILED test_function_base.py::...unsigned[uint16]",
    "FAILED test_function_base.py::...unsigned[uint64]",
    "= 4 failed, 50777 passed, 431 skipped in 719.65s =",
    "##[error]Process completed with exit code 1.",
]
ANSWER = ["np.gradient wraps the uint64 spacing when x decreases,", "so all 4 test_x_decreasing_unsigned cases fail."]
STATUS = [  # panel header, left: what ci-doctor is doing
    (0.0, "numpy CI · job log"),
    (8.3, "ci-doctor analyze 44946379365"),
    (9.3, "failing phase: script"),
    (10.0, "matcher official/pytest fired"),
    (13.0, "kept 328 of 50,441 lines"),
]
ACTS = [
    (0, "A failed CI job leaves 59,594 lines of log.", "Alone, your agent pages through it, one tool call at a time."),
    (8, "ci-doctor reads it once and keeps only the failure.", "It finds the failing phase; the pytest matcher picks out the lines."),
    (17, "Your agent answers from 328 lines instead.", "Fewer turns, a smaller bill, more root causes right."),
]

TX, TY, TW, TH = 40, 104, 560, 396  # log panel
PT, PITCH = TY + 46, 12  # first log row, log row pitch
RX, RW = 636, 284  # right column
STOP, OUTRO = 9.2, 25.0
# Rows (relative to the first visible row when the scroll stops) that hold the failure.
HITS = [2, 4, 5, 8, 10, 13, 15, 16, 19, 22, 25]


# --- motion -------------------------------------------------------------------------------------
def clamp(x):
    return max(0.0, min(1.0, x))


def out_cubic(t, start, dur):
    return 1 - (1 - clamp((t - start) / dur)) ** 3


def out_expo(t, start, dur):
    x = clamp((t - start) / dur)
    return 1.0 if x >= 1 else 1 - 2 ** (-10 * x)


def in_quad(t, start, dur):
    return clamp((t - start) / dur) ** 2


def lerp(a, b, p):
    return a + (b - a) * p


def rgb(c):
    return c if isinstance(c, tuple) else tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))


def mix(a, b, p):
    return tuple(round(lerp(x, y, clamp(p))) for x, y in zip(rgb(a), rgb(b)))


def scroll(t):
    """Log scroll offset in px: accelerates for 8 s, then brakes smoothly to a stop at STOP."""
    def accel(x):
        return 12 * (3 * x + 9 * x * x)
    if t <= 8:
        return accel(t)
    v, u = 12 * (3 + 18 * 8), min(t, STOP) - 8
    return accel(8) + v * (u - u * u / (2 * (STOP - 8)))


FIRST = int(scroll(STOP) // PITCH) + 1  # first fully visible row index at the stop
HIT_ROWS = {FIRST + k: j for j, k in enumerate(HITS)}


def shape(i):
    """Deterministic look of log row i: (indent, length, colour, has_dot)."""
    h = (i * 2654435761) & 0xFFFFFFFF
    dot = i in HIT_ROWS or (h >> 12) % 9 == 0
    return (0, 24, 48, 24)[h % 4], 60 + (h >> 8) % 360, GREYS[(h >> 4) % 3], dot


# --- drawing --------------------------------------------------------------------------------------
class Canvas:
    """ImageDraw in 960x540 coordinates on an S-times bigger image."""

    def __init__(self, img):
        self.d = ImageDraw.Draw(img)

    def pill(self, x0, y0, x1, y1, fill, r=None):
        if x1 - x0 < 0.5:
            return
        r = (y1 - y0) / 2 if r is None else r
        self.d.rounded_rectangle([x0 * S, y0 * S, x1 * S, y1 * S], radius=min(r, (x1 - x0) / 2) * S, fill=fill)

    def rect(self, x0, y0, x1, y1, fill):
        self.d.rectangle([x0 * S, y0 * S, x1 * S, y1 * S], fill=fill)

    def text(self, x, y, s, f, fill, anchor="la"):
        self.d.text((x * S, y * S), s, font=f, fill=fill, anchor=anchor)


def captions(c, t):
    start, title, sub = [a for a in ACTS if a[0] <= t][-1]
    a = out_cubic(t, start, 0.5) if start else 1
    c.text(40, 30, title, CAP, mix(BG, INK, a))
    c.text(40, 66, sub, SUB, mix(BG, MUTED, a))


def log_panel(c, t):
    c.rect(TX, TY, TX + TW, TY + TH, PANEL)
    off = scroll(t)
    gone = [in_quad(t, 11.2 + 0.012 * k, 0.45) for k in range(40)]  # noise rows retract, row by row
    first = int(off // PITCH)
    lx = TX + 20
    for i in range(first, first + 33):
        if i in HIT_ROWS:
            continue
        k = i - FIRST
        p = gone[min(max(k, 0), 39)] if t >= 11.2 else 0
        if p >= 1:
            continue
        indent, length, color, dot = shape(i)
        y = PT + i * PITCH - off
        x0 = lx + indent
        if dot:
            c.pill(lx, y, lx + 6, y + 6, color)
            x0 = lx + 14
        c.pill(x0, y, x0 + length * (1 - p), y + 6, color)

    for i, j in HIT_ROWS.items():  # the failure: lights up red, then opens into the real lines
        lit = out_cubic(t, 10.0 + 0.07 * j, 0.25)
        m = out_expo(t, 11.9 + 0.03 * j, 1.1)
        _, length, color, _ = shape(i)
        y0 = PT + i * PITCH - off
        y1 = PT + 4 + j * 22
        y, h = lerp(y0, y1, m), lerp(6, 18, m)
        dot = lerp(6, 8, m)
        c.pill(lx, y + (h - dot) / 2, lx + dot, y + (h + dot) / 2, mix(color, RED, lit))
        x0 = lx + lerp(14, 16, m)
        c.pill(x0, y, lerp(x0 + length, TX + TW - 16, m), y + h, mix(mix(color, RED, lit), RED_T, m))
        txt = out_cubic(t, 12.7 + 0.03 * j, 0.4)
        if txt > 0:
            c.text(x0 + 10, y + h / 2, SIGNAL[j], MONO, mix(RED_T, INK, txt), "lm")

    if t >= 17.4:  # the agent's answer
        a = out_cubic(t, 17.4, 0.4)
        y = PT + 11 * 22 + 18
        c.rect(TX + 20, y, TX + TW - 20, y + 1, mix(PANEL, HAIR, a))
        c.text(TX + 20, y + 16, "agent", LABEL, mix(PANEL, BLUE, a))
        for k, s in enumerate(ANSWER):
            n = max(0, int((t - 18.0 - k * 1.25) * 45))
            c.text(TX + 80, y + 16 + k * 22, s[:n], BODY, INK)

    c.rect(TX, TY, TX + TW, TY + 36, PANEL)  # header over anything scrolled under it
    c.rect(TX + 16, TY + 36, TX + TW - 16, TY + 37, HAIR)
    at, status = [s for s in STATUS if s[0] <= t][-1]
    n = max(0, int((t - at) * 55)) if at else len(status)
    c.text(TX + 20, TY + 18, status[:n], MONO, BLUE if at else MUTED, "lm")
    if t < 13.0:
        line = min(59594, int(59594 * (scroll(t) / scroll(STOP)) ** 1.3))
        c.text(TX + TW - 20, TY + 18, f"line {line:,} / 59,594", MONO, MUTED, "rm")
    else:
        c.text(TX + TW - 20, TY + 18, "2 KB · ~500 tokens", MONO, BLUE, "rm")


def context_column(c, t):
    c.text(RX, TY - 2, "What your agent reads", LABEL, INK)
    c.text(RX, TY + 20, "median tool output per diagnosis", NOTE, MUTED)

    def bar(y, name, color, kb, p):
        c.text(RX, y, name, BODY, INK)
        c.text(RX + RW, y, f"{round(kb * p)} KB", NUM, color, "ra")
        c.pill(RX, y + 26, RX + RW, y + 36, TRACK)
        c.pill(RX, y + 26, RX + max(10, RW * kb / 100 * p), y + 36, color)

    bar(TY + 56, "Agent alone", ALONE, 92, out_cubic(t, 0.4, 7.0))
    a = out_cubic(t, 2.5, 0.5)
    c.text(RX, TY + 102, "The raw log is ~1.9M tokens, far past", NOTE, mix(BG, MUTED, a))
    c.text(RX, TY + 119, "any context window.", NOTE, mix(BG, MUTED, a))
    if t >= 17.4:
        bar(TY + 150, "With ci-doctor", BLUE, 35, out_cubic(t, 17.4, 1.4))

    rows = [("turns", "30", "9"), ("time", "96 s", "38 s"), ("cost", "$0.025", "$0.007"), ("root cause right", "83%", "95%")]
    ty, ca, cb = TY + 212, RX + 180, RX + RW
    c.text(ca, ty, "alone", NOTE, mix(BG, MUTED, out_cubic(t, 5.5, 0.5)), "ra")
    c.text(cb, ty, "ci-doctor", NOTE, mix(BG, BLUE, out_cubic(t, 19.6, 0.5)), "ra")
    for k, (name, va, vb) in enumerate(rows):
        y, pa, pb = ty + 26 + k * 30, out_cubic(t, 5.5 + k * 0.12, 0.5), out_cubic(t, 19.6 + k * 0.12, 0.5)
        c.rect(RX, y - 6, RX + RW, y - 5, mix(BG, HAIR, pa))
        c.text(RX, y, name, BODY, mix(BG, INK, pa))
        c.text(ca, y, va, NUM, mix(BG, MUTED, pa), "ra")
        c.text(cb, y, vb, NUM_B, mix(BG, BLUE, pb), "ra")
    c.text(RX, TY + TH - 14, "Medians, 74 failed CI runs, 296 agent runs.", NOTE, MUTED)


# The logo: its six pills (from ci-doctor-logo.svg) are drawn here so they can print in; the
# wordmark is the real SVG, rasterised once.
LOGO_SCALE, LOGO_X, LOGO_Y = 0.5, 480 - 757 * 0.25, 84
LOGO_PILLS = [(72, 24, 112, BLUE_L), (24, 68, 208, BLUE), (24, 112, 32, RED), (72, 112, 160, RED),
              (24, 156, 176, BLUE), (72, 200, 112, BLUE_L)]


def wordmark():
    svg = re.sub(r"<rect[^>]*/>", "", (HERE / "ci-doctor-logo.svg").read_text())
    png = subprocess.run(["rsvg-convert", "-w", str(round(757 * LOGO_SCALE * S))], input=svg.encode(),
                         capture_output=True, check=True).stdout
    return Image.open(io.BytesIO(png)).convert("RGBA")


WORDMARK = wordmark()


def outro(img, c, t):
    for k, (x, y, w, color) in enumerate(LOGO_PILLS):  # the logo's own "print" animation
        p = out_cubic(t, OUTRO + 0.5 + 0.1 * k, 0.55)
        if k in (2, 3):  # the red line blinks once, like the animated logo
            p *= 1 - 0.75 * max(0.0, 1 - abs(t - (OUTRO + 1.95)) / 0.3)
        x0, y0, s = LOGO_X + x * LOGO_SCALE, LOGO_Y + y * LOGO_SCALE, LOGO_SCALE
        c.pill(x0, y0, x0 + w * s * clamp(p), y0 + 32 * s, mix(BG, color, min(1, p * 3)) if p else BG)
    a = out_cubic(t, OUTRO + 1.0, 0.5)
    if a > 0:
        wm = WORDMARK.copy()
        wm.putalpha(wm.getchannel("A").point(lambda v: round(v * a)))
        img.alpha_composite(wm, (round(LOGO_X * S), round(LOGO_Y * S)))
    cx = W / 2
    for k, (y, s, f, color) in enumerate([
        (262, "Root-cause analysis your coding agent can afford.", TAG, INK),
        (298, "On 74 real failed CI runs: 3.6× cheaper, 2.5× faster, 95% of root causes right.", SUB, MUTED),
    ]):
        c.text(cx, y, s, f, mix(BG, color, out_cubic(t, OUTRO + 1.4 + 0.15 * k, 0.5)), "mm")
    a = out_cubic(t, OUTRO + 1.8, 0.5)
    c.pill(cx - 282, 330, cx + 282, 374, mix(BG, PANEL, a))
    c.text(cx, 352, "uv tool install ci-doctorr && ci-doctor agent install", CMD, mix(PANEL, INK, a), "mm")
    c.text(cx, 404, "Claude Code, Cursor, Codex, Gemini CLI and more · air-gapped · read-only", NOTE,
           mix(BG, MUTED, out_cubic(t, OUTRO + 2.0, 0.5)), "mm")


def frame(t):
    img = Image.new("RGBA", (W * S, H * S), BG)
    c = Canvas(img)
    if t < OUTRO + 0.7:
        captions(c, t)
        context_column(c, t)
        panel = Image.new("RGBA", (W * S, H * S), PANEL)
        log_panel(Canvas(panel), t)
        box = (TX * S, TY * S, (TX + TW) * S, (TY + TH) * S)
        mask = Image.new("L", (TW * S, TH * S), 0)
        ImageDraw.Draw(mask).rounded_rectangle((0, 0, TW * S - 1, TH * S - 1), 16 * S, fill=255)
        img.paste(panel.crop(box), box[:2], mask)
    if t >= OUTRO:  # a white sheet slides in from the left, then the logo prints on it
        x = round(W * S * out_cubic(t, OUTRO, 0.7))
        sheet = Image.new("RGBA", (W * S, H * S), BG)
        outro(sheet, Canvas(sheet), t)
        img.paste(sheet.crop((0, 0, x, H * S)), (0, 0))
    return img.convert("RGB").resize((W, H), Image.LANCZOS)


def main():
    ff = subprocess.Popen(
        ["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
         "-r", str(FPS), "-i", "-", "-filter_complex",
         "split[a][b];[a]palettegen=max_colors=128[p];[b][p]paletteuse=dither=none:diff_mode=rectangle",
         "-loop", "0", str(OUT)], stdin=subprocess.PIPE)
    for i in range(FPS * SECONDS):
        ff.stdin.write(frame(i / FPS).tobytes())
    ff.stdin.close()
    assert ff.wait() == 0
    print(OUT, f"{OUT.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
