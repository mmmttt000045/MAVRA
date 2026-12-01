# Semantic Lookup Scaling (26 to 1,000 Definitions) and Selective Risk–Coverage

**Paper Reference:** §4.2 (*Lightweight Semantic Resolution*) and §6.4.1 (*Semantic Resolution and Catalog Scaling*), Table 4, Figure 5, and Figure 11.

## Overview

This directory contains the nested enterprise metric catalogs, multi-style query sets, catalog-synthesized training corpora, GPU/LLM evaluation pipelines, and aggregated results for semantic definition resolution across **$M \in \{26, 100, 500, 1000\}$ definitions** spanning **8 enterprise analytical domains** (Retail Categories, Digital Retail Channels, B2B/SaaS, Supply Chain/WMS, Finance/Payments, CRM/Loyalty, AdTech Attribution, and Store/Service Operations).

Core 26-definition baseline, confirmation, and repeated-phrasing summaries for Table 4 are stored in `exp/maintenance-guards/lookup-confirm/`, `exp/maintenance-guards/lookup-glm/`, and `exp/maintenance-guards/lookup-tecod/`, alongside the unified scaling summary in [scale-summary.json](scale-summary.json).

### Evaluation Sets

- **390 Main Requests**:
  - [requests_orig_96.json](requests_orig_96.json) — 96 human-authored core TPC-DS requests (canonical names, synonyms, facet-specific, 3 ambiguous homonymous pairs = 18 requests, and 17 out-of-catalog absent metrics; evaluated in Table 4 and at all catalog sizes).
  - [requests_glm_174.json](requests_glm_174.json) — 174 human-audited unseen-family paraphrases (`GLM-5.3`) of the core requests.
  - [requests_scale_120.json](requests_scale_120.json) — 120 multi-domain requests across $M \in \{100, 500, 1000\}$ (45 single-target, 35 homonymous/underspecified multi-definition, and 40 absent at $M=26$ with 24 absent even at $M=1000$).
- **204 Held-Out Paraphrases**:
  - [requests_glm_scale.json](requests_glm_scale.json) — 204 audited unseen-family paraphrases (`GLM-5.3`) of `requests_scale_120.json`.

### Compared Methods

1. `Name match` — Longest canonical metric-name substring match.
2. `Embedding top-1` — Off-the-shelf `BAAI/bge-m3` cosine top-1 (fixed and oracle thresholds + selective risk–coverage sweep).
3. `TeCoD` — Released `Qwen/Qwen3-Embedding-4B` + `Qwen3-Re4B-SQL-TeCoD-TMM` NLI template matcher in BF16 over 6 examples per definition (`pool_1000.json`, 6,000 examples).
4. `Single CE (no peer diffs)` — Single and three-seed 12-layer `XLM-RoBERTa` cross-encoders initialized from `BAAI/bge-reranker-base` trained on the exact same corpus without query-time peer differences.
5. `Top-8 + LLM` — Catalog-tuned `BAAI/bge-m3` top-8 candidates judged online by `deepseek-flash` (plus off-the-shelf `bge-m3` top-8 sensitivity control).
6. `MAVRA (0-retrain)` — Frozen 26-definition peer-difference cross-encoder ensemble with query-time candidate attribute and peer-difference rendering, absence check (`W`), peer-group check (`C`), and agent confirmation (`Refer`) on uncertain replies.
7. `MAVRA (refreshed)` — Catalog-tuned `BAAI/bge-m3` top-8 + three 12-layer `XLM-RoBERTa` consistency judges (`BAAI/bge-reranker-base`, seeds 13/14/15) rendered with bounded peer differences + decision-time checks (`W` + `C`) + agent confirmation, evaluated at both default (`80.5%` direct coverage, `3.8%` risk at $M=1{,}000$) and tightened (`56.9%` direct coverage, `1.8%` risk) thresholds.

### Judge Input $\times$ Decision Checks Attribution (Figure 11b)

At matched direct-resolution coverage across the 390 main requests, [scale-summary.json](scale-summary.json) and [risk-coverage.json](risk-coverage.json) decompose direct false-match risk (%) across a $2 \times 2$ design — query-time peer-difference input rendering vs. plain candidate text, crossed with decision-time peer-group and absence checks (`W + C`) vs. raw score thresholds:

| Catalog Size $M$ | Direct Coverage (%) | Peer Diffs + Checks (`MAVRA`) | Checks Only (`CE w/o diffs`) | Peer Diffs Only (no `W + C`) | Neither |
| ---: | ---: | ---: | ---: | ---: | ---: |
| 26 | 81.0 | 2.9 | 3.0 | 4.3 | 5.3 |
| 100 | 81.3 | 3.8 | 3.8 | 5.2 | 5.9 |
| 500 | 80.8 | 4.1 | 5.1 | 6.0 | 6.7 |
| 1,000 | 80.5 | 3.8 | 4.7 | 5.6 | 5.7 |

## Curated Files

- [catalog_26.json](catalog_26.json), [catalog_100.json](catalog_100.json), [catalog_500.json](catalog_500.json), [catalog_1000.json](catalog_1000.json) — Strictly nested metric catalogs (`catalog_1000_sha256`: `116bb9ef666aa1d07ac7f41454cfc40264765dee9dd99f4fd3b0e815d1378e96` in [benchmark-manifest.json](benchmark-manifest.json)).
- [pool_26.json](pool_26.json), [pool_1000.json](pool_1000.json) — Per-definition example pools (6 examples per definition).
- [train_26_clean.jsonl](train_26_clean.jsonl), [train_scale_extra.jsonl](train_scale_extra.jsonl), [train_scale_llm.jsonl](train_scale_llm.jsonl) — Catalog-synthesized training phrasings strictly disjoint from all 594 evaluation requests.
- [confirm_strict_main_M1000.jsonl](confirm_strict_main_M1000.jsonl), [confirm_strict_fresh_M1000.jsonl](confirm_strict_fresh_M1000.jsonl) — Per-request online confirmation outcomes under the tightened risk threshold ($\le 2\%$ target selective risk at $M=1{,}000$) on the 390 main requests and 204 held-out paraphrases.
- [scale-summary.json](scale-summary.json), [risk-coverage.json](risk-coverage.json) — Aggregated accuracy, latency, token, paired McNemar test, $2 \times 2$ attribution, and selective risk–coverage summaries consumed by `tools/figures/lookup_scale.py`.
- [analyse.py](analyse.py), [score_cache.py](score_cache.py), [policy.py](policy.py), [run_gpu.sh](run_gpu.sh), [run_ablation_gpu.sh](run_ablation_gpu.sh), [run_llm_methods.py](run_llm_methods.py), [run_gpu_methods.py](run_gpu_methods.py), [replay_plain_rule.py](replay_plain_rule.py) — End-to-end training, scoring, routing-policy replay, and LaTeX macro scripts.

## Reproduction

### 1. Generate Paper Macros & Figure 11 Offline (CPU Only, < 5 s)

```bash
python3 exp/semantic-lookup/analyse.py --tex results/gen/lookup-scale.tex
python3 tools/figures/build.py lookup-scale
```

### 2. Full GPU Training, Score Caching & Online Confirmation Pipeline

Install Python dependencies (`pip install -r exp/semantic-lookup/requirements.txt`), then run both GPU pipelines so both main (`results/lookup{,_fresh}/cache.json`) and ablation (`results/lookup_{plain,thin}/cache.json`) score caches are populated before replaying `analyse.py --results-dir`:

```bash
cd exp/semantic-lookup

# Deterministic 26-definition seed pairs + nested 1,000-definition catalogs
python3 build_seed_pairs.py
python3 build_scale_catalog.py

# 1) Train catalog-tuned bge-m3 retriever + 3 peer-difference XLM-R judges -> results/lookup{,_fresh}/cache.json
bash run_gpu.sh

# 2) Train no-peer-difference and matched-density ablations -> results/lookup_{plain,thin}/cache.json
bash run_ablation_gpu.sh

# Replay routing policies (main + plain/thin ablations) and run online LLM confirmation / Top-8 + LLM judge
python3 policy.py --cache results/lookup/cache.json --out results/lookup
python3 policy.py --cache results/lookup_fresh/cache.json --out results/lookup_fresh
python3 replay_plain_rule.py --plain-cache results/lookup_plain/cache.json --out results/lookup_plain
python3 policy.py --cache results/lookup_thin/cache.json --out results/lookup_thin
DEEPSEEK_API_KEY=... python3 run_llm_methods.py --for-llm results/lookup/for_llm --out results/lookup/llm

# Aggregate live outputs into summary JSONs and LaTeX macros
python3 analyse.py --results-dir results --tex ../../results/gen/lookup-scale.tex
```
