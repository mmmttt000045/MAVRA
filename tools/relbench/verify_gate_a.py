#!/usr/bin/env python3
"""Airgapped zero-LLM Gate A & dry-run smoke verifier for Stage 1 (mavra-v11).

Guarantees $0.00 API spend:
1. Blocks all non-loopback TCP connections at the Python socket layer.
2. Starts a local 127.0.0.1 mock OpenAI-compatible HTTP server and points both
   Python `harness.Llm` and Rust `mavra --extractor deepseek` strictly at it
   with a dummy key (`mock-zero-spend-key`).
3. Clones and force-drops at most ONE temporary PostgreSQL database at a time to
   bound temporary disk usage.
4. Evaluates strictly on `train_sample` and `val` splits (never reads `test.parquet`
   for model/feature selection or gating).

Example (from repo root):
  python3 tools/relbench/verify_gate_a.py \
    --v10-root results/relbench-v10 \
    --data-root results/relbench-data \
    --mid-bin ./target/release/mavra \
    --out results/relbench/gate-a-report.json
"""
import argparse
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import shutil
import socket
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)


# ───────────────────────── 1. Hard Loopback Airgap ─────────────────────────

_ORIG_CONNECT = socket.socket.connect
_ORIG_CREATE_CONN = socket.create_connection
_ALLOWED_HOSTS = {"127.0.0.1", "::1", "localhost", "::ffff:127.0.0.1"}
_BLOCKED_ATTEMPTS = []


def _check_loopback_addr(address):
    if isinstance(address, (str, bytes)):
        return  # UNIX domain socket (e.g. local PostgreSQL)
    if isinstance(address, tuple) and len(address) >= 1:
        host = str(address[0]).strip()
        if host in _ALLOWED_HOSTS or host.startswith("127."):
            return
        _BLOCKED_ATTEMPTS.append(host)
        raise RuntimeError(f"AIRGAP VIOLATION: blocked external connection to {address!r}")


def _guarded_connect(self, address):
    _check_loopback_addr(address)
    return _ORIG_CONNECT(self, address)


def _guarded_create_connection(address, *args, **kwargs):
    _check_loopback_addr(address)
    return _ORIG_CREATE_CONN(address, *args, **kwargs)


def install_loopback_airgap():
    socket.socket.connect = _guarded_connect
    socket.create_connection = _guarded_create_connection


# ───────────────────────── 2. Local Mock LLM Server ─────────────────────────

class MockLlmState:
    def __init__(self):
        self.lock = threading.Lock()
        self.planner_calls = 0
        self.extractor_calls = 0
        self.requests_log = []


def _build_mock_handler(state: MockLlmState):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, fmt, *args):
            return

        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length).decode("utf-8", errors="replace")
            body = json.loads(raw) if raw else {}
            msgs = body.get("messages") or []
            tools = body.get("tools") or []
            tool_names = [t.get("function", {}).get("name") for t in tools]
            sys_text = "\n".join(str(m.get("content") or "") for m in msgs if m.get("role") == "system")
            user_texts = [str(m.get("content") or "") for m in msgs if m.get("role") == "user"]
            tool_msgs = [m for m in msgs if m.get("role") == "tool"]

            with state.lock:
                is_extractor = ("feature definition extractor" in sys_text.lower()) or (not tools and any("submitted_sql" in u for u in user_texts))
                if is_extractor:
                    state.extractor_calls += 1
                    reply_msg = self._extractor_reply(user_texts)
                else:
                    state.planner_calls += 1
                    reply_msg = self._planner_reply(sys_text, user_texts, tool_msgs, tool_names)
                state.requests_log.append({
                    "path": self.path,
                    "kind": "extractor" if is_extractor else "planner",
                    "tool_names": tool_names,
                    "n_tool_msgs": len(tool_msgs),
                })

            resp = {
                "id": f"mock-{int(time.time() * 1000)}",
                "object": "chat.completion",
                "model": body.get("model") or "mock-deepseek",
                "choices": [{"index": 0, "finish_reason": "tool_calls" if reply_msg.get("tool_calls") else "stop", "message": reply_msg}],
                "usage": {"prompt_tokens": 120, "completion_tokens": 40, "total_tokens": 160},
            }
            payload = json.dumps(resp, ensure_ascii=False).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

        def _extractor_reply(self, user_texts):
            blob = "\n".join(user_texts)
            features = []
            if "badge_cnt_all" in blob:
                features.append({
                    "column": "badge_cnt_all",
                    "name": "user_badges_all",
                    "definition": "Total badges earned by user at or before seed_time",
                    "fact": "badges",
                    "measure": "count(*)",
                    "grain": ["id"],
                    "time": {"role": "badge_date", "fact_col": "badges.date", "strategy": "column", "grain": "day"},
                    "joins": [],
                    "filters": {},
                    "entity": {"table": "users", "key": "id", "via": "badges.userid", "window_days": None, "anchor": None},
                    "empty": "zero",
                })
            elif "post_cnt_all" in blob:
                features.append({
                    "column": "post_cnt_all",
                    "name": "user_posts_all",
                    "definition": "Total posts authored by user at or before seed_time",
                    "fact": "posts",
                    "measure": "count(*)",
                    "grain": ["id"],
                    "time": {"role": "post_date", "fact_col": "posts.creationdate", "strategy": "column", "grain": "day"},
                    "joins": [],
                    "filters": {},
                    "entity": {"table": "users", "key": "id", "via": "posts.owneruserid", "window_days": None, "anchor": None},
                    "empty": "zero",
                })
            return {"role": "assistant", "content": json.dumps({"features": features}, ensure_ascii=False)}

        def _planner_reply(self, sys_text, user_texts, tool_msgs, tool_names):
            first_user = user_texts[0] if user_texts else ""
            is_badge = "user-badge" in first_user
            m_ec = re.search(r"\(column `([a-z0-9_]+)` in the seed tables\)", sys_text)
            id_col = m_ec.group(1) if m_ec else ("userid" if is_badge else "owneruserid")

            def tc(name, args):
                return {
                    "role": "assistant",
                    "content": f"Executing {name}.",
                    "tool_calls": [{
                        "id": f"call_{name}_{len(tool_msgs)}",
                        "type": "function",
                        "function": {"name": name, "arguments": json.dumps(args)},
                    }],
                }

            # Warm cutoff (validate_additions exposed)
            if "validate_additions" in tool_names:
                if len(tool_msgs) == 0:
                    # Step 1: Intentionally probe task.* schema ban to verify forbid_task_schema guardrail!
                    bad_sql = (
                        f"SELECT s.{id_col}, s.seed_time, 1.0::double precision AS leak_probe "
                        f"FROM {{seeds}} s LEFT JOIN task.user_badge_train t ON t.userid = s.{id_col}"
                    )
                    return tc("validate_additions", {"sql": bad_sql})
                if len(tool_msgs) == 1:
                    if not is_badge:
                        clean_add = (
                            f"SELECT s.{id_col}, s.seed_time, "
                            f"ln(1.0 + coalesce(c.c_cnt, 0))::double precision AS log_comments_all "
                            f"FROM {{seeds}} s LEFT JOIN LATERAL ("
                            f"  SELECT count(*) AS c_cnt FROM public.comments c "
                            f"  WHERE c.userid = s.{id_col} AND c.creationdate <= s.seed_time"
                            f") c ON true"
                        )
                    else:
                        # Uninformative parity column on user-badge k=2 (whose k=1 SQL already includes post_cnt_all,
                        # so cross_task_start_union deduplicates user_posts_all and k=2 deterministically triggers dedup_unchanged_learn)
                        clean_add = (
                            f"SELECT s.{id_col}, s.seed_time, "
                            f"((s.{id_col} % 2)::double precision) AS parity_probe "
                            f"FROM {{seeds}} s"
                        )
                    return tc("validate_additions", {"sql": clean_add})
                if "submit" in tool_names:
                    return tc("submit", {})
                return tc("validate_additions", {"sql": f"SELECT s.{id_col}, s.seed_time, 0.0::double precision AS z FROM {{seeds}} s"})

            # Cold cutoff (validate_features)
            if len(tool_msgs) == 0 and "validate_features" in tool_names:
                if is_badge:
                    sql = (
                        f"SELECT s.{id_col}, s.seed_time, "
                        "coalesce(b.badge_cnt_all, 0)::double precision AS badge_cnt_all, "
                        "coalesce(b.badge_cnt_90d, 0)::double precision AS badge_cnt_90d, "
                        "coalesce(p.post_cnt_all, 0)::double precision AS post_cnt_all "
                        "FROM {seeds} s "
                        "LEFT JOIN LATERAL ("
                        "  SELECT count(*) AS badge_cnt_all, "
                        "         count(*) FILTER (WHERE b.date > s.seed_time - interval '90 days') AS badge_cnt_90d "
                        f"  FROM public.badges b WHERE b.userid = s.{id_col} AND b.date <= s.seed_time"
                        ") b ON true "
                        "LEFT JOIN LATERAL ("
                        "  SELECT count(*) AS post_cnt_all "
                        f"  FROM public.posts p WHERE p.owneruserid = s.{id_col} AND p.creationdate <= s.seed_time"
                        ") p ON true"
                    )
                else:
                    sql = (
                        f"SELECT s.{id_col}, s.seed_time, "
                        "coalesce(p.post_cnt_all, 0)::double precision AS post_cnt_all, "
                        "coalesce(p.post_cnt_90d, 0)::double precision AS post_cnt_90d "
                        "FROM {seeds} s "
                        "LEFT JOIN LATERAL ("
                        "  SELECT count(*) AS post_cnt_all, "
                        "         count(*) FILTER (WHERE p.creationdate > s.seed_time - interval '90 days') AS post_cnt_90d "
                        f"  FROM public.posts p WHERE p.owneruserid = s.{id_col} AND p.creationdate <= s.seed_time"
                        ") p ON true"
                    )
                return tc("validate_features", {"sql": sql})
            if "submit" in tool_names:
                return tc("submit", {})
            return {"role": "assistant", "content": "Done."}

    return Handler


