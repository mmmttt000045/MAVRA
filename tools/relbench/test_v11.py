"""Unit tests for Stage 1 mavra-v11 modules and harness guardrails."""
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np
import pandas as pd

import harness
from delta_features import NO_VARYING_MSG, filtered_delta_pool
from feature_selection import (
    cohort_margin,
    evaluate_dual_gate,
    select_subset,
    temporal_split_masks,
)
from typed_attributes import compile_view, filter_typed_columns, project_columns


class TypedAttributesStage1Tests(unittest.TestCase):
    def test_legacy_compile_view_is_unchanged(self):
        cols = [
            ("Id", "numeric"),
            ("AccountId", "numeric"),
            ("Reputation", "numeric"),
            ("DisplayName", "string"),
            ("CreationDate", "date"),
        ]
        sql, names = compile_view("users", "id", "userid", "creationdate", [], cols, expanded=True, clean_typed=False)
        self.assertIn("num_accountid", names)
        self.assertIn("cat_displayname", names)
        self.assertIn("len_displayname", names)
        self.assertIn("num_reputation", names)
        self.assertIn("age_creationdate", names)
        self.assertNotIn("has_displayname", names)
        self.assertIn("e.\"creationdate\" <= s.seed_time", sql)

    def test_clean_typed_excludes_surrogate_ids_and_high_card_hashes(self):
        cols = [
            ("id", "numeric"),
            ("accountid", "numeric"),
            ("external_id", "numeric"),
            ("row_uuid", "string"),
            ("reputation", "numeric"),
            ("displayname", "string"),
            ("brief_title", "string"),
            ("zip", "string"),
            ("overall_status", "string"),
            ("creationdate", "date"),
        ]
        sql, names = compile_view("studies", "id", "nct_id", "creationdate", [], cols, expanded=True, clean_typed=True)
        self.assertNotIn("num_accountid", names)
        self.assertNotIn("num_external_id", names)
        self.assertNotIn("has_row_uuid", names)
        self.assertNotIn("cat_displayname", names)
        self.assertNotIn("cat_brief_title", names)
        self.assertNotIn("cat_zip", names)
        self.assertIn("num_reputation", names)
        self.assertIn("has_displayname", names)
        self.assertIn("len_displayname", names)
        self.assertIn("has_brief_title", names)
        self.assertIn("len_brief_title", names)
        self.assertIn("has_overall_status", names)
        self.assertIn("len_overall_status", names)
        self.assertIn("cat_overall_status", names)
        self.assertIn("char_length(e.\"overall_status\"::text) > 32", sql)

    def test_filter_typed_columns_uses_training_values_only(self):
        xtr = pd.DataFrame({
            "num_reputation": np.arange(100, dtype=float),
            "len_title": np.arange(100, dtype=float) * 2.0,
            "has_title": np.ones(100, dtype=float),  # constant
            "cat_status": np.array([1.0, 2.0, 3.0, 4.0] * 25),  # 4 distinct <= 64
            "cat_code": np.arange(100, dtype=float),  # 100 distinct > 64
        })
        kept, dropped = filter_typed_columns(xtr, max_cat_distinct=64)
        self.assertEqual(kept, ["num_reputation", "len_title", "cat_status"])
        self.assertEqual(dict(dropped)["has_title"], "constant_on_train")
        self.assertEqual(dict(dropped)["cat_code"], "high_cardinality_hash")
        proj = project_columns("SELECT s.id, s.seed_time, 1.0 AS a FROM {seeds} s", "id", [])
        self.assertIn("0.0::double precision AS constant", proj)


class DualGateSelectionTests(unittest.TestCase):
    def test_temporal_split_masks_is_strictly_out_of_time(self):
        ts = pd.to_datetime(["2020-01-01"] * 80 + ["2020-02-01"] * 80 + ["2020-03-01"] * 50)
        y = pd.Series(([0, 1] * 105)[:210])
        split = temporal_split_masks(ts, y, higher=True)
        self.assertIsNotNone(split)
        tr_m, ho_m = split
        self.assertGreater(ts[ho_m].min(), ts[tr_m].max())
        self.assertGreaterEqual(int(tr_m.sum()), 100)
        self.assertGreaterEqual(int(ho_m.sum()), 30)

    def test_cohort_margin_scales_for_small_cohorts(self):
        yv_small = np.array([0] * 200 + [1] * 80)
        yv_large = np.array([0] * 15000 + [1] * 5000)
        m_small = cohort_margin(0.70, True, len(yv_small), yv_small, cohort_aware=True)
        m_large = cohort_margin(0.70, True, len(yv_large), yv_large, cohort_aware=True)
        m_high_auc = cohort_margin(0.90, True, len(yv_large), yv_large, cohort_aware=True)
        self.assertGreater(m_small, 0.0020)
        self.assertLess(m_large, 0.0010)
        self.assertEqual(m_high_auc, 0.0005)
        mae_small = cohort_margin(0.40, False, 300, None, cohort_aware=True)
        mae_large = cohort_margin(0.40, False, 10000, None, cohort_aware=True)
        self.assertAlmostEqual(mae_small, 0.002)
        self.assertAlmostEqual(mae_large, 0.0006)

    def test_dual_gate_blocks_temporal_holdout_regression_and_accepts_true_gain(self):
        ts = pd.to_datetime(["2020-01-01"] * 90 + ["2020-02-01"] * 90 + ["2020-03-01"] * 60)
        ytr = pd.Series(([0, 1] * 120))
        yva = pd.Series(([0, 1] * 150))
        base_xtr = pd.DataFrame({"signal": ytr.astype(float)})
        overfit_xtr = pd.DataFrame({"signal": ytr.astype(float), "bad": np.ones(len(ytr))})
        good_xtr = pd.DataFrame({"signal": ytr.astype(float), "good": np.ones(len(ytr))})

        def fake_fit(xt, yt, xv):
            if "bad" in xt.columns:
                return 1.0 - xv["signal"].to_numpy(), [("bad", 5.0)], 0.01
            if "good" in xt.columns:
                return xv["signal"].to_numpy() * 0.9 + 0.05, [("good", 5.0)], 0.01
            return xv["signal"].to_numpy() * 0.6 + 0.2, [("signal", 5.0)], 0.01

        def fake_score(y, p):
            return float(1.0 - np.mean(np.abs(np.asarray(y, dtype=float) - np.asarray(p, dtype=float))))

        rej = evaluate_dual_gate(
            base_xtr, overfit_xtr, ytr, ts, 0.700, 0.710, yva, True, fake_fit, fake_score, cohort_aware=True
        )
        self.assertFalse(rej["accepted"])
        self.assertEqual(rej["reason"], "temporal_holdout_regression")

        sub_margin = evaluate_dual_gate(
            base_xtr, good_xtr, ytr, ts, 0.700, 0.7002, yva, True, fake_fit, fake_score, cohort_aware=True
        )
        self.assertFalse(sub_margin["accepted"])
        self.assertEqual(sub_margin["reason"], "below_val_margin")
        self.assertEqual(sub_margin["fits"], 0)

        acc = evaluate_dual_gate(
            base_xtr, good_xtr, ytr, ts, 0.700, 0.710, yva, True, fake_fit, fake_score, cohort_aware=True
        )
        self.assertTrue(acc["accepted"])
        self.assertEqual(acc["reason"], "dual_gate_pass")

    def test_select_subset_respects_dual_gate_against_noisy_pruning(self):
        ts = pd.to_datetime(["2020-01-01"] * 100 + ["2020-02-01"] * 60)
        ytr = pd.Series(([0, 1] * 80))
        yva = pd.Series(([0, 1] * 80))
        cols = {f"f{i}": np.arange(160, dtype=float) + i for i in range(20)}
        xtr = pd.DataFrame(cols)
        xva = xtr.copy()
        imp = [(f"f{i}", float(20 - i)) for i in range(20)]

        def fit_worse_on_holdout(xt, yt, xv):
            if xt.shape[1] == 16 and len(xv) == 60:
                return np.zeros(len(xv)), [(c, 1.0) for c in xt.columns], 0.01
            if xt.shape[1] == 16:
                return yva.to_numpy(dtype=float), [(c, 1.0) for c in xt.columns], 0.01
            return yt.iloc[:len(xv)].to_numpy(dtype=float) * 0.8 + 0.1, [(c, 1.0) for c in xt.columns], 0.01

        res = select_subset(
            xtr, ytr, xva, yva, imp, 0.75, True,
            fit_worse_on_holdout,
            lambda y, p: float(1.0 - np.mean(np.abs(np.asarray(y) - np.asarray(p)))),
            seed_times=ts, cohort_aware=True,
        )
        self.assertEqual(res["chosen"]["name"], "unchanged")


