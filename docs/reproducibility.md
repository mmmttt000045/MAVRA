# Artifact Reproducibility Guide

This guide maps every empirical claim, table (**Tables 1–4**), figure (**Figures 1–12**), and algorithm (**Algorithm 1**) in *MAVRA: Sharing and Maintaining Executable Knowledge for Data Agents* (PVLDB Vol. 20, No. 1, 2027) to its runnable code, datasets, external baselines, and archived benchmark summaries under [`exp/`](../exp/README.md).

---

## 1. Execution Tiers

MAVRA's evaluation separates **deterministic database/system benchmarks** (which require zero LLM API keys) from **GPU neural lookup training** and **live LLM agent experiments**:

1. **Tier A — Zero-API-Key Offline & Figure Verification (~2 minutes, CPU only)**:
   - Runs all offline Rust unit tests (`cargo test --locked`), Python RelBench v11 (`test_*.py`, including `test_v11.py`) and mechanism unit tests, experiment catalog verification (`experiment-index.py --check`), and regenerates all 12 paper vector PDFs (`results/figures/*.pdf`) and summary macros (`results/gen/*.tex`) from archived `exp/` evidence.
2. **Tier B — Deterministic PostgreSQL System, Scaling & Ablation Benchmarks (Zero API Keys, PostgreSQL 16+)**:
   - Runs isolated correctness regressions (`make db-test`), controlled maintenance policy sweeps (`maint-bench`), concurrent `REPEATABLE READ` snapshot isolation & 16-shard trigger overhead (§6.3.3, `make q5-bench`), 1–32 agent shared validation scaling (§6.4.2 **Figure 12**, `make q5-bench`), TPC-DS SF1/SF3/SF10 scaling & **SF10 exact append delta validation** (§6.4.2, `replay-bench --append-spec exp/append-validation/store-sales.json`), 39-period unseen parameter-binding & `G1`–`G3` admission gate ablations (§6.5.1, `binding-bench`), and 4-schema × 12-update guard & `(iii)`/`G9` repair replay (§6.5.2, `replay-bench`).
3. **Tier C — Neural Semantic Resolution & GPU Baselines (PyTorch, CPU or CUDA GPU)**:
   - Runs the `BAAI/bge-m3` + 3-seed `BAAI/bge-reranker-base` (278M 12-layer `XLM-RoBERTa`) lookup service ([`tools/lookup/`](../tools/lookup/README.md)) and reproduces the 26-definition core evaluation (§6.4.1 **Table 4**) and 26-to-1,000 definition catalog scaling & risk–coverage curves (§6.4.1 **Figure 11**).
4. **Tier D — Live LLM Multi-Agent & RelBench Exploration (`DEEPSEEK_API_KEY` / `OPENAI_API_KEY` / `ZHIPU_API_KEY`)**:
   - Runs live multi-agent exploration for workload characterization (§2.1 **Figure 2**), 5-cutoff RelBench predictive feature reuse (§6.2.1 **Table 3**, **Figures 7–8**), 16-agent sequential TPC-DS sharing (§6.2.2 **Figure 9**), and 11-update end-to-end database evolution (§6.3.1–6.3.2 **Figure 10**).

---

## 2. Environment & External Baseline Setup

### 2.1 Core Build & Python Dependencies

```bash
# Build release binary (./target/release/mavra)
cargo build --release --locked

# Core analysis (including pglast AST fingerprinting), DuckDB TPC-H generator, and figure packages
python3 -m pip install -r tools/requirements.txt -r tools/figures/requirements.txt

# Offline RelBench harness test packages (or full tools/relbench/requirements.txt for live §6.2.1 runs)
python3 -m pip install -r tools/relbench/requirements-test.txt
```

Copy [`.env.example`](../.env.example) to `.env` and set `MAVRA_DB_URL` (and `MAVRA_TEST_DB_URL` for isolated PostgreSQL test suites). See [`data/README.md`](../data/README.md) for dataset generation and loading commands.

