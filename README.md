# MAVRA: Sharing and Maintaining Executable Knowledge for Data Agents

[![CI](https://github.com/mmmttt000045/MAVRA/actions/workflows/ci.yml/badge.svg)](https://github.com/mmmttt000045/MAVRA/actions/workflows/ci.yml)
[![License: Apache-2.0](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Rust](https://img.shields.io/badge/Rust-1.75%2B-orange.svg)](Cargo.toml)
[![Python](https://img.shields.io/badge/Python-3.10%2B-3776AB.svg)](tools/README.md)
[![PostgreSQL](https://img.shields.io/badge/PostgreSQL-16%2B-336791.svg)](https://www.postgresql.org/)

**MAVRA** (**M**etric-**A**ware **V**alidation and **R**euse for **A**gents) is a shared memory layer between data agents and PostgreSQL that automatically extracts, shares, and maintains executable database knowledge. Implemented in Rust and Python as a Model Context Protocol (MCP)-compatible tool service (`mavra` CLI/server + `tools/lookup/service.py` neural lookup service) over unmodified PostgreSQL, MAVRA organizes reusable analytical metrics and point-in-time predictive features as **conditional executable definitions** $m^{(r)} = \langle A, C, \Phi(m^{(r)}), E \rangle$ in a shared dependency graph. Across five public benchmarks (**RelBench**, **TPC-DS** SF1–SF10, **TPC-H**, **SSB**, and **BIRD `financial`**) and eight baselines, MAVRA reduces post-warmup token usage by **5.6–19.7$\times$** (up to **19.7$\times$**) and end-to-end latency by **2.8–7.1$\times$** (up to **7.1$\times$**) while preserving analytical accuracy and predictive quality.

---

## System Overview

MAVRA sits between data agents and the DBMS through four core components (Section 3, Figure 3; detailed in [`docs/architecture.md`](docs/architecture.md)):

1. **Knowledge Cache (`src/knowledge.rs`, `src/checks.rs`, `tools/lookup/`)** — Organizes versioned metric definitions, verified $N{:}1$ `JoinPath` edges, `BadPath` fan-out guards, point-in-time `EntityRef` predictive features, and task programs in a three-layer shared dependency graph $\mathcal{G} = (\mathcal{V}_T \cup \mathcal{V}_\Phi \cup \mathcal{V}_M, \mathcal{E})$. Deduplicated check nodes in $\mathcal{V}_\Phi$ are keyed by baseline-free condition signatures $\mathrm{sig}(\phi)$ so definitions and agents share check scans across unchanged table versions. An embedded semantic index combines an $O(1)$ alias cache, `BAAI/bge-m3` dense candidate recall ($k=8$, widened to $\alpha k=32$), and an ensemble of three 12-layer `XLM-RoBERTa` cross-encoders (`BAAI/bge-reranker-base`) over business attributes $A_i$ and peer differences $\Delta(m_i)$ to route each request to `Hit`, `Diffs`, `Refer`, or `Miss` (Section 4.2, Figure 5).
2. **Knowledge Extractor (`src/middle/metrics.rs`, `src/middle/features.rs`, `src/sqlscan.rs`)** — Distills verified exploration sessions off the critical path without exposing raw data rows or retaining raw SQL (Section 4.1, Figure 4). It traces SQL lineage, probes $N{:}1$ joins, separates request bindings $\beta = \langle P_{\mathrm{per}}, G, \mathrm{op} \rangle$ from the relational core $C = \langle T_{\mathrm{fact}}, \mathbf{k}_{\mathrm{grain}}, \mathrm{agg}, J, f_{\mathrm{biz}}, t, \psi \rangle$, canonicalizes SQL ASTs (`sqlparser`), and enforces three deterministic admission gates on source snapshot $D_{\mathrm{src}}$:
   - **`G1` (Lineage)**: explicit definition basis, verified source answer $a_{\mathrm{src}}$, and consistent single-snapshot SQL lineage replaying to $a_{\mathrm{src}}$ *(code stages `G1`, `G2`, `G5`, `G6`)*.
   - **`G2` (Structure)**: validated $N{:}1$ `JoinPath` edges, unique fact grain $\mathbf{k}_{\mathrm{grain}}$, valid aggregate $\mathrm{agg}$, and date-free business filters $f_{\mathrm{biz}}$ *(code stages `G3`, `G4`; `F1`, `F2` for predictive features)*.
   - **`G3` (Recompilation)**: $\mathrm{Compile}(C, \beta_{\mathrm{src}})$ reproduces $a_{\mathrm{src}}$ on $D_{\mathrm{src}}$ within task precision *(code stage `G7`; `F3` `2,000`-entity sample reproduction and `F4` `5,000`-seed time-censored leakage audit under masked `search_path` schemas for predictive features)*.
3. **Query Executor (`src/db.rs`, `src/catalog.rs`, `src/flight.rs`, `src/metric.rs`, `src/delta.rs`)** — Executes each `Hit` inside a single read-only `REPEATABLE READ` MVCC snapshot (`OnlineExecute`, Section 4.3.1, Algorithm 1) to prevent check-to-execution TOCTOU races without blocking concurrent writers. Table mutations are tracked via 16-shard transactional triggers `mavra_versions(table_name, shard, v)` (`pg_backend_pid() % 16`, with partition-root and logical-replication tracking in `src/sql/versions.sql`), concurrent identical check misses coalesce via single-flight `OnceCell` coordination (`src/flight.rs`), point-in-time predictive features fuse via `LATERAL` joins (`compose_features`), and optional transactional append summaries (`src/delta.rs`, `src/sql/append.sql`) provide sub-second post-commit validation on large fact tables.
4. **Maintenance Manager (`src/middle/metrics.rs`, `src/middle/optimize.rs`)** — Traverses $\mathcal{G}$ from updated tables to re-evaluate each stale revision check `(1)`–`(7)` at most once via the version-indexed check cache $\kappa(\phi, v) = (\mathrm{sig}(\phi), v[\mathrm{tbl}(\phi)])$ (Table 2, Figure 6). Coverage/null violations `(3)`, `(6)` retire the revision and scale shifts `(7)` mark it `Pending`. On structural breaks `(1)`, `(2)`, `(4)`, `(5)`, **certified repair** searches single-step physical normalization edits in $\psi$ (deduplication, low-cardinality equality filters $\le 20$ distinct values matching the key count, or alternate date encodings) and publishes $m^{(r+1)}$ if and only if a **unique** candidate ($|\mathcal{R}|=1$) passes **(i) Snapshot validity** on $D_{\mathrm{m}}$, **(ii) Source replay** *(code gate `G8`)*, and **(iii) Historical consistency** across unchanged time buckets *(code gate `G9`, verified via retained-snapshot schema `mavra_learn` or compact 128-bit MD5 multiset `HistorySummary` digests)*.

---

## Repository Structure

| Path | Contents |
| --- | --- |
| [`src/`](src/), [`src/middle/`](src/middle/), [`src/sql/`](src/sql/) | Core Rust MCP-compatible HTTP server (`mavra serve`), Knowledge Cache, admission/repair gates, SQL/feature compiler, 16-shard `mavra_versions` triggers, and exact append delta summaries (`src/delta.rs`, `src/sql/append.sql`) |
| [`src/bench/`](src/bench/) | Analytical population sharing (`metric-bench`), maintenance sweeps (`maint-bench`), 4-schema × 12-update policy & append-delta replay (`replay-bench`), unseen bindings (`binding-bench`), and workload profiler (`workload-bench`) |
| [`src/integration_tests.rs`](src/integration_tests.rs), [`src/q5_bench_tests.rs`](src/q5_bench_tests.rs) | Isolated PostgreSQL regressions (`make db-test`) and self-contained concurrency, snapshot-isolation, trigger-overhead, and agent-scaling benchmarks (`make q5-bench`) |
| [`tools/lookup/`](tools/lookup/README.md) | Lightweight semantic resolution HTTP service (`BAAI/bge-m3` recall + 3-seed `BAAI/bge-reranker-base` 12-layer `XLM-RoBERTa` cross-encoders) |
| [`tools/relbench/`](tools/README.md) | Multi-cutoff RelBench predictive feature reuse harness (`harness.py`, v11 feature selection/validation & `test_v11.py`, `verify_gate_a.py`, `paper-stats.py`, `compare-stats.py`) and baseline bridges (`ACE`, `AWM`, `G-Memory`, `TeCoD`, `FeatPilot*`) |
| [`tools/figures/`](tools/README.md), [`tools/`](tools/README.md) | Standalone vector PDF builders for all 12 paper figures (`make figures` -> `results/figures/`), statistics scripts, and PostgreSQL schema loaders |
| [`data/`](data/README.md) | Integration test SQL fixture ([`mock_fixture.sql`](data/mock_fixture.sql)) and dataset generation/loading instructions |
| [`exp/`](exp/README.md) | 15 curated benchmark suites, evaluation scripts, and archived experimental summaries validated by [`exp/catalog.json`](exp/catalog.json) |
| [`third_party/`](third_party/) | Vendored Apache-2.0 baseline implementations ([`ace/`](third_party/ace/README.md) and [`awm/`](third_party/awm/README.md)) |
| [`docs/`](docs/README.md) | [Architecture & Source Map](docs/architecture.md), [Artifact Reproducibility Guide](docs/reproducibility.md), and [Development & Testing Guide](docs/development.md) |

---

## Prerequisites & Build

- **Rust**: Stable toolchain (`1.75+`) with `rustfmt` and `clippy`
- **PostgreSQL**: `16+` (`18+` supported; required for database tests, middleware serving, and relational benchmarks)
- **Python**: `3.10+` (`3.12` recommended for RelBench, figure generation, and neural lookup scripts)

```bash
# 1. Build the release binary (./target/release/mavra)
cargo build --release --locked

# 2. (Optional) Start a local PostgreSQL instance via Docker
docker run -d --name mavra-pg -e POSTGRES_PASSWORD=postgres -p 5432:5432 postgres:16

# 3. Configure environment variables
cp .env.example .env
```

---

## 5-Minute Verification (Zero API Keys Required)

Every command below runs locally without external LLM API keys or paid services:

```bash
# 1. Experiment index check, Rust formatting, offline Rust unit tests, and Clippy (-D warnings)
make check

# 2. Offline Python unit tests (RelBench v11 suite incl. test_v11.py + mechanism studies)
python3 -m pip install -r tools/relbench/requirements-test.txt
make py-test

# 3. Isolated PostgreSQL 16+ integration regressions (provisions & drops temporary DBs automatically)
export MAVRA_TEST_DB_URL=postgres://postgres:postgres@127.0.0.1:5432/postgres
make db-test

# 4. Deterministic maintenance policy benchmark on built-in synthetic retail data (zero LLM calls)
export MAVRA_DB_URL=postgres://postgres:postgres@127.0.0.1:5432/postgres
./target/release/mavra --db "$MAVRA_DB_URL" maint-bench --rows 50000 --agents 8

# 5. Regenerate all 12 paper vector figures & summary macros into results/figures/ and results/gen/
python3 -m pip install -r tools/figures/requirements.txt
make figures
```

---

## Paper-to-Artifact Mapping (PVLDB Vol. 20, 2027)

Step-by-step dataset loading (`tpcds-load.sh`, `bench-load.sh`, `tools/relbench/prepare.py`), baseline setup (`G-Memory`, `TeCoD`), and full reproduction commands are documented in [`data/README.md`](data/README.md) and [`docs/reproducibility.md`](docs/reproducibility.md).

| Paper Section & Target | Evaluation Scope & Datasets | Runner / Figure / Analysis Command | LLM API? | Experiment Archive (`exp/`) |
| --- | --- | --- | :---: | --- |
| **§1 Fig. 1**, **§2.1 Fig. 2** | Redundant agent exploration & workload comparison: Redset (133.8M reads, 200 clusters) vs. 100 DeepSeek sessions | `./target/release/mavra workload-bench` · `python3 tools/workload-stats.py` · `python3 tools/figures/build.py metric-record workload` | Live run only | [`exp/workload-characterization/`](exp/workload-characterization/README.md) |
| **§2.2 Table 1**, **§3 Fig. 3**, **§4.1–4.3 Table 2, Figs. 4–6, Alg. 1** | System capability comparison, 4-component architecture, extraction gates `G1`–`G3`, peer-difference lookup, derived checks `(1)`–`(7)`/`(R1)`–`(R2)`, and certified repair `(i)`–`(iii)` | Implementation in `src/middle/{metrics,features,optimize}.rs` & `tools/lookup/` · `python3 tools/figures/build.py architecture extraction lookup maintenance` | No | [`exp/premise-optimization/`](exp/premise-optimization/README.md), [`exp/semantic-lookup/`](exp/semantic-lookup/README.md) |
| **§6.2.1 Table 3**, **Figs. 7–8** | End-to-end predictive reuse across 6 RelBench tasks × 5 temporal cutoffs (`rel-stack`, `rel-trial`) vs. 6 baselines + 4-call truncation & cutoff-1 refit attribution | `python3 tools/relbench/harness.py --arm mavra-retry` · `python3 tools/relbench/paper-stats.py --out results/gen` · `python3 tools/figures/build.py relbench-cumulative reuse-work` | Live run only (`FeatPilot*` is LLM-free) | [`exp/relbench-predictive/`](exp/relbench-predictive/README.md), [`exp/relbench-attribution/`](exp/relbench-attribution/README.md), [`exp/tpcds-scaling/`](exp/tpcds-scaling/README.md), [`exp/mechanism-studies/`](exp/mechanism-studies/README.md) |
| **§6.2.2 Fig. 9** | 16 sequential agents on TPC-DS SF1 across 5 runs (empty catalog) + sales restatement update resilience | `./target/release/mavra metric-bench --population --phrasings named ...` · `python3 tools/population-stats.py --out results/gen` · `python3 tools/figures/build.py population` | Live run only | [`exp/population-sharing/`](exp/population-sharing/README.md) |
| **§6.3.1 Fig. 10**, **§6.3.2** | Adaptivity across 11 updates (4 non-breaking, 5 integrity breaks, 2 semantic drift) on Synthetic Retail (1M) & TPC-H SF1 + direct vs. fallback split | `python3 exp/schema-evolution/run-study.py` · `python3 exp/schema-evolution/analyse.py` · `python3 exp/maintenance-guards/served-split.py` · `python3 tools/figures/build.py change-study` | Live run only | [`exp/schema-evolution/`](exp/schema-evolution/README.md), [`exp/maintenance-guards/`](exp/maintenance-guards/README.md) |
| **§6.3.3** | Concurrent `REPEATABLE READ` snapshot isolation (`0 / 11,297` TOCTOU violations), 64-session check sharing, and 16-shard `mavra_versions` write overhead | `make q5-bench` · `python3 tools/review-results.py --out results/gen` · `python3 exp/maintenance-guards/sustained/macros.py` | **No** | [`exp/cache-baseline-tpcds/`](exp/cache-baseline-tpcds/README.md), [`exp/maintenance-guards/`](exp/maintenance-guards/README.md), [`exp/mechanism-studies/`](exp/mechanism-studies/README.md) |
| **§6.4.1 Table 4**, **Fig. 11** | Semantic resolution on 26-definition TPC-DS (`96` first-time + `92` repeated phrasings) and catalog scaling (`26`→`1,000` definitions across 8 domains; `390` main + `204` held-out requests) | `python3 tools/lookup/service.py` · `python3 exp/semantic-lookup/analyse.py` · `python3 tools/figures/build.py lookup-scale` | Optional (`Top-8+LLM`) | [`exp/semantic-lookup/`](exp/semantic-lookup/README.md), [`exp/maintenance-guards/`](exp/maintenance-guards/README.md) |
| **§6.4.2 Fig. 12** & **SF1–SF10 Scaling** | Validation scaling across 1–32 staggered/simultaneous agents, TPC-DS SF1/SF3/SF10 full-scan scaling, and **SF10 exact append delta validation** (`0.18 s` on 598k-row append; `11.64 s` on 1.72M-row duplicate repair; 1,000-row microbatches) | `make q5-bench` · `python3 tools/figures/build.py shared-validation` · `./target/release/mavra replay-bench --schema tpcds --libs exp/cache-baseline-tpcds/tpcds-library.json --append-spec exp/append-validation/store-sales.json` | **No** | [`exp/shared-validation/`](exp/shared-validation/README.md), [`exp/tpcds-scaling/`](exp/tpcds-scaling/README.md), [`exp/append-validation/`](exp/append-validation/README.md) |
| **§6.5.1** | Admission gate ablations (`G1` Lineage, `G2` Structure, `G3` Recompilation) across 664 verified sessions & 39 unseen time bindings (`3,900` checks) | `python3 exp/maintenance-guards/binding-macros.py --tex results/gen/binding.tex` · `./target/release/mavra binding-bench --cells results/scen` · `python3 tools/sharing-stats.py` | **No** | [`exp/maintenance-guards/`](exp/maintenance-guards/README.md), [`exp/premise-optimization/`](exp/premise-optimization/README.md) |
| **§6.5.2** | Validity guard & historical consistency `(iii)` (`G9`) ablations across 4 schemas (`TPC-DS`, `TPC-H`, `SSB`, `financial`) × 12 update classes (`1,806` instances) vs. `dbt`-style table tests | `./target/release/mavra replay-bench --spec exp/multi-schema-generality/schemas/tpch.json --libs exp/multi-schema-generality/libs/tpch.json` · `python3 exp/maintenance-guards/analyse-replay.py` · `python3 exp/policy-replay/analyse.py` | **No** | [`exp/maintenance-guards/`](exp/maintenance-guards/README.md), [`exp/policy-replay/`](exp/policy-replay/README.md), [`exp/multi-schema-generality/`](exp/multi-schema-generality/README.md), [`exp/cache-baseline-tpcds/`](exp/cache-baseline-tpcds/README.md) |

---

## Running the MAVRA MCP-Compatible Tool Server

MAVRA implements the paper's MCP tool layer over lightweight HTTP/JSON endpoints (`mavra serve`) backed by the optional Python neural semantic resolver (`tools/lookup/service.py`) so any LLM agent loop can attach without modifying the DBMS:

```bash
# 1. (Optional) Pre-build exact transactional append summaries or partition/replication tracking
./target/release/mavra --db "$MAVRA_DB_URL" prepare-append --spec exp/append-validation/store-sales.json
# ./target/release/mavra --db "$MAVRA_DB_URL" track-versions --tables store_sales,date_dim,item

# 2. (Optional) Start the neural semantic lookup service (BAAI/bge-m3 + 3-seed bge-reranker-base)
python3 tools/lookup/service.py --host 127.0.0.1 --port 8090 &

# 3. Start MAVRA with full snapshot-bound validation, shared check caching, and certified repair
MAVRA_DB_URL=postgres://postgres:postgres@127.0.0.1:5432/tpcds_sf1 \
MAVRA_LOOKUP_URL=http://127.0.0.1:8090 \
  ./target/release/mavra serve --addr 127.0.0.1:8088 --mode full --no-etl
```

*(Omit `--no-etl` only when serving the synthetic retail demo schema managed by `mavra setup` / `mavra etl`. Pass `--extractor deepseek` or `--extractor openai` with `--mode relbench-mavra` to enable model-backed `/v1/learn_features` extraction.)*

### MCP-Compatible HTTP Endpoints

- `GET  /v1/tools` — Return MCP-style JSON Schemas for tools active under `--mode`:
  - Core & analytical tools (`--mode full`): `list_tables`, `describe_table`, `run_sql`, `join_path`, `check_join`, `find_metric`, `run_metric`
  - Predictive feature tools (`--mode relbench-mavra`): adds `find_features`, `compose_features`, `find_program`
  - Trajectory baseline tool (`--mode traj-global`): adds `find_trajectory`
- `POST /v1/tools/:name` — Invoke a tool within an agent session context:
  ```bash
  curl -s http://127.0.0.1:8088/v1/tools/list_tables \
    -H "Content-Type: application/json" \
    -d '{"agent": "analyst-1", "session": "s1", "args": {}}'
  ```
- `GET  /v1/knowledge` — Inspect admitted metric definitions, revisions, `JoinPath` edges, and `BadPath` warnings
- `GET  /v1/stats` — Inspect check evaluations, version-indexed cache hits, append-summary checks, single-flight coalescing, and DBMS latencies
- `POST /v1/learn_features` — Extract, leak-audit (`F1`–`F4`), and publish point-in-time predictive features from exploration traces
- `GET  /v1/features` — List published point-in-time `EntityRef` features and task programs

### Runtime Profiles (`--mode`)

| `--mode` Flag | Paper Method / Policy | Active Capabilities |
| --- | --- | --- |
| `full` / `mavra` / `metric-global-full` | **MAVRA** (Analytical) | Shared dependency graph, gates `G1`–`G3`, version-indexed check sharing, certified repair `(i)`–`(iii)`, and read-only `REPEATABLE READ` execution |
| `relbench-mavra` | **MAVRA** (Predictive, §6.2.1) | Point-in-time `EntityRef` feature catalog (`F1`–`F4`), time-censored leakage audit, `LATERAL` scan fusion, and task-program reuse |
| `metric-private` | **Single-agent memory** | Full MAVRA extraction, validation, and repair confined to each individual agent (`Scope::Agent`) |
| `traj-global` | **Example retrieval** | Shared trajectory retrieval (`find_trajectory`) replaying past SQL without validity checks or repair |
| `metric-global-recheck` | **Shared recheck** (§6.3–6.4) | Shared definitions with per-definition full recheck on updates, without cross-definition check sharing or repair |
| `metric-global-schema` / `metric-template-schema` | **Schema check only** (§6.3, §6.5) | Revalidates cached definitions only when referenced column/table schemas change |
| `metric-global-revoke` / `metric-template-revoke` | **Write invalidate** (§6.3, §6.5) | Retires affected definitions immediately on any base-table write |
| `middle-alone` / `direct` | **No memory** | Memoryless exploration with SQL join guards (`middle-alone`) or raw SQL pass-through (`direct`) |
| `paper-ace` / `paper-awm` / `paper-gmemory` / `paper-tecod` | External baselines (§6.2–6.3) | Identical database exploration tools (`list_tables`, `describe_table`, `run_sql`, `join_path`, `check_join`) paired with external memory/template services |

---

## Citation

If you use MAVRA or its evaluation benchmarks in your research, please cite our PVLDB paper ([`CITATION.bib`](CITATION.bib), [`CITATION.cff`](CITATION.cff)):

```bibtex
@article{ming2027mavra,
  title   = {{MAVRA}: Sharing and Maintaining Executable Knowledge for Data Agents},
  author  = {Ming, Tai and Zhao, Zhanhao and Zhang, Xinyi and Lu, Wei},
  journal = {Proceedings of the VLDB Endowment},
  volume  = {20},
  number  = {1},
  year    = {2027},
  url     = {https://github.com/mmmttt000045/MAVRA}
}
```

---

## License

MAVRA is released under the [Apache License, Version 2.0](LICENSE). Vendored baseline components in [`third_party/ace/`](third_party/ace/LICENSE) and [`third_party/awm/`](third_party/awm/LICENSE) are distributed under their respective Apache-2.0 licenses (see [`LICENSE`](LICENSE) for third-party notices).
