# System Architecture and Source Map

**MAVRA** (**M**etric-**A**ware **V**alidation and **R**euse for **A**gents) is a shared memory layer between data agents and PostgreSQL, implemented in Rust and Python as a Model Context Protocol (MCP)-compatible tool service (`mavra serve` + `tools/lookup/service.py`) over unmodified PostgreSQL. Rather than caching raw execution trajectories or unverified SQL strings, MAVRA organizes reusable analytical calculations and point-in-time predictive features as **conditional executable definitions** $m^{(r)} = \langle A, C, \Phi(m^{(r)}), E \rangle$ in a three-layer shared dependency graph $\mathcal{G} = (\mathcal{V}_T \cup \mathcal{V}_\Phi \cup \mathcal{V}_M, \mathcal{E})$.

---

## 1. Core System Components (Paper Section 3, Figure 3)

### 1.1 Knowledge Cache (`src/knowledge.rs`, `src/checks.rs`, `src/middle/mod.rs`, `tools/lookup/`)
- **Shared Dependency Graph $\mathcal{G}$ (Section 4.1.2)**: Connects base tables $\mathcal{V}_T$ (tracked by version $v[T]$), deduplicated validity checks $\mathcal{V}_\Phi$ (keyed by baseline-free condition signatures $\mathrm{sig}(\phi)$), and active definition revisions $\mathcal{V}_M$, alongside verified $N{:}1$ `JoinPath` edges, `BadPath` fan-out warnings, point-in-time `EntityRef` predictive features, and task programs (`program:<task>`).
- **Lightweight Semantic Resolution (Section 4.2, Figure 5)**: Matches natural-language requests against business attributes $A_i$ and peer differences $\Delta(m_i)$ in four stages:
  1. **Stage 1 ($O(1)$ Alias Cache)**: Strips time periods $P_{\mathrm{per}}$ and checks confirmed phrasings (cleared per peer group $\mathcal{P}(m)$ whenever a peer is published or retired).
  2. **Stage 2 (Bi-Encoder Recall)**: Retrieves top-$k=8$ candidates via `BAAI/bge-m3`.
  3. **Stage 3 (Peer-Difference Cross-Encoders)**: Averages sigmoid scores across $L=3$ `BAAI/bge-reranker-base` (278M 12-layer `XLM-RoBERTa`) seeds trained offline with pointwise binary cross-entropy (BCE) over positives, peer hard negatives, and random negatives, splitting candidates via $(\tau_{\mathrm{lo}}, \tau_{\mathrm{hi}}) = (0.1, 0.9)$ into high-confidence $\mathcal{H}$ and uncertain $\mathcal{U}$ sets.
  4. **Stage 4 (Selective Routing)**: Maps $(\mathcal{H}, \mathcal{U})$ to four outcomes with two routing checks (single-peer-group coherence in `Diffs` and widened $\alpha k = 32$ recall with $\tau_{\cos}$ check in `Miss`):
     - `Hit` ($|\mathcal{H}|=1, \mathcal{U}=\emptyset$) — unique match compiled and executed directly;
     - `Diffs` ($|\mathcal{H}|>1, \mathcal{U}=\emptyset$, single peer group) — returns distinguishing peer attributes;
     - `Miss` ($\mathcal{H}=\mathcal{U}=\emptyset$, widened $\alpha k$ below $\tau_{\mathrm{lo}}$ and top-1 cosine below $\tau_{\cos}$) — reports absence and routes to exploration;
     - `Refer` (remaining uncertain or cross-group cases) — defers narrowed candidates to the agent.
- When `MAVRA_LOOKUP_URL` points to `tools/lookup/service.py`, `find_metric` executes full neural resolution; when unset, it falls back to deterministic local name/alias lookup.

