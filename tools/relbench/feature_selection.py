"""Bounded selection over already computed features, using validation labels only.

The caller supplies the benchmark's unchanged learner and scoring function.
No SQL, model-service calls, task names, test features or test labels enter this
module. The incumbent is always retained as the fallback candidate.
"""
import math
import re
import time


PREFIX_SIZES = (16, 32, 64)


def cohort_margin(incumbent_score, higher, n_valid=None, yvalid=None, cohort_aware=False):
    """Validation improvement threshold; optionally scaled to small validation cohorts."""
    if not cohort_aware:
        return 0.0005 if higher else max(abs(incumbent_score) * 0.002, 1e-8)
    if higher:
        base = 0.0005
        if n_valid is None or n_valid <= 0:
            return base
        se = 0.25 / math.sqrt(max(n_valid, 1))
        if yvalid is not None and len(yvalid) == n_valid:
            try:
                import numpy as np

                yv = np.asarray(yvalid, dtype=float)
                n1 = int(np.sum(yv > 0.5))
                n0 = int(len(yv) - n1)
                if n1 > 0 and n0 > 0:
                    a = min(max(float(incumbent_score), 0.5), 0.99)
                    q1 = a / (2.0 - a)
                    q2 = 2.0 * a * a / (1.0 + a)
                    var = (a * (1.0 - a) + (n1 - 1) * (q1 - a * a) + (n0 - 1) * (q2 - a * a)) / (n1 * n0)
                    se = math.sqrt(max(var, 0.0))
            except Exception:
                pass
        return max(base, min(0.0025, 0.15 * se))
    if n_valid is not None and n_valid < 5000:
        return max(abs(incumbent_score) * 0.005, 1e-8)
    return max(abs(incumbent_score) * 0.0015, 1e-8)


def temporal_split_masks(seed_times, y=None, higher=True, holdout_frac=0.20, min_train=100, min_holdout=30):
    """Strict out-of-time split inside train_sample (every holdout timestamp > max train timestamp)."""
    if seed_times is None:
        return None
    import numpy as np
    import pandas as pd

    n = len(seed_times)
    if n < min_train + min_holdout:
        return None
    ts = pd.to_datetime(pd.Series(seed_times).reset_index(drop=True)).to_numpy()
    unique_ts = np.sort(pd.unique(ts))
    if len(unique_ts) < 2:
        return None
    target_ho = max(min_holdout, int(round(holdout_frac * n)))
    chosen = None
    for idx in range(len(unique_ts) - 1, 0, -1):
        ho = ts >= unique_ts[idx]
        tr = ~ho
        n_ho, n_tr = int(ho.sum()), int(tr.sum())
        if n_tr < min_train:
            break
        if n_ho >= min_holdout:
            chosen = (tr, ho)
            if n_ho >= target_ho:
                break
    if chosen is None:
        return None
    tr, ho = chosen
    if higher and y is not None:
        yv = pd.Series(y).reset_index(drop=True)
        if yv.iloc[tr].nunique(dropna=True) < 2 or yv.iloc[ho].nunique(dropna=True) < 2:
            return None
    return tr, ho


def evaluate_dual_gate(base_xtr, cand_xtr, ytr, seed_times, base_val, cand_val, yva,
                       higher, fit, score, cohort_aware=True, ho_rel_tol=0.0):
    """Require cohort-calibrated validation improvement AND non-degrading temporal holdout on train_sample."""
    margin = cohort_margin(base_val, higher, len(yva) if yva is not None else None, yva, cohort_aware=cohort_aware)
    if not math.isfinite(cand_val):
        return {"accepted": False, "reason": "non_finite_val", "val_margin": margin, "fits": 0, "train_seconds": 0.0}
    clears_val = (cand_val > base_val + margin) if higher else (cand_val < base_val - margin)
    if not clears_val:
        return {"accepted": False, "reason": "below_val_margin", "val_margin": margin, "fits": 0, "train_seconds": 0.0}
    split = temporal_split_masks(seed_times, ytr, higher=higher)
    if split is None or base_xtr is None or cand_xtr is None:
        return {"accepted": True, "reason": "val_margin_only", "val_margin": margin, "fits": 0, "train_seconds": 0.0}
    tr_m, ho_m = split
    p_base, _, s1 = fit(base_xtr.iloc[tr_m], ytr.iloc[tr_m], base_xtr.iloc[ho_m])
    ho_base = float(score(ytr.iloc[ho_m], p_base))
    p_cand, _, s2 = fit(cand_xtr.iloc[tr_m], ytr.iloc[tr_m], cand_xtr.iloc[ho_m])
    ho_cand = float(score(ytr.iloc[ho_m], p_cand))
    if not (math.isfinite(ho_base) and math.isfinite(ho_cand)):
        return {"accepted": False, "reason": "non_finite_holdout", "val_margin": margin,
                "fits": 2, "train_seconds": s1 + s2}
    tol = abs(ho_base) * ho_rel_tol
    ok = (ho_cand >= ho_base - tol) if higher else (ho_cand <= ho_base + tol)
    return {"accepted": ok, "reason": "dual_gate_pass" if ok else "temporal_holdout_regression",
            "val_margin": margin, "holdout_base": ho_base, "holdout_cand": ho_cand,
            "fits": 2, "train_seconds": s1 + s2}