def start_mock_llm():
    state = MockLlmState()
    srv = ThreadingHTTPServer(("127.0.0.1", 0), _build_mock_handler(state))
    port = srv.server_address[1]
    th = threading.Thread(target=srv.serve_forever, daemon=True)
    th.start()
    return srv, port, state


def resolve_admin_db_url(explicit_url=None):
    if explicit_url:
        return explicit_url
    for env_key in ("MAVRA_DB_URL", "AGENTDB_URL"):
        if os.environ.get(env_key):
            return os.environ[env_key]
    if os.path.exists(".env"):
        with open(".env", encoding="utf-8") as fh:
            for line in fh:
                s = line.strip()
                if s.startswith(("MAVRA_DB_URL=", "AGENTDB_URL=")):
                    return s.split("=", 1)[1].strip().strip('"').strip("'")
    return "postgresql://postgres@127.0.0.1:5432/postgres"


def configure_zero_spend_env(admin_url, mock_port, mid_bin):
    for key in list(os.environ):
        if key.startswith(("OPENAI_", "DEEPSEEK_", "ZHIPU_", "ANTHROPIC_")):
            os.environ.pop(key, None)
        if "proxy" in key.lower():
            os.environ.pop(key, None)
    mock_base = f"http://127.0.0.1:{mock_port}"
    os.environ["MAVRA_DB_URL"] = admin_url
    os.environ["AGENTDB_URL"] = admin_url
    os.environ["MAVRA_BIN"] = mid_bin
    os.environ["AGENTDB_MID_BIN"] = mid_bin
    os.environ["DEEPSEEK_API_KEY"] = "mock-zero-spend-key"
    os.environ["DEEPSEEK_BASE_URL"] = mock_base
    os.environ["DEEPSEEK_MODEL"] = "mock-deepseek"
    os.environ["DEEPSEEK_THINKING"] = "disabled"
    return {
        "MAVRA_DB_URL": admin_url,
        "AGENTDB_URL": admin_url,
        "MAVRA_BIN": mid_bin,
        "AGENTDB_MID_BIN": mid_bin,
        "DEEPSEEK_API_KEY": "mock-zero-spend-key",
        "DEEPSEEK_BASE_URL": mock_base,
        "DEEPSEEK_MODEL": "mock-deepseek",
        "DEEPSEEK_THINKING": "disabled",
    }


# ───────────────────────── 3. Verification Phases ─────────────────────────

def run_unit_tests():
    suite = unittest.defaultTestLoader.discover(HERE, pattern="test_*.py")
    buf_stream = open(os.devnull, "w")
    try:
        res = unittest.TextTestRunner(stream=buf_stream, verbosity=0).run(suite)
    finally:
        buf_stream.close()
    return {
        "tests_run": res.testsRun,
        "failures": len(res.failures),
        "errors": len(res.errors),
        "passed": res.wasSuccessful(),
        "failure_details": [f"{tc}: {tb[-400:]}" for tc, tb in (res.failures + res.errors)],
    }


def make_light_run(harness_mod, arm_name, data_dir, prep_dir, db_url, tasks=None, run_id=99):
    import yaml

    run = harness_mod.Run.__new__(harness_mod.Run)
    run.a = SimpleNamespace(
        arm=arm_name, run=run_id, data=data_dir, prep=prep_dir,
        tasks=tasks, cutoffs=None, eval_now=False, smoke=False,
    )
    run.arm = harness_mod.ARMS[arm_name]
    run.url = db_url
    run.timeline = json.load(open(os.path.join(prep_dir, "timeline.json")))
    run.tasks = {t: e for t, e in run.timeline["tasks"].items() if not tasks or t in tasks}
    run.manifest = yaml.safe_load(open(os.path.join(data_dir, "manifest.yaml")))
    run.task_desc = {t: yaml.safe_load(open(os.path.join(data_dir, "tasks", t, "manifest.yaml"))) for t in run.tasks}
    run.refs = {}
    run.prev_sql = {}
    run.anchor_sql = {}
    run.extracted_sqls = {}
    run.stored_program_sql = {}
    run.task_tried = {}
    run._schema_summary_cache = None
    run._typed_ref_cache = {}
    run._zero_feature_cache = {}
    run.incumbent_frames = {}
    run.incumbent_work = {}
    run.targets = {}
    run._fit_ledger = []
    return run