class FilteredDeltaPoolTests(unittest.TestCase):
    def test_filtered_delta_pool_accepts_16_cols_and_strips_noise_and_oot_harmful_cols(self):
        rng = np.random.RandomState(7)
        n_tr, n_ho, n_va = 140, 60, 80
        n = n_tr + n_ho
        ts = pd.to_datetime(["2020-01-01"] * n_tr + ["2020-02-01"] * n_ho)
        signal = rng.randn(n)
        y = pd.Series((signal > 0).astype(int))
        base_tr = pd.DataFrame({"base_sig": signal * 0.4 + rng.randn(n) * 0.8, "base_zero": rng.randn(n)})
        base_va = pd.DataFrame({"base_sig": rng.randn(n_va), "base_zero": rng.randn(n_va)})

        # Flip correlation on holdout so `trap_col` splits in train but hurts OOT holdout
        trap = signal.copy()
        trap[n_tr:] = -signal[n_tr:] * 2.0
        added_cols_tr = {
            "strong_add": signal + rng.randn(n) * 0.1,
            "trap_col": trap,
            "const_col": np.ones(n),
        }
        added_cols_va = {
            "strong_add": rng.randn(n_va),
            "trap_col": rng.randn(n_va),
            "const_col": np.ones(n_va),
        }
        for i in range(13):  # total 16 proposed columns (>12, <=24)
            added_cols_tr[f"noise_{i}"] = np.zeros(n) if i == 0 else rng.randn(n) * 1e-9
            added_cols_va[f"noise_{i}"] = rng.randn(n_va) * 1e-9

        def fit_booster(xt, yt):
            return harness.train_model("binary_classification", xt, yt)

        xt, xv, meta = filtered_delta_pool(
            base_tr, base_va, [("base_sig", 10.0), ("base_zero", 0.0)],
            pd.DataFrame(added_cols_tr), pd.DataFrame(added_cols_va),
            y, ts, True, fit_booster, lambda y0, p0: harness.score("binary_classification", y0, p0),
            max_new=12, max_propose=24, max_features=100,
        )
        self.assertEqual(list(xt.columns), list(xv.columns))
        self.assertIn("strong_add", meta["added_columns"])
        self.assertNotIn("trap_col", meta["added_columns"])
        self.assertNotIn("const_col", meta["added_columns"])
        self.assertLessEqual(len(meta["added_columns"]), 12)
        rejected_dict = dict(meta["rejected_oot_columns"])
        self.assertIn("trap_col", rejected_dict)

    def test_no_varying_message_gives_actionable_peer_guidance(self):
        base = pd.DataFrame({"b": [1.0, 2.0, 3.0]})
        added = pd.DataFrame({"c": [0.0, 0.0, 0.0]})
        with self.assertRaises(ValueError) as ctx:
            filtered_delta_pool(
                base, base.copy(), [("b", 1.0)], added, added.copy(),
                pd.Series([0, 1, 0]), pd.to_datetime(["2020-01-01"] * 3),
                True, None, None,
            )
        self.assertEqual(str(ctx.exception), NO_VARYING_MSG)
        self.assertIn("peer entities", str(ctx.exception))


