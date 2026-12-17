"""Renders assets/benchmark.png: ci-doctor's lead grows with the CI log.

    uv run --with matplotlib python assets/benchmark.py

Numbers are the per-band results of the 74-case A/B eval (296 runs; ci-doctor-evals,
results/size_study_v3/bands.csv). Minutes = all agent wall-clock time in the band
divided by the answers the judge marked fully right.
"""

from pathlib import Path

import matplotlib.pyplot as plt

BANDS = ["< 100 KB", "100 KB – 1 MB", "1 – 5 MB", "5 – 20 MB", "≥ 20 MB"]
N = [15, 15, 18, 19, 7]
MIN_A = [2.51, 1.70, 2.91, 5.01, 5.36]  # agent alone
MIN_B = [0.42, 0.95, 1.15, 1.19, 0.79]  # agent + ci-doctor
RIGHT_A = [90, 90, 89, 71, 71]
RIGHT_B = [100, 93, 94, 92, 100]

BG, INK, MUTED, GRID = "#f7f1e8", "#1c1a17", "#7a7065", "#ddd3c6"
RED, RED_FILL, GREY = "#a3201c", "#efd5cc", "#9b9186"

plt.rcParams.update({"font.family": "DejaVu Sans", "text.color": INK})
fig, ax = plt.subplots(figsize=(12, 8), dpi=150, facecolor=BG)
fig.subplots_adjust(left=0.09, right=0.80, top=0.80, bottom=0.27)
ax.set_facecolor(BG)
x = range(len(BANDS))

ax.fill_between(x, MIN_B, MIN_A, color=RED_FILL, zorder=1)
ax.plot(x, MIN_A, color=GREY, lw=2.5, marker="o", ms=7, zorder=3)
ax.plot(x, MIN_B, color=RED, lw=3, marker="o", ms=7, zorder=4)

ax.text(4.12, MIN_A[-1], "Agent alone", color=MUTED, fontsize=13, va="center", fontweight="bold")
ax.text(4.12, MIN_B[-1], "Agent + ci-doctor", color=RED, fontsize=13, va="center", fontweight="bold")
ax.text(3.5, 3.15, "Time saved", color=RED, fontsize=14, ha="center", style="italic")
ax.annotate("5 min → 1 min\nper correct answer", xy=(3, MIN_A[3]), xytext=(1.55, 4.75),
            fontsize=12, color=INK, arrowprops={"arrowstyle": "-", "color": MUTED, "lw": 1})

for i, (a, b) in enumerate(zip(MIN_A, MIN_B)):
    ax.text(i, a + 0.2, f"{a:.1f}", ha="center", fontsize=10, color=MUTED)
    ax.text(i, b - 0.38, f"{b:.1f}", ha="center", fontsize=10, color=RED)

ax.set_xticks(list(x), [f"{b}\n{n} cases" for b, n in zip(BANDS, N)], fontsize=11, color=INK)
ax.set_xlim(-0.35, 4.35)
ax.set_ylim(0, 6)
ax.set_ylabel("Minutes of agent time per correct diagnosis", fontsize=12, color=INK, labelpad=12)
ax.set_yticks([0, 1, 2, 3, 4, 5, 6])
ax.tick_params(colors=MUTED, length=0)
ax.grid(axis="y", color=GRID, ls="--", lw=0.8)
for side in ("top", "right"):
    ax.spines[side].set_visible(False)
for side in ("left", "bottom"):
    ax.spines[side].set_color(INK)

# Accuracy rows under the axis, aligned with the bands.
fig.text(0.09, 0.135, "Root cause right", fontsize=12, color=INK, fontweight="bold")
for i, (a, b) in enumerate(zip(RIGHT_A, RIGHT_B)):
    xfig = fig.transFigure.inverted().transform(ax.transData.transform((i, 0)))[0]
    fig.text(xfig, 0.095, f"{a}%", fontsize=12, color=MUTED, ha="center")
    fig.text(xfig, 0.06, f"{b}%", fontsize=13, color=RED, ha="center", fontweight="bold")
xlab = fig.transFigure.inverted().transform(ax.transData.transform((4.32, 0)))[0]
fig.text(xlab, 0.095, "alone", fontsize=11, color=MUTED)
fig.text(xlab, 0.06, "+ ci-doctor", fontsize=11, color=RED, fontweight="bold")
fig.text(0.445, 0.175, "Size of the biggest failed-job log", fontsize=12, color=INK, ha="center")

fig.text(0.05, 0.91, "The bigger the CI log, the more ci-doctor saves", fontsize=24, fontweight="bold")
fig.text(0.05, 0.855, "74 real failed GitHub Actions runs · Claude Code with and without ci-doctor · 296 runs",
         fontsize=12, color=MUTED)
fig.text(0.05, 0.012, "Also 3–4× cheaper per run in every size band. Same model, prompt and limits in both arms; "
         "answers judged against hand-reviewed references.", fontsize=10, color=MUTED)

fig.text(0.818, 0.60, "Why it isn't smooth", fontsize=11, color=INK, fontweight="bold")
fig.text(0.818, 0.585, "Results depend on which\nmatchers fire and on the\nlogs themselves. This is\n74 runs from public\n"
         "GitHub repos; the ≥ 20 MB\nband has only 7 cases.\nYour logs, your numbers.",
         fontsize=10, color=MUTED, va="top", linespacing=1.45)

fig.savefig(Path(__file__).with_name("benchmark.png"), facecolor=BG)