### 2.2 External Memory & Lookup Baselines (`ACE`, `AWM`, `G-Memory`, `TeCoD`, `FeatPilot*`)

- **ACE** and **AWM** are vendored unmodified under [`third_party/ace/`](../third_party/ace/README.md) and [`third_party/awm/`](../third_party/awm/README.md) (Apache-2.0) and run out of the box.
- **FeatPilot\*** (LLM-free relational join search with temporal cutoffs for §6.2.1) is implemented in [`tools/relbench/featpilot.py`](../tools/relbench/featpilot.py).
- **G-Memory** (used in §6.2.1 and §6.3.1): clone the upstream repository at pinned commit `7b581c5` into an isolated Python 3.12 virtual environment:
  ```bash
  mkdir -p results/ext
  git clone https://github.com/bingreeky/GMemory.git results/ext/GMemory
  git -C results/ext/GMemory checkout 7b581c5
  python3.12 -m venv results/ext/venv-gmem
  results/ext/venv-gmem/bin/pip install -r tools/relbench/requirements.txt
  ```
- **TeCoD** (used in §6.2.1, §6.3.1, and §6.4.1): clone the upstream repository at pinned commit `6739e32` and download its two 4B HuggingFace checkpoints (`Qwen/Qwen3-Embedding-4B` and `smitxxiv/Qwen3-Re4B-SQL-TeCoD-TMM`):
  ```bash
  mkdir -p results/ext/tecod-models
  git clone https://github.com/SSLab-CSE-IITB/tecod.git results/ext/tecod-src
  git -C results/ext/tecod-src checkout 6739e32
  python3.12 -m venv results/ext/venv-tecod
  results/ext/venv-tecod/bin/pip install torch transformers sentence-transformers huggingface_hub
  results/ext/venv-tecod/bin/huggingface-cli download Qwen/Qwen3-Embedding-4B \
    --local-dir results/ext/tecod-models/Qwen3-Embedding-4B
  results/ext/venv-tecod/bin/huggingface-cli download smitxxiv/Qwen3-Re4B-SQL-TeCoD-TMM \
    --local-dir results/ext/tecod-models/Qwen3-Re4B-SQL-TeCoD-TMM
  ```

---

## 3. Section-by-Section Paper Reproduction Commands

### Section 1 & Section 2.1 — Redundant Exploration & Workload Characterization (Figures 1–2)
- **Experiment archive**: [`exp/workload-characterization/`](../exp/workload-characterization/README.md)
- **Regenerate workload statistics and Figures 1–2 from archived traces**:
  ```bash
  # Requires pglast from tools/requirements.txt
  python3 tools/workload-stats.py
  python3 tools/figures/build.py metric-record workload
  ```
- **Run live memoryless agent sessions (`workload-bench`)**:
  ```bash
  ./target/release/mavra --db "$MAVRA_DB_URL" workload-bench --agent deepseek --concurrency 3 --rounds 2
  ```

---

### Sections 2.2, 3 & 4 — Architecture, Extraction, Lookup & Maintenance Diagrams (Tables 1–2, Figures 3–6, Algorithm 1)
- **Experiment archives**: [`exp/premise-optimization/`](../exp/premise-optimization/README.md), [`exp/semantic-lookup/`](../exp/semantic-lookup/README.md)
- **Regenerate system schematic figures (Figures 3–6)**:
  ```bash
  python3 tools/figures/build.py architecture extraction lookup maintenance
  ```
- See [`docs/architecture.md`](architecture.md) for the exact mapping between paper notation (`G1`–`G3`, Table 2 checks `(1)`–`(7)`/`(R1)`–`(R2)`, repair criteria `(i)`–`(iii)`) and Rust source modules.

---