def select_subset(xtrain, ytrain, xvalid, yvalid, importance, incumbent_score,
                  higher, fit, score, budget_seconds=15.0, clock=time.monotonic,
                  seed_times=None, cohort_aware=False):
    if list(xtrain.columns) != list(xvalid.columns):
        raise ValueError("training and validation columns must match in order")
    if len(xtrain) != len(ytrain) or len(xvalid) != len(yvalid):
        raise ValueError("feature rows and labels must have matching lengths")
    if not xtrain.columns.is_unique:
        raise ValueError("feature column names must be unique")
    if not math.isfinite(incumbent_score):
        raise ValueError("incumbent score must be finite")
    columns = list(xtrain.columns)
    ranked = [c for c, gain in importance if gain > 0 and c in columns]
    ranked = list(dict.fromkeys(ranked))
    started = clock()
    chosen = {"columns": columns, "val": incumbent_score, "name": "unchanged"}
    trials = []
    extra_fits = 0
    extra_train_s = 0.0
    margin = cohort_margin(incumbent_score, higher, len(yvalid), yvalid, cohort_aware=cohort_aware)
    seen = {tuple(columns)}
    for size in PREFIX_SIZES:
        if clock() - started >= budget_seconds:
            break
        wanted = set(ranked[:size])
        subset = [c for c in columns if c in wanted]
        if len(subset) < 2 or tuple(subset) in seen:
            continue
        seen.add(tuple(subset))
        t0 = clock()
        prediction, imp, train_seconds = fit(xtrain[subset], ytrain, xvalid[subset])
        val = float(score(yvalid, prediction))
        trial = {"name": f"gain_{size}", "columns": subset, "val": val,
                 "seconds": clock() - t0, "train_seconds": train_seconds,
                 "importance": imp}
        if not math.isfinite(val):
            trial["rejected"] = "non-finite validation score"
        elif cohort_aware or seed_times is not None:
            gate = evaluate_dual_gate(
                xtrain[chosen["columns"]], xtrain[subset], ytrain, seed_times,
                chosen["val"], val, yvalid, higher, fit, score, cohort_aware=cohort_aware)
            extra_fits += gate["fits"]
            extra_train_s += gate["train_seconds"]
            trial["dual_gate"] = {k: v for k, v in gate.items() if k not in ("fits", "train_seconds")}
            if gate["accepted"]:
                chosen = trial
        elif (val > chosen["val"] + margin if higher else val < chosen["val"] - margin):
            chosen = trial
        trials.append(trial)
    return {"chosen": chosen, "trials": trials, "seconds": clock() - started,
            "train_seconds": sum(t["train_seconds"] for t in trials) + extra_train_s,
            "fits": len(trials) + extra_fits, "selection_split": "validation", "margin": margin}


def complementary_pool(primary_train, primary_valid, secondary_train, secondary_valid,
                       secondary_importance, max_extra=40):
    """Keep genuinely different columns of a second attempt, with stable names.

    Hashes only shortlist possible duplicates; equality on both complete matrices
    confirms them. Same-valued training columns that differ on validation stay
    distinct. No labels are read by this operation.
    """
    import pandas as pd

    if not primary_train.index.equals(secondary_train.index) or not primary_valid.index.equals(secondary_valid.index):
        raise ValueError("both attempts must use identically ordered seed rows")
    if list(primary_train) != list(primary_valid) or list(secondary_train) != list(secondary_valid):
        raise ValueError("training and validation feature columns must match")
    if not primary_train.columns.is_unique or not secondary_train.columns.is_unique:
        raise ValueError("feature names must be unique within each attempt")

    def signature(train, valid):
        return (int(pd.util.hash_pandas_object(train, index=False).sum()),
                int(pd.util.hash_pandas_object(valid, index=False).sum()))

    seen = {}
    for c in primary_train:
        seen.setdefault(signature(primary_train[c], primary_valid[c]), []).append((primary_train[c], primary_valid[c]))
    extra, mapping, duplicates = [], {}, []
    for c, gain in secondary_importance if max_extra > 0 else []:
        if gain <= 0 or c not in secondary_train or c in mapping or c in duplicates:
            continue
        xt, xv = secondary_train[c], secondary_valid[c]
        key = signature(xt, xv)
        if any(xt.equals(t) and xv.equals(v) for t, v in seen.get(key, [])):
            duplicates.append(c)
            continue
        safe = re.sub(r"[^A-Za-z0-9_]", "_", str(c))
        name = f"p2_{len(extra)}_{safe}"[:63]
        nonce = 0
        while name in primary_train.columns or name in mapping.values():
            nonce += 1
            name = f"p2_{len(extra)}_{nonce}_{safe}"[:63]
        mapping[c] = name
        extra.append(c)
        seen.setdefault(key, []).append((xt, xv))
        if len(extra) >= max_extra:
            break
    train = pd.concat([primary_train, secondary_train[extra].rename(columns=mapping)], axis=1)
    valid = pd.concat([primary_valid, secondary_valid[extra].rename(columns=mapping)], axis=1)
    return train, valid, mapping, duplicates


