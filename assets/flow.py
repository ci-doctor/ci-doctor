"""Renders assets/flow.gif: how ci-doctor turns a huge CI log into a small, cheap brief.

    uv run --no-project --with pillow python assets/flow.py      # needs ffmpeg and DejaVu fonts

Story (about 32 s): 1. a real failed numpy job, 7.5 MB / 59,594 lines, floods the agent's
context; 2. ci-doctor finds the failing phase and a matcher keeps only the failure;
3. the agent answers from that brief. Log lines are real lines from that job (actions run
44946379365); the per-arm numbers are medians from the 74-case A/B eval (296 runs).
"""

import shutil
import subprocess
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H, FPS, SECONDS = 1200, 675, 12, 32
OUT = Path(__file__).with_name("flow.gif")

BG, INK, MUTED, LINE = "#f7f1e8", "#1c1a17", "#7a7065", "#ddd3c6"
RED, RED_SOFT, GREEN, GREEN_SOFT = "#a3201c", "#efd5cc", "#2f7d4f", "#d5e8dc"
TERM, TERM_INK, TERM_DIM, CARD = "#1e1e2e", "#cdd6f4", "#6c7086", "#fffdf9"


def font(name, size):
    return ImageFont.truetype(name, size)


MONO, MONO_B = font("DejaVuSansMono.ttf", 13), font("DejaVuSansMono-Bold.ttf", 13)
SANS, SANS_B = font("DejaVuSans.ttf", 16), font("DejaVuSans-Bold.ttf", 16)
SMALL, SMALL_B = font("DejaVuSans.ttf", 13), font("DejaVuSans-Bold.ttf", 13)
BIG_B, HUGE_B = font("DejaVuSans-Bold.ttf", 27), font("DejaVuSans-Bold.ttf", 34)

NOISE = [
    " * [new tag]           v1.0                       -> v1.0",
    "checking for dlfcn.h... (cached) yes",
    "checking for backtrace... (cached) yes",
    "/usr/bin/install -c -m 644 ./Lib/idlelib/percolator.py /Users/runner/.pyenv",
    "[239/333] Compiling C object numpy/_core/_multiarray_umath.cpython-314.so",
    "[240/333] Compiling C object numpy/_core/_multiarray_umath.cpython-314.so",
    "numpy/_core/tests/test_multiarray.py::test_sort_int[l-N110] PASSED",
    "numpy/_core/tests/test_multiarray.py::test_sort_int[l-N111] PASSED",
    "numpy/_core/tests/test_multiarray.py::test_partition_int[uint32-N486] PASSED",
    "numpy/_core/tests/test_overrides.py::TestArrayLike::test_exception_handling PASSED",
    "numpy/_core/tests/test_stringdtype.py::test_ufunc_multiply[unset-False] PASSED",
    "numpy/_core/tests/test_umath.py::TestDivisionIntegerOverflows::test_overflows PASSED",
    "character_bc_hook[check.0]: replaced `*norm=='1'||*norm=='i'` -> `norm`",
    "numpy/linalg/tests/test_linalg.py::TestMatrixPower::test_exceptions[3] PASSED",
    "numpy/_core/tests/test_multiarray.py::TestTemporaryElide::test_elide_broadcast PASSED",
    "numpy/_core/tests/test_multiarray.py::test_partition_int[uint32-N487] PASSED",
]
SIGNAL = [
    "=============================== FAILURES ===============================",
    "_________ TestGradient.test_x_decreasing_unsigned[uint8] _________",
    "    def test_x_decreasing_unsigned(self, x_dtype):",
    "        x = np.array([3, 2, 1], dtype=x_dtype)",
    "        dfdx = gradient(f, x)",
    ">       assert_array_equal(dfdx, [-2] * len(x))",
    "E        ACTUAL: array([-1.084202e-19, -1.084202e-19, -1.084202e-19])",
    "E        DESIRED: array([-2, -2, -2])",
    "FAILED .../test_function_base.py::...::test_x_decreasing_unsigned[uint16]",
    "FAILED .../test_function_base.py::...::test_x_decreasing_unsigned[uint64]",
    "= 4 failed, 50777 passed, 431 skipped in 719.65s =",
    "##[error]Process completed with exit code 1.",
]
# The frozen log view in step 2: signal lines buried in noise.
VIEW = []
for i, s in enumerate(SIGNAL):
    VIEW += [(NOISE[(i * 3 + k) % len(NOISE)], False) for k in range(1 if i % 3 else 2)] + [(s, True)]