### 1.2 Knowledge Extractor (`src/middle/metrics.rs`, `src/middle/features.rs`, `src/sqlscan.rs`)
- Runs off the critical path after a session answer $a_{\mathrm{src}}$ is verified on source snapshot $D_{\mathrm{src}}$ (Section 4.1.3, Figure 4), exposing no raw data rows and storing no raw SQL in the compiled core:
  - **Stage 1 (Lineage Tracing & Join Probing)**: Records per-query table versions $v_{\mathrm{src}}$, probes joins inside PostgreSQL (`JoinPath` vs. `BadPath`), and traces backward from $a_{\mathrm{src}}$ to prune dead-end schema probes.
  - **Stage 2 (Core Extraction & AST Canonicalization)**: Uses one constrained structured LLM call over verified `JoinPath` edges and schema terms to separate request bindings $\beta_{\mathrm{src}} = \langle P_{\mathrm{per}}, G, \mathrm{op} \rangle$ from relational core $C = \langle T_{\mathrm{fact}}, \mathbf{k}_{\mathrm{grain}}, \mathrm{agg}, J, f_{\mathrm{biz}}, t, \psi \rangle$, normalizes aliases and predicate order via `sqlparser`, and derives $\Phi(m^{(0)})$ baselines $b_\phi$ and historical bucket summaries.
  - **Stage 3 (Admission Gates & Graph Insertion)**: Enforces deterministic gates `G1`–`G3` (analytical) or `F1`–`F4` (predictive) before inserting into $\mathcal{G}$ and merging identical canonical cores.

### 1.3 Query Executor (`src/db.rs`, `src/catalog.rs`, `src/flight.rs`, `src/metric.rs`, `src/delta.rs`, `src/sqlscope.rs`)
- **Snapshot-Bound Execution (`OnlineExecute`, Section 4.3.1, Algorithm 1)**: Reads table versions $v$, evaluates stale checks $\Phi_{\mathrm{stale}}$ and request-bound checks $\Phi_{\mathrm{req}}(m^{(r)}, \beta)$, and executes $\mathrm{Compile}(C, \beta)$ inside **one** read-only `REPEATABLE READ` MVCC transaction, advancing $E.\mathrm{ver}[T] \gets \max(E.\mathrm{ver}[T], v[T])$ after snapshot close.
- **Transactional Version Tracking (`src/sql/versions.sql`)**: Uses 16-shard statement triggers on `mavra_versions(table_name, shard, v)` (`pg_backend_pid() % 16`), plus `nonappend` counters, `TRUNCATE`/DDL epoch stamps, `ALWAYS` row triggers for partitioned tables, and replica row triggers for logical replication (`public.mavra_version_state`).
- **Single-Flight Check Coalescing & Feature Fusion**: Concurrent cache misses on $\kappa(\phi, v) = (\mathrm{sig}(\phi), v[\mathrm{tbl}(\phi)])$ coalesce via `OnceCell` (`src/flight.rs`); point-in-time predictive features fuse via `LATERAL` joins (`compose_features`), while exploratory `run_sql` calls are guarded against known `BadPath` fan-outs (`src/sqlscope.rs`).
- **Exact Append Delta Validation (`src/delta.rs`, `src/sql/append.sql`)**: Optional transactional fact-append accumulators (`mavra_delta` schema, installed via `mavra prepare-append`) maintain exact grain multiplicities, dimension join coverage, non-null counts, and two-tier monthly median rank brackets in the writer's transaction for sub-second post-commit validation on large fact tables, automatically falling back to base-table SQL upon non-append writes or storage rewrites.

