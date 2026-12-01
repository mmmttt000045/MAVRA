"""Bound a complementary addition to an already computed feature matrix.

No test labels, SQL execution or model-service input enter this module. The caller
keeps the complete incumbent unless the checked joined candidate improves it.
"""
import hashlib
import time

from feature_selection import complementary_pool, temporal_split_masks


HEADER_ATTRIBUTE = '_mavra_source_headers_v1'
NO_VARYING_MSG = (
    'no varying complementary columns; propose a different feature signal '
    '(post-horizon outcome/event tables have zero rows on the seed entity itself before seed_time—'
    'aggregate them across peer entities via shared M:N bridge or foreign-key tables with time <= seed_time, '
    'or check non-zero variance with run_sql)'
)


def remember_headers(sql, frame, keys):
    """Keep result-description names from the query that actually produced a frame."""
    keys = tuple(keys)
    if len(keys) != 2 or any(not isinstance(k, str) or not k for k in keys) or keys[0] == keys[1]:
        raise ValueError('feature SQL needs two distinct named key columns')
    frame.attrs[HEADER_ATTRIBUTE] = {'sql_sha256': hashlib.sha256(sql.encode()).hexdigest(), 'keys': keys}


def cached_headers(sql, train, valid):
    """Names only: current-frame/seed validity is still checked by the caller."""
    expected = hashlib.sha256(sql.encode()).hexdigest()
    records = [f.attrs.get(HEADER_ATTRIBUTE) for f in (train, valid)]
    if any(not isinstance(r, dict) or r.get('sql_sha256') != expected for r in records):
        return None
    keys = records[0].get('keys')
    if (not isinstance(keys, (tuple, list)) or len(keys) != 2
            or any(not isinstance(k, str) or not k for k in keys) or keys[0] == keys[1]
            or records[1].get('keys') != keys):
        return None
    return list(keys)


def delta_pool(base_train, base_valid, importance, added_train, added_valid,
               max_new=12, max_features=100):
    if len(added_train.columns) > max_new:
        raise ValueError(f'at most {max_new} added columns are allowed')
    if max_features < 1 or max_new < 1:
        raise ValueError('feature limits must be positive')
    varying = [c for c in added_train if added_train[c].nunique(dropna=False) > 1]
    constants = [c for c in added_train if c not in varying]
    train, valid, mapping, duplicates = complementary_pool(
        base_train, base_valid, added_train, added_valid, [(c, 1.) for c in varying], max_extra=max_new)
    if not mapping:
        raise ValueError(NO_VARYING_MSG)
    available = max_features - len(mapping)
    if available < 0:
        raise ValueError('added columns exceed the final feature limit')
    ranked = list(dict.fromkeys([c for c, gain in importance if gain > 0 and c in base_train]
                                + list(base_train)))
    selected = set(ranked[:available])
    primary = [c for c in base_train if c in selected]
    names = primary + list(mapping.values())
    return train[names], valid[names], {
        'primary_columns': primary, 'added_columns': mapping, 'duplicate_columns': duplicates,
        'constant_columns': constants, 'dropped_primary': [c for c in base_train if c not in selected],
        'selection_inputs': 'training gains and complete train/validation feature values; no labels',
        'features': len(names)}