# Log panel, context panel.
LX, LY, LW, LH = 40, 112, 660, 470
RX, RY, RW, RH = 730, 112, 430, 470
ROW_H = 19


def rgb(c):
    return c if isinstance(c, tuple) else tuple(int(c[i:i + 2], 16) for i in (1, 3, 5))


def mix(a, b, t):
    t = max(0.0, min(1.0, t))
    return tuple(round(x + (y - x) * t) for x, y in zip(rgb(a), rgb(b)))


def ramp(t, start, dur):
    """0 before start, 1 after start + dur, eased in between."""
    x = max(0.0, min(1.0, (t - start) / dur))
    return x * x * (3 - 2 * x)


def caption(d, t):
    steps = [(0, "1", "A failed CI job: 7.5 MB of log. Your agent has to dig through all of it."),
             (9, "2", "ci-doctor finds where it failed, and a matcher keeps only the failure."),
             (19, "3", "Your agent answers from a small brief: faster, cheaper, more often right.")]
    for start, n, text in steps:
        a = ramp(t, start, 0.6) - ramp(t, start + 9.4, 0.6) if n != "3" else ramp(t, start, 0.6)
        if a <= 0:
            continue
        d.ellipse((40, 34, 72, 66), fill=mix(BG, RED, a))
        d.text((56, 50), n, font=SANS_B, fill=mix(RED, BG, a), anchor="mm")
        d.text((88, 50), text, font=font("DejaVuSans-Bold.ttf", 21), fill=mix(BG, INK, a), anchor="lm")


def log_panel(d, t):
    d.rounded_rectangle((LX, LY, LX + LW, LY + LH), 12, fill=TERM)
    for i, c in enumerate(("#f38ba8", "#f9e2af", "#a6e3a1")):
        d.ellipse((LX + 16 + i * 20, LY + 14, LX + 28 + i * 20, LY + 26), fill=c)
    collapse = ramp(t, 13.5, 2.5)
    title = "numpy CI · failing-job.log" if collapse < 1 else "ci-doctor brief · the evidence your agent gets"
    d.text((LX + 84, LY + 20), title, font=SMALL_B, fill=TERM_INK, anchor="lm")
    lines_read = int(59594 * ramp(int(t * 4) / 4, 0.3, 8.2))
    if t < 9:
        count = f"line {lines_read:,} / 59,594 · 7.5 MB"
    elif collapse < 1:
        count = "59,594 lines · 7.5 MB"
    else:
        count = "328 lines kept · 2 KB"
    d.text((LX + LW - 16, LY + 20), count, font=SMALL_B, anchor="rm",
           fill=TERM_INK if collapse < 1 else (166, 227, 161))
    top, clip = LY + 46, LY + LH - 12

    if t < 9:  # Step 1: the log floods by, a few screens a second.
        # ponytail: whole-row jumps 4x a second, like a real terminal; smooth scrolling made the GIF 4x bigger.
        tq = int(t * 4) / 4
        first = int(tq * (2 + 30 * ramp(tq, 0.5, 3)))
        for k in range(23):
            d.text((LX + 18, top + k * ROW_H), NOISE[(first + k * 5) % len(NOISE)][:80], font=MONO, fill=TERM_INK)
        return

    # Step 2: freeze, highlight what the matcher fires on, collapse the rest.
    hl = ramp(t, 11.2, 0.8)
    sig_i = 0
    for k, (text, is_sig) in enumerate(VIEW):
        y_full = top + k * ROW_H
        if is_sig:
            y = y_full + (top + 8 + sig_i * (ROW_H + 4) - y_full) * collapse
            sig_i += 1
            if hl:
                d.rectangle((LX + 10, y - 2, LX + LW - 10, y + ROW_H - 3), fill=mix(TERM, "#4a2330", hl))
                d.rectangle((LX + 10, y - 2, LX + 13, y + ROW_H - 3), fill=mix(TERM, "#f38ba8", hl))
            d.text((LX + 22, y), text[:80], font=MONO_B if hl else MONO, fill=mix(TERM_INK, "#ffffff", hl))
        else:
            fade = ramp(t, 12.5, 1.5)
            if fade < 1 and y_full <= clip - ROW_H:
                d.text((LX + 22, y_full), text[:84], font=MONO, fill=mix(TERM_DIM, TERM, fade))


