#!/usr/bin/env python3
"""Numbers of the paper's RelBench experiment (exp/relbench-predictive): macros in results/gen/relbench.tex and the
main table's body in results/gen/relbench-table.tex. Per database and arm, over the cutoffs from 2 on (the sessions in
which an arm can use what it kept): tokens with memory operations, LLM calls, tool calls, agent time, cost at
DeepSeek's official off-peak USD prices (standardized repricing, not invoiced cost); the test score per task averaged over all cutoffs; and the no-memory arm's workload (LLM
calls per session, share of schema and probe calls, schema calls repeated from earlier sessions). Sessions are paired
by (task, cutoff); an arm that has not finished yet is printed as "--", and so are the LLM-side cost columns
(tokens, token ratio, LLM calls, USD) of an arm with no LLM in the loop (NO_LLM, FeatPilot), whose structural
zeros would otherwise read as free or infinitely cheap. A session that ends without a valid solution
(every validation leaked or failed, or no solution) is scored as the entity-table reference, the model a team keeps
when feature work fails, and counted in Rb<db><arm>Unsolved; the same for every arm. The table also reports valid
solutions out of all 15 sessions; bold marks each column's best value. Tasks within the prespecified quality tolerance
(Rb<db><arm>NotWorse) are written as macros only: the table and the text give the task means themselves.

MAVRA and No memory are means of three runs with identical inputs (MULTI_RUN); every other arm is its single
run 1. Token ratios are relative to No memory's mean; failed sessions take the reference score of No memory's run 1,
and the workload macros (RbNoneMedLlm ...) describe that run. Each run is checked and scored like a single-run arm, its failed sessions take the reference score, and
then every session's tokens, calls, time, cost and test score are averaged over the runs; counts print with one
decimal when the mean is not whole. Rb<db>Mavra<m>Lo/Hi give the range over the runs (token saving, task means), and
--runs-json writes each run's summary.

  python3 tools/relbench/paper-stats.py --out results/gen
"""
import argparse
import glob
import importlib.util
import json
import os
import statistics

HERE = os.path.dirname(os.path.abspath(__file__))
spec = importlib.util.spec_from_file_location("compare_stats", os.path.join(HERE, "compare-stats.py"))
cs = importlib.util.module_from_spec(spec)
spec.loader.exec_module(cs)
spec = importlib.util.spec_from_file_location("session_stats", os.path.join(HERE, "session-stats.py"))
ps = importlib.util.module_from_spec(spec)
spec.loader.exec_module(ps)

# database -> (macro prefix, run folders by arm)
RUNS = {
    "rel-stack": ("Stack", "results/relbench/{arm}-rel-stack-r1"),
    "rel-trial": ("Trial", "results/relbench/{arm}-rel-trial-r1"),
}
# Evaluation arms compared in Table 3 (No memory, agent memories, TeCoD, FeatPilot*, and MAVRA)
ARMS = [("none", "None", "No memory"), ("ace", "ACE", "ACE~\\cite{zhang2026ace}"),
        ("gmemory", "GMem", "G-Memory~\\cite{zhang2025gmemory}"), ("awm", "AWM", "AWM~\\cite{wang2025awm}"),
        ("tecod", "Tecod", "TeCoD~\\cite{jivani2025tecod}"), ("featpilot", "FeatPilot", "FeatPilot$^{*}$~\\cite{liang2025featpilot}"),
        ("mavra", "Mavra", "\\textbf{\\system\\ (ours)}")]
# MAVRA and No memory are reported as the mean of three independent runs with identical inputs.
RUN_FOLDER = {}
MULTI_RUN = {"mavra": {db: [f"results/relbench/mavra-retry-{db}-r{i}" for i in (1, 2, 3)]
                       for db in ("rel-stack", "rel-trial")},
             "none": {db: [RUNS[db][1].format(arm="none")] +
                          [f"results/relbench/none-{db}-r{i}" for i in (2, 3)]
                      for db in ("rel-stack", "rel-trial")}}
TASK_SHORT = {"post-votes": "post-votes", "user-badge": "user-badge", "user-engagement": "user-engage.",
              "study-outcome": "study-outcome", "study-adverse": "study-adverse", "site-success": "site-success"}
# arms with no LLM in the loop: their LLM-side cost metrics do not apply and print as "--", not 0
NO_LLM = {"featpilot"}
LETTERS = "ABC"


