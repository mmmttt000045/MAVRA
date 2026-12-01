# Evaluation, Lookup, and Analysis Tools

Auxiliary Python scripts, schema loaders, neural semantic-resolution services, RelBench harnesses, and vector figure builders for **MAVRA** (*MAVRA: Sharing and Maintaining Executable Knowledge for Data Agents*, PVLDB Vol. 20, No. 1).

## Root Utilities (`tools/`)

Install core SQL AST fingerprinting (`pglast`, required when running `workload-stats.py`, `tpcds-library.py`, `tpcds-sharing.py`, or `bench-library.py` on raw SQL traces/templates) and DuckDB data-generation dependencies with:

```bash
python3 -m pip install -r tools/requirements.txt
```

- `experiment-index.py` — Validates `exp/catalog.json` against `exp/*/` directories (`--check`, used in CI) and regenerates `exp/README.md` using only the Python standard library.
- `check-llm.py` — Official-API connectivity and tool-calling smoke check (`deepseek`, `openai`, `zhipu`).
- `tpcds-load.sh`, `tpcds-library.py`, `tpcds-sharing.py` — Load `dsdgen` TPC-DS data (SF1–SF10) into PostgreSQL (`MAVRA_DB_URL`), extract structured metric libraries from official TPC-DS templates, and measure natural condition sharing across queries (§6.2.2, §6.4.2, §6.5.2).
- `bench-load.sh`, `bench-library.py`, `bench-support.py` — Load TPC-H SF1 (via DuckDB `tpch`), Star Schema Benchmark (`ssb`), and BIRD `financial` into PostgreSQL (`MAVRA_DB_URL`), and build filtered metric definition libraries (`exp/multi-schema-generality/`, §6.3.1, §6.5.2).
- `workload-stats.py` — Classifies memoryless agent tool traces via `pglast` AST fingerprinting, computes database-call share of session wall-clock time, and compares agent exploration against parameterized application SQL (`exp/workload-characterization/`, §1 Example 1 / Fig. 1 and §2.1 / Fig. 2). When invoked with no directory arguments, summarizes archived `exp/workload-characterization/workload-stats.json` without requiring `pglast`.
- `population-stats.py` — Aggregates 16-agent sequential analytical sharing and post-correction accuracy/cost statistics on TPC-DS SF1 into Markdown and `results/gen/population.tex` (`exp/population-sharing/`, §6.2.2, Fig. 9).
- `sharing-stats.py` — Summarizes extraction admission gates (`G1` Lineage, `G2` Structure, `G3` Recompilation; mapped from legacy `G1`–`G7` log tags), consumer speedup, and optimization rules into `results/gen/sharing.tex` (`exp/premise-optimization/`, §6.5.1).
- `replay-stats.py`, `review-results.py` — Compute paired maintenance-policy replay outcomes across 4 analytical schemas and 12 update classes (`95%` cluster-bootstrap CIs), `REPEATABLE READ` snapshot-isolation stress metrics, sustained-write version-trigger overhead, and validity-guard ablations in `results/gen/` (`exp/cache-baseline-tpcds/`, `exp/multi-schema-generality/`, `exp/policy-replay/`, `exp/maintenance-guards/`, §6.3.2, §6.3.3, §6.5.2).

## Subdirectories

- [`tools/lookup/`](lookup/README.md) — Standalone HTTP service (`POST /resolve`, `GET /health`) implementing §4.2 Lightweight Semantic Resolution (`BAAI/bge-m3` dense recall, 3-seed `BAAI/bge-reranker-base` `XLM-RoBERTa` peer-difference consistency scoring, and `(0.10, 0.90)` selective `Hit / Diffs / Refer / Miss` routing via `MAVRA_LOOKUP_URL`; evaluated in §6.4.1, Table 4, and Fig. 11).
- `tools/relbench/` — Five-cutoff RelBench predictive feature reuse harness and Stage-1 v11 modules (`harness.py`, `delta_features.py`, `feature_selection.py`, `typed_attributes.py`, `prepare.py`, `run-queue.py`), airgapped zero-spend verifier (`verify_gate_a.py`), paper Table 3 & attribution summaries (`paper-stats.py`, `compare-stats.py`, `session-stats.py`, `reuse-work-data.py`, `frozen-program.py`, `frozen-summary.py`, `explain-quality.py`), external baseline bridges (`featpilot.py`, `gmemory_service.py`, `tecod_service.py`, `tecod_server.py`, `embed_service.py`, plus `third_party/ace` and `third_party/awm`), and offline unit tests (`python3 -m unittest discover -s tools/relbench -p "test_*.py"`, `requirements-test.txt`, `requirements.txt`; §6.2.1, Table 3, Figs. 7–8).
- [`tools/figures/`](figures/README.md) — Deterministic vector PDF generators (`python3 tools/figures/build.py` -> `results/figures/*.pdf` for Figures 1–12, plus `mechanism.py` -> `results/gen/mechanism.tex`) reading archived experiment JSONs in `exp/` and `reference_macros.json`.

## Paper Tables and Figures Covered

- **Tables 1–4**: Table 1 (§2.2 system capabilities), Table 2 (§4.1 derived validity conditions), Table 3 (§6.2.1 RelBench predictive quality & reuse cost via `tools/relbench/paper-stats.py`), and Table 4 (§6.4.1 26-definition semantic resolution via `tools/lookup/` and `exp/semantic-lookup/`).
- **Figures 1–12**: Built end-to-end by `python3 tools/figures/build.py` into `results/figures/` (see [`tools/figures/README.md`](figures/README.md)).

## Self-Contained PostgreSQL System Benchmarks

Self-contained PostgreSQL mechanism and scaling drivers (shared validation scaling from 1 to 32 concurrent agents in §6.4.2 / Fig. 12, `REPEATABLE READ` snapshot-bound TOCTOU isolation and 16-shard `mavra_versions` sustained-write throughput in §6.3.3, exact append delta validation in §4.3 / §6.4.2, and backup-table repair ambiguity in §6.5.2) live in [`src/q5_bench_tests.rs`](../src/q5_bench_tests.rs) and `src/integration_tests.rs`, and run with zero LLM API keys via `make q5-bench` and `make db-test`.