class HarnessV11GuardrailTests(unittest.TestCase):
    def test_mavra_v11_registered_and_legacy_retry_preserved(self):
        self.assertIn("mavra-v11", harness.ARMS)
        self.assertIn("mavra-all1", harness.ARMS)
        self.assertEqual(harness.ARMS["mavra-v11"], harness.ARMS["mavra-all1"])
        self.assertEqual(harness.ARMS["mavra-retry"]["cold_validation_timeout"], 45)
        self.assertNotIn("dual_gate_cv", harness.ARMS["mavra-retry"])
        self.assertEqual(harness.ARMS["mavra-v11"]["cold_validation_timeout"], 180)
        self.assertEqual(harness.ARMS["mavra-v11"]["reuse_validation_timeout"], 120)
        self.assertTrue(harness.ARMS["mavra-v11"]["prefer_varying_cold_attempt"])

    def test_check_public_only_sql_blocks_task_schema_and_pg_stats_and_ignores_comments(self):
        harness.check_public_only_sql(
            "-- seed table is task.study_outcome_train; do not touch pg_stats\n"
            "SELECT s.nct_id, s.seed_time, count(e.id) AS n "
            "FROM {seeds} s LEFT JOIN public.studies e ON e.nct_id = s.nct_id GROUP BY 1, 2"
        )
        for bad_sql in (
            "SELECT s.nct_id, s.seed_time FROM {seeds} s LEFT JOIN task.study_outcome_train t ON t.nct_id = s.nct_id",
            'SELECT s.userid, s.seed_time FROM {seeds} s JOIN "task"."user_badge_val" v ON v.userid = s.userid',
            "SELECT s.facility_id, s.seed_time, (SELECT avg(target) FROM task.site_success_train_sample) FROM {seeds} s",
            "SELECT s.userid, s.seed_time, (SELECT count(*) FROM pg_stats WHERE tablename = 'users') FROM {seeds} s",
            "SELECT s.userid, s.seed_time, (SELECT count(*) FROM pg_catalog.pg_statistic) FROM {seeds} s",
        ):
            with self.subTest(sql=bad_sql), self.assertRaises(harness.FeatureError):
                harness.check_public_only_sql(bad_sql)

    def test_bug_b_cold_attempt_selection_prefers_varying_over_constant_fallback(self):
        a1 = {
            "rec": {
                "attempt": 1,
                "stop": "submitted",
                "llm": [],
                "tools": [],
                "validations": [{"val": 0.406048}],
                "best_val": 0.406048,
                "final_sql": "SELECT s.facility_id, s.seed_time, count(fs.id) AS n_trials FROM {seeds} s LEFT JOIN public.facilities_studies fs ON fs.facility_id = s.facility_id AND fs.date <= s.seed_time GROUP BY 1, 2",
                "agent_seconds": 26.0,
                "audit_seconds": 1.0,
            },
            "msgs": [],
            "chosen": None,
            "gmem_tokens": [0, 0],
            "part": "site_success-k1-a1",
        }
        a2 = {
            "rec": {
                "attempt": 2,
                "stop": "llm_budget",
                "llm": [],
                "tools": [],
                "validations": [],
                "best_val": 0.394914,
                "final_sql": "SELECT s.facility_id, s.seed_time, 0.0::double precision AS constant FROM {seeds} s",
                "used_checked_fallback": {"source": "entity_reference", "val": 0.394914},
                "agent_seconds": 40.0,
                "audit_seconds": 1.0,
            },
            "msgs": [],
            "chosen": None,
            "gmem_tokens": [0, 0],
            "part": "site_success-k1-a2",
        }

        def run_session(arm_name):
            run = harness.Run.__new__(harness.Run)
            run.arm = harness.ARMS[arm_name]
            run.a = SimpleNamespace(arm=arm_name, run=1, eval_now=False)
            run.tasks = {"site-success": {"task_type": "regression"}}
            run.has_program = Mock(return_value=False)
            run.explore = Mock(side_effect=[a1, a2])
            run.combine_cold_start = Mock()
            run.finish = Mock(side_effect=lambda t, k, seeds, middle, chosen, others=(): chosen["rec"])
            out = run.session("site-success", 1, {}, Mock())
            return out, run.combine_cold_start

        v11_out, v11_union = run_session("mavra-v11")
        self.assertEqual(v11_out["attempt"], 1)
        self.assertAlmostEqual(v11_out["best_val"], 0.406048)
        v11_union.assert_called_once()

        retry_out, _ = run_session("mavra-retry")
        self.assertEqual(retry_out["attempt"], 2)
        self.assertAlmostEqual(retry_out["best_val"], 0.394914)

    def test_dedup_unchanged_learn_skips_or_resyncs_program_only_without_reextracting(self):
        run = harness.Run.__new__(harness.Run)
        run.arm = harness.ARMS["mavra-v11"]
        run.url = "unused"
        run.tasks = {
            "user-badge": {
                "entity_col": "userid",
                "entity_table": "users",
                "cutoffs": [{"test_timestamp": f"2020-0{i}-01"} for i in range(1, 7)],
            }
        }
        run.task_desc = {"user-badge": {"description": "predict badge"}}
        run.manifest = {"tables": {"users": {"pkey": "id"}}}
        run.refs = {("user-badge", i): {"val": 0.60} for i in range(1, 7)}
        run.extracted_sqls = {}
        run.stored_program_sql = {}
        run.task_tried = {}

        seeds = {
            "train_sample": pd.DataFrame({"userid": [1, 2], "seed_time": pd.to_datetime(["2020-01-01"] * 2)}),
            "val": pd.DataFrame({"userid": [1, 2], "seed_time": pd.to_datetime(["2020-02-01"] * 2)}),
        }

        def middle_reply(path, body, timeout=1800):
            if body.get("program_only"):
                return {"extraction": {"input_tokens": 0, "output_tokens": 0}, "features": [], "program": {"task": "user-badge", "sql_full": body["sql"]}}
            return {"extraction": {"input_tokens": 500, "output_tokens": 120}, "features": [], "program": {"task": "user-badge", "sql_full": body["sql"]}}

        middle = Mock()
        middle.post.side_effect = middle_reply

        sql_a = "SELECT s.userid, s.seed_time, 1.0 AS f_a FROM {seeds} s"
        sql_b = "SELECT s.userid, s.seed_time, 1.0 AS f_a, 2.0 AS f_b FROM {seeds} s"
        sql_low = "SELECT s.userid, s.seed_time, 0.5 AS f_low FROM {seeds} s"
        rec_k1 = {"best_val": 0.85, "higher_is_better": True, "metric": "roc_auc", "audit": {"result": "clean"}, "final_sql": sql_a, "validations": [{"sql": sql_a, "columns": ["f_a"], "importance": ["f_a"]}]}
        rec_k2 = {"best_val": 0.86, "higher_is_better": True, "metric": "roc_auc", "audit": {"result": "clean"}, "final_sql": sql_a, "validations": [{"sql": "SELECT bad", "columns": ["f_a", "noisy_delta"], "leak": False}], "tried_before": []}
        rec_k3_low = {"best_val": 0.55, "higher_is_better": True, "metric": "roc_auc", "audit": {"result": "clean"}, "final_sql": sql_low, "validations": [{"sql": sql_low, "columns": ["f_low"], "importance": ["f_low"]}], "tried_before": ["noisy_delta"]}
        rec_k4_restore_a = {"best_val": 0.86, "higher_is_better": True, "metric": "roc_auc", "audit": {"result": "clean"}, "final_sql": sql_a, "validations": [], "tried_before": ["noisy_delta"]}
        rec_k5_b = {"best_val": 0.88, "higher_is_better": True, "metric": "roc_auc", "audit": {"result": "clean"}, "final_sql": sql_b, "validations": [{"sql": sql_b, "columns": ["f_a", "f_b"], "importance": ["f_b", "f_a"]}]}
        chosen_a = {"sql": sql_a, "columns": ["f_a"], "importance": ["f_a"]}

        with patch.object(harness.psycopg, "connect"), patch.object(harness, "copy_rows"):
            r1 = run.learn("user-badge", 1, rec_k1, seeds, middle, "a", "s1")
            self.assertEqual(run.stored_program_sql["user-badge"], sql_a)
            r2 = run.learn("user-badge", 2, rec_k2, seeds, middle, "a", "s2", chosen=chosen_a)
            r3 = run.learn("user-badge", 3, rec_k3_low, seeds, middle, "a", "s3")
            self.assertEqual(run.stored_program_sql["user-badge"], sql_low)
            r4 = run.learn("user-badge", 4, rec_k4_restore_a, seeds, middle, "a", "s4", chosen=chosen_a)
            self.assertEqual(run.stored_program_sql["user-badge"], sql_a)
            r4_repeat = run.learn("user-badge", 4, rec_k4_restore_a, seeds, middle, "a", "s4b", chosen=chosen_a)
            r5 = run.learn("user-badge", 5, rec_k5_b, seeds, middle, "a", "s5")
            self.assertEqual(run.stored_program_sql["user-badge"], sql_b)
            r6 = run.learn("user-badge", 6, rec_k4_restore_a, seeds, middle, "a", "s6", chosen=chosen_a)
            self.assertEqual(run.stored_program_sql["user-badge"], sql_a)

        self.assertEqual(r1["input_tokens"], 500)
        self.assertEqual(r2["skipped"], "unchanged_sql_already_extracted")
        self.assertIn("noisy_delta", run.task_tried["user-badge"])
        self.assertEqual(r3["input_tokens"], 0)
        # r4 resynced Middle program:<task> back to sql_a with program_only=True (0 tokens)
        self.assertTrue(r4.get("resynced_program_only"))
        self.assertEqual(r4["input_tokens"], 0)
        # Once stored_program_sql is back to sql_a, repeating sql_a skips HTTP call completely
        self.assertEqual(r4_repeat["skipped"], "unchanged_sql_already_extracted")
        # r5 extracts sql_b (500 tokens); r6 restoring sql_a uses program_only=True (0 tokens, no duplicate extraction)
        self.assertEqual(r5["input_tokens"], 500)
        self.assertTrue(r6.get("resynced_program_only"))
        self.assertEqual(r6["input_tokens"], 0)

    def test_cold_k1_explore_does_not_call_dual_gate_and_cold_union_uses_uninflated_margin(self):
        run = harness.Run.__new__(harness.Run)
        run.arm = harness.ARMS["mavra-v11"]
        run.url = "unused"
        run.a = SimpleNamespace(arm="mavra-v11", run=1, data="unused", prep="unused", out="/tmp", eval_now=False, smoke=False)
        run.tasks = {
            "study-outcome": {
                "entity_col": "nct_id",
                "entity_table": "studies",
                "target_col": "y",
                "task_type": "binary_classification",
                "timedelta": "1 year",
                "cutoffs": [{"val_timestamp": "2020-01-01", "test_timestamp": "2020-06-01"}],
            }
        }
        run.task_desc = {"study-outcome": {"description": "predict study outcome"}}
        run.manifest = {"tables": {"studies": {"pkey": "nct_id"}}}
        run.targets = {}
        run.incumbent_frames = {}
        run.incumbent_work = {}
        run.prev_sql = {}
        run.gmem = None
        run.tecod = None

        ts = pd.to_datetime(["2019-01-01"] * 80 + ["2019-06-01"] * 40)
        seeds = {
            "train": pd.DataFrame({"nct_id": [f"n{i}" for i in range(120)], "seed_time": ts, "y": [0, 1] * 60}),
            "train_sample": pd.DataFrame({"nct_id": [f"n{i}" for i in range(120)], "seed_time": ts, "y": [0, 1] * 60}),
            "val": pd.DataFrame({"nct_id": [f"v{i}" for i in range(60)], "seed_time": pd.to_datetime(["2020-01-01"] * 60), "y": [0, 1] * 30}),
        }
        p1 = ("SELECT s.nct_id, s.seed_time, 1.0 AS a FROM {seeds} s", pd.DataFrame({"a": np.arange(120, dtype=float)}), pd.DataFrame({"a": np.arange(60, dtype=float)}), [("a", 5.0)])
        p2 = ("SELECT s.nct_id, s.seed_time, 1.0 AS b FROM {seeds} s", pd.DataFrame({"b": np.arange(120, dtype=float) * 2 + 1}), pd.DataFrame({"b": np.arange(60, dtype=float) * 2 + 1}), [("b", 5.0)])
        primary = {"rec": {"best_val": 0.68, "final_sql": p1[0], "higher_is_better": True, "validations": [], "agent_seconds": 0.0, "audit_seconds": 0.0}, "frames": p1}
        other = {"rec": {"best_val": 0.67, "final_sql": p2[0], "attempt": 2}, "frames": p2}

        with patch("feature_selection.select_union", return_value={"chosen": {"name": "single_attempt", "val": 0.68, "columns": ["a"]}}) as mock_su:
            run.combine_cold_start("study-outcome", 1, seeds, primary, [other])
        self.assertFalse(mock_su.call_args.kwargs["cohort_aware"])
        self.assertIsNotNone(mock_su.call_args.kwargs["seed_times"])

    def test_enforce_seed_row_independence_strips_pct_rank_and_rejects_all_batch_cols(self):
        from delta_features import cached_headers, remember_headers

        run = harness.Run.__new__(harness.Run)
        run.arm = harness.ARMS["mavra-v11"]
        run.url = "unused"
        run.tasks = {"site-success": {"entity_col": "facility_id", "target_col": "y", "task_type": "regression"}}
        run.check_columns = Mock()

        seeds_val = pd.DataFrame({
            "facility_id": list(range(20)),
            "seed_time": pd.to_datetime(["2020-01-01"] * 10 + ["2020-04-01"] * 10),
            "y": np.linspace(0.0, 1.0, 20),
        })
        seeds_tr = seeds_val.copy()
        seeds = {"train_sample": seeds_tr, "val": seeds_val}

        sql = "SELECT s.facility_id, s.seed_time, clean_a, clean_b, pct_n_all, pct_tenure FROM {seeds} s"
        xtr = pd.DataFrame({
            "clean_a": np.arange(20, dtype=float),
            "clean_b": np.arange(20, dtype=float) * 2.0 + 1.0,
            "pct_n_all": np.linspace(0.0, 1.0, 20),
            "pct_tenure": np.linspace(0.1, 0.9, 20),
        })
        xva = xtr.copy()
        remember_headers(sql, xtr, ["facility_id", "seed_time"])
        remember_headers(sql, xva, ["facility_id", "seed_time"])

        def fake_subset_features(url, q, tbl, sub_df, ec, timeout_s=120):
            # Each seed_time group shrunk from 10 -> 5 rows (10 probe seeds total)
            self.assertEqual(len(sub_df), 10)
            pos = seeds_val.merge(sub_df[["facility_id", "seed_time"]], on=["facility_id", "seed_time"]).index
            # Matching rows in xva: clean_a and clean_b stay identical; pct_* shift on smaller cohort!
            sub_got = xva.loc[sub_df["facility_id"].tolist()].reset_index(drop=True).copy()
            sub_got["pct_n_all"] = np.linspace(0.0, 1.0, len(sub_df))
            sub_got["pct_tenure"] = np.linspace(0.2, 0.8, len(sub_df))
            return sub_got, 0.05

        with patch.object(harness.psycopg, "connect"), \
             patch.object(harness, "copy_rows"), \
             patch.object(harness, "features", side_effect=fake_subset_features):
            ev, proj = run.enforce_seed_row_independence("site-success", 1, seeds, sql, xtr, xva)

        self.assertIsNotNone(proj)
        self.assertTrue(ev["accepted"])
        self.assertEqual(ev["removed_columns"], ["pct_n_all", "pct_tenure"])
        proj_sql, pxtr, pxva = proj
        self.assertEqual(list(pxtr.columns), ["clean_a", "clean_b"])
        self.assertEqual(cached_headers(proj_sql, pxtr, pxva), ["facility_id", "seed_time"])
        run.check_columns.assert_called_once()

        # When ALL columns are batch-dependent, raise FeatureError with clear guidance
        xtr_only_bad = xtr[["pct_n_all", "pct_tenure"]].copy()
        xva_only_bad = xva[["pct_n_all", "pct_tenure"]].copy()
        remember_headers(sql, xtr_only_bad, ["facility_id", "seed_time"])
        remember_headers(sql, xva_only_bad, ["facility_id", "seed_time"])

        def fake_all_bad(url, q, tbl, sub_df, ec, timeout_s=120):
            sub_got = pd.DataFrame({
                "pct_n_all": np.zeros(len(sub_df)),
                "pct_tenure": np.ones(len(sub_df)),
            })
            return sub_got, 0.05

        with patch.object(harness.psycopg, "connect"), \
             patch.object(harness, "copy_rows"), \
             patch.object(harness, "features", side_effect=fake_all_bad):
            with self.assertRaises(harness.FeatureError) as ctx:
                run.enforce_seed_row_independence("site-success", 1, seeds, sql, xtr_only_bad, xva_only_bad)
        self.assertIn("depend on other rows in {seeds}", str(ctx.exception))

    def test_cached_start_skips_expensive_healthy_anchor_c1_check_and_dedups_cross_union(self):
        run = harness.Run.__new__(harness.Run)
        run.arm = harness.ARMS["mavra-v11"]
        run.url = "unused"
        run.tasks = {
            "study-outcome": {
                "entity_col": "nct_id",
                "target_col": "y",
                "task_type": "binary_classification",
                "cutoffs": [{"test_timestamp": "2018-01-01"}, {"test_timestamp": "2019-01-01"}, {"test_timestamp": "2020-01-01"}],
            }
        }
        run.anchor_sql = {"study-outcome": (1, "SELECT s.nct_id, s.seed_time, 1.0 AS c1_col FROM {seeds} s")}
        run.anchor_dominated_by = {}
        run.tested_cross_union = {}
        run.refs = {("study-outcome", 3): {"val": 0.58}}
        run.incumbent_work = {("study-outcome", 3): {"sql_seconds": 42.0, "agent_seconds": 50.0}}

        ts = pd.to_datetime(["2018-01-01"] * 60 + ["2018-06-01"] * 60)
        seeds = {
            "train_sample": pd.DataFrame({"nct_id": [f"n{i}" for i in range(120)], "seed_time": ts, "y": [0, 1] * 60}),
            "val": pd.DataFrame({"nct_id": [f"v{i}" for i in range(40)], "seed_time": pd.to_datetime(["2019-06-01"] * 40), "y": [0, 1] * 20}),
        }
        cached = {
            "sql": "SELECT s.nct_id, s.seed_time, 2.0 AS c2_col FROM {seeds} s",
            "val": 0.68,
            "train": pd.DataFrame({"c2_col": np.arange(120, dtype=float)}),
            "valid": pd.DataFrame({"c2_col": np.arange(40, dtype=float)}),
            "importance": [("c2_col", 10.0)],
        }
        with patch.object(harness, "features", side_effect=AssertionError("should not re-run expensive anchor_c1 SQL")):
            rec = run.cached_start("study-outcome", 3, seeds, cached, feats={"sql": "SELECT d", "features": []})
        self.assertEqual(rec.get("anchor_c1_skipped"), "expensive_healthy_incumbent")

    def test_v11_2_probe_hygiene_and_cold_probe_cap_and_frozen_constants(self):
        # Frozen RelBench benchmark protocol constants must remain untouched
        self.assertEqual(harness.PATIENCE, 2)
        self.assertEqual(harness.MAX_VALIDATIONS, 8)
        self.assertEqual(harness.MAX_LLM_CALLS, 40)
        self.assertEqual(harness.ARMS["mavra-v11"]["cold_first_validation_by"], 6)
        self.assertEqual(harness.ARMS["mavra-v11"]["cold_probe_limit"], 12)
        self.assertEqual(harness.ARMS["mavra-v11"]["probe_timeout"], 30)

        # run_sql allows public.* and task.*_train / _train_sample, blocks task.*_val / _test and pg_stats
        for ok_sql in (
            "SELECT * FROM public.outcomes LIMIT 10",
            "SELECT avg(success_rate) FROM task.site_success_train",
            "SELECT count(*) FROM task.site_success_train_sample",
            "-- comment mentioning task.site_success_val and pg_stats\nSELECT 1",
        ):
            harness.check_probe_sql(ok_sql)
        for bad_sql in (
            "SELECT s.success_rate FROM task.site_success_val s",
            'SELECT * FROM "task"."user_badge_test"',
            "SELECT * FROM pg_stats WHERE tablename = 'facilities'",
            "SELECT * FROM pg_catalog.pg_statistic",
        ):
            with self.subTest(sql=bad_sql), self.assertRaises(harness.FeatureError):
                harness.check_probe_sql(bad_sql)

        run = harness.Run.__new__(harness.Run)
        run.arm = harness.ARMS["mavra-v11"]
        names_before = {s["function"]["name"] for s in run.step_tools(1, calls_used=2, tools_used=4, validations_used=1, probes_used=11)}
        names_after = {s["function"]["name"] for s in run.step_tools(1, calls_used=2, tools_used=12, validations_used=1, probes_used=12)}
        self.assertIn("run_sql", names_before)
        self.assertNotIn("run_sql", names_after)
        self.assertIn("validate_features", names_after)

    def test_v11_2_anniversary_scoping_constant_ref_message_and_warm_self_heal(self):
        run = harness.Run.__new__(harness.Run)
        run.arm = harness.ARMS["mavra-v11"]
        run.a = SimpleNamespace(arm="mavra-v11", run=1, data=None, prep=None)
        run.targets = {}
        run.manifest = {
            "description": "test db",
            "tables": {
                "users": {"pkey": "Id", "time_col": "CreationDate"},
                "facilities": {"pkey": "facility_id", "time_col": None},
            },
        }
        run.tasks = {
            "user-badge": {
                "entity_table": "users",
                "entity_col": "UserId",
                "target_col": "WillGetBadge",
                "task_type": "binary_classification",
                "timedelta": "90 days",
                "cutoffs": [{"val_timestamp": "2020-01-01", "test_timestamp": "2020-04-01"}],
            },
            "site-success": {
                "entity_table": "facilities",
                "entity_col": "facility_id",
                "target_col": "success_rate",
                "task_type": "regression",
                "timedelta": "365 days",
                "cutoffs": [{"val_timestamp": "2016-01-02", "test_timestamp": "2017-01-02"}],
            },
        }
        run.task_desc = {
            "user-badge": {"description": "predict badge"},
            "site-success": {"description": "predict site success"},
        }
        seeds = {"train": pd.DataFrame({"seed_time": pd.to_datetime(["2015-01-01", "2015-06-01"])})}

        p_badge = run.system_prompt("user-badge", 1, seeds)
        p_site = run.system_prompt("site-success", 1, seeds)
        # user-badge keeps entity-tenure MOD(..., 365.25) on users.creationdate; site-success forbids MOD(..., 365.25)
        self.assertIn("e.creationdate", p_badge)
        self.assertIn("365.25", p_badge)
        self.assertIn("NEVER compute calendar day-of-year", p_badge)
        self.assertIn("Because `facilities` has no creation timestamp column, do NOT use `MOD(..., 365.25)` anywhere", p_site)

        # Constant start message exposes exact constant reference score with actionable missing-signal guidance
        legacy_msg = run.constant_start_message()
        self.assertNotIn("zero-feature constant validation", legacy_msg)
        v11_msg = run.constant_start_message("mae", 0.394914)
        self.assertIn("zero-feature constant validation mae=0.39491", v11_msg)
        self.assertNotIn("is overfitting noise", v11_msg)
        self.assertIn("add missing relational signals rather than deleting columns", v11_msg)

        # Self-healing warm cutoff: exposes validate_features alongside validate_additions when allow_full_replace=True
        normal_warm = {s["function"]["name"] for s in run.delta_step_tools(2, 0, 0, 0, has_base=True, clean_trial=False, allow_full_replace=False)}
        heal_warm = {s["function"]["name"] for s in run.delta_step_tools(2, 0, 0, 0, has_base=True, clean_trial=False, allow_full_replace=True)}
        self.assertNotIn("validate_features", normal_warm)
        self.assertIn("validate_additions", normal_warm)
        self.assertIn("validate_features", heal_warm)
        self.assertIn("validate_additions", heal_warm)

    def test_v11_3_multi_union_sql_1_2_and_3_way_contracts(self):
        psql = "SELECT s.nct_id, s.seed_time, 1.0 AS f_a, 2.0 AS f_drop FROM {seeds} s"
        dsql = 'SELECT q."nct_id", q."seed_time", q."b" AS "p2_0_b" FROM (SELECT s.nct_id, s.seed_time, 3.0 AS b FROM {seeds} s) AS q'
        rsql = 'SELECT q."nct_id", q."seed_time", q."cat_src" AS "ref_0_cat_src" FROM (SELECT s.nct_id, s.seed_time, 4.0 AS cat_src FROM {seeds} s) AS q'
        keys = ["nct_id", "seed_time"]

        # 1-part mem_program delegates to select_columns_sql; 1-part already-projected CTE returns as-is
        q1_prog = harness.multi_union_sql([("mem_program", psql, keys, ["f_a"])])
        self.assertEqual(q1_prog, harness.select_columns_sql(psql, keys, ["f_a"]))
        q1_ref = harness.multi_union_sql([("mem_entity_ref", rsql, keys, ["ref_0_cat_src"])])
        self.assertEqual(q1_ref, rsql)

        # 2-part (mem_program + mem_definitions) delegates verbatim to union_sql
        q2_std = harness.multi_union_sql([
            ("mem_program", psql, keys, ["f_a"]),
            ("mem_definitions", dsql, keys, ["p2_0_b"]),
        ])
        self.assertEqual(q2_std, harness.union_sql(psql, keys, ["f_a"], dsql, keys, ["p2_0_b"]))

        # 3-part (mem_program + mem_definitions + mem_entity_ref) joins all three on (nct_id, seed_time)
        q3 = harness.multi_union_sql([
            ("mem_program", psql, keys, ["f_a"]),
            ("mem_definitions", dsql, keys, ["p2_0_b"]),
            ("mem_entity_ref", rsql, keys, ["ref_0_cat_src"]),
        ])
        self.assertIn("WITH mem_program AS (", q3)
        self.assertIn("mem_definitions AS (", q3)
        self.assertIn("mem_entity_ref AS (", q3)
        self.assertIn('p0."f_a", p1."p2_0_b", p2."ref_0_cat_src"', q3)
        self.assertIn('LEFT JOIN mem_definitions p1 ON p1."nct_id" = p0."nct_id" AND p1."seed_time" = p0."seed_time"', q3)
        self.assertIn('LEFT JOIN mem_entity_ref p2 ON p2."nct_id" = p0."nct_id" AND p2."seed_time" = p0."seed_time"', q3)

    def test_v11_3_three_way_combine_cold_start_and_2way_entity_ref_fallback(self):
        from delta_features import cached_headers, remember_headers

        def make_run():
            run = harness.Run.__new__(harness.Run)
            run.arm = harness.ARMS["mavra-v11"]
            run.url = "unused"
            run.tasks = {
                "study-adverse": {
                    "entity_col": "nct_id",
                    "entity_table": "studies",
                    "target_col": "y",
                    "task_type": "regression",
                }
            }
            run.check_columns = Mock()
            run.enforce_seed_row_independence = Mock(return_value=({"probe_seeds": 10, "sql_seconds": 0.01, "accepted": False}, None))
            run.audit = Mock(return_value={"result": "clean"})
            return run

        ts = pd.to_datetime(["2019-01-01"] * 40 + ["2019-06-01"] * 40)
        seeds = {
            "train_sample": pd.DataFrame({"nct_id": [f"n{i}" for i in range(80)], "seed_time": ts, "y": np.linspace(1.0, 80.0, 80)}),
            "val": pd.DataFrame({"nct_id": [f"v{i}" for i in range(30)], "seed_time": pd.to_datetime(["2020-01-01"] * 30), "y": np.linspace(1.0, 30.0, 30)}),
        }
        psql = "SELECT s.nct_id, s.seed_time, 1.0 AS peer_rate FROM {seeds} s"
        dsql = "SELECT s.nct_id, s.seed_time, 2.0 AS noisy_or_comp FROM {seeds} s"
        rsql = "SELECT s.nct_id, s.seed_time, 3.0 AS cat_source_class, 1.0 AS dup_peer_rate FROM {seeds} s"

        pxtr = pd.DataFrame({"peer_rate": np.arange(80, dtype=float)})
        pxva = pd.DataFrame({"peer_rate": np.arange(30, dtype=float)})
        dxtr = pd.DataFrame({"noisy_or_comp": np.arange(80, dtype=float) * 3.0 + 5.0})
        dxva = pd.DataFrame({"noisy_or_comp": np.arange(30, dtype=float) * 3.0 + 5.0})
        # dup_peer_rate equals peer_rate and must be deduplicated; cat_source_class is unique and informative
        rxtr = pd.DataFrame({"cat_source_class": (np.arange(80) % 4).astype(float), "dup_peer_rate": np.arange(80, dtype=float)})
        rxva = pd.DataFrame({"cat_source_class": (np.arange(30) % 4).astype(float), "dup_peer_rate": np.arange(30, dtype=float)})

        for sql_i, tr_i, va_i in ((psql, pxtr, pxva), (dsql, dxtr, dxva), (rsql, rxtr, rxva)):
            remember_headers(sql_i, tr_i, ["nct_id", "seed_time"])
            remember_headers(sql_i, va_i, ["nct_id", "seed_time"])

        # Case A: 3-way pool wins directly, selecting columns from primary + alternate + ref_frames
        run_a = make_run()
        primary_a = {
            "rec": {"best_val": 21.73, "final_sql": psql, "higher_is_better": False, "validations": [], "agent_seconds": 0.0, "audit_seconds": 0.0},
            "frames": (psql, pxtr, pxva, [("peer_rate", 20.0)]),
            "ref_frames": (rsql, rxtr, rxva, [("cat_source_class", 45.0), ("dup_peer_rate", 10.0)]),
        }
        alt_a = {
            "rec": {"best_val": 22.16, "final_sql": dsql, "attempt": 1},
            "frames": (dsql, dxtr, dxva, [("noisy_or_comp", 15.0)]),
        }
        chosen_cols_3way = ["peer_rate", "p2_0_noisy_or_comp", "ref_0_cat_source_class"]
        with patch("feature_selection.select_union", return_value={
            "chosen": {"name": "complementary", "val": 20.10, "columns": chosen_cols_3way,
                       "importance": [(c, 10.0) for c in chosen_cols_3way]},
            "fits": 4,
        }) as mock_su_a:
            run_a.combine_cold_start("study-adverse", 1, seeds, primary_a, [alt_a])
        self.assertEqual(mock_su_a.call_count, 1)
        self.assertTrue(primary_a["rec"]["memory_union"]["accepted"])
        self.assertIn("dup_peer_rate", primary_a["rec"]["memory_union"]["ref_duplicate_columns"])
        self.assertAlmostEqual(primary_a["rec"]["best_val"], 20.10)
        self.assertIn("mem_entity_ref", primary_a["rec"]["final_sql"])
        self.assertEqual(cached_headers(primary_a["frames"][0], primary_a["frames"][1], primary_a["frames"][2]), ["nct_id", "seed_time"])
        run_a.check_columns.assert_called_once()
        run_a.enforce_seed_row_independence.assert_called_once()
        run_a.audit.assert_called_once()

        # Case B: 3-way pool returns single_attempt (alt diluted), 2-way fallback (primary + entity_ref) rescues!
        run_b = make_run()
        primary_b = {
            "rec": {"best_val": 21.73, "final_sql": psql, "higher_is_better": False, "validations": [], "agent_seconds": 0.0, "audit_seconds": 0.0},
            "frames": (psql, pxtr, pxva, [("peer_rate", 20.0)]),
            "ref_frames": (rsql, rxtr, rxva, [("cat_source_class", 45.0), ("dup_peer_rate", 10.0)]),
        }
        alt_b = {
            "rec": {"best_val": 22.16, "final_sql": dsql, "attempt": 1},
            "frames": (dsql, dxtr, dxva, [("noisy_or_comp", 15.0)]),
        }
        side_effects = [
            {"chosen": {"name": "single_attempt", "val": 21.73, "columns": ["peer_rate"]}, "fits": 4},
            {"chosen": {"name": "complementary", "val": 20.35, "columns": ["peer_rate", "ref_0_cat_source_class"],
                        "importance": [("peer_rate", 20.0), ("ref_0_cat_source_class", 45.0)]}, "fits": 4},
            {"chosen": {"name": "single_attempt", "val": 21.73, "columns": ["peer_rate"]}, "fits": 4},
        ]
        with patch("feature_selection.select_union", side_effect=side_effects) as mock_su_b:
            run_b.combine_cold_start("study-adverse", 1, seeds, primary_b, [alt_b])
        self.assertEqual(mock_su_b.call_count, 3)
        self.assertEqual(primary_b["rec"]["memory_union"].get("fallback_2way"), "entity_ref")
        self.assertAlmostEqual(primary_b["rec"]["best_val"], 20.35)
        self.assertIn("mem_entity_ref", primary_b["rec"]["final_sql"])
        self.assertNotIn("mem_definitions", primary_b["rec"]["final_sql"])

        # Case C: Single successful attempt (others=[]) still combines with ref_frames when informative
        run_c = make_run()
        primary_c = {
            "rec": {"best_val": 21.73, "final_sql": psql, "higher_is_better": False, "validations": [], "agent_seconds": 0.0, "audit_seconds": 0.0},
            "frames": (psql, pxtr, pxva, [("peer_rate", 20.0)]),
            "ref_frames": (rsql, rxtr, rxva, [("cat_source_class", 45.0)]),
        }
        with patch("feature_selection.select_union", return_value={
            "chosen": {"name": "complementary", "val": 20.40, "columns": ["peer_rate", "ref_0_cat_source_class"],
                       "importance": [("peer_rate", 20.0), ("ref_0_cat_source_class", 45.0)]},
            "fits": 4,
        }) as mock_su_c:
            run_c.combine_cold_start("study-adverse", 1, seeds, primary_c, [])
        self.assertEqual(mock_su_c.call_count, 1)
        self.assertAlmostEqual(primary_c["rec"]["best_val"], 20.40)

        # Case D: Both attempts finished on ref_frames (cand_f[0] == psql == rsql), only primary has agent_frames
        run_d = make_run()
        primary_d = {
            "rec": {"best_val": 24.15, "final_sql": rsql, "higher_is_better": False, "validations": [], "agent_seconds": 0.0, "audit_seconds": 0.0, "attempt": 1},
            "frames": (rsql, rxtr, rxva, [("cat_source_class", 45.0)]),
            "ref_frames": (rsql, rxtr, rxva, [("cat_source_class", 45.0)]),
            "agent_frames": (dsql, dxtr, dxva, [("noisy_or_comp", 15.0)]),
        }
        alt_d = {
            "rec": {"best_val": 24.15, "final_sql": rsql, "attempt": 2},
            "frames": (rsql, rxtr, rxva, [("cat_source_class", 45.0)]),
        }
        with patch("feature_selection.select_union", return_value={
            "chosen": {"name": "complementary", "val": 20.50, "columns": ["cat_source_class", "p2_0_noisy_or_comp"],
                       "importance": [("cat_source_class", 45.0), ("p2_0_noisy_or_comp", 15.0)]},
            "fits": 4,
        }) as mock_su_d:
            run_d.combine_cold_start("study-adverse", 1, seeds, primary_d, [alt_d])
        self.assertEqual(mock_su_d.call_count, 1)
        self.assertAlmostEqual(primary_d["rec"]["best_val"], 20.50)

    def test_v11_3_typed_reference_cached_across_cold_attempts_without_phantom_audit_deduction(self):
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            os.makedirs(os.path.join(tmpdir, "sessions"), exist_ok=True)
            run = harness.Run.__new__(harness.Run)
            run.arm = harness.ARMS["mavra-v11"]
            run.url = "unused"
            run.a = SimpleNamespace(arm="mavra-v11", run=1, data="unused", prep="unused", out=tmpdir, eval_now=False, smoke=False)
            run.tasks = {
                "study-adverse": {
                    "entity_col": "nct_id",
                    "entity_table": "studies",
                    "target_col": "y",
                    "task_type": "regression",
                    "timedelta": "1 year",
                    "cutoffs": [{"val_timestamp": "2020-01-01", "test_timestamp": "2020-06-01"}],
                }
            }
            run.task_desc = {"study-adverse": {"description": "predict severe adverse events"}}
            run.manifest = {"description": "trial db", "tables": {"studies": {"pkey": "nct_id", "time_col": "start_date", "columns": []}}}
            run.targets = {}
            run.incumbent_frames = {}
            run.incumbent_work = {}
            run.prev_sql = {}
            run.gmem = None
            run.tecod = None
            run._typed_ref_cache = {}
            run._schema_summary_cache = ""

            seeds = {
                "train": pd.DataFrame({"nct_id": ["n1", "n2"], "seed_time": pd.to_datetime(["2019-01-01", "2019-06-01"]), "y": [1.0, 5.0]}),
                "train_sample": pd.DataFrame({"nct_id": ["n1", "n2"], "seed_time": pd.to_datetime(["2019-01-01", "2019-06-01"]), "y": [1.0, 5.0]}),
                "val": pd.DataFrame({"nct_id": ["v1", "v2"], "seed_time": pd.to_datetime(["2020-01-01", "2020-01-01"]), "y": [2.0, 4.0]}),
            }
            rsql = "SELECT s.nct_id, s.seed_time, 1.0 AS cat_src FROM {seeds} s"
            rxtr = pd.DataFrame({"cat_src": [1.0, 2.0]})
            rxva = pd.DataFrame({"cat_src": [1.0, 2.0]})
            rframes = (rsql, rxtr, rxva, [("cat_src", 12.0)])
            rrec = {"audit": "clean", "val": 24.15, "audit_seconds": 7.5, "sql_seconds": 1.2, "train_seconds": 0.4}
            run.typed_reference_start = Mock(return_value=(rframes, 24.15, rrec))

            # Mock LLM to immediately submit without sql so explore() finishes in 1 call
            run.llm = Mock()
            run.llm.chat.side_effect = lambda *a, **kw: {
                "message": {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "function": {"name": "submit", "arguments": "{}"}}]},
                "finish_reason": "tool_calls", "model": "mock", "input_tokens": 10, "output_tokens": 5,
                "cached_tokens": 0, "reasoning_tokens": 0, "invalid_responses": [], "seconds": 0.01,
                "discarded": 0, "discarded_tokens": 0, "retries": 0, "retry_seconds": 0.0,
            }
            middle = Mock()
            middle.call.return_value = {"features": [], "program": None}

            with patch("feature_selection.select_subset", return_value={"chosen": {"columns": ["cat_src"], "val": 24.15, "importance": [("cat_src", 12.0)]}}):
                st1 = run.explore("study-adverse", 1, seeds, middle, attempt=1)
                st2 = run.explore("study-adverse", 1, seeds, middle, attempt=2)

        # typed_reference_start executed ONLY once across both attempts; attempt 2 has 0 phantom audit_seconds!
        # Also verifies compact k=1 entity-view summary (no raw SELECT dump) and 35-65 column guidance.
        run.typed_reference_start.assert_called_once()
        self.assertIs(st1["ref_frames"], rframes)
        self.assertIs(st2["ref_frames"], rframes)
        self.assertIn("Cached entity-view columns: cat_src", st1["msgs"][1]["content"])
        self.assertNotIn("SELECT s.nct_id", st1["msgs"][1]["content"])
        self.assertIn("35–65 relational columns", st1["msgs"][1]["content"])
        self.assertIn("35–65 relational columns", st1["msgs"][0]["content"])
        self.assertNotIn("parsed numeric bounds", st1["msgs"][0]["content"])
        self.assertAlmostEqual(st1["rec"]["memory_reference"]["audit_seconds"], 7.5)
        self.assertAlmostEqual(st2["rec"]["memory_reference"]["audit_seconds"], 0.0)
        self.assertTrue(st2["rec"]["memory_reference"].get("cached_from_earlier_attempt"))
        self.assertGreaterEqual(st2["rec"]["agent_seconds"], -0.05)

    def test_v11_3_prompt_multi_subtype_all_time_peer_structural_breadth_and_no_lateral(self):
        run = harness.Run.__new__(harness.Run)
        run.arm = harness.ARMS["mavra-v11"]
        run.a = SimpleNamespace(arm="mavra-v11", run=1, data=None, prep=None)
        run.targets = {}
        run._schema_summary_cache = "public.studies(nct_id text PK, start_date timestamp, enrollment float)"
        run.manifest = {
            "description": "clinical trials",
            "tables": {"studies": {"pkey": "nct_id", "time_col": "start_date"}},
        }
        run.tasks = {
            "study-adverse": {
                "entity_table": "studies",
                "entity_col": "nct_id",
                "target_col": "num_affected",
                "task_type": "regression",
                "timedelta": "365 days",
                "cutoffs": [{"val_timestamp": "2020-01-01", "test_timestamp": "2021-01-01"}],
            }
        }
        run.task_desc = {"study-adverse": {"description": "predict severe adverse events and deaths"}}
        seeds = {"train": pd.DataFrame({"seed_time": pd.to_datetime(["2018-01-01", "2019-01-01"])})}

        sys_p = run.system_prompt("study-adverse", 1, seeds)
        self.assertIn("target-subtype totals", sys_p)
        self.assertIn("Sum all target-contributing event/outcome subtype categories together", sys_p)
        self.assertIn("SUM(events) / NULLIF(SUM(at_risk), 0)", sys_p)
        self.assertIn("Aggregate **all-time** historical resolved records", sys_p)
        self.assertIn("never truncating peer priors to `365d` alone", sys_p)
        self.assertIn("NEVER use correlated `LEFT JOIN LATERAL` subqueries", sys_p)
        self.assertIn("Resolved history vs in-flight pending pipeline", sys_p)
        self.assertNotIn("parsed numeric bounds", sys_p)

    def test_v11_4_zero_feature_val_unlocks_warm_below_ref_and_defers_sub_constant_anchor(self):
        import json
        import os
        import tempfile

        with tempfile.TemporaryDirectory() as tmpdir:
            os.makedirs(os.path.join(tmpdir, "sessions"), exist_ok=True)
            run = harness.Run.__new__(harness.Run)
            run.arm = harness.ARMS["mavra-v11"]
            run.url = "unused"
            run.a = SimpleNamespace(arm="mavra-v11", run=1, data="unused", prep="unused", out=tmpdir, eval_now=False, smoke=False)
            run.tasks = {
                "site-success": {
                    "entity_col": "facility_id",
                    "entity_table": "facilities",
                    "target_col": "y",
                    "task_type": "regression",
                    "timedelta": "1 year",
                    "cutoffs": [
                        {"val_timestamp": "2019-01-01", "test_timestamp": "2019-06-01"},
                        {"val_timestamp": "2020-01-01", "test_timestamp": "2020-06-01"},
                    ],
                }
            }
            run.task_desc = {"site-success": {"description": "predict site success"}}
            run.manifest = {"description": "trial db", "tables": {"facilities": {"pkey": "facility_id", "time_col": None, "columns": []}}}
            run.targets = {("site-success", 2): {"val": 0.45375}}
            # Simulate overfit raw entity reference (0.50556) while zero-feature constant is ~0.418
            run.refs = {("site-success", 1): {"val": 0.500}, ("site-success", 2): {"val": 0.50556}}
            run.prev_sql = {}
            run.anchor_sql = {}
            run.extracted_sqls = {}
            run.stored_program_sql = {}
            run.task_tried = {}
            run.incumbent_frames = {}
            run.incumbent_work = {}
            run._typed_ref_cache = {}
            run._zero_feature_cache = {}
            run._schema_summary_cache = ""
            run.gmem = None
            run.tecod = None

            y_tr = np.array([0.0, 1.0] * 30, dtype=float)
            y_va = np.array([0.1, 0.9] * 15, dtype=float)  # zero-feature constant pred ~0.5 -> MAE = 0.40
            seeds = {
                "train": pd.DataFrame({"facility_id": list(range(60)), "seed_time": pd.to_datetime(["2018-01-01"] * 60), "y": y_tr}),
                "train_sample": pd.DataFrame({"facility_id": list(range(60)), "seed_time": pd.to_datetime(["2018-01-01"] * 60), "y": y_tr}),
                "val": pd.DataFrame({"facility_id": list(range(30)), "seed_time": pd.to_datetime(["2019-01-01"] * 30), "y": y_va}),
            }
            cval = run.zero_feature_val("site-success", seeds, k=1)
            self.assertAlmostEqual(cval, 0.40, places=2)

            # 1) finish() at k=1 with sub-constant best_val (0.43 > 0.40) defers anchor_sql instead of locking it!
            middle = Mock()
            middle.post.return_value = {"extraction": {"input_tokens": 0, "output_tokens": 0}, "features": [], "program": {"task": "site-success"}}
            sub_sql = "SELECT s.facility_id, s.seed_time, 1.0 AS weak_col FROM {seeds} s"
            st_k1 = {
                "rec": {
                    "arm": "mavra-v11", "run": 1, "task": "site-success", "k": 1, "agent": "site_success-agent",
                    "session": "s1", "attempt": 1, "metric": "mae", "higher_is_better": False,
                    "llm": [], "tools": [], "validations": [{"tool_i": 0, "sql": sub_sql, "val": 0.43, "leak": False, "columns": ["weak_col"]}],
                    "stop": "patience", "error": None, "final_sql": sub_sql, "best_val": 0.43,
                    "agent_seconds": 1.0, "audit_seconds": 0.1,
                },
                "msgs": [], "chosen": None, "gmem_tokens": [0, 0], "part": "site_success-k1",
            }
            with patch.object(harness.psycopg, "connect"), patch.object(harness, "copy_rows"):
                rec_out1 = run.finish("site-success", 1, seeds, middle, st_k1)
            self.assertNotIn("site-success", run.anchor_sql)
            self.assertIn("anchor_c1_deferred", rec_out1)

            # 2) At k=2, even though refs[('site-success', 2)]['val'] = 0.50556 > 0.45375 and fallback is None,
            # zero_feature_val (~0.40) < 0.45375 triggers below_ref_warm and exposes validate_features!
            seen_tool_sets = []

            def capture_llm(msgs, specs):
                seen_tool_sets.append({s["function"]["name"] for s in specs})
                return {
                    "message": {"role": "assistant", "content": "", "tool_calls": [{"id": "c1", "function": {"name": "validate_features", "arguments": json.dumps({"sql": sub_sql})}}]}
                    if len(seen_tool_sets) == 1 else
                    {"role": "assistant", "content": "", "tool_calls": [{"id": "c2", "function": {"name": "submit", "arguments": "{}"}}]},
                    "finish_reason": "tool_calls", "model": "mock", "input_tokens": 10, "output_tokens": 5,
                    "cached_tokens": 0, "reasoning_tokens": 0, "invalid_responses": [], "seconds": 0.01,
                    "discarded": 0, "discarded_tokens": 0, "retries": 0, "retry_seconds": 0.0,
                }

            run.llm = Mock()
            run.llm.chat.side_effect = capture_llm
            run.llm.history = lambda m: m
            inc_tr = pd.DataFrame({"weak_col": np.linspace(0.0, 1.0, 60)})
            inc_va = pd.DataFrame({"weak_col": np.linspace(0.0, 1.0, 30)})
            run.incumbent_frames[("site-success", 2)] = {
                "audit": "clean", "previous": (1, sub_sql),
                "train_seeds": seeds["train_sample"][["facility_id", "seed_time", "y"]].copy(),
                "valid_seeds": seeds["val"][["facility_id", "seed_time", "y"]].copy(),
                "sql": sub_sql, "val": 0.45375, "train": inc_tr, "valid": inc_va, "importance": [("weak_col", 1.0)],
            }
            middle.call.return_value = {"features": []}
            with patch.object(harness, "features", side_effect=[(inc_tr, 0.01), (inc_va, 0.01)]), \
                 patch.object(run, "enforce_seed_row_independence", return_value=(None, None)), \
                 patch.object(run, "audit", return_value={"result": "clean"}), \
                 patch("feature_selection.select_subset", return_value={"chosen": {"columns": ["weak_col"], "val": 0.45375, "importance": [("weak_col", 1.0)]}}):
                st_k2 = run.explore("site-success", 2, seeds, middle)
            self.assertIn("validate_features", seen_tool_sets[0])
            self.assertIn("trails the single-table reference", st_k2["msgs"][1]["content"])


if __name__ == "__main__":
    unittest.main()