def filtered_delta_pool(base_train, base_valid, importance, added_train, added_valid,
                        ytrain, seed_times, higher, fit_model_fn, score_fn,
                        max_new=12, max_propose=24, max_features=100):
    """Filter candidate additions by out-of-time gain on train_sample before joining.

    Uses only ``train_sample`` features/labels (never validation labels) to prune
    zero-gain or out-of-time-harmful additions and to protect split-active base
    columns when approaching ``max_features``.
    """
    import numpy as np

    if len(added_train.columns) > max_propose:
        raise ValueError(f'at most {max_propose} proposed columns are allowed in one addition query (top {max_new} kept)')
    if max_features < 1 or max_new < 1:
        raise ValueError('feature limits must be positive')
    varying = [c for c in added_train if added_train[c].nunique(dropna=False) > 1]
    constants = [c for c in added_train if c not in varying]
    train, valid, mapping, duplicates = complementary_pool(
        base_train, base_valid, added_train, added_valid, [(c, 1.) for c in varying], max_extra=max_propose)
    if not mapping:
        raise ValueError(NO_VARYING_MSG)

    t0 = time.monotonic()
    split = temporal_split_masks(seed_times, ytrain, higher=higher)
    rev_map = {new: old for old, new in mapping.items()}
    added_names = list(mapping.values())
    rejected_oot = []
    if split is not None and fit_model_fn is not None and score_fn is not None:
        tr_m, ho_m = split
        model, joint_imp, fit_secs = fit_model_fn(train.iloc[tr_m], ytrain.iloc[tr_m])
        gain_of = dict(joint_imp)
        xho = train.iloc[ho_m]
        yho = ytrain.iloc[ho_m]
        pred0 = model.predict_proba(xho)[:, 1] if higher else model.predict(xho)
        u0 = float(score_fn(yho, pred0)) * (1.0 if higher else -1.0)
        scored_adds = []
        for idx, new_col in enumerate(added_names):
            g = float(gain_of.get(new_col, 0.0))
            if g <= 0.0:
                rejected_oot.append((rev_map[new_col], 'zero_split_gain'))
                continue
            rng = np.random.RandomState(42 + idx)
            drops = []
            col_vals = xho[new_col].to_numpy()
            for _ in range(2):
                xp = xho.copy()
                xp[new_col] = rng.permutation(col_vals)
                pp = model.predict_proba(xp)[:, 1] if higher else model.predict(xp)
                up = float(score_fn(yho, pp)) * (1.0 if higher else -1.0)
                drops.append(u0 - up)
            oot_gain = float(np.mean(drops))
            if oot_gain < 0.0:
                rejected_oot.append((rev_map[new_col], f'negative_oot_gain({oot_gain:.6g})'))
                continue
            scored_adds.append((oot_gain, g, new_col))
        scored_adds.sort(key=lambda x: (-x[0], -x[1]))
        kept_new = [c for _, _, c in scored_adds[:max_new]]
    elif fit_model_fn is not None:
        _, joint_imp, fit_secs = fit_model_fn(train, ytrain)
        gain_of = dict(joint_imp)
        scored_adds = [(float(gain_of.get(c, 0.0)), c) for c in added_names if float(gain_of.get(c, 0.0)) > 0.0]
        for c in added_names:
            if float(gain_of.get(c, 0.0)) <= 0.0:
                rejected_oot.append((rev_map[c], 'zero_split_gain'))
        scored_adds.sort(key=lambda x: -x[0])
        kept_new = [c for _, c in scored_adds[:max_new]]
    else:
        fit_secs = 0.0
        gain_of = dict(importance)
        kept_new = added_names[:max_new]

    if not kept_new:
        raise ValueError(
            'none of the proposed columns improved out-of-time training signal '
            f'(rejected: {rejected_oot[:6]}); propose stronger complementary features or submit without sql'
        )
    kept_mapping = {old: new for old, new in mapping.items() if new in set(kept_new)}
    kept_ordered = list(kept_mapping.values())
    available = max_features - len(kept_ordered)
    if available < 0:
        raise ValueError('added columns exceed the final feature limit')
    # Prefer retaining base columns that split positively in both joint and base fits.
    base_gain_order = [c for c, g in sorted(
        [(c, float(gain_of.get(c, 0.0))) for c in base_train],
        key=lambda x: -x[1]
    ) if g > 0.0]
    prior_order = [c for c, g in importance if g > 0 and c in base_train]
    zero_order = [c for c in base_train if float(gain_of.get(c, 0.0)) <= 0.0]
    ranked = list(dict.fromkeys(base_gain_order + prior_order + zero_order))
    selected = set(ranked[:available])
    primary = [c for c in base_train if c in selected]
    names = primary + kept_ordered
    return train[names], valid[names], {
        'primary_columns': primary,
        'added_columns': kept_mapping,
        'duplicate_columns': duplicates,
        'constant_columns': constants,
        'rejected_oot_columns': rejected_oot,
        'dropped_primary': [c for c in base_train if c not in selected],
        'filter_fit_seconds': fit_secs,
        'filter_elapsed_seconds': time.monotonic() - t0,
        'selection_inputs': 'train_sample temporal split gains and complete train/validation feature values; no validation/test labels',
        'features': len(names),
    }