def chips(d, t):
    names = [("segment", 9.6), ("phase: script", 10.4), ("matcher: official/pytest fired", 11.2),
             ("budget: kept 328 lines", 15.2)]
    x = LX
    for i, (name, start) in enumerate(names):
        a = ramp(t, start, 0.4)
        w = d.textlength(name, font=SMALL_B) + 26
        if i:
            d.text((x - 9, 612), "→", font=SANS_B, fill=mix(BG, MUTED, a), anchor="mm")
        d.rounded_rectangle((x, 598, x + w, 626), 14, fill=mix(BG, RED, a))
        d.text((x + w / 2, 612), name, font=SMALL_B, fill=mix(BG, "#ffffff", a), anchor="mm")
        x += w + 18


def meter_row(d, y, label, color, soft, fill, stats, a, t_stats):
    d.text((RX + 22, y), label, font=SANS_B, fill=mix(CARD, color, a))
    d.rounded_rectangle((RX + 22, y + 30, RX + RW - 22, y + 52), 11, fill=mix(CARD, LINE, a))
    if fill > 0.01:
        d.rounded_rectangle((RX + 22, y + 30, RX + 22 + (RW - 44) * fill, y + 52), 11, fill=color)
    for i, (k, v) in enumerate(stats):
        sa = ramp(t_stats, i * 0.35, 0.4)
        cx = RX + 22 + i * 98
        d.text((cx, y + 66), v, font=font("DejaVuSans-Bold.ttf", 20), fill=mix(CARD, color, sa))
        d.text((cx, y + 92), k, font=SMALL, fill=mix(CARD, MUTED, sa))


def context_panel(d, t):
    d.rounded_rectangle((RX, RY, RX + RW, RY + RH), 12, fill=CARD, outline=LINE, width=2)
    d.text((RX + 22, RY + 20), "What lands in the agent's context", font=SMALL_B, fill=MUTED)
    a = ramp(t, 1.0, 0.6)
    meter_row(d, RY + 52, "Agent alone", RED, RED_SOFT, 0.92 * ramp(t, 1.0, 7),
              [("turns", "30"), ("time", "96 s"), ("cost", "$0.025"), ("right", "83%")], a, t - 4.5)
    if t < 19:
        note_a = ramp(t, 2.5, 0.6)
        d.text((RX + 22, RY + 182), "Raw log ≈ 1.9M tokens: too big for any context",
               font=SMALL, fill=mix(CARD, MUTED, note_a))
        d.text((RX + 22, RY + 200), "window, so the agent pages through it, turn by turn.",
               font=SMALL, fill=mix(CARD, MUTED, note_a))
    b = ramp(t, 19.3, 0.6)
    meter_row(d, RY + 232, "Agent + ci-doctor", GREEN, GREEN_SOFT, 0.35 * ramp(t, 19.6, 2.2),
              [("turns", "9"), ("time", "38 s"), ("cost", "$0.007"), ("right", "95%")], b, t - 21.2)
    ans = ramp(t, 23.6, 0.6)
    if ans:
        d.rounded_rectangle((RX + 22, RY + 362, RX + RW - 22, RY + RH - 18), 10, fill=mix(CARD, GREEN_SOFT, ans))
        d.text((RX + 36, RY + 376), "Root cause", font=SMALL_B, fill=mix(CARD, GREEN, ans))
        for i, s in enumerate(["np.gradient wraps the uint64 spacing", "when x decreases, so all 4",
                               "test_x_decreasing_unsigned cases fail."]):
            d.text((RX + 36, RY + 398 + i * 19), s, font=SMALL, fill=mix(CARD, INK, ans))
    # Medians label under the panel.
    d.text((RX + RW, 612), "medians over 74 real failed CI runs, 296 agent runs", font=SMALL,
           fill=mix(BG, MUTED, ramp(t, 4.5, 0.6)), anchor="rm")


