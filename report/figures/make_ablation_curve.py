#!/usr/bin/env python3
"""Generate publication-ready turn-budget ablation figure for Archive Claim Audit.

All six curves in ONE axes: one color per model, solid = strict pass rate,
dashed = submission rate.
"""
from pathlib import Path
import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
from matplotlib import font_manager as fm
from matplotlib.lines import Line2D
from matplotlib.legend_handler import HandlerBase

OUT = Path(__file__).resolve().parent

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
            return fm.findfont(
                fm.FontProperties(family=[family], weight=weight),
                fallback_to_default=False,
            )
        except Exception:
            pass
    return None


FONT_PATH = find_font()
FONT_BOLD = find_font("bold")
if FONT_PATH:
    fm.fontManager.addfont(FONT_PATH)
if FONT_BOLD:
    fm.fontManager.addfont(FONT_BOLD)
fp = fm.FontProperties(fname=FONT_PATH) if FONT_PATH else fm.FontProperties()
fp_bold = fm.FontProperties(fname=FONT_BOLD) if FONT_BOLD else fm.FontProperties(weight="bold")

plt.rcParams["axes.unicode_minus"] = False
plt.rcParams["font.family"] = fp.get_name()

TURNS = [14, 24, 32, 48]
# strict pass counts / submitted counts out of 65, verified from result JSON files
SERIES = [
    ("Qwen4-35B-A3B-FP8 (low)",   [27, 33, 37, 38], [50, 53, 61, 62], "#0072B2", "o"),
    ("LongCat-2.6-Flash-Preview", [11, 23, 29, 24], [15, 44, 47, 38], "#D55E00", "s"),
    ("Sage-A1.5-1124",            [5, 11, 14, 28],  [7, 15, 25, 45],  "#009E73", "^"),
]


class DualLineHandler(HandlerBase):
    """Legend handle showing both the solid (strict) and dashed (submit) line."""

    def __init__(self, color, marker):
        self.color = color
        self.marker = marker

    def create_artifacts(self, **kwargs):
        solid = Line2D([0, 1], [0.75, 0.75], color=self.color, lw=2.5, ls="-",
                       marker=self.marker, markersize=6, markeredgecolor="white",
                       markeredgewidth=0.8)
        dashed = Line2D([0, 1], [0.25, 0.25], color=self.color, lw=2.0, ls="--",
                        marker=self.marker, markersize=6, markerfacecolor="white",
                        markeredgecolor=self.color, markeredgewidth=1.2)
        return (solid, dashed)


fig, ax = plt.subplots(figsize=(9.2, 6.0), dpi=300)
fig.patch.set_facecolor("white")
ax.set_facecolor("white")

for label, strict, submitted, color, marker in SERIES:
    sp = [100.0 * c / 65.0 for c in strict]
    ap = [100.0 * c / 65.0 for c in submitted]
    # dashed: submission rate
    ax.plot(TURNS, ap, color=color, linewidth=2.0, linestyle="--",
            marker=marker, markersize=7.0, markerfacecolor="white",
            markeredgecolor=color, markeredgewidth=1.4, zorder=2)
    # solid: strict pass rate
    ax.plot(TURNS, sp, color=color, linewidth=2.5, linestyle="-",
            marker=marker, markersize=8.5, markeredgecolor="white",
            markeredgewidth=1.0, label=label, zorder=3)
    # label strict pass rate (solid) only, to keep the single axes uncluttered
    for t, c, p in zip(TURNS, strict, sp):
        if label.startswith("Qwen4"):
            dy = 9
        elif label.startswith("LongCat"):
            dy = -14 if t == 48 else 9
        else:  # Sage
            dy = 9 if t == 48 else -14
        va = "bottom" if dy > 0 else "top"
        ax.annotate(f"{p:.1f}%", (t, p), textcoords="offset points",
                    xytext=(0, dy), ha="center", va=va,
                    fontsize=9.0, color=color, fontproperties=fp_bold, zorder=5,
                    bbox=dict(facecolor="white", edgecolor="none", alpha=0.85, pad=0.5))

ax.set_xlim(10, 52)
ax.set_ylim(0, 104)
ax.set_xticks(TURNS)
ax.set_xticklabels([str(t) for t in TURNS], fontsize=11.5, fontproperties=fp)
ax.set_yticks(range(0, 101, 10))
ax.set_yticklabels([f"{v}%" for v in range(0, 101, 10)], fontsize=10.5, fontproperties=fp)
ax.set_xlabel("单题最大交互轮数（max_turns）", fontsize=12, fontproperties=fp, labelpad=9)
ax.set_ylabel("严格通过率 / 交卷率", fontsize=12, fontproperties=fp, labelpad=9)
ax.set_title("Archive Claim Audit 轮数消融实验结果", fontsize=16, fontproperties=fp_bold, pad=38, loc="left")

ax.grid(True, which="major", color="#E5E7EB", linestyle="-", linewidth=0.9, zorder=0)
for spine in ("top", "right"):
    ax.spines[spine].set_visible(False)
for spine in ("left", "bottom"):
    ax.spines[spine].set_color("#4B5563")
    ax.spines[spine].set_linewidth(1.0)
ax.tick_params(axis="both", colors="#374151", length=4, width=0.9)

handler_map = {
    label: DualLineHandler(color, marker) for label, _, _, color, marker in SERIES
}
leg = ax.legend(loc="lower left", bbox_to_anchor=(0.0, 1.01), ncol=3,
                frameon=False, fontsize=10.2, columnspacing=1.6,
                handlelength=2.8, handletextpad=0.6, borderpad=0.2,
                handler_map=handler_map)
for txt in leg.get_texts():
    txt.set_fontproperties(fp)

note = (
    "图例说明：同色实线 = 严格通过率（strict，判定/数值/单位/证据/绑定全对），虚线 = 交卷率（提交 answer.json / 65）；标注数字为严格通过率。\n"
    "实验设置：hard-65 子集，自造四动作 JSON harness，均启用 --binding-evidence；Qwen4-35B-A3B-FP8/Sage max_tokens=8192，LongCat max_tokens=16384。\n"
    "交卷率（t14/t24/t32/t48）：Qwen4-35B-A3B-FP8 76.9/81.5/93.8/95.4%；LongCat 23.1/67.7/72.3/58.5%；Sage 10.8/23.1/38.5/69.2%。"
)
fig.text(0.015, 0.012, note, fontsize=8.3, color="#4B5563", fontproperties=fp, linespacing=1.45)

plt.subplots_adjust(left=0.105, right=0.975, top=0.82, bottom=0.245)
png = OUT / "Archive_Claim_Audit_轮数消融_三模型对比.png"
pdf = OUT / "Archive_Claim_Audit_轮数消融_三模型对比.pdf"
fig.savefig(png, dpi=300, facecolor="white")
fig.savefig(pdf, facecolor="white")
print("saved:", png)
print("saved:", pdf)
