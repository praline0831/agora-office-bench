#!/usr/bin/env python3
"""Generate figures for the Archive Claim Audit report draft.

Outputs both vector PDF and 300-dpi PNG into the same directory as this script.
All numbers are taken from the result JSONs under data/aca_v3/model_runs/.
"""
from pathlib import Path
import os
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager as fm
from matplotlib.patches import Patch
import numpy as np

OUT = Path(__file__).resolve().parent

# Prefer Microsoft YaHei on Windows; fall back to CJK fonts available on Linux/macOS.
FONT_CANDIDATES = [
    "Microsoft YaHei",
    "SimHei",
    "Noto Sans CJK JP",
    "Noto Sans CJK SC",
    "WenQuanYi Zen Hei",
    "PingFang SC",
    "Arial Unicode MS",
]


def find_font(weight="normal"):
    for family in FONT_CANDIDATES:
        try:
            path = fm.findfont(
                fm.FontProperties(family=[family], weight=weight),
                fallback_to_default=False,
            )
            if os.path.exists(path):
                return path
        except Exception:
            pass
    return None


FONT_PATH = find_font()
if FONT_PATH:
    fm.fontManager.addfont(FONT_PATH)
    plt.rcParams["font.family"] = fm.FontProperties(fname=FONT_PATH).get_name()
plt.rcParams["axes.unicode_minus"] = False
plt.rcParams["pdf.fonttype"] = 42
plt.rcParams["ps.fonttype"] = 42
plt.rcParams["font.size"] = 8.5
plt.rcParams["axes.titlesize"] = 9.0
plt.rcParams["axes.labelsize"] = 8.5
plt.rcParams["xtick.labelsize"] = 7.6
plt.rcParams["ytick.labelsize"] = 7.6
plt.rcParams["legend.fontsize"] = 7.6

COL_QWEN = "#0072B2"
COL_LC = "#D55E00"
COL_SAGE = "#009E73"
COL_GRAY = "#94A3B8"
COL_LIGHT = "#CBD5E1"
COL_TEAL = "#0F766E"
COL_TEXT = "#1F2937"
GRID = dict(color="#E5E7EB", linewidth=0.7)


def style_ax(ax, ymax, yticks):
    ax.set_ylim(0, ymax)
    ax.set_yticks(yticks)
    ax.yaxis.grid(True, **GRID)
    ax.set_axisbelow(True)
    for side in ("top", "right"):
        ax.spines[side].set_visible(False)
    for side in ("left", "bottom"):
        ax.spines[side].set_color("#9CA3AF")
        ax.spines[side].set_linewidth(0.8)
    ax.tick_params(colors=COL_TEXT, length=2.5, width=0.6)


# ---------------------------------------------------------------------------
# Figure 3: thinking levels (自造 harness) + harness comparison
# ---------------------------------------------------------------------------
fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(7.25, 3.05), dpi=300,
                               gridspec_kw={"width_ratios": [0.9, 1.8]})
fig.patch.set_facecolor("white")
fig.subplots_adjust(left=0.075, right=0.985, bottom=0.22, top=0.84, wspace=0.24)

# (a) Qwen4-35B-A3B-FP8 thinking levels, 自造 harness 48 turns
levels = ["关思考", "low", "high", "xhigh"]
answered = [54, 62, 63, 61]
strict = [26, 38, 41, 39]
x = np.arange(len(levels))
w = 0.34
ax1.bar(x - w / 2, answered, w, color=COL_LIGHT, edgecolor="none", label="交卷")
ax1.bar(x + w / 2, strict, w, color=COL_QWEN, edgecolor="none", label="strict")
for xi, a, s in zip(x, answered, strict):
    pct = 100.0 * s / 65.0
    ax1.text(xi + w / 2, s + 1.2, f"{pct:.1f}%", ha="center", va="bottom",
             fontsize=6.8, color=COL_QWEN, fontweight="bold")
style_ax(ax1, 76, [0, 20, 40, 60])
ax1.set_xticks(x)
ax1.set_xticklabels(levels)
ax1.set_xlabel("思考档位（自造 harness，48 轮）", labelpad=2.5)
ax1.set_ylabel("题数（/65）")
ax1.set_title("(a) Qwen4-35B-A3B-FP8：high 见顶", loc="left", fontweight="bold", color=COL_TEXT, pad=5)
ax1.legend(loc="upper left", frameon=False, handlelength=1.1, borderpad=0.1, columnspacing=1.0)

# (b) 自造 harness vs mini-swe strict counts (48 turns unless noted)
groups = ["Qwen4-35B\nA3B-FP8 low\n48 轮", "Qwen4-35B\nA3B-FP8 high\n48 轮",
          "Qwen4-35B\nA3B-FP8 xhigh\n48 轮", "LongCat-2.5\n48 轮",
          "LongCat-2.6\n48 轮", "Sage-A1.5\n48 轮"]
homemade = [38, 41, 39, 10, 24, 28]
mini = [45, 44, 43, 33, 46, 42]
deltas = [b - a for a, b in zip(homemade, mini)]
x = np.arange(len(groups))
w = 0.34
ax2.bar(x - w / 2, homemade, w, color=COL_GRAY, edgecolor="none", label="自造 harness")
ax2.bar(x + w / 2, mini, w, color=COL_TEAL, edgecolor="none", label="mini-swe bash-only")
for xi, a, b, d in zip(x, homemade, mini, deltas):
    ax2.text(xi - w / 2, a + 1.1, f"{a}", ha="center", va="bottom", fontsize=6.4, color="#475569")
    ax2.text(xi + w / 2, b + 1.1, f"{b}", ha="center", va="bottom", fontsize=6.4,
             color=COL_TEAL, fontweight="bold")
    ax2.text(xi, max(a, b) + 5.2, f"+{d}", ha="center", va="bottom", fontsize=6.6,
             color=COL_TEAL, fontweight="bold")