def verify_stack_temp_db(harness_mod, admin_url, data_root):
    data_dir = os.path.join(data_root, "rel-stack")
    prep_dir = os.path.join(data_root, "rel-stack-prep")
    db_name = f"relbench_gatea_stack_{os.getpid()}"
    db_url = f"{harness_mod.base_url(admin_url)}/{db_name}"
    out = {"db": db_name, "typed_views": {}, "schema_check": {}}
    harness_mod.create_run_db(admin_url, "relbench_stack_t1", db_name)
    try:
        r_v10 = make_light_run(harness_mod, "mavra-retry", data_dir, prep_dir, db_url)
        r_v11 = make_light_run(harness_mod, "mavra-v11", data_dir, prep_dir, db_url)
        schema_txt = r_v11.public_schema_summary()
        posts_line = next((ln for ln in schema_txt.splitlines() if ln.startswith("- public.posts ")), "")
        out["schema_check"] = {
            "tables_listed": len(schema_txt.splitlines()),
            "posts_line": posts_line,
            "posts_score_absent": ("score:" not in posts_line),
        }
        seeds = r_v11.seed_tables(1)
        for task in ("user-badge", "user-engagement", "post-votes"):
            if task not in seeds:
                raise RuntimeError(f"Expected rel-stack task {task!r} missing from timeline.json ({list(seeds)})")
            f10, v10_val, rec10 = r_v10.typed_reference_start(task, 1, seeds[task])
            f11, v11_val, rec11 = r_v11.typed_reference_start(task, 1, seeds[task])
            cols10 = list(f10[1].columns) if f10 is not None else []
            cols11 = list(f11[1].columns) if f11 is not None else []
            out["typed_views"][task] = {
                "v10_val": v10_val,
                "v10_chosen": (rec10.get("chosen") or {}).get("kind"),
                "v10_cols": cols10,
                "v11_val": v11_val,
                "v11_chosen": (rec11.get("chosen") or {}).get("kind"),
                "v11_cols": cols11,
                "v11_audit": rec11.get("audit"),
                "surrogates_removed": ("num_accountid" not in cols11 and "cat_displayname" not in cols11 and "cat_body" not in cols11 and "cat_title" not in cols11),
            }
    finally:
        harness_mod.drop_db(admin_url, db_name)
    return out


def verify_stack_mock_smoke(harness_mod, data_root, mock_state: MockLlmState, tmp_root):
    smoke_out = os.path.join(tmp_root, "mock-smoke-stack")
    if os.path.exists(smoke_out):
        shutil.rmtree(smoke_out)
    os.makedirs(smoke_out, exist_ok=True)
    args = SimpleNamespace(
        arm="mavra-v11",
        run=99,
        data=os.path.join(data_root, "rel-stack"),
        prep=os.path.join(data_root, "rel-stack-prep"),
        template="relbench_stack_t1",
        out=smoke_out,
        tasks=["user-badge", "user-engagement"],
        cutoffs=["1", "2"],
        parallel=1,
        port=None,
        keep_db=False,
        targets_from=None,
        llm="deepseek",
        reasoning_effort=None,
        eval_now=False,  # do not run test evaluation for tuning; Run.main runs evaluate_after_run at end
        smoke=False,
    )
    before_ext = mock_state.extractor_calls
    before_plan = mock_state.planner_calls
    t0 = time.time()
    runner = harness_mod.Run(args)
    runner.main()
    elapsed = time.time() - t0

    sessions = {}
    for fn in sorted(os.listdir(os.path.join(smoke_out, "sessions"))):
        if fn.endswith(".json") and not fn.endswith(".partial.json"):
            rec = json.load(open(os.path.join(smoke_out, "sessions", fn)))
            task_schema_blocked = any(
                "do not query schema task directly" in str(v.get("error") or "")
                for v in (rec.get("validations") or [])
            )
            lr = rec.get("learning") or {}
            sessions[fn[:-5]] = {
                "stop": rec.get("stop"),
                "best_val": rec.get("best_val"),
                "audit": (rec.get("audit") or {}).get("result"),
                "llm_calls": (rec.get("totals") or {}).get("llm_calls"),
                "learn_tokens": int(lr.get("input_tokens") or 0) + int(lr.get("output_tokens") or 0),
                "learning_skipped": lr.get("skipped"),
                "task_schema_blocked": task_schema_blocked,
                "definitions_offered": (rec.get("memory_select") or {}).get("definitions_offered"),
            }
    features_store = json.load(open(os.path.join(smoke_out, "features.json")))
    expected_sessions = {"user_badge-k1", "user_badge-k2", "user_engagement-k1", "user_engagement-k2"}
    if set(sessions) != expected_sessions:
        raise RuntimeError(f"Expected 4 smoke sessions {sorted(expected_sessions)}, got {sorted(sessions)}")
    if not any(s.get("learning_skipped") == "unchanged_sql_already_extracted" and s.get("learn_tokens") == 0 for s in sessions.values()):
        raise RuntimeError(f"Expected at least one k=2 session to exercise dedup_unchanged_learn: {sessions}")
    if not all(sessions[k2].get("task_schema_blocked") for k2 in ("user_badge-k2", "user_engagement-k2")):
        raise RuntimeError(f"Expected both k=2 sessions to block task.* schema probe: {sessions}")
    return {
        "elapsed_seconds": round(elapsed, 2),
        "planner_calls": mock_state.planner_calls - before_plan,
        "extractor_calls": mock_state.extractor_calls - before_ext,
        "published_features_count": len(features_store.get("features") or features_store if isinstance(features_store, (dict, list)) else []),
        "sessions": sessions,
    }


