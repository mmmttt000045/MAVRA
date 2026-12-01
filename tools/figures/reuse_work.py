"""Agent tool calls per reuse session in the five-cutoff RelBench study (Table 3, cutoffs 2-5).

Data: exp/relbench-predictive/reuse-work-data.json (tools/relbench/reuse-work-data.py; twelve reuse sessions per
method and database, failures included); the two databases are drawn side by side to fit one column.
"""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/figures"))
from matplotlib.patches import Patch
import mplstyle
import style

NAME = "reuse-work"
TEX_WIDTH = 0.97  # matches width=0.97\linewidth in paper layout
W, H = style.COLUMN * TEX_WIDTH, style.COLUMN * 0.88 * (38.0 / 84.6)
METHODS = [("none", "No memory", "No memory"), ("ace", "ACE", "ACE"), ("awm", "AWM", "AWM"),
           ("gmemory", "G-Memory", "G-Memory"), ("tecod", "TeCoD", "TeCoD"), ("mavra", "MAVRA", "MAVRA")]
KINDS = [("schema", "Schema", "Schema", "#B8CDE5", ""),
         ("probe", "SQL probes", "SQL probes", "#E1B78D", "//"),
         ("validate", "Validation", "Validation", "#8FBCA0", ".."),
         ("memory", "Memory tools", "Memory tools", "#B3A7C9", "xxx"),
         ("submit", "Submission", "Submission", "#D4D4D4", "\\\\")]
TEXT = {"en": {"y": "Tool calls per session", "panels": ["(a) rel-stack", "(b) rel-trial"]}}


def figure(lang):
    work = json.loads((ROOT / "exp/relbench-predictive/reuse-work-data.json").read_text(encoding="utf-8"))["work"]
    fig = mplstyle.figure(W, H)
    axes = fig.subplots(1, 2, gridspec_kw=dict(left=.108, right=.992, top=.84, bottom=.335, wspace=.20))
    yticks_map = {"rel-stack": [0, 10, 20, 30], "rel-trial": [0, 20, 40]}
    for ax, ds, title in zip(axes, ["rel-stack", "rel-trial"], TEXT[lang]["panels"]):
        bottom = [0.0] * len(METHODS)
        for key, en, zh, color, hatch in KINDS:
            ys = [work[ds][m[0]][key] for m in METHODS]
            ax.bar(range(len(METHODS)), ys, bottom=bottom, color=color, edgecolor="black", hatch=hatch, linewidth=.4, width=.66)
            bottom = [a + b for a, b in zip(bottom, ys)]
        ax.set_xticks(range(len(METHODS)), [m[1] if lang == "en" else m[2] for m in METHODS], rotation=31, ha="right",
                      rotation_mode="anchor", fontsize=6.35)
        ax.tick_params(axis="x", pad=1.3)
        ax.set_yticks(yticks_map[ds])
        ax.set_ylim(0, max(bottom) * 1.23)
        ax.tick_params(axis="y", labelsize=6.35)
        ax.yaxis.grid(True)
        box = ax.get_position()
        fig.text((box.x0 + box.x1) / 2, 0.005, title, ha="center", va="bottom", fontsize=7.5)
        for i, v in enumerate(bottom):
            ax.text(i, v + max(bottom) * .018, f"{v:.1f}", ha="center", va="bottom", fontsize=6.15,
                    fontweight="bold" if METHODS[i][0] == "mavra" else "normal")
    axes[0].set_ylabel(TEXT[lang]["y"], fontsize=6.8, labelpad=3.0, y=0.50)
    fig.legend(handles=[Patch(facecolor=c, edgecolor="black", hatch=h, linewidth=.4, label=en if lang == "en" else zh)
                        for _, en, zh, c, h in KINDS], loc="upper center", ncol=5, bbox_to_anchor=(.53, 1.008), fontsize=6.35,
               handlelength=1.28, handletextpad=.36, columnspacing=.68)
    return fig


if __name__ == "__main__":
    for path in style.build(sys.modules[__name__]):
        print(path)