### 1.4 Maintenance Manager (`src/middle/metrics.rs`, `src/middle/optimize.rs`, `src/feedback.rs`)
- **Dependency-Guided Revalidation (`Maintain`, Section 4.3.2, Table 2)**: Locates affected revisions in two hops along $\mathcal{G}$ from modified tables and evaluates each stale check at most once via the shared check cache.
- **Certified Repair (Figure 6b)**: On repairable structural breaks, searches single-step physical normalization edits in $\psi$ (exact-row deduplication, low-cardinality equality filters $\le 20$ distinct values matching distinct key count, or alternate date encodings) while freezing $A$ and logical calculation fields. Publishes $m^{(r+1)}$ if and only if a **unique** candidate ($|\mathcal{R}|=1$) passes **(i) Snapshot validity**, **(ii) Source replay**, and **(iii) Historical consistency**; retires $m^{(r)}$ otherwise while retaining business semantics and join guards to guide fallback exploration.

---

## 2. Paper-to-Code Terminology & Gate Mapping

### 2.1 Admission Gates & Repair Verification Criteria

The paper groups the implementation's fine-grained gate identifiers (`src/middle/metrics.rs` and `src/middle/features.rs`) into three analytical admission gates (`G1`–`G3`, Section 4.1.3) and three certified repair checks (`(i)`–`(iii)`, Section 4.3.2):

