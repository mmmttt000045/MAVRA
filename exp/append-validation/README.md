# Exact Append Delta Validation and Partition/Replication Version Tracking (TPC-DS SF10)

**Paper Reference:** §4.3 (*Snapshot-Bound Validation and Certified Repair*), §5 (*Implementation*), and §6.4.2 (*Scaling Agent Count and Data Size*).

## Overview

This directory contains the paired TPC-DS SF10 (`dsdgen 2.10.0`, `28,800,991` `store_sales` rows on PostgreSQL 18.6) evaluation of MAVRA's exact append delta summaries (`src/delta.rs`, `src/sql/append.sql`) and transactional version tracking across partitioned tables and native logical replication (`src/sql/versions.sql`).

Both bulk update events affect the four `store_sales` metric definitions from the 5-definition TPC-DS scaling workload (12 held-out evaluation questions per event, 24 total). After each replay, the benchmark verifies retained-snapshot row counts, content fingerprints, column sets, active revisions, and held-out answers.

### SF10 Paired Replay Summary

All timings are in seconds on the same 48-vCPU server (`28,800,991` `store_sales` rows):

| Update Event | Written Rows | Archived SF10 Full-Scan SQL (s) | Same-Host Full-Scan SQL (s) | Delta Summary SQL (s) | Delta Validation Wall (s) | Single `INSERT` Statement: Full $\rightarrow$ Delta (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Non-breaking append (`append`) | 598,150 | 142.59 | 205.10 | 0.184 | 0.192 | 9.57 $\rightarrow$ 50.72 |
| Exact-row duplicate load (`dupload`) | 1,717,527 | 319.13 | 195.21 | 11.641 | 11.679 | 24.50 $\rightarrow$ 195.71 |

Across both events, full-scan and delta-summary validation produce identical revisions, identical 88 condition outcomes, identical 4 duplicate-repair gate sequences, and **24 / 24** exact held-out answers. Including held-out answer execution on a separate connection, the duplicate-load maintenance cycle takes `453.61 s` (full-scan) vs. `266.12 s` (delta summary); the total scenario write stages (including commit, batch log, and `ANALYZE`) are `53.35 s` (`append`) and `196.31 s` (`dupload`).

### Ten Consecutive 1,000-Row Microbatches

| Stage | Median (s) | Max (s) |
| --- | ---: | ---: |
| `INSERT` through transaction commit | 0.383 | 0.465 |
| Post-commit validation across 4 definitions | 3.070 | 3.379 |
| End-to-end (`INSERT` through 4-definition validation) | 3.434 | 3.757 |

Initial summary installation occupies **6.48 GiB** (`6,962,298,880` bytes) and takes **283.7 s** (`4.73 min`); indexing and `CLUSTER`ing the read-only learning snapshot on the fact date key for duplicate-repair historical checks takes **119.0 s** (`1.98 min`). `EXPLAIN` confirms that all 17 registered check queries read compact summary tables rather than scanning `store_sales`.

### Scope, Exactness Guarantees, and Replication/Partition Tracking

- **Grain, non-null, and join summaries**: Multiplicity-tracked dimension key summaries evaluate `NotNull` counts and single-column star-join `RowConservation` in a single pass over newly appended rows. A fact-grain B-tree tracks multiplicity and duplicate-key counts per non-null composite key, storing physical `ctid` references for unique rows present at cold start and typed representative rows for newly inserted keys. On key collisions, PostgreSQL whole-row comparison separates exact row duplicates from conflicting payloads (escalating conflicting payloads to full SQL verification); non-append writes or heap rewrites automatically invalidate `ctid` proofs.
- **Exact monthly median scale guards**: Retaining the $\ge 30$ non-null, non-zero monthly sample threshold, sharded counters maintain sample count $n$, strict-less count $\text{lt}$, and less-or-equal count $\text{le}$ around each month's baseline median $m$. Whenever $\text{lt} < \lfloor(n+1)/2\rfloor \le \text{le}$, $m$ remains the exact `percentile_disc(0.5)`; months whose median shifts or newly crosses 30 rows resolve the exact observation through a two-level monthly histogram.
- **Partitions and native logical replication**: Ordinary heap tables maintain summaries inside the writer transaction via statement-level triggers. Partition roots install clonable `ALWAYS` row triggers coalesced per root table and transaction, while version tokens incorporate partition membership, heap `relfilenode`, and trigger state (covering child `TRUNCATE` and `ATTACH PARTITION`). On PostgreSQL 18.7 native `PUBLICATION`/`SUBSCRIPTION` (`publish_via_partition_root`), initial `COPY` advances both ordinary and partitioned subscriber counters to `2`, subsequent streamed `INSERT`/`UPDATE`/`DELETE`/`TRUNCATE` transactions advance both counters monotonically to `3, 4, 5, 6`, and a replicated 64-row batch advances the subscriber version (`7 -> 8`) while invalidating local append summaries so readers fall back cleanly to snapshot SQL.

## Curated Files

- [store-sales.json](store-sales.json) — Declarative SF10 append-summary specification for `store_sales` (composite grain, 5 non-null measures, 5 star joins, and monthly scale-guard columns).
- [results.json](results.json) — Machine-readable summary of full-scan vs. delta-summary timings, per-definition maintenance latency, microbatch distributions, `EXPLAIN` summary-table plans, and PostgreSQL 18.7 logical-replication verification counters.
- [full-replay.json.gz](full-replay.json.gz) — Raw `replay-bench` report for same-host full-scan validation on SF10.
- [delta-replay.json.gz](delta-replay.json.gz) — Raw `replay-bench` report for exact append delta validation and 10 $\times$ 1,000-row microbatches on SF10.

## Reproduction

Load TPC-DS SF10 (`tools/tpcds-load.sh`) into a template database (e.g. `delta_sf10`) accessible via `MAVRA_DB_URL` with `CREATEDB` privilege (`replay-bench` clones an isolated working database per run):

```bash
cargo build --release --locked

# Extract the 5-definition TPC-DS scaling library from the curated 93-definition library
mkdir -p results/append-validation
python3 -c '
import json, pathlib
src = json.loads(pathlib.Path("exp/cache-baseline-tpcds/tpcds-library.json").read_text())
keep = {
    "metric:query4_b1_store_sales",
    "metric:query19_b0_store_sales",
    "metric:query42_b0_store_sales",
    "metric:query77_b5_store_returns",
    "metric:query79_b1_store_sales",
}
src["cell"] = "tpcds-q2-5defs"
src["templates"] = 5
src["metric_report"]["entries"] = [e for e in src["metric_report"]["entries"] if e["key"] in keep]
pathlib.Path("results/append-validation/q2-5defs.json").write_text(json.dumps(src, indent=2) + "\n")
'

# Run SF10 paired replay with exact append summaries and 10 x 1,000-row microbatches
./target/release/mavra --out results/append-validation/delta replay-bench \
  --schema tpcds --template-db delta_sf10 \
  --libs results/append-validation/q2-5defs.json \
  --policies condition --oracles snapshot \
  --changes append,dupload --sql-timeout-secs 3600 \
  --append-spec exp/append-validation/store-sales.json \
  --microbatches 1000,1000,1000,1000,1000,1000,1000,1000,1000,1000
```

For live service deployments, build summaries once with `mavra prepare-append --spec exp/append-validation/store-sales.json` (and register any partitioned roots with `mavra track-versions --tables <partition_root>`) before starting `mavra serve --no-etl`.
