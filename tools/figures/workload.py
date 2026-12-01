"""Fig. 2: comparison of application SQL (Redset) and data agent workloads.

(a) Two-column workload overview (Redset vs. Data agents, separate denominators).
(b) Repeated exploration in agent sessions, ordered descending (93% -> 71% -> 38% -> 0% baseline dot).
Labels use the terms of Sec. 2.1 (exploration operations, final answer query, exploratory SQL probes).

Data: exp/workload-characterization/redset/redset_stats.json (provisioned reads)
and exp/workload-characterization/workload-stats.json (pooled agent sessions).
"""
import json
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "tools/figures"))
from matplotlib import colors
from matplotlib.patches import Rectangle
import mplstyle
import style

NAME = "workload"
W, H = style.COLUMN, 47.0

TEXT = {
    "en": {
        "panels": ["(a) Workload overview", "(b) Repeated exploration in agent sessions"],
        "cols": ["Redset", "Data agents"],
        "redset_rows": ["Reads repeating a template", "Reads querying schema metadata"],
        "agent_rows": ["SQL queries repeating a template", "Calls inspecting schema metadata"],
        "rows_b": [
            "Exploration operations: revisit",
            "Time before final answer query",
            "Exploratory SQL probes: revisit",
            "Probes reusing identical SQL text",
        ],
        "x": "Share (%)",
    },
}


def _pale(hex_color, weight=0.40):
    rgb = colors.to_rgb(hex_color)
    return tuple(weight * c + (1.0 - weight) for c in rgb)


def load():
    r_stats = json.loads(
        (ROOT / "exp/workload-characterization/redset/redset_stats.json").read_text(encoding="utf-8")
    )["provisioned"]["read"]["stats"]
    w_stats = json.loads(
        (ROOT / "exp/workload-characterization/workload-stats.json").read_text(encoding="utf-8")
    )["pooled"]

    redset_vals = [100.0 * r_stats["fp_repeat_frac"]["pooled"], 100.0 * r_stats["sys_only_frac"]["pooled"]]
    agent_vals = [w_stats["sql_template_repeat_pct"], w_stats["category_pct"]["schema"]]
    vals_b = [
        w_stats["redundancy"]["fact_repeat_pct"],
        w_stats["llm"]["mean_time_before_answer_sql_pct"],
        w_stats["redundancy"]["sql_fact_repeat_pct"],
        w_stats["redundancy"]["sql_text_repeat_pct"],
    ]

    style.agree("RedsetFpRepeat", f"{redset_vals[0]:.1f}", "93.4")
    style.agree("RedsetSysOnly", f"{redset_vals[1]:.1f}", "7.6")
    style.agree("AgentTemplateRepeat", f"{agent_vals[0]:.1f}", "24.4")
    style.agree("AgentSchemaCalls", f"{agent_vals[1]:.1f}", "66.6")
    style.agree("AgentFactRepeat", f"{vals_b[0]:.0f}", "93")
    style.agree("AgentPreAnswerTime", f"{vals_b[1]:.0f}", "71")
    style.agree("AgentSqlFactRepeat", f"{vals_b[2]:.0f}", "38")
    style.agree("AgentSqlTextRepeat", f"{vals_b[3]:.0f}", "0")
    return redset_vals, agent_vals, vals_b