| Stage | Paper Notation | Code Identifier(s) | What Is Verified |
| --- | --- | --- | --- |
| **Analytical Admission** (§4.1.3) | **`G1` (Lineage)** | `G1`, `G2`, `G5`, `G6` | Explicit definition basis (`Basis`), verified answer $a_{\mathrm{src}}$, read-only AST review, and single-snapshot SQL chain replaying to $a_{\mathrm{src}}$ |
| **Analytical Admission** (§4.1.3) | **`G2` (Structure)** | `G3`, `G4` | Schema/column existence, validated $N{:}1$ `JoinPath` edges, unique grain $\mathbf{k}_{\mathrm{grain}}$ on $D_{\mathrm{src}}$, valid $\mathrm{agg}$, and no date literals in $f_{\mathrm{biz}}$ |
| **Analytical Admission** (§4.1.3) | **`G3` (Recompilation)** | `G7` | Discards raw SQL, runs $\mathrm{Compile}(C, \beta_{\mathrm{src}})$ on $D_{\mathrm{src}}$, and checks numerical match to $a_{\mathrm{src}}$ within task precision |
| **Predictive Admission** (§5, §6.1) | **Feature Gates** | `F1`, `F2`, `F3`, `F4` | Entity/join static validation (`F1`), grain uniqueness (`F2`), `2,000`-entity sample column reproduction (`F3`), and `5,000`-seed time-censored temporal leakage audit under masked `search_path` (`F4`) |
| **Certified Repair** (§4.3.2) | **`(i)` Snapshot validity** | `G3`, `G4`, `G5` + $\Phi(m)$ | Candidate edit in $\psi$ restores all structural and value revision checks $\Phi(m)$ on maintenance snapshot $D_{\mathrm{m}}$ |
| **Certified Repair** (§4.3.2) | **`(ii)` Source replay** | `G8` (`g8_example`, `g8_snapshot`) | $\mathrm{Compile}(C', \beta_{\mathrm{src}})$ reproduces $a_{\mathrm{src}}$ on retained source snapshot $D_{\mathrm{src}}$ (`mavra_learn`) or $D_{\mathrm{m}}$ when source rows are unchanged |
| **Certified Repair** (§4.3.2) | **`(iii)` Historical consistency** | `G9` (`history_check`) | Unchanged time buckets between $D_{\mathrm{src}}$ and $D_{\mathrm{m}}$ preserve historical aggregates (via `mavra_learn` or 128-bit MD5 multiset `HistorySummary` digests, `~25–33 KB`/def) |
| **Certified Repair** (§4.3.2) | **Uniqueness ($|\mathcal{R}|=1$)** | `repair_unique` | Publishes $m^{(r+1)}$ iff exactly one candidate edit passes `(i)`–`(iii)`; retires $m^{(r)}$ on ties (e.g., ambiguous backup flags) |

### 2.2 Derived Validity Conditions (Paper Table 2 vs. `src/checks.rs`)

| Table 2 ID | Paper Condition | Rust `Check` Variant / Mechanism | Action on Failure |
| --- | --- | --- | --- |
| `(1)` | **Fact grain**: $\mathbf{k}_{\mathrm{grain}}$ unique on $T_{\mathrm{fact}}$ (under $\psi$) | `Check::KeyUnique` / `Check::DistinctKeyUnique` | Certified repair |
| `(2)` | **Join key**: dimension key unique on each table in $J$ (under $\psi$) | `Check::KeyUnique` | Certified repair |
| `(3)` | **Inner-join coverage**: unmatched fact-row ratio $\le b_\phi + \epsilon$ | `Check::RowConservation` / `Check::PathCoverage` ($\epsilon = 0.001$) | `Retire` |
| `(4)` | **Date key**: date key (and alternate encoding in $\psi$) unique | `Check::KeyUnique` | Certified repair |
| `(5)` | **Date coverage**: unmapped fact-row ratio $\le b_\phi + \epsilon$ | `Check::DateCoverage` ($\epsilon = 0.001$) | Certified repair |
| `(6)` | **Null guard**: null ratio $\le b_\phi + \epsilon$ on filter/measure columns | `Check::NotNull` ($\epsilon = 0.001$) | `Retire` |
| `(7)` | **Scale guard**: monthly non-zero median within $\gamma\times$ baseline | `Check::MeasureScale` ($\gamma = 5$, months with $\ge 30$ rows) | `Pending` |
| `(R1)` | **Period coverage**: date table covers target periods for $\mathrm{op}$ | Request-bound period check in `run_metric` | `Escalate` |
| `(R2)` | **Grouping joins**: extra joins for $G$ satisfy $N{:}1$ and coverage | Request-bound `JoinPath` & coverage check in `run_metric` | `Escalate` |

---

## 3. Repository Source Map

All paths are relative to the repository root.

### Core Middleware & SQL (`src/`, `src/middle/`, `src/sql/`)

| Path | Responsibility |
| --- | --- |
| [`src/main.rs`](../src/main.rs) | CLI entry point (`mavra`): `serve`, `prepare-append`, `track-versions`, `setup`, `etl`, and benchmark subcommands |
| [`src/server.rs`](../src/server.rs) | Asynchronous `axum` MCP-compatible HTTP/JSON tool interface (`/v1/*`) |
| [`src/db.rs`](../src/db.rs), [`src/etl.rs`](../src/etl.rs) | PostgreSQL pool, read-only `REPEATABLE READ` snapshot binding, and synthetic retail ETL transitions |
| [`src/delta.rs`](../src/delta.rs), [`src/sql/append.sql`](../src/sql/append.sql) | Exact transactional fact-append accumulators (`mavra_delta` schema: grain B-tree, join coverage, null counts, and two-tier monthly median histograms) |
| [`src/catalog.rs`](../src/catalog.rs), [`src/sql/versions.sql`](../src/sql/versions.sql) | Schema/join/grain catalog and 16-shard `mavra_versions` / `mavra_version_state` triggers (heap, partition roots, and logical replication) |
| [`src/checks.rs`](../src/checks.rs) | Derived condition signatures $\mathrm{sig}(\phi)$ and SQL check generators for Table 2 checks `(1)`–`(7)` |
| [`src/flight.rs`](../src/flight.rs), [`src/timing.rs`](../src/timing.rs) | Single-flight (`OnceCell`) concurrent check coalescing and task-local latency/SQL attribution |
| [`src/sqlscan.rs`](../src/sqlscan.rs), [`src/sqlscope.rs`](../src/sqlscope.rs) | `sqlparser` AST canonicalization, alias normalization, and query-scoped grain uniqueness proofs |
| [`src/metric.rs`](../src/metric.rs), [`src/knowledge.rs`](../src/knowledge.rs) | Conditional executable definitions, `HistorySummary` 128-bit digests, deterministic SQL & `LATERAL` feature compilation, and versioned store |
| [`src/feedback.rs`](../src/feedback.rs) | Low-cardinality repair candidate pruning ($\le 20$ distinct values) and check-failure diagnostics |
| [`src/llm.rs`](../src/llm.rs) | Multi-provider LLM client (`openai`, `deepseek`, `zhipu`, `anthropic`) with tool-calling loop and token accounting |
| [`src/middle/mod.rs`](../src/middle/mod.rs) | Middleware coordinator, version-indexed check cache, and MCP tool schema/dispatch table |
| [`src/middle/profiles.rs`](../src/middle/profiles.rs) | Named runtime profiles shared by `mavra serve --mode` and evaluation runners |
| [`src/middle/metrics.rs`](../src/middle/metrics.rs) | Analytical extraction gates, semantic lookup client (`find_metric_neural`), snapshot-bound execution, and certified repair |
| [`src/middle/features.rs`](../src/middle/features.rs) | Point-in-time predictive feature admission (`F1`–`F4`), `LATERAL` fusion, and time-censored leakage audits |
| [`src/middle/optimize.rs`](../src/middle/optimize.rs) | Equivalence-preserving query optimization verification and premise rollback |
| [`src/integration_tests.rs`](../src/integration_tests.rs) | Isolated PostgreSQL regressions covering HTTP lifecycle, snapshot binding, repair, append summaries, partitions, and logical replication (`make db-test`) |
| [`src/q5_bench_tests.rs`](../src/q5_bench_tests.rs) | Self-contained PostgreSQL benchmarks for concurrent snapshot isolation, 16-shard write overhead (§6.3.3), and 1–32 agent shared validation scaling (§6.4.2) (`make q5-bench`) |

### Benchmark Harnesses & Python Services (`src/bench/` and `tools/`)

| Path | Responsibility |
| --- | --- |
| [`src/bench/metricbench.rs`](../src/bench/metricbench.rs) | 16-agent sequential TPC-DS sharing (§6.2.2, Fig. 9) and 11-update evolution runner (§6.3.1, Fig. 10) (`metric-bench`) |
| [`src/bench/maintbench.rs`](../src/bench/maintbench.rs) | Controlled maintenance policy comparison without LLM calls (`maint-bench`) |
| [`src/bench/replaybench.rs`](../src/bench/replaybench.rs) | Paired 4-schema × 12-update guard/policy replay (§6.5.2) and SF10 append-delta & microbatch replay (§6.4.2) (`replay-bench`) |
| [`src/bench/bindingbench.rs`](../src/bench/bindingbench.rs) | 39-period unseen parameter-binding compilation & `G1`–`G3` gate ablation (§6.5.1) (`binding-bench`) |
| [`src/bench/workloadbench.rs`](../src/bench/workloadbench.rs) | Memoryless agent exploration profiler (§2.1, Fig. 2) (`workload-bench`) |
| [`src/bench/scenario.rs`](../src/bench/scenario.rs), [`src/bench/specchange.rs`](../src/bench/specchange.rs), [`src/bench/tpcds.rs`](../src/bench/tpcds.rs) | Synthetic retail, TPC-DS, TPC-H, SSB, and BIRD `financial` workload definitions and 12-class data mutations |
| [`tools/lookup/`](../tools/lookup/README.md) | Neural semantic resolution HTTP service (`BAAI/bge-m3` + 3-seed `BAAI/bge-reranker-base` peer-difference cross-encoders; §4.2, §6.4.1) |
| [`tools/relbench/`](../tools/README.md) | Multi-cutoff RelBench predictive harness (`harness.py`, `delta_features.py`, `feature_selection.py`, `typed_attributes.py`, `verify_gate_a.py`, `test_v11.py`), baseline bridges, and statistics scripts (§6.2.1, Table 3, Figs. 7–8) |
| [`tools/figures/`](../tools/README.md) | Standalone vector PDF figure builders for all 12 paper figures (`make figures` -> `results/figures/`) |

---

## 4. MCP-Compatible HTTP Interface & Runtime Profiles (`mavra serve`)

`mavra serve` exposes MCP-style JSON tool schemas and session-scoped invocation over HTTP (`127.0.0.1:8088` by default):

| Method & Path | Description |
| --- | --- |
| `GET /v1/tools` | Returns MCP-compatible JSON Schemas (`name`, `description`, `schema`) for tools active in `--mode`: `list_tables`, `describe_table`, `run_sql`, `join_path`, `check_join`, `find_metric`, `run_metric`, plus `find_features`, `compose_features`, `find_program` (in `relbench-mavra`) and `find_trajectory` (in `traj-global`). |
| `POST /v1/tools/:name` | Executes tool `:name` inside an agent context `{"agent": "...", "session": "...", "task": "...", "tables": [...], "args": {...}}`. |
| `GET /v1/knowledge` | Exports active and historical metric definitions, revisions, `JoinPath` edges, and `BadPath` warnings. |
| `GET /v1/stats` | Returns check counts, version-indexed cache hits, `append_checks` summary reads, coalesced flights, and DBMS latencies. |
| `POST /v1/learn_features` | Extracts, leak-audits (`F1`–`F4`), and publishes point-in-time predictive features from a completed trace (requires `--extractor <profile>` and `--mode relbench-mavra`). |
| `GET /v1/features` | Lists admitted point-in-time `EntityRef` feature definitions and task programs. |

### Complete `--mode` Runtime Profile Reference (`src/middle/profiles.rs`)

| `--mode` Profile | Paper Method Name | Configuration Summary |
| --- | --- | --- |
| `full`, `mavra`, `metric-global-full` | **MAVRA** (Analytical) | Global dependency graph, `G1`–`G3` admission, condition-level shared check cache (`cond_reuse`), certified repair `(i)`–`(iii)` (`G8`/`G9`, `repair_unique`), equivalence optimization, and `REPEATABLE READ` execution (`snapshot_exec`). |
| `metric-global-snap` | **MAVRA** (Snapshot-retained `G8`/`G9`) | Same as `metric-global-full` with retained source snapshot database (`g8_snapshot_db`) for repair replay without equivalence optimization. |
| `relbench-mavra` | **MAVRA** (Predictive, §6.2.1) | Enables point-in-time feature memory (`find_features`, `compose_features`, `find_program`, `/v1/learn_features`) with `F1`–`F4` leakage audits. |
| `metric-private` | **Single-agent memory** | Confines MAVRA's catalog, check cache, and repairs to each individual agent (`Scope::Agent`). |
| `traj-global` | **Example retrieval** | Shared trajectory retrieval (`find_trajectory`) replaying historical SQL without validity checks or repair. |
| `metric-global-recheck` | **Shared recheck** | Shared definitions with per-definition full recheck (`Maint::Definition`), `snapshot_exec`, no cross-definition condition reuse, and no repair (`repair = false`). |
| `metric-global-schema`, `metric-template-schema` | **Schema check only** | Skips data-condition checks and revalidates only when referenced table/column schemas change (`Maint::Schema`). |
| `metric-global-revoke`, `metric-template-revoke` | **Write invalidate** | Retires cached definitions immediately whenever a dependent base table advances version (`Maint::Revoke`). |
| `middle-alone`, `middle`, `direct` | **No memory** | Memoryless SQL exploration with task/global join guards (`middle-alone` / `middle`) or raw SQL pass-through (`direct`). |
| `paper-ace`, `paper-awm`, `paper-gmemory`, `paper-tecod` | **ACE / AWM / G-Memory / TeCoD** | Exposes identical database exploration tools (`metric_tools = false`) while external memory/template adapters supply experience. |