### Section 6.2.1 — End-to-End Predictive Reuse on RelBench (Table 3, Figures 7–8)
- **Experiment archives**: [`exp/relbench-predictive/`](../exp/relbench-predictive/README.md), [`exp/relbench-attribution/`](../exp/relbench-attribution/README.md), [`exp/tpcds-scaling/`](../exp/tpcds-scaling/README.md) (`relbench-4call-truncation.json`), [`exp/mechanism-studies/`](../exp/mechanism-studies/README.md)
- **Run offline RelBench v11 unit tests & regenerate Table 3 and Figures 7–8**:
  ```bash
  python3 -m unittest discover -s tools/relbench -p "test_*.py"
  python3 tools/relbench/paper-stats.py --out results/gen
  python3 tools/relbench/frozen-summary.py
  python3 tools/figures/build.py relbench-cumulative reuse-work
  ```
- **Run a 5-cutoff RelBench trajectory (`none`, `ace`, `awm`, `gmemory`, `tecod`, `featpilot`, `mavra-retry`)**:
  ```bash
  # Prepare rel-stack / rel-trial first (see data/README.md)
  python3 tools/relbench/harness.py \
    --arm mavra-retry --run 1 \
    --data results/relbench-data/rel-stack \
    --prep results/relbench-data/rel-stack-prep \
    --template relbench_stack_t1 \
    --out results/relbench-runs/mavra-rel-stack-r1
  ```

---

### Section 6.2.2 — Cross-Agent Analytical Sharing on TPC-DS SF1 (Figure 9)
- **Experiment archive**: [`exp/population-sharing/`](../exp/population-sharing/README.md)
- **Regenerate population macros and Figure 9**:
  ```bash
  python3 tools/population-stats.py --out results/gen
  python3 tools/figures/build.py population
  ```
- **Run live 16-agent sequential TPC-DS SF1 sharing (`No memory`, `Single-agent memory`, `Example retrieval`, `MAVRA`)**:
  ```bash
  # Requires tpcds_sf1 loaded via tools/tpcds-load.sh (see data/README.md)
  ./target/release/mavra --db "$MAVRA_DB_URL" --out results/population metric-bench \
    --population --spec exp/multi-schema-generality/schemas/tpcds.json \
    --defs exp/population-sharing/tpcds-defs.json --metrics M1,M2,M3,M4,M5 \
    --phrasings named --pop-agents 16 --pop-questions 7 \
    --agent deepseek --extractor deepseek \
    --modes middle-alone,metric-private,traj-global,metric-global-snap
  ```

---

### Section 6.3.1 & Section 6.3.2 — Performance Under Evolving Databases & Direct-vs-Fallback Breakdown (Figure 10)
- **Experiment archives**: [`exp/schema-evolution/`](../exp/schema-evolution/README.md) and [`exp/maintenance-guards/`](../exp/maintenance-guards/README.md)
- **Regenerate 11-update macros, direct-vs-fallback breakdown (`210 / 276` served directly; `66` fallbacks), and Figure 10**:
  ```bash
  python3 exp/schema-evolution/analyse.py --tex results/gen/change-study.tex
  python3 exp/maintenance-guards/served-split.py --tex results/gen/served-split.tex
  python3 tools/figures/build.py change-study
  ```
- **Run live 11-update study across Synthetic Retail (1M rows) and TPC-H SF1**:
  ```bash
  python3 exp/schema-evolution/run-study.py --help
  ```

---

### Section 6.3.3 — Concurrent Snapshot Isolation and Write Overhead (Zero API Keys)
- **Experiment archives**: [`exp/cache-baseline-tpcds/`](../exp/cache-baseline-tpcds/README.md), [`exp/maintenance-guards/`](../exp/maintenance-guards/README.md) (`sustained/summary.json`), [`exp/mechanism-studies/`](../exp/mechanism-studies/README.md)
- **Regenerate snapshot-isolation & sustained-write macros from archived JSON**:
  ```bash
  python3 tools/review-results.py --out results/gen
  python3 exp/maintenance-guards/sustained/macros.py
  python3 tools/figures/mechanism.py --out results/gen/mechanism.tex
  ```
- **Run live PostgreSQL `REPEATABLE READ` TOCTOU barrier & 16-shard `mavra_versions` sustained-write benchmarks**:
  ```bash
  export MAVRA_TEST_DB_URL=postgres://postgres:postgres@127.0.0.1:5432/postgres
  make q5-bench
  ```