def verify_trial_temp_db(harness_mod, admin_url, data_root, v10_root):
    from feature_selection import evaluate_dual_gate

    data_dir = os.path.join(data_root, "rel-trial")
    prep_dir = os.path.join(data_root, "rel-trial-prep")
    db_name = f"relbench_gatea_trial_{os.getpid()}"
    db_url = f"{harness_mod.base_url(admin_url)}/{db_name}"
    out = {
        "db": db_name,
        "typed_views": {},
        "bug_b_r3_site_success_k1": {},
        "dts_materialized_archetype_k1": {},
        "v10_warm_dual_gate_replay": [],
    }
    harness_mod.create_run_db(admin_url, "relbench_trial_t1", db_name)
    try:
        r_v10 = make_light_run(harness_mod, "mavra-retry", data_dir, prep_dir, db_url)
        r_v11 = make_light_run(harness_mod, "mavra-v11", data_dir, prep_dir, db_url)
        seeds_k1 = r_v11.seed_tables(1)

        # 3a. Clean typed attributes on rel-trial k=1
        for task in ("site-success", "study-adverse", "study-outcome"):
            if task not in seeds_k1:
                continue
            f10, v10_val, rec10 = r_v10.typed_reference_start(task, 1, seeds_k1[task])
            f11, v11_val, rec11 = r_v11.typed_reference_start(task, 1, seeds_k1[task])
            cols10 = list(f10[1].columns) if f10 is not None else []
            cols11 = list(f11[1].columns) if f11 is not None else []
            out["typed_views"][task] = {
                "v10_val": v10_val,
                "v10_chosen": (rec10.get("chosen") or {}).get("kind"),
                "v10_cols_n": len(cols10),
                "v11_val": v11_val,
                "v11_chosen": (rec11.get("chosen") or {}).get("kind"),
                "v11_cols": cols11,
                "v11_audit": rec11.get("audit"),
                "high_card_hashes_removed": all(
                    bad not in cols11 for bad in ("cat_name", "cat_zip", "cat_brief_title", "cat_official_title", "cat_criteria")
                ),
            }

        # 3b. Direct replay of Bug B: v10-r3 site_success-k1.json Attempt 1 vs Attempt 2 constant fallback
        r3_ss_k1 = os.path.join(v10_root, "mavra-retry-rel-trial-r3", "sessions", "site_success-k1.json")
        if os.path.exists(r3_ss_k1):
            rec_r3 = json.load(open(r3_ss_k1))
            other_a1 = (rec_r3.get("other_attempts") or [{}])[0]
            sql_a1 = other_a1.get("final_sql")
            sql_a2 = rec_r3.get("final_sql")
            s_ss = seeds_k1["site-success"]
            ec_ss = r_v11.tasks["site-success"]["entity_col"].lower()
            yc_ss = r_v11.tasks["site-success"]["target_col"].lower()
            tt_ss = r_v11.tasks["site-success"]["task_type"]
            xtr1, s1_tr = harness_mod.features(db_url, sql_a1, "task.site_success_train_sample", s_ss["train_sample"], ec_ss, timeout_s=180)
            xva1, s1_va = harness_mod.features(db_url, sql_a1, "task.site_success_val", s_ss["val"], ec_ss, timeout_s=180)
            p1, _, _ = harness_mod.train_predict(tt_ss, xtr1, s_ss["train_sample"][yc_ss], xva1)
            val1 = harness_mod.score(tt_ss, s_ss["val"][yc_ss], p1)
            aud1 = r_v11.audit("site-success", 1, sql_a1, s_ss)

            xtr2, _ = harness_mod.features(db_url, sql_a2, "task.site_success_train_sample", s_ss["train_sample"], ec_ss, timeout_s=180)
            xva2, _ = harness_mod.features(db_url, sql_a2, "task.site_success_val", s_ss["val"], ec_ss, timeout_s=180)
            p2, _, _ = harness_mod.train_predict(tt_ss, xtr2, s_ss["train_sample"][yc_ss], xva2)
            val2 = harness_mod.score(tt_ss, s_ss["val"][yc_ss], p2)

            out["bug_b_r3_site_success_k1"] = {
                "attempt1_varying_features": int(xtr1.shape[1]),
                "attempt1_informative": bool(r_v11.start_is_informative(xtr1)),
                "attempt1_sql_seconds": round(s1_tr + s1_va, 2),
                "attempt1_val": round(val1, 6),
                "attempt1_audit": aud1.get("result"),
                "attempt2_constant_features": int(xtr2.shape[1]),
                "attempt2_informative": bool(r_v11.start_is_informative(xtr2)),
                "attempt2_val": round(val2, 6),
                "v10_selected": "attempt2_constant_fallback",
                "v11_selected": "attempt1_varying" if (r_v11.start_is_informative(xtr1) and not r_v11.start_is_informative(xtr2)) else "unexpected",
            }

        # 3c. Benchmark fast `WITH dts AS MATERIALIZED` 2-hop M:N peer-prior SQL on study-outcome k=1
        if "study-outcome" in seeds_k1:
            try:
                s_so = seeds_k1["study-outcome"]
                ec_so = r_v11.tasks["study-outcome"]["entity_col"].lower()
                yc_so = r_v11.tasks["study-outcome"]["target_col"].lower()
                tt_so = r_v11.tasks["study-outcome"]["task_type"]
                sp_fks = {k0.lower(): str(v0).lower() for k0, v0 in (r_v11.manifest["tables"]["sponsors_studies"].get("fkeys") or {}).items()}
                sp_col = next((col for col in sp_fks if col != "nct_id"), "sponsor_id")
                dts_sql = f"""
WITH dts AS MATERIALIZED (
    SELECT DISTINCT seed_time FROM {{seeds}}
),
study_out AS MATERIALIZED (
    SELECT oa.nct_id,
           max(oa.date) AS resolved_date,
           min(CASE WHEN oa.p_value >= 0 AND oa.p_value <= 1 THEN oa.p_value END) AS min_p
    FROM public.outcome_analyses oa
    JOIN public.outcomes o ON o.id = oa.outcome_id
    WHERE o.outcome_type = 'Primary' AND oa.date IS NOT NULL
    GROUP BY oa.nct_id
),
sponsor_prior AS MATERIALIZED (
    SELECT dts.seed_time,
           ss.{sp_col} AS sp_key,
           count(*) AS n_hist,
           sum(CASE WHEN so.min_p < 0.05 THEN 1.0 ELSE 0.0 END) AS pos_hist
    FROM dts
    JOIN study_out so ON so.resolved_date <= dts.seed_time
    JOIN public.sponsors_studies ss ON ss.nct_id = so.nct_id AND ss.date <= dts.seed_time
    GROUP BY dts.seed_time, ss.{sp_col}
)
SELECT s.{ec_so},
       s.seed_time,
       coalesce(ln(1.0 + greatest(st.enrollment, 0)), 0.0)::double precision AS log_enrollment,
       coalesce(extract(epoch FROM (s.seed_time - st.start_date)) / 86400.0, 0.0)::double precision AS study_age_days,
       coalesce(sp.max_sp_rate, 0.5)::double precision AS max_sponsor_hit_rate,
       coalesce(sp.sum_sp_n, 0.0)::double precision AS sum_sponsor_hist_n
FROM {{seeds}} s
LEFT JOIN public.studies st ON st.nct_id = s.{ec_so} AND st.start_date <= s.seed_time
LEFT JOIN LATERAL (
    SELECT max((p.pos_hist + 5.0 * 0.5) / (p.n_hist + 5.0)) AS max_sp_rate,
           sum(p.n_hist) AS sum_sp_n
    FROM public.sponsors_studies ss0
    LEFT JOIN sponsor_prior p ON p.seed_time = s.seed_time AND p.sp_key = ss0.{sp_col}
    WHERE ss0.nct_id = s.{ec_so} AND ss0.date <= s.seed_time
) sp ON true
"""
                xtr_d, sd1 = harness_mod.features(db_url, dts_sql, "task.study_outcome_train_sample", s_so["train_sample"], ec_so, timeout_s=60)
                xva_d, sd2 = harness_mod.features(db_url, dts_sql, "task.study_outcome_val", s_so["val"], ec_so, timeout_s=60)
                pd_so, _, _ = harness_mod.train_predict(tt_so, xtr_d, s_so["train_sample"][yc_so], xva_d)
                val_d = harness_mod.score(tt_so, s_so["val"][yc_so], pd_so)
                aud_d = r_v11.audit("study-outcome", 1, dts_sql, s_so)
                out["dts_materialized_archetype_k1"] = {
                    "sql_seconds": round(sd1 + sd2, 2),
                    "val_roc_auc": round(val_d, 5),
                    "audit": aud_d.get("result"),
                }
            except Exception as err:
                out["dts_materialized_archetype_k1"] = {"error": str(err)[:300]}

        # 3d. Replay v10 r1..r3 k=2..5 changed SQL transitions against c1 anchor using Dual-Gate (train_sample + val ONLY)
        prev_ts = next(iter(r_v11.tasks.values()))["cutoffs"][0]["test_timestamp"]
        for k in range(2, 6):
            cur_ts = next(iter(r_v11.tasks.values()))["cutoffs"][k - 1]["test_timestamp"]
            r_v11.append(harness_mod.pd.Timestamp(prev_ts), harness_mod.pd.Timestamp(cur_ts))
            prev_ts = cur_ts
            seeds_k = r_v11.seed_tables(k)
            for run_idx in (1, 2, 3):
                sdir = os.path.join(v10_root, f"mavra-retry-rel-trial-r{run_idx}", "sessions")
                if not os.path.isdir(sdir):
                    continue
                for task in ("site-success", "study-adverse", "study-outcome"):
                    f_c1 = os.path.join(sdir, f"{harness_mod.tname(task)}-k1.json")
                    f_ck = os.path.join(sdir, f"{harness_mod.tname(task)}-k{k}.json")
                    if not (os.path.exists(f_c1) and os.path.exists(f_ck)):
                        continue
                    rec1 = json.load(open(f_c1))
                    reck = json.load(open(f_ck))
                    sql1 = rec1.get("final_sql")
                    # If r3 site-success k1 used constant fallback, use Attempt 1's clean varying SQL as the c1 anchor
                    if rec1.get("used_checked_fallback") and rec1.get("other_attempts"):
                        sql1 = rec1["other_attempts"][0].get("final_sql") or sql1
                    sqlk = reck.get("final_sql")
                    if not sql1 or not sqlk or sql1 == sqlk:
                        continue
                    e = r_v11.tasks[task]
                    ec, yc = e["entity_col"].lower(), e["target_col"].lower()
                    higher = harness_mod.metric_of(e["task_type"])[1]
                    sk = seeds_k[task]
                    try:
                        xtr1, _ = harness_mod.features(db_url, sql1, f"task.{harness_mod.tname(task)}_train_sample", sk["train_sample"], ec, timeout_s=180)
                        xva1, _ = harness_mod.features(db_url, sql1, f"task.{harness_mod.tname(task)}_val", sk["val"], ec, timeout_s=180)
                        p1, _, _ = harness_mod.train_predict(e["task_type"], xtr1, sk["train_sample"][yc], xva1)
                        v1 = harness_mod.score(e["task_type"], sk["val"][yc], p1)

                        xtrk, _ = harness_mod.features(db_url, sqlk, f"task.{harness_mod.tname(task)}_train_sample", sk["train_sample"], ec, timeout_s=180)
                        xvak, _ = harness_mod.features(db_url, sqlk, f"task.{harness_mod.tname(task)}_val", sk["val"], ec, timeout_s=180)
                        pk, _, _ = harness_mod.train_predict(e["task_type"], xtrk, sk["train_sample"][yc], xvak)
                        vk = harness_mod.score(e["task_type"], sk["val"][yc], pk)

                        gate = evaluate_dual_gate(
                            xtr1, xtrk, sk["train_sample"][yc], sk["train_sample"]["seed_time"],
                            v1, vk, sk["val"][yc], higher,
                            lambda a, b, c: harness_mod.train_predict(e["task_type"], a, b, c),
                            lambda y, p: harness_mod.score(e["task_type"], y, p),
                            cohort_aware=True,
                        )
                        out["v10_warm_dual_gate_replay"].append({
                            "run": run_idx,
                            "task": task,
                            "k": k,
                            "anchor_c1_val": round(v1, 5),
                            "v10_ck_val": round(vk, 5),
                            "dual_gate_accepted": gate["accepted"],
                            "dual_gate_reason": gate["reason"],
                            "val_margin": round(gate["val_margin"], 5),
                            "holdout_c1": round(gate["holdout_base"], 5) if "holdout_base" in gate else None,
                            "holdout_ck": round(gate["holdout_cand"], 5) if "holdout_cand" in gate else None,
                        })
                    except Exception as err:
                        out["v10_warm_dual_gate_replay"].append({
                            "run": run_idx, "task": task, "k": k, "error": str(err)[:250],
                        })
    finally:
        harness_mod.drop_db(admin_url, db_name)
    return out