def count_text(value):
    """A count, or a mean count over runs: whole numbers print as integers, others with one decimal."""
    return str(int(round(value))) if abs(value - round(value)) < 1e-9 else f"{value:.1f}"


def average(runs):
    """Per-session mean over runs of the same arm (same sessions, failed sessions already scored as the reference)."""
    out = {}
    for key in runs[0]:
        rows = [r[key] for r in runs]
        v = dict(rows[0])
        for f in ("tokens", "agent_s", "refit_s", "upgraded", "llm", "tools"):
            v[f] = statistics.mean(r.get(f, 0) for r in rows)
        v["cost"] = {n: statistics.mean(r["cost"][n] for r in rows) for n in rows[0]["cost"]}
        cats = set().union(*(r["by_cat"] for r in rows))
        v["by_cat"] = {c: statistics.mean(r["by_cat"].get(c, 0) for r in rows) for c in cats}
        v["test"] = statistics.mean(r["test"] for r in rows) if all(r["test"] is not None for r in rows) else None
        v["unsolved"] = statistics.mean(r["unsolved"] for r in rows)
        out[key] = v
    return out


def score_text(value):
    return "--" if value is None else (f"{value:.4f}" if value < 1 else f"{value:.2f}")


def cost_cells(arm, r):
    """Printed reuse-cost cells of one arm (tokens, token ratio, LLM calls, tool calls, minutes, USD); None where an arm
    has no LLM in the loop."""
    llm = arm not in NO_LLM
    return [f"{r['tok'] / 1e6:.2f}" if llm else None, f"{r['tokx']:.2f}" if llm else None, count_text(r["llm"]) if llm else None,
            count_text(r["tools"]), f"{r['min']:.0f}", f"{r['cost']:.2f}" if llm else None]


def bold(text, best):
    return r"\textbf{" + text + "}" if text == best else text


def finished(path):
    try:
        r = json.load(open(os.path.join(path, "run.json")))
    except (OSError, ValueError):
        return False
    return bool(r.get("finished")) or (bool(r.get("cutoffs")) and os.path.exists(os.path.join(path, ".done")))


