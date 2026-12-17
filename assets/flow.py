"""Renders assets/flow.gif: how ci-doctor turns a huge CI log into a small, cheap brief.

    uv run --no-project --with pillow python assets/flow.py      # needs ffmpeg; fetches IBM Plex once

Story (30 s): 1. a real failed numpy job, 59,594 lines, and an agent paging through it;
2. ci-doctor finds the failing phase, the pytest matcher keeps 328 lines; 3. the agent answers
from that brief. Log lines are real lines from that job (GitHub Actions run 44946379365); the
numbers are medians from the 74-case A/B eval (296 agent runs).
"""

import subprocess
import urllib.request
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H, FPS, SECONDS = 960, 540, 25, 30
OUT = Path(__file__).with_name("flow.gif")

BG, INK, MUTED, RULE, TRACK = "#f7f1e8", "#1c1a17", "#6b6157", "#ddd3c6", "#e9e0d3"
RED, GREEN = "#a3201c", "#2f6f47"
TERM, T_INK, T_DIM, T_HIT, T_HIT_INK, T_OK = "#1f1c19", "#e9e3da", "#948a7f", "#3d2420", "#fbe1da", "#a6d5b3"

FONT_DIR = Path.home() / ".cache" / "ci-doctor-flow-fonts"
PLEX = "https://raw.githubusercontent.com/IBM/plex/master/packages/plex-{}/fonts/complete/ttf/IBMPlex{}-{}.ttf"


def font(family, style, size):
    path = FONT_DIR / f"IBMPlex{family}-{style}.ttf"
    if not path.exists():
        FONT_DIR.mkdir(parents=True, exist_ok=True)
        urllib.request.urlretrieve(PLEX.format(family.lower(), family, style), path)
    return ImageFont.truetype(str(path), size)


CAP, SUB = font("Sans", "SemiBold", 26), font("Sans", "Regular", 17)
LABEL, BODY, NOTE = font("Sans", "SemiBold", 15), font("Sans", "Regular", 15), font("Sans", "Regular", 13)
MONO, NUM = font("Mono", "Regular", 14), font("Mono", "Regular", 15)
WORDMARK, TAGLINE, CMD = font("Sans", "SemiBold", 46), font("Sans", "SemiBold", 22), font("Mono", "Regular", 16)

NOISE = [
    " * [new tag]           v1.0                -> v1.0",
    "checking for dlfcn.h... (cached) yes",
    "checking for backtrace... (cached) yes",
    "/usr/bin/install -c -m 644 ./Lib/idlelib/percolator.py",
    "[239/333] Compiling C object numpy/_core/_multiarray_umath",
    "[240/333] Compiling C object numpy/_core/_multiarray_umath",
    "_core/tests/test_multiarray.py::test_sort_int[l-N110] PASSED",
    "_core/tests/test_multiarray.py::test_sort_int[l-N111] PASSED",
    "_core/tests/test_multiarray.py::test_partition_int PASSED",
    "_core/tests/test_overrides.py::TestArrayLike PASSED",
    "_core/tests/test_stringdtype.py::test_ufunc_multiply PASSED",
    "_core/tests/test_umath.py::test_overflows PASSED",
    "character_bc_hook[check.0]: replaced `*norm=='1'` -> `norm`",
    "linalg/tests/test_linalg.py::TestMatrixPower PASSED",
    "_core/tests/test_multiarray.py::test_elide_broadcast PASSED",
    "_core/tests/test_multiarray.py::test_partition_int PASSED",
]
SIGNAL = [
    "=================== FAILURES ===================",
    "___ TestGradient.test_x_decreasing_unsigned[uint8] ___",
    "    x = np.array([3, 2, 1], dtype=x_dtype)",
    "    dfdx = gradient(f, x)",
    ">   assert_array_equal(dfdx, [-2] * len(x))",
    "E   ACTUAL: array([-1.084202e-19, -1.084202e-19, ...",
    "E   DESIRED: array([-2, -2, -2])",
    "FAILED test_function_base.py::...unsigned[uint16]",
    "FAILED test_function_base.py::...unsigned[uint64]",
    "= 4 failed, 50777 passed, 431 skipped in 719.65s =",
    "##[error]Process completed with exit code 1.",
]
# Step 2's frozen view: the failure lines buried in noise, as (text, is_signal, compact_row).
VIEW = []
for i, s in enumerate(SIGNAL):
    VIEW += [(NOISE[(i * 5 + k) % len(NOISE)], False, None) for k in range(2 if i % 2 else 1)]
    VIEW.append((s, True, i))