def check_leftover_temp_dbs(harness_mod, admin_url):
    import psycopg

    with psycopg.connect(f"{harness_mod.base_url(admin_url)}/postgres", autocommit=True) as con:
        rows = con.execute(
            "SELECT datname FROM pg_database WHERE datname LIKE 'relbench_gatea_%' OR datname LIKE 'relbench_mavra_v11_%'"
        ).fetchall()
    return [r[0] for r in rows]


def verify_v11_r1_site_success_replay(harness_mod, admin_url, data_root, v11_r1_dir):
    """Airgapped $0.00 replay of v11-r1 site_success-k1 Attempt 1 + Attempt 2 + k=2 delta check (train_sample + val ONLY)."""
    data_dir = os.path.join(data_root, "rel-trial")
    prep_dir = os.path.join(data_root, "rel-trial-prep")
    db_name = f"relbench_gatea_v11_1_{os.getpid()}"
    db_url = f"{harness_mod.base_url(admin_url)}/{db_name}"
    f_k1 = os.path.join(v11_r1_dir, "sessions", "site_success-k1.json")
    if not os.path.exists(f_k1):
        raise RuntimeError(f"Missing v11-r1 session file: {f_k1}")
    rec_k1 = json.load(open(f_k1))
    sql_a1 = ((rec_k1.get("memory_union") or {}).get("primary_before") or {}).get("sql") or rec_k1.get("final_sql")
    sql_a2 = ((rec_k1.get("other_attempts") or [{}])[0]).get("final_sql")
    if not sql_a1 or not sql_a2:
        raise RuntimeError("Could not extract Attempt 1 and Attempt 2 SQLs from site_success-k1.json")

    out = {"db": db_name}
    harness_mod.create_run_db(admin_url, "relbench_trial_t1", db_name)
    try:
        r_v11 = make_light_run(harness_mod, "mavra-v11", data_dir, prep_dir, db_url, tasks=["site-success"])
        seeds_k1 = r_v11.seed_tables(1)
        s_ss = seeds_k1["site-success"]
        e = r_v11.tasks["site-success"]
        ec, yc, tt = e["entity_col"].lower(), e["target_col"].lower(), e["task_type"]

        # Proof 1: enforce_seed_row_independence auto-strips pct_* columns from Attempt 1
        xtr1_raw, s1_tr = harness_mod.features(db_url, sql_a1, "task.site_success_train_sample", s_ss["train_sample"], ec, timeout_s=180)
        xva1_raw, s1_va = harness_mod.features(db_url, sql_a1, "task.site_success_val", s_ss["val"], ec, timeout_s=180)
        ri_event, ri_proj = r_v11.enforce_seed_row_independence("site-success", 1, s_ss, sql_a1, xtr1_raw, xva1_raw)
        expected_pct = {"pct_n_all", "pct_dec365", "pct_tenure", "pct_mean_enroll"}
        removed_set = set((ri_event or {}).get("removed_columns") or [])
        if ri_proj is None or not (ri_event or {}).get("accepted") or not expected_pct.issubset(removed_set):
            raise RuntimeError(f"Expected enforce_seed_row_independence to strip {sorted(expected_pct)}, got: {ri_event}")
        proj_sql1, pxtr1, pxva1 = ri_proj
        p1, imp1, _ = r_v11.fit_feature_model(tt, pxtr1, s_ss["train_sample"][yc], pxva1, "replay_a1_clean")
        val1 = harness_mod.score(tt, s_ss["val"][yc], p1)
        aud1 = r_v11.audit("site-success", 1, proj_sql1, s_ss)
        if aud1.get("result") != "clean":
            raise RuntimeError(f"Cleaned Attempt 1 failed audit: {aud1}")
        out["proof_1_row_independence"] = {
            "raw_columns_n": int(xtr1_raw.shape[1]),
            "removed_columns": ri_event.get("removed_columns"),
            "kept_columns_n": int(pxtr1.shape[1]),
            "probe_seeds": ri_event.get("probe_seeds"),
            "clean_a1_val_mae": round(val1, 6),
            "audit": aud1.get("result"),
        }

        # Proof 2: combine_cold_start (Attempt 1 cleaned + Attempt 2) passes check_columns() cleanly
        xtr2, _ = harness_mod.features(db_url, sql_a2, "task.site_success_train_sample", s_ss["train_sample"], ec, timeout_s=180)
        xva2, _ = harness_mod.features(db_url, sql_a2, "task.site_success_val", s_ss["val"], ec, timeout_s=180)
        ri2_ev, ri2_proj = r_v11.enforce_seed_row_independence("site-success", 1, s_ss, sql_a2, xtr2, xva2)
        if ri2_proj is not None:
            sql_a2, xtr2, xva2 = ri2_proj
        p2, imp2, _ = r_v11.fit_feature_model(tt, xtr2, s_ss["train_sample"][yc], xva2, "replay_a2_clean")
        val2 = harness_mod.score(tt, s_ss["val"][yc], p2)
        aud2 = r_v11.audit("site-success", 1, sql_a2, s_ss)
        if aud2.get("result") != "clean":
            raise RuntimeError(f"Attempt 2 failed audit: {aud2}")

        primary_st = {
            "rec": {
                "best_val": val1,
                "final_sql": proj_sql1,
                "higher_is_better": False,
                "validations": [],
                "agent_seconds": 0.0,
                "audit_seconds": 0.0,
            },
            "frames": (proj_sql1, pxtr1, pxva1, imp1),
        }
        other_st = {
            "rec": {"best_val": val2, "final_sql": sql_a2, "attempt": 2},
            "frames": (sql_a2, xtr2, xva2, imp2),
        }
        r_v11.combine_cold_start("site-success", 1, s_ss, primary_st, [other_st])
        mu = primary_st["rec"].get("memory_union") or {}
        if mu.get("error") or mu.get("rejected"):
            raise RuntimeError(f"combine_cold_start failed check_columns or audit: {mu}")
        # Explicitly verify check_columns on the winning k=1 SQL as well
        chk_k1 = {"sql_seconds": 0.0}
        r_v11.check_columns("site-success", 1, primary_st["rec"]["final_sql"], s_ss, primary_st["frames"][2], chk_k1, timeout_s=120)
        out["proof_2_cold_union"] = {
            "attempt1_clean_val": round(val1, 6),
            "attempt2_clean_val": round(val2, 6),
            "attempt2_removed_columns": (ri2_ev or {}).get("removed_columns") or [],
            "union_accepted": bool(mu.get("accepted")),
            "chosen": mu.get("chosen"),
            "final_k1_val": round(primary_st["rec"]["best_val"], 6),
            "final_k1_features_n": int(primary_st["frames"][1].shape[1]),
            "check_columns_error": mu.get("error"),
            "audit": mu.get("audit", "clean"),
        }

        # Proof 3: k=2 prepare_delta (union_sql + check_columns) on the cleaned k=1 base passes cleanly
        t1 = e["cutoffs"][0]["test_timestamp"]
        t2 = e["cutoffs"][1]["test_timestamp"]
        r_v11.append(harness_mod.pd.Timestamp(t1), harness_mod.pd.Timestamp(t2))
        seeds_k2 = r_v11.seed_tables(2)
        s_ss2 = seeds_k2["site-success"]
        base_sql = primary_st["rec"]["final_sql"]
        bxtr2, _ = harness_mod.features(db_url, base_sql, "task.site_success_train_sample", s_ss2["train_sample"], ec, timeout_s=180)
        bxva2, _ = harness_mod.features(db_url, base_sql, "task.site_success_val", s_ss2["val"], ec, timeout_s=180)
        bp2, bimp2, _ = r_v11.fit_feature_model(tt, bxtr2, s_ss2["train_sample"][yc], bxva2, "replay_k2_base")
        bval2 = harness_mod.score(tt, s_ss2["val"][yc], bp2)
        base_k2 = (base_sql, bxtr2, bxva2, bimp2)

        # Replay saved k=2 delta_sql from site_success-k2.json if present, plus a deterministic varying delta SQL
        f_k2 = os.path.join(v11_r1_dir, "sessions", "site_success-k2.json")
        saved_deltas = []
        if os.path.exists(f_k2):
            rec_k2 = json.load(open(f_k2))
            saved_deltas = [v["delta_sql"] for v in (rec_k2.get("validations") or []) if v.get("delta_sql")]
        fallback_delta = (
            f"SELECT s.{ec}, s.seed_time, "
            f"ln(1.0 + coalesce(fs.cnt_180d, 0))::double precision AS replay_log_trials_180d, "
            f"coalesce(fs.cnt_45d, 0)::double precision / (1.0 + coalesce(fs.cnt_365d, 0)) AS replay_vel_45_365 "
            f"FROM {{seeds}} s LEFT JOIN LATERAL ("
            f"  SELECT count(*) FILTER (WHERE fs.date > s.seed_time - interval '180 days') AS cnt_180d, "
            f"         count(*) FILTER (WHERE fs.date > s.seed_time - interval '45 days') AS cnt_45d, "
            f"         count(*) FILTER (WHERE fs.date > s.seed_time - interval '365 days') AS cnt_365d "
            f"  FROM public.facilities_studies fs WHERE fs.facility_id = s.{ec} AND fs.date <= s.seed_time"
            f") fs ON true"
        )
        tested_deltas = []
        any_reproduced = False
        for idx, dsql in enumerate([*saved_deltas[:2], fallback_delta]):
            dev = {}
            try:
                comb_sql, cxt, cxv = r_v11.prepare_delta("site-success", 2, s_ss2, base_k2, dsql, dev)
                caud = r_v11.audit("site-success", 2, comb_sql, s_ss2)
                if dev.get("values_reproduced") and caud.get("result") == "clean":
                    any_reproduced = True
                tested_deltas.append({
                    "index": idx,
                    "source": "saved_v11_r1_k2" if idx < len(saved_deltas[:2]) else "synthetic_clean_delta",
                    "values_reproduced": bool(dev.get("values_reproduced")),
                    "features_n": int(cxt.shape[1]),
                    "added_columns": dev.get("added_columns"),
                    "audit": caud.get("result"),
                })
            except Exception as err:
                if "extended SQL differs" in str(err):
                    raise RuntimeError(f"check_columns STILL failed on cleaned k=2 base: {err}")
                tested_deltas.append({
                    "index": idx,
                    "source": "saved_v11_r1_k2" if idx < len(saved_deltas[:2]) else "synthetic_clean_delta",
                    "non_check_columns_rejection": str(err)[:250],
                })
        if not any_reproduced:
            raise RuntimeError(f"Expected at least one k=2 validate_additions query to reproduce & pass audit: {tested_deltas}")
        out["proof_3_k2_validate_additions"] = {
            "k2_base_val_mae": round(bval2, 6),
            "tested_deltas": tested_deltas,
        }
    finally:
        harness_mod.drop_db(admin_url, db_name)
    return out