style_ax(ax2, 72, [0, 15, 30, 45, 60])
ax2.set_xticks(x)
ax2.set_xticklabels(groups, linespacing=1.05)
ax2.tick_params(axis="x", labelsize=6.5)
ax2.set_xlabel("模型 / 最大轮数", labelpad=2.5)
ax2.set_ylabel("strict 通过题数（/65）")
ax2.set_title("(b) mini-swe vs 自造：48 轮对照均有提升", loc="left", fontweight="bold",
              color=COL_TEXT, pad=5)
ax2.legend(loc="upper left", frameon=False, ncol=2, handlelength=1.1, columnspacing=1.0,
           borderpad=0.1)

fig.savefig(OUT / "fig_thinking_harness.pdf", bbox_inches="tight", pad_inches=0.04)
fig.savefig(OUT / "fig_thinking_harness.png", dpi=300, bbox_inches="tight", pad_inches=0.04)
plt.close(fig)


# ---------------------------------------------------------------------------
# Figure 4: per-question minimum turns + T=14 slicing vs actual
# ---------------------------------------------------------------------------
fig, (ax1, ax2) = plt.subplots(1, 2, figsize=(7.25, 3.05), dpi=300,
                               gridspec_kw={"width_ratios": [1.35, 1.0]})
fig.patch.set_facecolor("white")
fig.subplots_adjust(left=0.075, right=0.985, bottom=0.22, top=0.84, wspace=0.28)

# (a) cumulative count of questions solved within <=K turns in best trajectory
ks = [4, 6, 8, 10, 12, 14, 16, 18, 20, 24, 28, 32, 48]
cum = [1, 5, 16, 32, 38, 45, 47, 51, 52, 54, 55, 55, 55]
ax1.plot(ks, cum, color=COL_QWEN, linewidth=2.0, marker="o", markersize=3.8,
         markerfacecolor="white", markeredgecolor=COL_QWEN, markeredgewidth=1.1, zorder=3)
ax1.fill_between(ks, cum, color=COL_QWEN, alpha=0.09, zorder=1)
ax1.axhline(55, color="#9CA3AF", linestyle="--", linewidth=0.9, zorder=2)
ax1.text(48, 56.2, "55/65（曾做对过）", ha="right", va="bottom", fontsize=6.7, color="#6B7280")
for k, v in [(8, 16), (10, 32), (14, 45), (24, 54)]:
    ax1.annotate(f"{v}", xy=(k, v), xytext=(0, 5), textcoords="offset points",
                 ha="center", va="bottom", fontsize=6.8, color=COL_QWEN, fontweight="bold")
style_ax(ax1, 65, [0, 15, 30, 45, 60])
ax1.set_xlim(2, 50)
ax1.set_xticks([4, 8, 12, 16, 24, 32, 48])
ax1.set_xlabel("每题成功轨迹的最小轮数阈值 K", labelpad=2.5)
ax1.set_ylabel("至少做对过一次的题数（/65）")
ax1.set_title("(a) Qwen4-35B-A3B-FP8：最小轮数累积", loc="left",
              fontweight="bold", color=COL_TEXT, pad=5)

# (b) T=14: slice from 48-turn run vs actual 14-turn run
groups = ["Qwen4-35B\nA3B-FP8 low\n自造 harness", "LongCat-2.6\n自造 harness", "Qwen4-35B\nA3B-FP8 low\nmini-swe"]
slice_vals = [11, 4, 24]
actual = [27, 11, 34]
deltas = [b - a for a, b in zip(slice_vals, actual)]
x = np.arange(len(groups))
w = 0.34
ax2.bar(x - w / 2, slice_vals, w, color=COL_LIGHT, edgecolor="none", label="48 轮轨迹切片")
ax2.bar(x + w / 2, actual, w, color=COL_LC, edgecolor="none", label="实跑 T=14")
for xi, a, b, d in zip(x, slice_vals, actual, deltas):
    ax2.text(xi - w / 2, a + 0.7, f"{a}", ha="center", va="bottom", fontsize=6.8, color="#475569")
    ax2.text(xi + w / 2, b + 0.7, f"{b}", ha="center", va="bottom", fontsize=6.8,
             color=COL_LC, fontweight="bold")
    ax2.text(xi, max(a, b) + 3.6, f"+{d}", ha="center", va="bottom", fontsize=7.0,
             color=COL_LC, fontweight="bold")
style_ax(ax2, 42, [0, 10, 20, 30, 40])
ax2.set_xticks(x)
ax2.set_xticklabels(groups, linespacing=1.05)
ax2.set_xlabel("模型 / harness", labelpad=2.5)
ax2.set_ylabel("strict 通过题数（/65）")
ax2.set_title("(b) T=14 切片 vs 实跑：实跑明显更高", loc="left", fontweight="bold",
              color=COL_TEXT, pad=5)
ax2.legend(loc="upper left", frameon=False, handlelength=1.1, borderpad=0.1)

fig.savefig(OUT / "fig_min_turns_slicing.pdf", bbox_inches="tight", pad_inches=0.04)
fig.savefig(OUT / "fig_min_turns_slicing.png", dpi=300, bbox_inches="tight", pad_inches=0.04)
plt.close(fig)

print("wrote", OUT / "fig_thinking_harness.pdf", OUT / "fig_min_turns_slicing.pdf")