---

### Section 6.4.1 — Semantic Resolution and Catalog Scaling up to 1,000 Definitions (Table 4, Figure 11)
- **Experiment archives**: [`exp/semantic-lookup/`](../exp/semantic-lookup/README.md) and [`exp/maintenance-guards/`](../exp/maintenance-guards/README.md) (`lookup-*`)
- **Run the standalone semantic lookup HTTP service and attach `mavra serve`**:
  ```bash
  python3 -m pip install -r tools/lookup/requirements.txt
  python3 tools/lookup/service.py --catalog exp/semantic-lookup/catalog_1000.json --port 8090 &
  MAVRA_LOOKUP_URL=http://127.0.0.1:8090 ./target/release/mavra serve --mode full --no-etl
  ```
- **Reproduce catalog scaling (`26` / `100` / `500` / `1,000` definitions across 8 domains) & risk–coverage curves (Figure 11)**:
  ```bash
  python3 -m pip install -r exp/semantic-lookup/requirements.txt
  python3 exp/semantic-lookup/analyse.py
  python3 tools/figures/build.py lookup-scale
  ```
  See [`exp/semantic-lookup/README.md`](../exp/semantic-lookup/README.md) for GPU retriever/cross-encoder training (`train_retriever.py`, `train_scale_ce.py`) and evaluation (`run_gpu.sh`, `run_ablation_gpu.sh`, `run_llm_methods.py`).

---

### Section 6.4.2 — Scaling Agent Count (1–32 Agents) & Warehouse Data Size (TPC-DS SF1–SF10 + Exact Append Summaries, Figure 12)
- **Experiment archives**: [`exp/shared-validation/`](../exp/shared-validation/README.md), [`exp/tpcds-scaling/`](../exp/tpcds-scaling/README.md), and [`exp/append-validation/`](../exp/append-validation/README.md)
- **1. Agent-Count Validation Scaling (1–32 staggered & simultaneous agents, Figure 12)**:
  ```bash
  # Regenerate Figure 12 from archived 108-cell stats
  python3 exp/shared-validation/analyse.py --tex results/gen/shared-validation.tex
  python3 tools/figures/build.py shared-validation

  # Re-run live on PostgreSQL (zero LLM calls)
  export MAVRA_TEST_DB_URL=postgres://postgres:postgres@127.0.0.1:5432/postgres
  cargo test --release --locked q5_bench_tests::postgres_shared_validation_scaling -- --ignored --nocapture --test-threads=1
  ```
- **2. TPC-DS SF1 / SF3 / SF10 Full-Scan Validation & Repair Scaling** (`2.88M`–`28.80M` `store_sales` rows):
  ```bash
  # Requires tpcds_sf1 / tpcds_sf3 / tpcds_sf10 loaded via tools/tpcds-load.sh
  ./target/release/mavra --db "$MAVRA_DB_URL" --pool 16 replay-bench \
    --libs exp/cache-baseline-tpcds/tpcds-library.json \
    --schema tpcds --tpcds-db tpcds_sf10 \
    --policies revoke,schema,tabletest,condition --oracles snapshot --sql-timeout-secs 1800
  ```
- **3. SF10 Exact Append Delta Validation & Microbatch Appends (`exp/append-validation/`, `src/delta.rs`)**:
  Reproduces the `0.18 s` post-commit validation on a `598,150`-row append (vs. `205.1 s` full-scan), `11.64 s` validation + 4 deduplication repairs on a `1,717,527`-row duplicate load (vs. `195.2 s`; `24 / 24` exact answers), and ten `1,000`-row microbatch appends (`3.43 s` median end-to-end). See [`exp/append-validation/README.md`](../exp/append-validation/README.md) for the exact 5-definition SF10 subset extraction from `exp/cache-baseline-tpcds/tpcds-library.json`:
  ```bash
  # Requires a CREATEDB connection in MAVRA_DB_URL and an SF10 template database (tpcds_sf10)
  ./target/release/mavra --db "$MAVRA_DB_URL" --out results/append-delta replay-bench \
    --schema tpcds --template-db tpcds_sf10 \
    --libs exp/cache-baseline-tpcds/tpcds-library.json \
    --policies condition --oracles snapshot \
    --changes append,dupload --sql-timeout-secs 3600 \
    --append-spec exp/append-validation/store-sales.json \
    --microbatches 1000,1000,1000,1000,1000,1000,1000,1000,1000,1000
  ```