def select_union(xtrain, ytrain, xvalid, yvalid, primary_columns, incumbent_score,
                 higher, fit, score, max_features=100, budget_seconds=30.0, clock=time.monotonic,
                 seed_times=None, cohort_aware=False):
    """Choose a bounded union, retaining the best individual attempt as fallback.

    One joint fit ranks the combined pool; at most three further fits evaluate
    global and complementary feature subsets. The fixed learner is unchanged.
    """
    if (list(xtrain) != list(xvalid) or not xtrain.columns.is_unique
            or len(xtrain) != len(ytrain) or len(xvalid) != len(yvalid)):
        raise ValueError("feature matrices and labels must align")
    if not set(primary_columns).issubset(xtrain.columns) or len(primary_columns) > max_features:
        raise ValueError("the primary candidate must fit the feature limit")
    if not math.isfinite(incumbent_score):
        raise ValueError("incumbent score must be finite")
    base = list(primary_columns)
    incumbent = {"name": "single_attempt", "columns": base, "val": incumbent_score}
    rec = {"chosen": incumbent, "trials": [], "fits": 0, "train_seconds": 0.0}
    started = clock()
    if len(xtrain.columns) <= len(base) or budget_seconds <= 0:
        return {**rec, "seconds": clock() - started}
    split = temporal_split_masks(seed_times, ytrain, higher=higher) if seed_times is not None else None
    if split is not None:
        tr_m, _ = split
        _, importance, duration = fit(xtrain.iloc[tr_m], ytrain.iloc[tr_m], xvalid.iloc[:1])
    else:
        _, importance, duration = fit(xtrain, ytrain, xvalid.iloc[:1])
    rec["fits"] += 1
    rec["train_seconds"] += duration
    ranked = list(dict.fromkeys(c for c, gain in importance if gain > 0 and c in xtrain))
    extra = [c for c in ranked if c not in base]
    own = [c for c in ranked if c in base]
    added = min(16, len(extra), max(0, max_features - 1))
    complementary = own[:max_features - added] + extra[:added]
    specifications = [("joint_top100", ranked[:max_features]),
                      ("joint_top64", ranked[:min(64, max_features)]),
                      ("complementary", complementary)]
    margin = cohort_margin(incumbent_score, higher, len(yvalid), yvalid, cohort_aware=cohort_aware)
    seen = {tuple(base)}
    for name, proposed in specifications:
        if clock() - started >= budget_seconds:
            break
        wanted = set(proposed)
        columns = [c for c in xtrain if c in wanted]
        if len(columns) < 2 or tuple(columns) in seen:
            continue
        seen.add(tuple(columns))
        ts = clock()
        prediction, imp, duration = fit(xtrain[columns], ytrain, xvalid[columns])
        val = float(score(yvalid, prediction))
        rec["fits"] += 1
        rec["train_seconds"] += duration
        trial = {"name": name, "columns": columns, "val": val, "importance": imp,
                 "train_seconds": duration, "seconds": clock() - ts}
        if math.isfinite(val) and (cohort_aware or seed_times is not None):
            gate = evaluate_dual_gate(
                xtrain[rec["chosen"]["columns"]], xtrain[columns], ytrain, seed_times,
                rec["chosen"]["val"], val, yvalid, higher, fit, score, cohort_aware=cohort_aware)
            rec["fits"] += gate["fits"]
            rec["train_seconds"] += gate["train_seconds"]
            trial["dual_gate"] = {k: v for k, v in gate.items() if k not in ("fits", "train_seconds")}
            if gate["accepted"]:
                rec["chosen"] = trial
        elif math.isfinite(val) and (val > rec["chosen"]["val"] + margin if higher else val < rec["chosen"]["val"] - margin):
            rec["chosen"] = trial
        rec["trials"].append(trial)
    return {**rec, "seconds": clock() - started, "margin": margin, "selection_split": "validation"}