def verify_v11_2_adverse_replay(harness_mod, admin_url, data_root, v11_2_r1_dir):
    """Airgapped $0.00 replay of v11.2 k=1 rel-trial sessions with v11.4 3-way combine_cold_start (train_sample + val ONLY)."""
    data_dir = os.path.join(data_root, "rel-trial")
    prep_dir = os.path.join(data_root, "rel-trial-prep")
    db_name = f"relbench_gatea_v11_4_{os.getpid()}"
    db_url = f"{harness_mod.base_url(admin_url)}/{db_name}"
    sessions_dir = os.path.join(v11_2_r1_dir, "sessions")
    for fn in ("study_adverse-k1.json", "site_success-k1.json", "study_outcome-k1.json"):
        p = os.path.join(sessions_dir, fn)
        if not os.path.exists(p):
            raise RuntimeError(f"Missing v11.2 session file: {p}")

    out = {"db": db_name, "tasks": {}, "prompt_and_guard_checks": {}}
    saved_run_id = int(json.load(open(os.path.join(sessions_dir, "site_success-k1.json"))).get("run", 1))
    harness_mod.create_run_db(admin_url, "relbench_trial_t1", db_name)
    try:
        r_v11 = make_light_run(harness_mod, "mavra-v11", data_dir, prep_dir, db_url, run_id=saved_run_id)
        seeds_k1 = r_v11.seed_tables(1)

        # Check prompt de-bloat & constant baseline guards on live schema (train_sample + val ONLY)
        sys_sa = r_v11.system_prompt("study-adverse", 1, seeds_k1["study-adverse"])
        sys_ss = r_v11.system_prompt("site-success", 1, seeds_k1["site-success"])
        const_ss = r_v11.zero_feature_val("site-success", seeds_k1["site-success"], k=1)
        cmsg_ss = r_v11.constant_start_message("mae", const_ss)
        if "parsed numeric bounds" in sys_sa or "is overfitting noise" in cmsg_ss:
            raise RuntimeError("De-bloated v11.4 prompt still contains deprecated v11.3/v11.2 phrases")
        out["prompt_and_guard_checks"] = {
            "study_adverse_sys_chars": len(sys_sa),
            "site_success_sys_chars": len(sys_ss),
            "site_success_zero_feature_val": round(const_ss, 6),
            "actionable_constant_msg": ("add missing relational signals rather than deleting columns" in cmsg_ss),
            "no_lateral_rule": ("NEVER use correlated `LEFT JOIN LATERAL`" in sys_sa),
            "facilities_bans_mod_365": ("do NOT use `MOD(..., 365.25)` anywhere" in sys_ss),
        }

        for task, fn in (
            ("study-adverse", "study_adverse-k1.json"),
            ("site-success", "site_success-k1.json"),
            ("study-outcome", "study_outcome-k1.json"),
        ):
            rec_k1 = json.load(open(os.path.join(sessions_dir, fn)))
            sql_p = ((rec_k1.get("memory_union") or {}).get("primary_before") or {}).get("sql") or rec_k1.get("final_sql")
            sql_o = ((rec_k1.get("other_attempts") or [{}])[0]).get("final_sql")
            if not sql_p or not sql_o:
                raise RuntimeError(f"Could not extract Attempt 1 & Attempt 2 SQLs from {fn}")

            s_t = seeds_k1[task]
            e = r_v11.tasks[task]
            ec, yc, tt = e["entity_col"].lower(), e["target_col"].lower(), e["task_type"]
            higher = harness_mod.metric_of(tt)[1]

            # 1. Typed reference start (cached clean entity view if informative)
            r_frames, r_val, r_rec = r_v11.typed_reference_start(task, 1, s_t)
            ref_frames = r_frames if (r_frames is not None and r_v11.start_is_informative(r_frames[1])) else None

            # 2. Evaluate primary & alternate attempts on (train_sample, val) ONLY
            tbl_tr = f"task.{harness_mod.tname(task)}_train_sample"
            tbl_va = f"task.{harness_mod.tname(task)}_val"
            pxtr, _ = harness_mod.features(db_url, sql_p, tbl_tr, s_t["train_sample"], ec, timeout_s=240)
            pxva, _ = harness_mod.features(db_url, sql_p, tbl_va, s_t["val"], ec, timeout_s=240)
            ri_p, proj_p = r_v11.enforce_seed_row_independence(task, 1, s_t, sql_p, pxtr, pxva)
            if proj_p is not None:
                sql_p, pxtr, pxva = proj_p
            pp, pimp, _ = r_v11.fit_feature_model(tt, pxtr, s_t["train_sample"][yc], pxva, f"replay_{task}_p")
            val_p = harness_mod.score(tt, s_t["val"][yc], pp)

            dxtr, _ = harness_mod.features(db_url, sql_o, tbl_tr, s_t["train_sample"], ec, timeout_s=240)
            dxva, _ = harness_mod.features(db_url, sql_o, tbl_va, s_t["val"], ec, timeout_s=240)
            ri_o, proj_o = r_v11.enforce_seed_row_independence(task, 1, s_t, sql_o, dxtr, dxva)
            if proj_o is not None:
                sql_o, dxtr, dxva = proj_o
            dp, dimp, _ = r_v11.fit_feature_model(tt, dxtr, s_t["train_sample"][yc], dxva, f"replay_{task}_o")
            val_o = harness_mod.score(tt, s_t["val"][yc], dp)

            primary_st = {
                "rec": {
                    "best_val": val_p,
                    "final_sql": sql_p,
                    "higher_is_better": higher,
                    "validations": [],
                    "agent_seconds": 0.0,
                    "audit_seconds": 0.0,
                },
                "frames": (sql_p, pxtr, pxva, pimp),
            }
            if ref_frames is not None:
                primary_st["ref_frames"] = ref_frames
            other_st = {
                "rec": {"best_val": val_o, "final_sql": sql_o, "attempt": 1},
                "frames": (sql_o, dxtr, dxva, dimp),
            }
            r_v11.combine_cold_start(task, 1, s_t, primary_st, [other_st])
            mu = primary_st["rec"].get("memory_union") or {}
            if mu.get("error") or mu.get("rejected"):
                raise RuntimeError(f"{task} combine_cold_start failed check_columns/row-ind/audit: {mu}")
            if mu.get("accepted"):
                # combine_cold_start already verified check_columns + enforce_seed_row_independence + Run.audit on final_sql
                aud_final = {"result": mu.get("audit")}
            else:
                chk = {"sql_seconds": 0.0}
                r_v11.check_columns(task, 1, primary_st["rec"]["final_sql"], s_t, primary_st["frames"][2], chk, timeout_s=120)
                aud_final = r_v11.audit(task, 1, primary_st["rec"]["final_sql"], s_t)
            if aud_final.get("result") != "clean":
                raise RuntimeError(f"{task} final SQL failed audit: {aud_final}")

            same_frames_v11_2_val = None
            if task == "site-success":
                # Prove bit-for-bit parity with cold_union_typed_ref=False on the exact same materialized frames (0 SQL scans)
                from feature_selection import complementary_pool, select_union
                xt2, xv2, _, _ = complementary_pool(pxtr, pxva, dxtr, dxva, dimp)
                sel2 = select_union(
                    xt2, s_t["train_sample"][yc], xv2, s_t["val"][yc], list(pxtr),
                    val_p, higher,
                    lambda a, b, c: r_v11.fit_feature_model(tt, a, b, c, "v11_2_parity_check"),
                    lambda y, p: harness_mod.score(tt, y, p),
                    max_features=harness_mod.MAX_FEATURES,
                    seed_times=s_t["train_sample"]["seed_time"],
                    cohort_aware=False,
                )
                same_frames_v11_2_val = round(float(sel2["chosen"]["val"]), 6)

            out["tasks"][task] = {
                "v11_2_saved_best_val": round(float(rec_k1.get("best_val")), 6),
                "primary_val_before": round(val_p, 6),
                "other_val_before": round(val_o, 6),
                "entity_ref_informative": ref_frames is not None,
                "entity_ref_val": round(r_val, 6) if r_val is not None else None,
                "ref_offered": mu.get("ref_offered", 0),
                "fallback_2way": mu.get("fallback_2way"),
                "union_accepted": bool(mu.get("accepted")),
                "chosen_spec": (mu.get("chosen") or {}).get("name"),
                "v11_4_final_val": round(float(primary_st["rec"]["best_val"]), 6),
                "v11_2_same_frames_val": same_frames_v11_2_val,
                "v11_4_features_n": int(primary_st["frames"][1].shape[1]),
                "audit": aud_final.get("result"),
            }

        # Key assertions on study-adverse & site-success
        sa_res = out["tasks"]["study-adverse"]
        ss_res = out["tasks"]["site-success"]
        if sa_res["ref_offered"] <= 0:
            raise RuntimeError(f"Expected ref_frames to offer missing studies columns on v11.2 study-adverse: {sa_res}")
        if not (sa_res["v11_4_final_val"] < sa_res["primary_val_before"]):
            raise RuntimeError(f"Expected 3-way union to strictly improve v11.2 study-adverse k1 val: {sa_res}")
        if ss_res["entity_ref_informative"] is not False or ss_res["ref_offered"] != 0:
            raise RuntimeError(f"Expected site-success entity_ref_informative == False and ref_offered == 0: {ss_res}")
        if ss_res["v11_4_final_val"] != ss_res["v11_2_same_frames_val"]:
            raise RuntimeError(f"Expected exact 0.0 parity vs v11.2 union on identical site-success frames: {ss_res}")
        if not (ss_res["v11_4_final_val"] < ss_res["primary_val_before"] and abs(ss_res["v11_4_final_val"] - ss_res["v11_2_saved_best_val"]) < 2e-3):
            raise RuntimeError(f"Expected site-success k1 union to match v11.2 within parallel-agg float tolerance: {ss_res}")
    finally:
        harness_mod.drop_db(admin_url, db_name)
    return out