TRACE = [
    (8.3, "$ ci-doctor analyze 44946379365"),
    (9.6, "  failing phase   script"),
    (10.2, "  matcher         official/pytest fired"),
    (13.4, "  evidence        328 of 50,441 lines kept"),
]
ANSWER = ["np.gradient wraps the uint64 spacing when x decreases,", "so all 4 test_x_decreasing_unsigned cases fail."]

TX, TY, TW, TH = 40, 104, 560, 396  # terminal
ROW, TOP = 21, TY + 44  # terminal row height, first row's y
RX, RW = 636, 284  # right column
ACTS = [
    (0, "A failed CI job leaves 59,594 lines of log.", "Alone, your agent pages through it, one tool call at a time."),
    (8, "ci-doctor reads it once and keeps only the failure.", "It finds the failing phase; the pytest matcher cuts the evidence."),
    (18, "Your agent answers from 328 lines instead.", "Fewer turns, a smaller bill, more root causes right."),
]
OUTRO = 26.0


def rgb(c):
    return c if isinstance(c, tuple) else tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))


def mix(a, b, t):
    t = max(0.0, min(1.0, t))
    return tuple(round(x + (y - x) * t) for x, y in zip(rgb(a), rgb(b)))


def expo(t, start, dur):
    """Exponential ease-out progress: 0 before start, 1 after start + dur."""
    x = max(0.0, min(1.0, (t - start) / dur))
    return 1.0 if x >= 1 else 1 - 2 ** (-10 * x)


def typed(s, t, start, cps=40):
    return s[:max(0, int((t - start) * cps))]


def captions(d, t):
    start, title, sub = [a for a in ACTS if a[0] <= t][-1]
    a = expo(t, start, 0.4) if start else 1
    d.text((40, 30), title, font=CAP, fill=mix(BG, INK, a))
    d.text((40, 66), sub, font=SUB, fill=mix(BG, MUTED, a))


def terminal(d, t):
    left, right, ok = body(d, t)
    d.rectangle((TX, TY, TX + TW, TY + 32), fill=TERM)  # header on top of anything scrolled under it
    d.line((TX, TY + 32, TX + TW, TY + 32), fill="#2e2a26")
    d.text((TX + 16, TY + 9), left, font=MONO, fill=T_DIM)
    d.text((TX + TW - 16, TY + 9), right, font=MONO, fill=T_OK if ok else T_DIM, anchor="ra")


def body(d, t):
    """Draws the terminal body; returns the header's (left, right, right_is_ok)."""
    hx, hr = TX + 16, TX + TW - 16
    if t < 8:  # Step 1: the log floods by. Whole-line jumps at 12.5 Hz, like a real terminal.
        tq = int(t * 12.5) / 12.5
        first = int(tq * 12.5) * 3
        for k in range(16):
            d.text((hx, TOP + k * ROW), NOISE[((first + k) * 7) % len(NOISE)], font=MONO, fill=T_INK)
        return "numpy CI · job log", f"line {int(59594 * min(1, tq / 7.6)):,} / 59,594", False

    shift = 5 * ROW * expo(t, 18.0, 0.6)  # step 3: the trace scrolls away, the answer comes in
    for i, (at, s) in enumerate(TRACE):
        d.text((hx, TOP + i * ROW - shift), typed(s, t, at, 60 if i else 36), font=MONO, fill=T_INK if i else T_OK)

    hit, fade, fold = expo(t, 11.0, 0.5), expo(t, 11.8, 0.4), expo(t, 12.2, 1.0)
    for j, (s, signal, row) in enumerate(VIEW):
        y = TOP + (5 + j + ((row if signal else j) - j) * fold) * ROW - shift
        if signal:
            d.rectangle((TX + 8, y - 3, TX + 8 + (TW - 16) * hit, y + ROW - 4), fill=T_HIT)
            d.text((hx, y), s, font=MONO, fill=mix(T_INK, T_HIT_INK, hit))
        elif fade < 1:
            d.text((hx, y), s, font=MONO, fill=mix(T_INK, TERM, fade))

    if t >= 18.8:
        y = TOP + 12 * ROW
        d.line((hx, y - 8, hr, y - 8), fill="#3a342f")
        d.text((hx, y), "agent", font=MONO, fill=T_OK)
        for k, s in enumerate(ANSWER):
            d.text((hx + 60, y + k * ROW), typed(s, t, 19.6 + k * 1.3), font=BODY, fill=T_INK)
    if t >= 13.2:
        return "ci-doctor brief", "328 lines kept · 2 KB", True
    return "numpy CI · job log", "59,594 lines", False