---

### Section 6.5.1 — Ablation: Effect of Extraction Admission Gates (`G1`–`G3`, Zero API Keys)
- **Experiment archives**: [`exp/maintenance-guards/`](../exp/maintenance-guards/README.md) (`binding-report.json`) and [`exp/premise-optimization/`](../exp/premise-optimization/README.md)
- **Regenerate `G1`–`G3` admission & 39-period unseen time-binding macros (`3,900` checks across `100` canonical definitions; `273 / 273` errors on `G3`-rejected drafts) from archived `binding-report.json`, or re-run live on synthetic `metric-bench` `cell-*.json` outputs (`results/scen`)**:
  ```bash
  # Offline macro generation from archived exp/maintenance-guards/binding-report.json
  python3 exp/maintenance-guards/binding-macros.py --tex results/gen/binding.tex

  # Live PostgreSQL evaluation over synthetic-retail metric-bench cell-*.json outputs
  ./target/release/mavra --db "$MAVRA_DB_URL" binding-bench --cells results/scen --rows 200000
  ```

---

### Section 6.5.2 — Ablation: Effect of Validity Guards `(6)`–`(7)` and Historical Comparison `(iii)` (`G9`, Zero API Keys)
- **Experiment archives**: [`exp/maintenance-guards/`](../exp/maintenance-guards/README.md) (`replay-guards.json`), [`exp/policy-replay/`](../exp/policy-replay/README.md), [`exp/multi-schema-generality/`](../exp/multi-schema-generality/README.md), and [`exp/cache-baseline-tpcds/`](../exp/cache-baseline-tpcds/README.md)
- **Regenerate 1,806-instance guard & `(iii)`/`G9` ablation macros across all 4 schemas × 12 update classes**:
  ```bash
  python3 exp/policy-replay/analyse.py --tex results/gen/replay-policies.tex
  python3 exp/maintenance-guards/analyse-replay.py --tex results/gen/replay-guards.tex
  ```
- **Run live deterministic replay across maintenance policies (`condition`, `definition`, `schema`, `revoke`, `tabletest`)**:
  ```bash
  # Multi-schema generality libraries: tpch, ssb, and financial
  ./target/release/mavra --db "$MAVRA_DB_URL" replay-bench \
    --spec exp/multi-schema-generality/schemas/tpch.json \
    --libs exp/multi-schema-generality/libs/tpch.json \
    --policies condition,schema,revoke,tabletest --oracles snapshot

  # TPC-DS SF1 curated 93-definition library (requires tpcds_sf1 loaded via tools/tpcds-load.sh)
  ./target/release/mavra --db "$MAVRA_DB_URL" replay-bench \
    --schema tpcds --tpcds-db tpcds_sf1 \
    --libs exp/cache-baseline-tpcds/tpcds-library.json \
    --policies condition,schema,revoke,tabletest --oracles snapshot

  # Built-in synthetic retail warehouse (using metric-bench cell-*.json outputs in results/scen)
  ./target/release/mavra --db "$MAVRA_DB_URL" replay-bench \
    --libs results/scen \
    --schema synthetic --rows 200000 \
    --policies condition,definition,schema,revoke,tabletest
  ```

---

## 4. Regenerating All 12 Paper Vector Figures Standalone

[`Makefile`](../Makefile) builds all 12 vector PDFs (`results/figures/*.pdf`) and mechanism macros (`results/gen/mechanism.tex`) directly from the archived JSON summaries in `exp/` without requiring TeX Live (automatically using `libertine`/`inconsolata` fonts when installed, and clean fallback fonts otherwise):

```bash
make figures
```