def main():
    ap = argparse.ArgumentParser(description="Zero-LLM Gate A & smoke verifier for Stage 1 (mavra-v11).")
    ap.add_argument("--v10-root", default="")
    ap.add_argument("--replay-v11-r1", default="", help="Fast airgapped $0.00 replay of v11-r1 site-success k=1..2 SQLs")
    ap.add_argument("--replay-v11-2-adverse", default="", help="Fast airgapped $0.00 replay of v11.2 rel-trial k=1 sessions with v11.4")
    ap.add_argument("--data-root", required=True)
    ap.add_argument("--mid-bin", default="./target/release/mavra")
    ap.add_argument("--db-admin", default=None)
    ap.add_argument("--skip-trial", action="store_true", help="Run only [GateA 1..3] (unit tests + rel-stack typed & mock smoke)")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    t_all = time.time()
    install_loopback_airgap()
    admin_url = resolve_admin_db_url(args.db_admin)
    srv, mock_port, mock_state = start_mock_llm()
    tmp_dir = tempfile.mkdtemp(prefix="mavra-gatea-")
    try:
        clean_env = configure_zero_spend_env(admin_url, mock_port, args.mid_bin)
        import harness as harness_mod

        harness_mod.load_env = lambda path=".env": dict(clean_env)

        print("[GateA 1] Running offline Python unit tests...", flush=True)
        unit_res = run_unit_tests()
        if not unit_res["passed"]:
            raise RuntimeError(f"Unit tests failed: {unit_res}")

        if args.replay_v11_2_adverse:
            print("[GateA 2] Running $0.00 airgapped replay of v11.2 rel-trial k=1 with v11.4 3-way union...", flush=True)
            v11_2_replay = verify_v11_2_adverse_replay(harness_mod, admin_url, args.data_root, args.replay_v11_2_adverse)
            leftover_dbs = check_leftover_temp_dbs(harness_mod, admin_url)
            report = {
                "status": "PASS" if (unit_res["passed"] and not _BLOCKED_ATTEMPTS and not leftover_dbs) else "FAIL",
                "elapsed_seconds": round(time.time() - t_all, 2),
                "airgap": {
                    "mock_llm_port": mock_port,
                    "blocked_external_attempts": _BLOCKED_ATTEMPTS,
                    "real_llm_spend_usd": 0.0,
                },
                "unit_tests": unit_res,
                "v11_2_cold_replay": v11_2_replay,
                "leftover_temp_dbs": leftover_dbs,
            }
        elif args.replay_v11_r1:
            print("[GateA 2] Running $0.00 airgapped replay of v11-r1 site_success-k1..k2...", flush=True)
            v11_replay = verify_v11_r1_site_success_replay(harness_mod, admin_url, args.data_root, args.replay_v11_r1)
            leftover_dbs = check_leftover_temp_dbs(harness_mod, admin_url)
            report = {
                "status": "PASS" if (unit_res["passed"] and not _BLOCKED_ATTEMPTS and not leftover_dbs) else "FAIL",
                "elapsed_seconds": round(time.time() - t_all, 2),
                "airgap": {
                    "mock_llm_port": mock_port,
                    "blocked_external_attempts": _BLOCKED_ATTEMPTS,
                    "real_llm_spend_usd": 0.0,
                },
                "unit_tests": unit_res,
                "v11_r1_site_success_replay": v11_replay,
                "leftover_temp_dbs": leftover_dbs,
            }
        else:
            if not args.v10_root and not args.skip_trial:
                raise RuntimeError("--v10-root is required unless --replay-v11-r1 or --skip-trial is set")
            print("[GateA 2/4] Verifying rel-stack clean typed attributes on temp DB...", flush=True)
            stack_views = verify_stack_temp_db(harness_mod, admin_url, args.data_root)

            print("[GateA 3/4] Running end-to-end mocked-LLM mavra-v11 smoke (k=1..2) on rel-stack...", flush=True)
            stack_smoke = verify_stack_mock_smoke(harness_mod, args.data_root, mock_state, tmp_dir)

            if args.skip_trial:
                print("[GateA 4/4] Skipped rel-trial (--skip-trial).", flush=True)
                trial_res = {"skipped": True}
            else:
                print("[GateA 4/4] Verifying rel-trial Bug B rescue, dts-materialized archetype, and Dual-Gate replay...", flush=True)
                trial_res = verify_trial_temp_db(harness_mod, admin_url, args.data_root, args.v10_root)

            leftover_dbs = check_leftover_temp_dbs(harness_mod, admin_url)
            report = {
                "status": "PASS" if (unit_res["passed"] and not _BLOCKED_ATTEMPTS and not leftover_dbs) else "FAIL",
                "elapsed_seconds": round(time.time() - t_all, 2),
                "airgap": {
                    "mock_llm_port": mock_port,
                    "blocked_external_attempts": _BLOCKED_ATTEMPTS,
                    "real_llm_spend_usd": 0.0,
                },
                "unit_tests": unit_res,
                "rel_stack_typed_and_schema": stack_views,
                "rel_stack_mock_harness_smoke": stack_smoke,
                "rel_trial_gate_a": trial_res,
                "leftover_temp_dbs": leftover_dbs,
            }
        os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)
        with open(args.out, "w", encoding="utf-8") as fh:
            json.dump(report, fh, ensure_ascii=False, indent=2)
        print(f"[GateA DONE] status={report['status']} elapsed={report['elapsed_seconds']}s -> {args.out}", flush=True)
        if report["status"] != "PASS":
            sys.exit(1)
    finally:
        srv.shutdown()
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    main()