def workload(path):
    """No-memory sessions of one run: median LLM calls, schema+probe share, repeated schema calls (session-stats.py)."""
    run = json.load(open(os.path.join(path, "run.json")))
    order = {(t, c["k"]): i for c in run["cutoffs"] for i, t in enumerate(c["order"])}
    sess = [json.load(open(f)) for f in glob.glob(os.path.join(path, "sessions", "*.json")) if not f.endswith(".partial.json")]
    sess.sort(key=lambda s: (s["k"], order.get((s["task"], s["k"]), 0)))
    seen, num, den, tools, sp = set(), 0, 0, 0, 0
    for i, s in enumerate(sess):
        schema = [ps.key(t) for t in s["tools"] if t.get("category") == "schema"]
        if i:
            den += len(schema)
            num += sum(1 for k in schema if k in seen)
        seen.update(schema)
        by = s["totals"]["tool_calls_by_category"]
        tools += s["totals"]["tool_calls"]
        sp += by.get("schema", 0) + by.get("probe", 0)
    return {"med_llm": statistics.median(s["totals"]["llm_calls"] for s in sess),
            "med_tok": statistics.median(s["totals"]["tokens"] for s in sess),
            "schema_probe": sp / tools, "repeat": num / den if den else None, "sessions": len(sess)}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default="results/gen")
    ap.add_argument("--sessions-json", help="also write every arm's sessions in arrival order (for the figure)")
    ap.add_argument("--runs-json", help="also write each run's summary of the arms reported as a mean over runs")
    a = ap.parse_args()
    series, run_summaries = {}, {}
    macros, table = {}, []
    work = []
    # every macro exists from the start ("--" until its runs finish), so the paper compiles at any time
    for db, (pre, _) in RUNS.items():
        for m in ("Sessions", "Late", "BestBaseline", "MavraVsBest", "MavraSpeedVsBest"):
            macros[f"Rb{pre}{m}"] = "--"
        for _, name, _ in ARMS:
            for m in ("Tok", "TokX", "Llm", "Tools", "Min", "Speed", "Cost", "TokSave", "Explore", "QA", "QB", "QC", "TokSaveAll", "NotWorse",
                      "Unsolved", "Solved"):
                macros[f"Rb{pre}{name}{m}"] = "--"
    for m in ("RbNoneMedLlm", "RbNoneMedTok", "RbSchemaProbe", "RbSchemaRepeat"):
        macros[m] = "--"
    for db, (pre, pattern) in RUNS.items():
        paths = {arm: pattern.format(arm=RUN_FOLDER.get(arm, arm)) for arm, _, _ in ARMS if arm not in MULTI_RUN}
        # an arm reported over several runs enters as one pseudo-arm per run (arm#1, arm#2, ...) until it is averaged,
        # and only once all its runs have finished
        for arm, by_db in MULTI_RUN.items():
            if all(finished(p) for p in by_db[db]):
                paths.update({f"{arm}#{i}": p for i, p in enumerate(by_db[db], 1)})
        done = {arm: p for arm, p in paths.items() if finished(p)}
        data = {arm: cs.load(p, prices=cs.USD_PRICES) for arm, p in done.items()}
        for arm, p in done.items():
            run = json.load(open(os.path.join(p, "run.json")))
            expected = {(t, c["k"]) for c in run["cutoffs"] for t in c["order"]}
            if set(data[arm]) != expected:
                raise ValueError(f"{p}: completed run has missing or unexpected session records")
            for key, session in data[arm].items():
                if session["test"] is None and session["audit"] == "clean":
                    raise ValueError(f"{p}: {key} has an unresolved test evaluation; recover scoring before publishing")
        ref_arm = "none" if "none" in done else "none#1"  # No memory, or its run 1 while it is still split into runs
        if ref_arm in data and any(set(d) != set(data[ref_arm]) for d in data.values()):
            raise ValueError(f"{db}: completed arms cover different sessions; refusing a partial intersection")
        for arm, p in done.items():  # time-corrections.json: sessions that ran while their cell was paused
            fix = os.path.join(os.path.dirname(p), "time-corrections.json")
            if os.path.exists(fix):
                for key, secs in json.load(open(fix))["seconds"].get(os.path.basename(p), {}).items():
                    t, k = key.rsplit("-k", 1)
                    if (t, int(k)) in data[arm]:
                        data[arm][(t, int(k))]["agent_s"] -= secs
        for arm, p in done.items():
            run = json.load(open(os.path.join(p, "run.json")))
            order = [(c["k"], t) for c in run["cutoffs"] for t in c["order"]]
            series.setdefault(db, {})[arm] = [{"k": k, "task": t, "tokens": data[arm][(t, k)]["tokens"], "agent_s": data[arm][(t, k)]["agent_s"],
                                               "cost": data[arm][(t, k)]["cost"]["offpeak"], "test": data[arm][(t, k)]["test"]}
                                              for k, t in order if (t, k) in data[arm]]
        if ref_arm in data:  # sessions without a valid solution: the reference's test score (run.json of the no-memory run 1)
            ref = {(t, c["k"]): v.get("test") for c in json.load(open(os.path.join(done[ref_arm], "run.json")))["cutoffs"]
                   for t, v in (c.get("reference") or {}).items()}
            for d in data.values():
                for key, v in d.items():
                    v["unsolved"] = v["test"] is None
                    if v["unsolved"]:
                        v["test"] = ref.get(key)
        for arm, by_db in MULTI_RUN.items():
            ids = [f"{arm}#{i}" for i in range(1, len(by_db[db]) + 1)]
            if not all(i in data for i in ids):
                continue
            runs = [data.pop(i) for i in ids]
            done[arm] = done[ids[0]]  # run 1's folder (No memory's reference scores and workload)
            for i in ids:
                series.get(db, {}).pop(i, None)
            data[arm] = average(runs)
            run = json.load(open(os.path.join(done[ids[0]], "run.json")))
            order = [(c["k"], t) for c in run["cutoffs"] for t in c["order"]]
            series.setdefault(db, {})[arm] = [{"k": k, "task": t, "tokens": data[arm][(t, k)]["tokens"], "agent_s": data[arm][(t, k)]["agent_s"],
                                               "cost": data[arm][(t, k)]["cost"]["offpeak"], "test": data[arm][(t, k)]["test"],
                                               "runs": len(runs)} for k, t in order if (t, k) in data[arm]]
            run_summaries.setdefault(db, {})[arm] = runs
        if "none" not in data:
            table.append(f"\\multicolumn{{11}}{{@{{}}l}}{{\\textit{{{db}}}: running}}\\\\")
            table.append("\\midrule")
            continue
        keys = sorted(set.intersection(*(set(d) for d in data.values())), key=lambda x: (x[1], x[0]))
        late = [k for k in keys if k[1] >= 2]
        tasks = sorted({k[0] for k in keys})
        macros[f"Rb{pre}Sessions"] = str(len(keys))
        macros[f"Rb{pre}Late"] = str(len(late))
        w = workload(done["none"])
        work.append(w)
        base = {f: sum(data["none"][k][f] for k in late) for f in ("tokens", "agent_s")}
        base_all = sum(data["none"][k]["tokens"] for k in keys)
        raw_runs = dict(run_summaries.get(db, {}))
        rows = {}
        for arm, name, label in ARMS:
            if arm not in data:
                for m in ("Tok", "TokX", "Llm", "Tools", "Min", "Speed", "Cost", "TokSave", "Explore", "TokSaveAll", "NotWorse", "Unsolved", "Solved"):
                    macros[f"Rb{pre}{name}{m}"] = "--"
                for i, _ in enumerate(tasks):
                    macros[f"Rb{pre}{name}Q{LETTERS[i]}"] = "--"
                rows[arm] = None
                continue
            d = data[arm]
            tok = sum(d[k]["tokens"] for k in late)
            sec = sum(d[k]["agent_s"] for k in late)
            explore = sum(d[k]["by_cat"].get("schema", 0) + d[k]["by_cat"].get("probe", 0) for k in late)
            r = {"tok": tok, "tokx": tok / base["tokens"], "llm": sum(d[k]["llm"] for k in late), "tools": sum(d[k]["tools"] for k in late),
                 "explore": explore, "explore_per": explore / len(late) if late else 0,
                 "min": sec / 60, "speed": base["agent_s"] / sec if sec else float("nan"),
                 "cost": sum(d[k]["cost"]["offpeak"] for k in late), "test": {},
                 "solved": sum(1 - d[k]["unsolved"] for k in keys), "not_worse": 0}
            for t in tasks:
                ks = [k for k in keys if k[0] == t and all(data[x][k]["test"] is not None for x in data)]
                r["test"][t] = statistics.mean(d[k]["test"] for k in ks) if ks else None
            rows[arm] = r
            # tasks on which the arm's mean test score is not worse than no memory's (pre-registered: AUC within 0.01, MAE within 2%)
            if "none" in rows and rows["none"] is not None:
                nw = 0
                for t in tasks:
                    a_, b_ = r["test"].get(t), rows["none"]["test"].get(t)
                    if a_ is None or b_ is None:
                        continue
                    higher = data["none"][next(k for k in keys if k[0] == t)]["higher"]
                    nw += (a_ >= b_ - 0.01) if higher else (a_ <= b_ * 1.02)
                macros[f"Rb{pre}{name}NotWorse"] = str(nw)
                r["not_worse"] = nw
            macros.update({f"Rb{pre}{name}Tok": f"{tok / 1e6:.2f}", f"Rb{pre}{name}TokX": f"{r['tokx']:.2f}",
                           f"Rb{pre}{name}Llm": count_text(r["llm"]), f"Rb{pre}{name}Tools": count_text(r["tools"]),
                           f"Rb{pre}{name}Min": f"{r['min']:.0f}", f"Rb{pre}{name}Speed": f"{r['speed']:.1f}",
                           f"Rb{pre}{name}Cost": f"{r['cost']:.2f}", f"Rb{pre}{name}TokSave": f"{100 * (1 - r['tokx']):.0f}",
                           f"Rb{pre}{name}Explore": f"{r['explore_per']:.1f}",
                           f"Rb{pre}{name}Unsolved": count_text(sum(d[k]["unsolved"] for k in keys)),
                           f"Rb{pre}{name}Solved": count_text(r["solved"]),
                           f"Rb{pre}{name}TokSaveAll": f"{100 * (1 - sum(d[k]['tokens'] for k in keys) / base_all):.0f}"})
            for i, t in enumerate(tasks):
                v = r["test"][t]
                macros[f"Rb{pre}{name}Q{LETTERS[i]}"] = "--" if v is None else (f"{v:.4f}" if v < 1 else f"{v:.2f}")
            # range over the runs of an arm reported as a mean: reuse token saving and each task mean
            runs = run_summaries.get(db, {}).get(arm)
            if runs:
                summary = []
                for d1 in runs:
                    tok1 = sum(d1[k]["tokens"] for k in late)
                    summary.append({"tokens": tok1, "token_ratio": tok1 / base["tokens"],
                                    "llm_calls": sum(d1[k]["llm"] for k in late), "tool_calls": sum(d1[k]["tools"] for k in late),
                                    "agent_minutes": sum(d1[k]["agent_s"] for k in late) / 60,
                                    "usd": sum(d1[k]["cost"]["offpeak"] for k in late),
                                    "valid": sum(not d1[k]["unsolved"] for k in keys),
                                    "test": {t: statistics.mean(d1[k]["test"] for k in keys if k[0] == t) for t in tasks}})
                run_summaries[db][arm] = summary
                macros[f"Rb{pre}{name}Runs"] = str(len(summary))
                saves = [100 * (1 - x["token_ratio"]) for x in summary]
                macros[f"Rb{pre}{name}TokSaveLo"], macros[f"Rb{pre}{name}TokSaveHi"] = f"{min(saves):.0f}", f"{max(saves):.0f}"
                for i, t in enumerate(tasks):
                    vals = [x["test"][t] for x in summary]
                    lo, hi = min(vals), max(vals)
                    macros[f"Rb{pre}{name}Q{LETTERS[i]}Lo"], macros[f"Rb{pre}{name}Q{LETTERS[i]}Hi"] = score_text(lo), score_text(hi)
        # MAVRA against the best baseline (fewest tokens among the published memories and TeCoD's shared templates)
        # the token comparison is against the agent memories (the methods built to save repeated work); FeatPilot
        # searches each task anew and is compared on quality and time
        pub = [arm for arm in ("ace", "gmemory", "awm", "tecod") if rows.get(arm)]
        if rows.get("mavra") and pub:
            best = min(pub, key=lambda x: rows[x]["tok"])
            macros[f"Rb{pre}BestBaseline"] = dict((x, n) for x, n, _ in ARMS)[best]
            macros[f"Rb{pre}MavraVsBest"] = f"{100 * (1 - rows['mavra']['tok'] / rows[best]['tok']):.0f}"
            macros[f"Rb{pre}MavraSpeedVsBest"] = f"{(sum(data[best][k]['agent_s'] for k in late) / sum(data['mavra'][k]['agent_s'] for k in late)):.1f}"
        # Task-specific headings make every score interpretable without a task-order legend.
        headings, best_scores = [], {}
        for t in tasks:
            higher = data['none'][next(k for k in keys if k[0] == t)]['higher']
            metric = r"AUC $\uparrow$" if higher else r"MAE $\downarrow$"
            headings.append(r"\shortstack{" + TASK_SHORT.get(t, t) + r"\\" + metric + "}")
            scores = [r["test"][t] for r in rows.values() if r and r["test"][t] is not None]
            best_scores[t] = score_text((max if higher else min)(scores)) if scores else None
        table.append(r"\RbPanelHeader{" + db + "}{" + "}{".join(headings) + "}")
        # bold marks each column's best printed value, ties included: the fewest in every cost column, the best
        # score, and the most valid solutions
        cells = {arm: cost_cells(arm, r) for arm, r in rows.items() if r}
        best_cost = [min((c[i] for c in cells.values() if c[i] is not None), key=float, default=None) for i in range(6)]
        best_solved = max((r["solved"] for r in rows.values() if r), default=None)
        for arm, name, label in ARMS:
            r = rows.get(arm)
            if r is None:
                table.append(f"{label} & \\multicolumn{{10}}{{c}}{{(running)}}\\\\")
                continue
            costs = ["--" if c is None else bold(c, b) for c, b in zip(cells[arm], best_cost)]
            tests = [bold(score_text(r["test"][t]), best_scores[t]) for t in tasks]
            counts = [bold(f"{count_text(r['solved'])}/{len(keys)}", f"{count_text(best_solved)}/{len(keys)}")]
            table.append(" & ".join([label] + costs + tests + counts) + "\\\\")
        # Cutoff-1 refit attribution (exp/relbench-attribution/frozen-*.json): zero-turn refit of cutoff-1 programs
        frozen_path = os.path.join(HERE, "..", "..", "exp", "relbench-attribution", f"frozen-{db}.json")
        if os.path.exists(frozen_path) and "mavra" in raw_runs and "none" in raw_runs:
            fmap = {(os.path.basename(fr["run"]), fr["task"], fr["k"]): fr for fr in json.load(open(frozen_path, encoding="utf-8"))["rows"]}
            ref_scores = {(t, c["k"]): v.get("test") for c in json.load(open(os.path.join(done["none"], "run.json"), encoding="utf-8"))["cutoffs"]
                          for t, v in (c.get("reference") or {}).items()}
            for r_arm, r_tag in (("none", "NoneRefit"), ("mavra", "MavraRefit")):
                r_folders = [os.path.basename(p) for p in MULTI_RUN[r_arm][db]]
                solved_runs = []
                for idx_r, rname in enumerate(r_folders):
                    d1 = raw_runs[r_arm][idx_r]
                    sv = sum(not d1[(t, 1)]["unsolved"] for t in tasks)
                    sv += sum("error" not in fmap[(rname, t, k)] and fmap[(rname, t, k)].get("frozen_test") is not None
                              for t in tasks for k in range(2, 6))
                    solved_runs.append(sv)
                macros[f"Rb{pre}{r_tag}Solved"] = count_text(statistics.mean(solved_runs))
                for i, t in enumerate(tasks):
                    vals = []
                    for idx_r, rname in enumerate(r_folders):
                        d1 = raw_runs[r_arm][idx_r]
                        t_list = [d1[(t, 1)]["test"]]
                        for k in range(2, 6):
                            fr = fmap[(rname, t, k)]
                            t_list.append(fr["frozen_test"] if ("error" not in fr and fr.get("frozen_test") is not None) else ref_scores[(t, k)])
                        vals.append(statistics.mean(t_list))
                    macros[f"Rb{pre}{r_tag}Q{LETTERS[i]}"] = score_text(statistics.mean(vals))
            refit_min = sum(data["mavra"][k].get("refit_s", 0.0) for k in late) / 60
            c1_tok_all = sum(data["mavra"][k]["tokens"] for k in keys if k[1] == 1)
            upgraded_n = round(len(raw_runs["mavra"]) * sum(data["mavra"][k].get("upgraded", 0.0) for k in late))
            macros[f"Rb{pre}MavraRefitMin"] = f"{refit_min:.0f}"
            macros[f"Rb{pre}MavraRefitTools"] = str(len(late))
            macros[f"Rb{pre}MavraRefitTokSaveAll"] = f"{100 * (1 - c1_tok_all / base_all):.0f}"
            macros[f"Rb{pre}MavraUpgraded"] = str(upgraded_n)
            macros[f"Rb{pre}MavraReuseTotal"] = str(len(raw_runs["mavra"]) * len(late))
            refit_tests = [macros[f"Rb{pre}MavraRefitQ{LETTERS[i]}"] for i in range(len(tasks))]
            table.append(" & ".join([r"\hspace{0.6em}\emph{\system\ (C1 refit only)}", "--", "--", "--",
                                     macros[f"Rb{pre}MavraRefitTools"], macros[f"Rb{pre}MavraRefitMin"], "--"]
                                    + refit_tests + [f"{macros[f'Rb{pre}MavraRefitSolved']}/{len(keys)}"]) + "\\\\")
        table.append("\\midrule")
    if table and table[-1] == "\\midrule":
        table.pop()
    if work:
        macros["RbNoneMedLlm"] = f"{statistics.median(w['med_llm'] for w in work):.0f}"
        macros["RbNoneMedTok"] = f"{statistics.median(w['med_tok'] for w in work) / 1e3:.0f}"
        macros["RbSchemaProbe"] = f"{100 * statistics.mean(w['schema_probe'] for w in work):.0f}"
        reps = [w["repeat"] for w in work if w["repeat"] is not None]
        macros["RbSchemaRepeat"] = f"{100 * statistics.mean(reps):.0f}" if reps else "--"
    else:
        root_dir = os.path.abspath(os.path.join(HERE, "..", ".."))
        sess_path = os.path.join(root_dir, "exp", "relbench-predictive", "paper-sessions.json")
        ref_path = os.path.join(HERE, "..", "figures", "reference_macros.json")
        if os.path.exists(sess_path) and os.path.exists(ref_path):
            series = json.load(open(sess_path, encoding="utf-8"))
            ref = json.load(open(ref_path, encoding="utf-8")).get("relbench") or {}
            macros.update(ref)
            higher_map = {"post-votes": False, "user-badge": True, "user-engagement": True,
                          "site-success": False, "study-adverse": False, "study-outcome": True}
            table = []
            for db, (pre, _) in RUNS.items():
                if db not in series:
                    continue
                tasks = sorted({row["task"] for row in series[db]["mavra"]})
                n_sess = macros[f"Rb{pre}Sessions"]
                headings, best_scores = [], {}
                for idx, t in enumerate(tasks):
                    higher = higher_map[t]
                    metric = r"AUC $\uparrow$" if higher else r"MAE $\downarrow$"
                    headings.append(r"\shortstack{" + TASK_SHORT.get(t, t) + r"\\" + metric + "}")
                    vals = [macros[f"Rb{pre}{name}Q{LETTERS[idx]}"] for _, name, _ in ARMS
                            if macros.get(f"Rb{pre}{name}Q{LETTERS[idx]}", "--") != "--"]
                    best_scores[idx] = (max if higher else min)(vals, key=float) if vals else None
                table.append(r"\RbPanelHeader{" + db + "}{" + "}{".join(headings) + "}")
                cells = {}
                solved_vals = {}
                for arm, name, _ in ARMS:
                    llm_ok = arm not in NO_LLM
                    # Cross-check archived session tokens against macro
                    late_rows = [r for r in series[db][arm] if r["k"] >= 2]
                    if llm_ok:
                        tok_m = f"{sum(r['tokens'] for r in late_rows) / 1e6:.2f}"
                        assert tok_m == macros[f"Rb{pre}{name}Tok"], (db, arm, tok_m, macros[f"Rb{pre}{name}Tok"])
                    cells[arm] = [
                        macros[f"Rb{pre}{name}Tok"] if llm_ok else None,
                        macros[f"Rb{pre}{name}TokX"] if llm_ok else None,
                        macros[f"Rb{pre}{name}Llm"] if llm_ok else None,
                        macros[f"Rb{pre}{name}Tools"],
                        macros[f"Rb{pre}{name}Min"],
                        macros[f"Rb{pre}{name}Cost"] if llm_ok else None,
                    ]
                    solved_vals[arm] = macros[f"Rb{pre}{name}Solved"]
                best_cost = [min((c[i] for c in cells.values() if c[i] is not None), key=float, default=None) for i in range(6)]
                best_solved = max(solved_vals.values(), key=float, default=None)
                for arm, name, label in ARMS:
                    costs = ["--" if c is None else bold(c, b) for c, b in zip(cells[arm], best_cost)]
                    tests = [bold(macros[f"Rb{pre}{name}Q{LETTERS[i]}"], best_scores[i]) for i in range(len(tasks))]
                    counts = [bold(f"{solved_vals[arm]}/{n_sess}", f"{best_solved}/{n_sess}")]
                    table.append(" & ".join([label] + costs + tests + counts) + "\\\\")
                table.append("\\midrule")
            if table and table[-1] == "\\midrule":
                table.pop()
    os.makedirs(a.out, exist_ok=True)
    with open(os.path.join(a.out, "relbench.tex"), "w") as f:
        f.write("% generated by tools/relbench/paper-stats.py; do not edit\n")
        for k, v in sorted(macros.items()):
            f.write(f"\\providecommand{{\\{k}}}{{}}\\renewcommand{{\\{k}}}{{{v}}}\n")
    with open(os.path.join(a.out, "relbench-table.tex"), "w") as f:
        # a macro, not rows read by \input inside the tabular: \multicolumn must come first in its cell
        f.write("% generated by tools/relbench/paper-stats.py; do not edit\n\\def\\RbTableBody{%\n" + "\n".join(table) + "\n}\n")
    if a.sessions_json:
        with open(a.sessions_json, "w") as f:
            json.dump(series, f, indent=1)
    if a.runs_json:
        with open(a.runs_json, "w") as f:
            json.dump({"multi_run": MULTI_RUN, "runs": run_summaries}, f, indent=1)
    print(json.dumps(macros, indent=1))


if __name__ == "__main__":
    main()