def context_column(d, t):
    d.text((RX, TY - 2), "What your agent reads", font=LABEL, fill=INK)
    d.text((RX, TY + 20), "median tool output per diagnosis", font=NOTE, fill=MUTED)

    def bar(y, name, color, kb, p):
        d.text((RX, y), name, font=BODY, fill=INK)
        d.text((RX + RW, y), f"{round(kb * p)} KB", font=NUM, fill=color, anchor="ra")
        d.rectangle((RX, y + 26, RX + RW, y + 35), fill=TRACK)
        if p > 0:
            d.rectangle((RX, y + 26, RX + RW * kb / 100 * p, y + 35), fill=color)

    bar(TY + 56, "Agent alone", RED, 92, expo(t, 0.6, 6.0))
    a = expo(t, 2.5, 0.4)
    d.text((RX, TY + 102), "The raw log is ~1.9M tokens, far past", font=NOTE, fill=mix(BG, MUTED, a))
    d.text((RX, TY + 119), "any context window.", font=NOTE, fill=mix(BG, MUTED, a))
    if t >= 18.6:
        bar(TY + 150, "With ci-doctor", GREEN, 35, expo(t, 18.6, 1.6))

    rows = [("turns", "30", "9"), ("time", "96 s", "38 s"), ("cost", "$0.025", "$0.007"), ("root cause right", "83%", "95%")]
    ty, ca, cb = TY + 212, RX + 180, RX + RW
    d.text((ca, ty), "alone", font=NOTE, fill=mix(BG, MUTED, expo(t, 5.5, 0.4)), anchor="ra")
    d.text((cb, ty), "ci-doctor", font=NOTE, fill=mix(BG, MUTED, expo(t, 21.0, 0.4)), anchor="ra")
    for k, (name, va, vb) in enumerate(rows):
        y = ty + 26 + k * 30
        d.line((RX, y - 6, RX + RW, y - 6), fill=mix(BG, RULE, expo(t, 5.5 + k * 0.15, 0.4)))
        d.text((RX, y), name, font=BODY, fill=mix(BG, INK, expo(t, 5.5 + k * 0.15, 0.4)))
        d.text((ca, y), va, font=NUM, fill=mix(BG, RED, expo(t, 5.5 + k * 0.15, 0.4)), anchor="ra")
        d.text((cb, y), vb, font=NUM, fill=mix(BG, GREEN, expo(t, 21.0 + k * 0.15, 0.4)), anchor="ra")
    d.text((RX, TY + TH - 14), "Medians, 74 failed CI runs, 296 agent runs.", font=NOTE, fill=MUTED)


def outro():
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    cx = W // 2
    d.text((cx, 150), "ci-doctor", font=WORDMARK, fill=RED, anchor="mm")
    d.text((cx, 212), "Root-cause analysis your coding agent can afford.", font=TAGLINE, fill=INK, anchor="mm")
    d.text((cx, 250), "On 74 real failed CI runs: 3.6× cheaper, 2.5× faster, 95% of root causes right.",
           font=SUB, fill=MUTED, anchor="mm")
    d.rectangle((cx - 290, 296, cx + 290, 340), fill=TERM)
    d.text((cx, 318), "uv tool install ci-doctorr && ci-doctor agent install", font=CMD, fill=T_INK, anchor="mm")
    d.text((cx, 378), "Claude Code, Cursor, Codex, Gemini CLI and more · air-gapped · read-only",
           font=NOTE, fill=MUTED, anchor="mm")
    return img


END = outro()


def frame(t):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    captions(d, t)
    context_column(d, t)
    layer = Image.new("RGB", (W, H), TERM)  # terminal on its own layer, so moving lines clip to it
    terminal(ImageDraw.Draw(layer), t)
    box = (TX, TY, TX + TW, TY + TH)
    mask = Image.new("L", (TW, TH), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, TW - 1, TH - 1), 6, fill=255)
    img.paste(layer.crop(box), box[:2], mask)
    if t >= OUTRO:  # wipe to the outro from the left
        x = int(W * expo(t, OUTRO, 0.7))
        if x:
            img.paste(END.crop((0, 0, x, H)), (0, 0))
    return img


def main():
    ff = subprocess.Popen(
        ["ffmpeg", "-loglevel", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
         "-r", str(FPS), "-i", "-", "-filter_complex",
         "split[a][b];[a]palettegen=max_colors=96[p];[b][p]paletteuse=dither=none:diff_mode=rectangle",
         "-loop", "0", str(OUT)], stdin=subprocess.PIPE)
    for i in range(FPS * SECONDS):
        ff.stdin.write(frame(i / FPS).tobytes())
    ff.stdin.close()
    assert ff.wait() == 0
    print(OUT, f"{OUT.stat().st_size // 1024} KB")


if __name__ == "__main__":
    main()