def outro(img, t):
    a = ramp(t, 28.0, 0.8)
    if not a:
        return img
    layer = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(layer)
    d.text((W / 2, 170), "ci-doctor", font=font("DejaVuSans-Bold.ttf", 48), fill=RED, anchor="mm")
    d.text((W / 2, 240), "Root-cause analysis your coding agent can afford.", font=BIG_B, fill=INK, anchor="mm")
    for i, (big, small) in enumerate([("3.6×", "cheaper"), ("2.5×", "faster"), ("95%", "root causes right")]):
        cx = W / 2 + (i - 1) * 300
        d.text((cx, 340), big, font=font("DejaVuSans-Bold.ttf", 52), fill=GREEN, anchor="mm")
        d.text((cx, 392), small, font=SANS, fill=MUTED, anchor="mm")
    cmd = "uv tool install ci-doctorr && ci-doctor agent install"
    w = d.textlength(cmd, font=font("DejaVuSansMono.ttf", 20)) + 48
    d.rounded_rectangle((W / 2 - w / 2, 460, W / 2 + w / 2, 512), 10, fill=TERM)
    d.text((W / 2, 486), cmd, font=font("DejaVuSansMono.ttf", 20), fill=TERM_INK, anchor="mm")
    d.text((W / 2, 560), "Works with Claude Code, Cursor, Codex, Gemini CLI and more · air-gapped · read-only",
           font=SMALL, fill=MUTED, anchor="mm")
    return Image.blend(img, layer, a)


def frame(t):
    img = Image.new("RGB", (W, H), BG)
    d = ImageDraw.Draw(img)
    caption(d, t)
    # Draw the log panel on its own layer and paste it through a rounded mask, so moving lines clip.
    layer = Image.new("RGB", (W, H), BG)
    log_panel(ImageDraw.Draw(layer), t)
    box = (LX, LY, LX + LW, LY + LH)
    mask = Image.new("L", (LW, LH), 0)
    ImageDraw.Draw(mask).rounded_rectangle((0, 0, LW - 1, LH - 1), 12, fill=255)
    img.paste(layer.crop(box), box[:2], mask)
    context_panel(d, t)
    if t >= 9:
        chips(d, t)
    return outro(img, t)


def main():
    tmp = Path(tempfile.mkdtemp())
    try:
        for i in range(SECONDS * FPS):
            frame(i / FPS).save(tmp / f"{i:05d}.png")
        subprocess.run(["ffmpeg", "-loglevel", "error", "-y", "-framerate", str(FPS), "-i", tmp / "%05d.png",
                        "-filter_complex", "split[a][b];[a]palettegen=max_colors=64:stats_mode=diff[p];[b][p]paletteuse=dither=none:diff_mode=rectangle",
                        OUT], check=True)
    finally:
        shutil.rmtree(tmp)
    print(OUT, OUT.stat().st_size // 1024, "KB")


if __name__ == "__main__":
    main()