def _draw_overview_column(ax, title, labels, vals, fill_color, hatch, ink_color, accent_rule):
    ax.set_xlim(0, 100)
    ax.set_ylim(0, 100)
    ax.axis("off")

    ax.add_patch(Rectangle(
        (0.0, 0.5), 100.0, 99.0,
        facecolor="#FAF9F7", edgecolor="#6E6E6E", linewidth=0.55, clip_on=False, zorder=0
    ))

    ax.text(4.5, 84.5, title, ha="left", va="center", fontsize=6.4, fontweight="bold", color=ink_color)
    ax.plot([4.5, 95.5], [73.0, 73.0], color=accent_rule, lw=0.55, zorder=1)

    row_ys = [55.5, 23.0]
    bar_h = 10.8
    x0, full_w = 4.5, 91.0

    for label, val, ry in zip(labels, vals, row_ys):
        ax.text(x0, ry, label, ha="left", va="bottom", fontsize=5.65, color=mplstyle.INK)
        ax.text(x0 + full_w, ry, f"{val:.1f}%", ha="right", va="bottom",
                fontsize=6.05, fontweight="bold", color=ink_color)

        by = ry - bar_h - 3.0
        ax.add_patch(Rectangle(
            (x0, by), full_w, bar_h,
            facecolor="#ECEBE8", edgecolor="#C2C0BC", linewidth=0.4, zorder=1
        ))
        fw = full_w * (val / 100.0)
        ax.add_patch(Rectangle(
            (x0, by), fw, bar_h,
            facecolor=fill_color, edgecolor="none", hatch=hatch, zorder=2
        ))
        ax.add_patch(Rectangle(
            (x0, by), fw, bar_h,
            facecolor="none", edgecolor=mplstyle.INK, linewidth=0.45, zorder=3
        ))


def figure(lang):
    t = TEXT[lang]
    redset_vals, agent_vals, vals_b = load()

    fig = mplstyle.figure(W, H)
    c_app = _pale("#3B6B9B", 0.40)
    c_agent = _pale("#D96B27", 0.42)
    ink_app = "#1F456E"
    ink_agent = "#963B06"

    # Panel (a): Two-column workload overview
    gs_a = fig.add_gridspec(1, 2, left=0.012, right=0.985, top=0.912, bottom=0.545, wspace=0.048)
    ax_a1 = fig.add_subplot(gs_a[0, 0])
    ax_a2 = fig.add_subplot(gs_a[0, 1])

    _draw_overview_column(ax_a1, t["cols"][0], t["redset_rows"], redset_vals, c_app, "///", ink_app, "#B7C6D6")
    _draw_overview_column(ax_a2, t["cols"][1], t["agent_rows"], agent_vals, c_agent, "\\\\\\", ink_agent, "#E2BFA8")
    fig.text(0.012, 0.930, t["panels"][0], ha="left", va="bottom", fontsize=6.9, fontweight="bold")

    # Panel (b): Repeated exploration in agent sessions (descending 93% -> 71% -> 38% -> 0%)
    ax_b = fig.add_axes([0.395, 0.140, 0.590, 0.310])
    ys_b = [3.0, 2.0, 1.0, 0.0]
    bar_h_b = 0.54

    for y, v in zip(ys_b, vals_b):
        disp = f"{v:.0f}%"
        if v > 0:
            ax_b.barh(y, v, height=bar_h_b, facecolor=c_agent, edgecolor="none", hatch="\\\\\\", zorder=2)
            ax_b.barh(y, v, height=bar_h_b, facecolor="none", edgecolor=mplstyle.INK, linewidth=0.5, zorder=5)
            ax_b.text(v + 1.8, y, disp, va="center", ha="left",
                      fontsize=6.05, fontweight="bold", color=ink_agent)
        else:
            ax_b.plot(
                0.0, y, marker="o", markersize=4.0,
                markerfacecolor="#D96B27", markeredgecolor=mplstyle.INK, markeredgewidth=0.55,
                clip_on=False, zorder=6
            )
            ax_b.text(2.8, y, disp, va="center", ha="left",
                      fontsize=6.05, fontweight="bold", color=ink_agent)

    ax_b.set_ylim(-0.56, 3.56)
    ax_b.set_xlim(0, 111)
    ax_b.set_xticks([0, 25, 50, 75, 100], ["0%", "25%", "50%", "75%", "100%"])
    ax_b.set_yticks(ys_b, t["rows_b"])
    ax_b.tick_params(axis="y", length=0, labelsize=6.05, pad=4.2)
    ax_b.tick_params(axis="x", labelsize=6.0)
    ax_b.xaxis.grid(True)
    ax_b.set_xlabel(t["x"], fontsize=6.5, labelpad=1.8)

    fig.text(0.012, 0.470, t["panels"][1], ha="left", va="bottom", fontsize=6.9, fontweight="bold")
    return fig


if __name__ == "__main__":
    for path in style.build(sys.modules[__name__]):
        print(path)
