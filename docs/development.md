# Development and Testing Guide

## 1. Prerequisites

- **Rust**: Stable toolchain (`1.75+`) with `rustfmt` and `clippy`.
- **PostgreSQL**: Version `16+` (`18+` supported) for database integration regressions and relational benchmarks. A role with `CREATEDB` privilege is sufficient for isolated test suites (`SUPERUSER` is required only if testing native PostgreSQL logical `PUBLICATION`/`SUBSCRIPTION` replication).
- **Python**: Version `3.10+` (`3.12` recommended for RelBench and neural lookup tools).

---

## 2. Fast Offline Checks (No Database, Network, or API Keys)

The default Rust unit test suite (with PostgreSQL integration and scaling benchmarks gated behind `#[ignore]`), Clippy lints, Python RelBench v11 (`tools/relbench/test_*.py`, including `test_v11.py`) and mechanism unit tests, and the experiment catalog validator run completely offline using in-memory mocks and local loopback stubs:

```bash
# Experiment index check, Rust formatting, offline Rust unit tests, and Clippy (-D warnings)
make check

# Offline Python unit tests for the RelBench v11 harness and mechanism analysis scripts
python3 -m pip install -r tools/relbench/requirements-test.txt
make py-test
```

Without `make` (including Windows PowerShell):

```powershell
cargo fmt --check
cargo test --locked
cargo clippy --locked --all-targets -- -D warnings
python tools/experiment-index.py --check
python -m unittest discover -s tools/relbench -p "test_*.py"
python -m unittest discover -s exp/mechanism-studies
```

---

## 3. Isolated PostgreSQL Regressions (`make db-test`)

Integration regressions in [`src/integration_tests.rs`](../src/integration_tests.rs) connect to `MAVRA_TEST_DB_URL` (or `AGENTDB_TEST_URL`), create a uniquely named temporary database per test from [`data/mock_fixture.sql`](../data/mock_fixture.sql), and drop it automatically on completion, failure, or panic.

Start a disposable PostgreSQL container if you do not have a local instance:

```bash
docker run -d --name mavra-pg -e POSTGRES_PASSWORD=postgres -p 5432:5432 postgres:16
```

Run the integration suite on Linux / macOS:

```bash
export MAVRA_TEST_DB_URL=postgres://postgres:postgres@127.0.0.1:5432/postgres
make db-test
```

Or on Windows PowerShell:

```powershell
$env:MAVRA_TEST_DB_URL = 'postgres://postgres:postgres@127.0.0.1:5432/postgres'
$env:RUST_MIN_STACK = '16777216'
cargo test --locked integration_tests:: -- --ignored --test-threads=1
```

The regression suite verifies:
- MCP-compatible HTTP tool lifecycle (`/v1/tools`, `/v1/tools/:name`), session context isolation, and single-flight check coalescing;
- Query-scoped SQL admission, join fan-out rejection (`BadPath`), and CTE grain uniqueness proofs;
- Point-in-time `LATERAL` feature fusion (`compose_features`) and future-row temporal leakage prevention (`F1`–`F4`);
- Date-key alias repair, equivalence optimization with premise invalidation, and certified single-edit repair (`(i)`–`(iii)` / `G8`–`G9` via retained `mavra_learn` snapshots and 128-bit `HistorySummary` digests);
- Concurrent read-only `REPEATABLE READ` snapshot binding and 16-shard `mavra_versions` version tracking across heap tables, partitioned roots (`ATTACH` / `DETACH` / leaf `TRUNCATE`), and logical replication;
- Exact transactional append delta summaries (`src/delta.rs`, `src/sql/append.sql`), including duplicate-key detection, join-coverage maintenance, and two-tier monthly median updates across rank-bucket boundaries.

---

## 4. Transactional Append Summaries & Partition Tracking

For large append-mostly warehouse fact tables (Section 5 & Section 6.4.2, [`exp/append-validation/`](../exp/append-validation/README.md)), pre-build exact transactional append summaries once with the table owner before starting `mavra serve`:

```bash
# Optional: install transactional write tracking on partitioned roots or explicit public tables
./target/release/mavra --db "$MAVRA_DB_URL" track-versions --tables partitioned_sales

# Build transactional append accumulators from a JSON fact specification
./target/release/mavra --db "$MAVRA_DB_URL" prepare-append --spec exp/append-validation/store-sales.json
./target/release/mavra --db "$MAVRA_DB_URL" serve --mode full --no-etl
```

- Ordinary `INSERT` and `COPY` operations into a prepared heap update grain multiplicities, dimension join coverage, non-null counts, and monthly median rank brackets inside the writer's transaction (`mavra_delta` schema).
- At startup, `mavra serve` automatically detects transactional version tracking (`public.mavra_version_state`) and validates declared metric references inside the query's read-only `REPEATABLE READ` snapshot (`version_ttl_ms = 0`).
- Any `UPDATE`, `DELETE`, `TRUNCATE`, logical replication apply, storage rewrite (`CLUSTER` / `VACUUM FULL`), or dimension change advances `nonappend` or alters the relation stamp, transparently falling back to full in-snapshot SQL checks until `prepare-append` is re-run.

---

## 5. Self-Contained Concurrency & Scaling Benchmarks (`make q5-bench`)

Heavy row-count and multi-session PostgreSQL benchmarks for Section 6.3.3 (concurrent `REPEATABLE READ` snapshot isolation, 64-session check sharing, and 16-shard `mavra_versions` trigger overhead) and Section 6.4.2 (1–32 agent shared validation scaling, Figure 12) live in [`src/q5_bench_tests.rs`](../src/q5_bench_tests.rs) (`#[ignore]` by default so CI stays fast):

```bash
export MAVRA_TEST_DB_URL=postgres://postgres:postgres@127.0.0.1:5432/postgres
make q5-bench
```

*(Optional row-scale override for scenario regressions: set `MAVRA_SCENARIO_ROWS`, defaulting to `20000` / `200000` depending on test.)*

---

## 6. Codebase Conventions

- **Separation of runtime and evaluation**: Runtime profiles belong in [`src/middle/profiles.rs`](../src/middle/profiles.rs); production serving (`mavra serve`) must never depend on benchmark-only modules under `src/bench/`.
- **Formatting & lints**: Rust code follows [`rustfmt.toml`](../rustfmt.toml) (`max_width = 140`, `use_small_heuristics = "Max"`). All compiler and Clippy warnings are treated as errors in CI (`.github/workflows/ci.yml`).
- **Experiment catalog integrity**: Every directory under `exp/` is indexed by `exp/catalog.json` and validated in CI via `python3 tools/experiment-index.py --check`. Run `make index` after updating `exp/catalog.json`.
