# MindForge

### Your agent remembers what you told it last month — and won't feed you facts that expired three months ago.

**Lifelong memory for AI agents, in one local file.** Close your agent tonight — tomorrow it still knows your name, your preferences, your project. Encrypted at rest, millisecond recall, no cloud account.

**Hard numbers, not download counts:** 2,401 tests · 100k entries (~10M chars) search p50 **3.0 ms** (resident process, indexes already hydrated) · one **98 MB** SQLite file (~700 MB TF-IDF process memory at 100k). Reproducible scripts and protocols — [docs/BENCHMARKS.md](docs/BENCHMARKS.md).

> **The story** — built solo over eight months, from v1.0 (March 2026) to v6.9.30: no team, no funding, 2,401 tests in the suite. [Read the journey →](https://opok-ops.github.io/MindForge/#developer)
>
> *Timeline note (v6.6.0):* "seven months" counts from project start (2026-03, pre-git prototyping era). Git history begins 2026-07-17 with the v5.7.x repository consolidation — earlier code lived outside this repo. The 416+ commits reflect consolidated history only.

> **Maintainer** — **Gu Fengyu (顾冯雨)** · GitHub: [opok-ops](https://github.com/opok-ops) · 抖音: [shidianduo3116](https://www.douyin.com/user/shidianduo3116) · 小红书: [4406811524](https://xhslink.cn/o/3m71WBRPD17) · Feedback: [2638895480@qq.com](mailto:2638895480@qq.com)

*Single-machine by design: no horizontal scaling path; >10^5 entries require separate evaluation. See [measured bounds](#scale--quality-benchmarks-v649-measured).*

[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](LICENSE)
[![Version](https://img.shields.io/badge/version-6.9.30-green.svg)](https://github.com/opok-ops/MindForge/releases)
[![Stars](https://img.shields.io/github/stars/opok-ops/MindForge.svg)](https://github.com/opok-ops/MindForge/stargazers)
[![Forks](https://img.shields.io/github/forks/opok-ops/MindForge.svg)](https://github.com/opok-ops/MindForge/forks)
[![Open Issues](https://img.shields.io/github/issues/opok-ops/MindForge.svg)](https://github.com/opok-ops/MindForge/issues)
[![Last Commit](https://img.shields.io/github/last-commit/opok-ops/MindForge.svg)](https://github.com/opok-ops/MindForge/commits/master)
[![CI](https://github.com/opok-ops/MindForge/actions/workflows/ci.yml/badge.svg)](https://github.com/opok-ops/MindForge/actions/workflows/ci.yml)
[![Documentation](https://img.shields.io/badge/docs-pages-blue.svg)](https://opok-ops.github.io/MindForge/)

[English](README.md) · [中文文档](README.zh-CN.md) · [Live Demo](https://opok-ops.github.io/MindForge/) · [Documentation](docs/) · [Discussions](https://github.com/opok-ops/MindForge/discussions)

![Before/after — plain LLM forgets across sessions (simulated); with MindForge, a brand-new process still recalls (real CLI output). Generator: scripts/make_before_after_gif.py](docs/assets/before_after.gif)

![MindForge CLI demo — add a memory, close, reopen, still recalled](docs/assets/demo.gif)

### 60-second proof — one command, no docs required

Install, then run a single command. It teaches a fact in one process, exits, and recalls it in a **brand-new process** against a throwaway temp db (never touches yours). Zero-dependency mode is enough:

```bash
pip install mindforge-memory && MindForge demo
```

```text
Day 1 · teach your agent something
  ✅ saved. process exits.
Day 2 · brand-new process — does it still remember?
  ✅ recalled: "User's name is Alex. Prefers concise, type-hinted Python."
Still remembered. One local file · no cloud · two separate processes.
```

If that line prints, cross-session memory works on your machine. ~2 s, no API key, no cloud account.

### Memory Portability — your memories follow you, across tools and platforms

Your memories are your data; they shouldn't be locked inside one product's servers. Import what other AIs already know about you, then take it anywhere:

```bash
# ChatGPT: Settings → Data Controls → Export data (you get a ZIP — feed it in directly)
MindForge import-chat ~/Downloads/chatgpt_export.zip

# Claude: Settings → Privacy → Export data (same story)
MindForge import-chat claude_export.zip

# Preview first, write nothing:
MindForge import-chat chatgpt_export.zip --dry-run

# Take it back out anytime — open formats, re-importable:
MindForge export-md memories.md && MindForge export-obsidian vault/
```

Auto-detects the platform, keeps first-person profile facts as HIGH-importance memories, drops assistant chatter and prompt-injection noise, tags every memory with its source. Full story: [docs/MEMORY_PORTABILITY.md](docs/MEMORY_PORTABILITY.md).

### Chinese semantic search + plugins — say it another way, still found (v6.9.25)

Zero-dependency retrieval now understands "said differently" in Chinese: a built-in 110-group synonym/abbreviation lexicon feeds query expansion (会议↔开会↔例会，生日↔诞辰，KPI↔绩效考核…), so lexical indexes still recall memories written with different wording — hit@3 on a fixed 24-query zh eval set: 79% → 96% (`scripts/eval_zh_semantic.py`, honest scope: lexicon coverage, not embeddings). And the ecosystem layer is open:

```bash
MindForge plugin list                      # built-in zh-business-pack ships in the box
MindForge plugin create my-pack            # scaffold → manifest.json + setup(ctx)
MindForge plugin install ./plugins/my-pack # inject domain synonyms into retrieval
MindForge plugin search 词包               # browse the bundled registry
```

Plugins are trusted code (no sandbox — stated plainly in [docs/PLUGIN_SDK.md](docs/PLUGIN_SDK.md)); broken plugins fail bounded and never take search down.

---

## Overview

In plain words: **your agent's memory survives restarts, stays on your disk, and answers in milliseconds.** Under the hood that's a four-tier lifecycle model, knowledge graphs, hybrid retrieval, at-rest encryption of memory content (derived indexes excluded), and MCP / CLI / REST interfaces — but you don't need any of those words to use it.

Agent memory solutions that rely on cloud backends introduce latency, cost, and privacy trade-offs. MindForge takes the opposite approach: memory is computed and stored locally, encrypted at rest, and exposed through standard interfaces your existing agents already speak.

Key design decisions:

- **Local-first.** No cloud dependency. Storage runs on SQLite + FTS5 with WAL, a single file that moves with you.
- **Structured memory.** Four tiers (sensory, short-term, long-term, permanent) with promotion and decay driven by the Ebbinghaus forgetting curve.
- **Retrieval quality.** Six complementary retrieval paths fused into one ranked result, instead of a single vector index.
- **Encryption by default.** AES-256-GCM at rest with scrypt as the default KDF (PBKDF2 retained for historical compatibility). Exact scope: memory *content* is encrypted. Derived indexes are **not** covered by `MINDFORGE_ENCRYPT_DERIVED` in general — that switch encrypts **only vector embeddings** (v2 `MFv2` blob); knowledge-graph entities, audit details, and timestamps stay plaintext. Since v6.9.27, two derived text columns in encrypted stores are encrypted by default (`memory_evolutions.from_preview`/`to_preview`/`reason` and `memory_notes.content`, stored with an `"MFENC1:"` prefix and transparently decrypted on read, compatible with legacy plaintext rows). Full boundary: [SECURITY.md](SECURITY.md) and [ADR-001](docs/ADR-001-derived-data-encryption.md).
- **Open interfaces.** MCP server (90 tools), Python SDK, CLI with shell completion, and a REST API for non-Python consumers.

## Quick Start

Install from PyPI (or from source), then start writing and reading memories in minutes:

```bash
pip install mindforge-memory               # zero ML deps: 3-path retrieval (TF-IDF + FTS5 + fuzzy)
pip install "mindforge-memory[embedding]"  # + vector path → full 6-way hybrid retrieval
```

Or from source:

```bash
git clone https://github.com/opok-ops/MindForge.git
cd MindForge
pip install -e .               # zero ML deps: 3-path retrieval (TF-IDF + FTS5 + fuzzy)
pip install -e ".[embedding]"  # + vector path → full 6-way hybrid retrieval
```

> Without the `embedding` extra, MindForge runs in zero-dependency mode — fully functional, but paraphrased queries may go unrecalled (no semantic path). With it, a small sentence-transformers model downloads on first vector search.

> **Default DB paths differ by interface:** CLI and MCP default to `~/.MindForge/data/store/memory.db` (see `mindforge/core/paths.py`), while the Python SDK (`MemoryConfig`) defaults to `./data/memory.db` relative to the current working directory. Pass `--db-path` (CLI/MCP) or `db_path=` (Python) explicitly when different interfaces must share one store.

```python
from mindforge import MindForge

m = MindForge(db_path="./data/memory.db", encrypted=False)
m.add("User prefers type-hinted Python code", category="preferences", importance="HIGH")
result = m.search("coding preferences")
print(result.chunks[0].content)
```

CLI:

```bash
MindForge add "User likes cats" --category preferences --importance HIGH
MindForge search "what does user like"
MindForge stats
```


## Benchmark Suite (v6.7.0, `mindforge.bench`)

Open standardized evaluation pipeline for agent memory systems — three-stage decoupled design: **Backend (retrieval) → Answerer (generation) → Judge (scoring)**. MindForge is just one built-in backend; any system implementing the `BaseBackend` protocol (add/search) competes on equal footing.

```bash
# Zero-cost pipeline: no API key needed, reproducible
MindForge-bench run                                        # smoke set (12 zh questions)
MindForge-bench run --backend context_window               # bare context-window baseline
MindForge-bench report out1.json out2.json --out cmp.md    # comparison table

# Full pipeline (same protocol as the 58.4% LoCoMo full-suite report)
MindForge-bench run --dataset locomo --data locomo10.json \
    --judge llm --answerer llm --judge-api-key sk-xxx
```

- Datasets: built-in zh smoke set (12 questions, singlehop/multihop/temporal) + LoCoMo loader (1,986 questions / 10 conversations; category map aligned bucket-by-bucket with the v6.5.12 full-suite report). LoCoMo data file not bundled — download from `snap-research/locomo`.
- Judges: `deterministic` (keyword / gold-substring matching, zero cost) and `llm` (1–10 score, **≥9 = correct** — the exact protocol of the 58.4% full-suite report).
- Guardrails: per-conversation isolated memory stores; answerer never touches gold answers (interface-level leak prevention); judge failures are counted explicitly in reports, never silently dropped.

## Scale & Quality Benchmarks (v6.4.9, measured)

| Scale | add throughput | search p50 (rare token) | search p50 (realistic mixed) | search p50 (pathological all-common) | db size |
|---|---|---|---|---|---|
| 200 entries (baseline) | — | 1.8 ms | — | — | <1 MB |
| 10,000 | 1,080/s | ~9.5 ms | ~16 ms | — | 10 MB |
| 100,000 (~10M chars) | ~546/s | 6.8 ms | 3.0 ms | 0.4 ms | 98 MB |

- **Ten-million-character library, millisecond-class across all query types (v6.4.9)**: pathological 218→**0.4ms** (−99.8%), mixed 143→**3.0ms** (−98%), rare 6.8ms, combined 17.8ms (100k full-pipeline, clean environment). The last bottleneck — FTS5 high-frequency-phrase bm25 scoring — is now pruned query-side via trigram-df pre-check (df upper bound = min trigram df, pruned at 5% corpus size, symmetric to the TF-IDF max_df design; df served from an in-process cache — fts5vocab is a streaming virtual table, per-term probes scan it fully).
- **Index-blindness fix (v6.4.8)**: TF-IDF vocabulary was locked to the first 5 documents since v6.4.6 — incremental adds indexed as empty vectors (TF-IDF effectively half-dead; previous numbers carried by FTS5/fuzzy). Fixed with incremental vocabulary growth; all pipeline numbers above are now *true full-pipeline* measurements.
- Retrieval quality (fixed-seed, `benchmarks/quality_bench.py`, 2k entries): needle Recall@1 = 1.0, MRR = 1.0, topic Recall@1 = 1.0, noise false-recall = 0.
- **LoCoMo full-suite, LLM-judged (v6.6.0, 2026-11-13)**: 1,986 questions across all 10 conversations — **51.5% accuracy (≥9/10 judge score)** [^locomo-ladder], 2.13× over the 24.2% pre-assembly baseline; cross-validated by two independent judges (DeepSeek 51.5% / Kimi K3.1 52.72%, Δ1.2pt); excluding the adversarial "should-refuse" bucket, **43.05%** (663/1540). Per-bucket: adversarial 93.9%, single-hop 57.8%, multi-hop 25.2%, temporal 9.6%, open-domain 10.4% — temporal evidence recall and two-hop chain retrieval are the named v6.6 targets. Scripts remain in `benchmarks/`; raw result files (`benchmarks/results/`) are **no longer committed on main since v6.9.21** (only `.gitkeep` is tracked) — check out historical tags (e.g. `git checkout v6.9.14 -- benchmarks/results/` or `git show <tag>:benchmarks/results/<file>`) to inspect archived per-question JSONL.
- **Latest LoCoMo judged score vs best differential score**: the latest full independent rerun is **75.78% (1,505/1,986, judge-v3)** (recorded at v6.9.11 and replay-aligned in the v6.9.14 evaluation review; `refuse-retry` 折算 **77.14%** is an *extrapolation* from retrying a 101-question refusal pool where 27 were rescued, **not** a full-suite judged score). **75.83% (1,506/1,986)** is the **v6.8.8 differential-protocol best** (128 gated questions regenerated on top of frozen predictions), not a fresh end-to-end rerun. LongMemEval — interface ready, **not yet run** (requires external LLM API key).
- **Latency measurement conditions**: the 3.0 ms p50 above was measured in a **resident process with the in-memory indexes already hydrated** (steady-state queries, not cold process startup). At 100k entries, TF-IDF degraded-mode process memory is **~700 MB** (roughly **7×** the 98 MB SQLite file). Index LRU cap: 100,000 docs (`MINDFORGE_INDEX_MAX_DOCS`). These are local single-machine bounds: no horizontal scaling path exists, and >100k entries / >700 MB must be evaluated separately.

[^locomo-ladder]: **How 51.5% → 75.83% happened (protocol changed at every stage):** retrieval budget widened from k=5 to k=30 (58.4% release protocol kept v1 prompt + k=5), generation prompt went v1 → v5, and the LLM judge relaxed from v1 → v2 (semantic equivalence) → v3 (calendar equivalence, which alone moved 71.30% → 73.57% on identical predictions). The final v6.8.8 step to 75.83% was **differential** and gated on non-adversarial categories (`category == 5` adversarial gold is refusal and was excluded from rescue): only 128 gated refusal drafts were regenerated on frozen base predictions. On a **continuous full-pipeline rerun** with fresh sampling (`--refine-gate --refine-infer`), the same pipeline measured **74.52%** (1,480/1,986, judge-v3). See [docs/BENCHMARKS.md](docs/BENCHMARKS.md) §2.5–2.11 and the v6.9.14 review section.

## What's New

> **Scope of this section:** the v6.9.28 entry below summarizes the current release; entries after it are a curated historical excerpt (mainly up to v6.9.10). Full release-by-release history is in **[CHANGELOG.md](CHANGELOG.md)**, the authoritative and latest source. References below to "latest judged score 75.83%" reflect the score at that historical release's date — the latest full rerun is **75.78%** (see Scale & Quality above).

- **v6.9.28 — storage split & layering decoupling done + standard RRF main-path fusion + encrypted-store scale & key-recovery escrow** (2026-12-25). `storage.py` is physically split into a **968-line facade** plus **11 domain mixins** under `mindforge/core/storage_engines/` (all 304 pre-split method signatures and 71 module-level exports preserved, shipped in wheel). Core→modules direct imports drop from 44 to **0** outside `module_defaults.py` (44 lazy factory keys, AST guard). `search_broad` and `search_enhanced` now default to **standard RRF** (`fusion_strategy='rrf'`, `rrf_k=60.0`; `relevance_score` is RRF-scale ~0.016–0.05 — switch `fusion_strategy='legacy'` or `MINDFORGE_FUSION_STRATEGY=legacy` to restore legacy behavior; single-query `mf.search` scores unchanged and `search_multi` stays legacy by default). Encrypted retrieval adds an HMAC keyed-hash blind index (`memory_blind_index`) so fuzzy search can recall memories older than a truncated candidate window (`MINDFORGE_BLIND_INDEX=0` disables), and vector search moves to streaming blocks with a bounded top-k heap (removes the default 100k scan cap). Optional key-escrow recovery (`key-recovery create` / `key-recovery reset-password` CLI and `MFREC1-` recovery keys — not enabled by default; password + recovery key both lost is still unrecoverable). Backup retention `--keep N` / `MINDFORGE_BACKUP_KEEP`. mypy gate widened to 10 modules (0 errors); CI adds real Docker build & smoke job and a polling `release_gate.py` gate. Full suite **2317** tests collected (2300 passed, 17 skipped, 0 failed). LoCoMo LLM judge not rerun (latest full rerun 75.78%). Full notes: **[CHANGELOG.md](CHANGELOG.md)** and [docs/RELEASE_NOTES_v6.9.28.md](docs/RELEASE_NOTES_v6.9.28.md).
- **v6.9.27 — security & reliability hardening + full-entry unlock of encrypted stores** (2026-12-25). `rekey` re-encrypts archived ciphertext and `MFENC1:` evolution/note text columns in one transaction; `MFENC1:` text columns are encrypted by default on encrypted stores while `MINDFORGE_ENCRYPT_DERIVED` still controls vectors only. Encrypted-store fuzzy search prioritizes newer memories (`created_at DESC`, default candidate budget 50,000) with explicit truncation reporting. MCP (`--password` / `MINDFORGE_PASSWORD`) and daemon (`MINDFORGE_PASSWORD`) can now unlock encrypted stores (still fail-closed with exit code 2 when no password is given). REST adds `Host`/`Origin` allowlists, CSRF Content-Type 415 protection, `MINDFORGE_ADMIN_KEY` for `/api/meta/report` & `/api/meta/privacy`, and HTTP 503 on `critical` health. Online-snapshot atomic ZIP backup (`MindForge.backup`) and atomic rollback restore (`MindForge.restore_backup` for ZIP / `StorageEngine.restore_backup` for `.db`), hardened `doctor --fix` (mandatory pre-backup, corrupt-store refusal, non-TTY `--yes` guard), cross-process `key_generation` stale-key write protection, KDF legacy floor validation & atomic key-file writes. Plugins refuse symlinks and cap size/count at install and load at init/explicitly instead of search hot path. CI adds ruff (0 exemptions), coverage gates (total ≥55% measured 63.27%, `encryption.py` ≥60% measured 88.13%), and mypy across 5 core modules (0 errors). Full suite **2,145** tests. Latest LoCoMo full-suite rerun remains **75.78%** (75.83% was the v6.8.8 differential-protocol optimum; judge not rerun in this release). Breaking/behavior notes & upgrade steps: **[CHANGELOG.md](CHANGELOG.md)** and [docs/RELEASE_NOTES_v6.9.27.md](docs/RELEASE_NOTES_v6.9.27.md).
- **v6.9.10 — bug-fix release: install + static-analysis + review audit** (2026-12-12). Repo installed from scratch (venv + editable), swept with ruff strict rules / mypy / bandit -lll / pip-audit, the full suite, three E2E scripts, and a semantic code review. Three fixes: (1) CLI `forget-run --days 0` rejected since v6.9.2 (`_positive_int` ≥1) although 0 = cooldown-off is valid in core and MCP (`lo=0`) → now `_non_negative_int`, negatives still rejected; (2) `dashboard_3d_snapshot` applied `link_limit` as a SQL LIMIT over the whole table (oldest-first rowid order) while visible nodes are the newest `node_limit` — visible links beyond the cap were silently dropped → cursor scan, filter by visibility first, cap at `link_limit`, 50k-row scan guard; (3) fragile `from queue import deque` in `knowledge_graph.find_path` removed (undocumented re-export shadowing the top-level `collections.deque`). 7 new contracts; full suite **1,895** (1,884 passed / 11 skipped).
- **v6.9.9 — answer-quality rehearsal: deterministic relative-time resolution** (2026-12-10). `resolve_relative_time()` converts "yesterday / last night / the day before yesterday / N days ago" into absolute dates (ISO + long-form) anchored to each fragment's `[YYYY-MM-DD]` prefix — **append-only** (the original sentence is never replaced), so zero reversals by construction; overlap guard makes the longest expression win. A/B on 497 questions (deterministic judge, no LLM): **+4 temporal rescues / 0 reversals**, proxy accuracy 6.6% → 7.4% — a strict substring proxy, **not** a judged score (latest judged score remains 75.83%). Existence gate measured **0 triggers** in practice (best-overlap is never 0 for extractive answers) → stays default-off. Runner passes `category` to answerers (legacy signatures degrade on TypeError); leak-guard contract now asserts a parameter whitelist with no gold-shaped parameter. 26 new contracts; full suite **1,888** (1,885 passed / 3 skipped). Product defaults unchanged.
- **v6.9.8 — assembly alignment + v6.9.6 attribution correction** (2026-12-10). Docs/protocol release, no code change. v6.9.6's "assembly 28→36, dense 36→74" attribution was measured under `base_results=None` — the base fills the whole budget and routing contributes ≈0, so the 74% belongs to **dense + the k60 base**, not assembly. Aligned protocol on the full pool (1,977 questions): assembly 92.3% vs pure base 93.9% (**−1.6pt** overall, −4pt multi-hop); parity at k=90. Frozen eval protocol: **pure-base dense k=90** (96.1% overall, 0 bucket regressions); `mindforge-assembly` stays as an experimental backend. Lesson recorded: the 3-conversation subset showed +4pt for assembly, the full pool reversed the sign — subsets select parameters, only the full pool concludes.
- **v6.9.7 — retrieval ceiling II: k=90 Pareto point, feedback hop refuted** (2026-12-10). Full pool (1,977 questions, ctxwin=3, dense = fastembed bge-small-en-v1.5): plain base **k=90** reaches multi-hop **84%** / temporal 97% / open-domain 81% / single-hop 100% / adversarial 100% — overall **96.1%**, 0 bucket regressions vs the v6.9.6 baseline; acceptance line (multi-hop ≥80% / temporal ≥90% / open-domain ≥75%) fully met. The chain-retrieval feedback hop is **refuted**: fb0 == fb1 on all-evidence hit (append candidates only fill budget slack; the slot-reserving variant is worse, 79% → 74%) → flag kept, default 0. Fixed a real bug: `AssemblyMindForgeBackend.search()` raised `AttributeError` for backends built via `object.__new__`. 16 new contracts; full suite **1,862**.
- **v6.9.6 — retrieval ceiling I: dense + three-way hybrid recall in bench** (2026-12-10). Bench backends gain `embedding` (fastembed = local ONNX, BAAI/bge-small-en-v1.5, zero torch; fake = deterministic) via `mindforge-bench run --embedding fastembed`; the evidence-recall harness gains `--backend mindforge-assembly`. Measured on the full 1,977-question pool: multi-hop all-evidence hit 28% (lexical k30) → 52% (dense k30) → **74%** (k60; attribution corrected in v6.9.8), 0 bucket regressions. Defaults unchanged — dense engages only when explicitly requested. 10 new contracts; full suite **1,846**.
- **v6.9.5 — full bug audit: semantic fuzz sweep** (2026-12-09). F1: single-character tokens ("42", "plan B") are no longer silently dropped from the TF-IDF index — numeric-fact queries now hit top-1 correctly. F2: bench date parsing accepts month abbreviations and validates with a real calendar (no more fake `2023-02-30` anchors). F3: `add/update/supersede` time parameters accept datetime/ISO strings instead of raising raw `float()` stack traces. Audit surface all green: facade invariant fuzz (6×150 random ops), MCP 90 tools × 27 adversarial parameter sets = 0 exceptions, REST all endpoints 0×5xx, encryption/rekey/backup-restore/bi-temporal round-trips. 16 new contracts; full suite **1,836**.
- **v6.9.4 — packaging integrity: dashboard ships in the wheel** (2026-12-09). `mindforge.dashboard` was missing from the `packages` list since v6.8.0, so `/dashboard` was a permanent 404 on pip installs (source/checkout installs worked). Fixed, with two reconciliation contracts: every regular `mindforge.*` subpackage must appear in the packages list (future omissions fail CI), and a real wheel build must contain the dashboard modules. 6 new contracts; full suite **1,820**.
- **v6.9.3 — 3D live preview: watch your memory store work** (2026-12-09). `MindForge dashboard` now serves `/dashboard/3d`: memories are stars, `memory_links` are lines, audit events are ripple pulses. Deterministic layout — layer = radius ring (sensory inner → permanent outer), category sector + id-hash jitter = angle, importance = height, access count = size; hover shows preview/tags/access; drag to rotate, wheel to zoom, double-click to reset, idle auto-spin. "Working" feel: the page polls the audit trail every 2s (`since`-incremental), so add/search/delete/evolve pulse their memory nodes in real time and searches flash a banner with the query text. Zero-dependency 3D: Canvas 2D with a hand-written perspective projection (no three.js/WebGL), same shell/data separation and `textContent`-only XSS posture as the 2D dashboard, privacy model identical to `/api/dashboard`. 11 new contract tests; full suite **1,814** (1,811 passed / 3 skipped). Defaults unchanged.
- **v6.9.2 — full-surface bug audit: no more silent wrong results or stack traces** (2026-12-08). SQLite treats a negative LIMIT as "unlimited" and a negative OFFSET as 0 — `list --limit -5` used to silently return every row and print `use --offset -5 for more`; `tags --top -5` silently dropped the stats; `search --limit -3` raised a raw ValueError. All 126 numeric CLI entry points (`--limit/--offset/--top/--count/--days/--port`, …) are now validated at the argparse boundary, and `--port` is bounded to 1–65535. The bench CLI validates `--k/--convs/--expand-context/--assembly-*` and turns missing `--data`, missing judge keys, and missing/corrupt reports into readable exit-code-2 errors; `mindforge-bench export` refuses to write an empty submission (missing `records`, malformed report or `--questions` file used to silently write 0 predictions with exit 0). `import_json` now rejects non-object JSON, missing/non-list `memories`, and malformed JSON instead of silently importing 0 rows or raising AttributeError; the REST layer clamps `limit/depth/min_cluster_size/max_nags/max_tokens` through `_safe_int`, MCP drops its three raw `int(args.get("limit"))` sites, and LLM/embedding endpoints must be http(s) so `file://` cannot be misconfigured. 44 new contract tests; full suite **1,803** (1,800 passed / 3 skipped). Behavior on valid input is unchanged.
- **v6.9.1 — copy honesty: the reranker is a heuristic, not a neural cross-encoder** (2026-12-08). Documentation-only patch, no behavior change. The 5 ms "Cross-Encoder Rerank" figure always measured a dependency-free multi-feature heuristic (token / phrase / n-gram / proximity priors) — `CrossEncoderReranker` loads no transformer weights. Tables now say "+Heuristic Rerank", with an explicit footnote that a neural reranker belongs to the optional `[embedding]` path and is not in that table; website / CLI / MCP / facade copy aligned. Also folds in the post-6.9.0 audit: `CITATION.cff` synced to 6.9.1, the roadmap covers v6.4–v6.9, `BASELINE.md` is marked as a frozen 2026-12-03 snapshot, and `REPO_EXPOSURE` refreshed to 1,759 tests / 75.83%. Packaging re-verified: the wheel contains only `mindforge/*` plus the `MindForge.py` shim; `import mindforge` takes 129 ms and pulls no heavy optional dependency. Full suite 1,759.
- **v6.9.0 — assembly layer: bucket-routed retrieval + LoCoMo-Refined export** (2026-12-08). The bench pipeline now routes weak buckets to existing product capabilities instead of reimplementing retrieval in the harness: multi-hop → `search_chain` (zero-LLM entity decomposition), temporal → new `search_temporal` (bi-temporal `_fact_current` + time-anchor iteration), open-domain → `search_broad`; strong buckets keep plain search. Base candidates are preserved in order and assembly results only fill the remaining budget — zero regressions by construction (an earlier global re-rank was measured to evict temporal evidence, 1.0→0.0, and was rejected). Also fixed the root cause that made LoCoMo time anchors dead all along: dates like `"1:56 pm on 8 May, 2023"` were truncated by `[:10]` into an unparseable string, so `_parse_query_window` / `_normalize_temporal` never fired; `mindforge/bench/dates.py` now parses them to strict ISO. New `mindforge-bench export --format locomo-refined` emits the official `{"qa_id": "conv-26#q0000", "predicted_answer": ...}` JSONL. Deterministic evidence recall on the three v6.8.8 wrong pools (276 questions with gold evidence, no LLM): all-evidence 49.3% → **66.3%** (multi-hop 34.5→55.6, temporal 74.4→84.1, open-domain 50.0→67.3; 47 gains / 0 regressions). Honest boundary: a plain k=60 base still leads on multi-hop (62.7%) and by 3.6pt overall — assembly recovers most of the larger-k gain through per-bucket routing, it does not beat k=60 for free. No judged rerun this round (no LLM key in the environment); latest judged score remains **75.83%**. 33 new contracts; full suite 1,759. Defaults unchanged.
- **v6.8.8 — refusal rescue: relative-time resolution** (2026-12-07). Wrong-answer structure showed every non-adversarial refusal is a wrong answer (128/128 at judge-v3 <9 — cat 1-4 gold never contains "not mentioned"), 73 of them with annotated evidence inside the top-30 retrieval. Root cause is expression shape, not missing evidence: fragments state the fact with relative time ("last night", "for 3 years now", "next Sunday") while every fragment carries its `[session date]` prefix — the v5 verbatim-existence gate refuses rather than resolve. `--refine-rescue` fires on refusal drafts in non-adversarial categories only (adversarial gold IS the refusal — 358 correct refusals untouchable by construction, category-excluded, prompt-independent) and dispatches a rescue prompt: resolve relative time against fragment dates, subtract dates for durations, attribute facts spoken by the other speaker. Differential protocol (only the 128 gated refusals regenerated on top of the rgate+rinfer frozen preds; both judges re-run): judge-v3 **75.03% → 75.83%** (1,506/1,986, **16 rescues / 0 reversals**); judge-v2 72.21% → 73.01% (16 rescues / 0 reversals). Reversal risk is structurally zero — all 128 started at 0. temporal 71.3% → 74.1%, open-domain 41.7% → 43.8%, multi-hop 49.3% → 49.6%; adversarial 359/446 bit-identical. Prompt iteration note: a two-step variant scored worse (+10 vs +16) and was rejected wholesale — one shipped prompt, full-set differential only. 10 new contracts; full suite 1,726. Defaults unchanged.
- **v6.8.6 — LoCoMo 75% reached: inference-aware refine** (2026-12-06). Wrong-answer structure at 74.57% showed the largest fixable cluster: open-domain inference-shaped questions (would / might / could / likely / based on) whose gold is itself an inference — the v5 verbatim-existence refusal gate is structurally wrong for them (45 false refusals, 21 with all evidence in context). `--refine-infer` fires only on inference-shaped, non-temporal questions (question text only, no category labels; 47/1,986 coverage: open-domain 41, single-hop 3, adversarial 3) and dispatches a dedicated refine prompt that turns "not verbatim in fragments" from a refusal reason into an inference license. Differential protocol (only the 47 gated questions regenerated with the shipped implementation on top of the rgate full-suite preds; the other 1,939 preds untouched; both judges re-run on those 47): judge-v3 **74.57% → 75.03%** (1,490/1,986, **9 rescues / 0 reversals**) — the 75% milestone, exactly closing the 9-question gap; judge-v2 71.60% → 72.21% (12 rescues / 0 reversals). open-domain 32.3% → 41.7%; adversarial 359/446 untouched (0 reversals — the gate covers only 3 adversarial questions and healthy refusals stay 10→10). Ladder on one generation pipeline: 58.4% (release protocol) → 64.6% → 71.3% → 71.6% → 73.6% → 74.6% → **75.0%**. 9 new contracts; full suite 1,716. Defaults unchanged.
- **v6.8.5 — LoCoMo 73.6% → 74.6% final: gated refine confirmed at full scale** (2026-12-06). Doc-sync release, no code change: the v6.8.3 question-shape gate (`--refine-gate`) completed the full 1,986-question suite — 71.30% → **71.60%** (+0.30pt, judge-v2), and re-judged under the calendar-equivalence judge → **74.57%**. The same-preds comparison 73.57% → 74.57% means gated refine's true full-suite effect is **+1.0pt**, exactly matching smoke. Judge ladder on one generation pipeline: 58.4% (release protocol) → 64.6% → 71.3% → 71.6% → 73.6% → **74.6%** — 0.43pt (9 questions) short of 75%. Per-bucket finals: multi-hop 49.3%, temporal 71.3%, single-hop 86.0%, open-domain 32.3%, adversarial 80.5% (60 rescues / 1 reversal, defensive line intact).
- **v6.8.4 — LoCoMo 71.3% → 73.6%: calendar-equivalence judge** (2026-12-05). The temporal gap decomposed: of 105 wrong temporal answers at judge-v2, 79 have all gold evidence in context — 27 of them are "when" questions whose gold is itself a fuzzy relational phrase ("the week before 6 July"), and giving the arithmetically correct absolute date gets mis-scored (e.g. "the Tuesday before 20 July" → "18 July" scored wrong). Judge-v3 (`--judge-prompt v3`) adds one calendar-equivalence rule on top of v2: relational gold ≡ correctly converted absolute date, wrong arithmetic still penalized. Re-judging all 1,986 answers on the same v5@k30 preds: **71.30% → 73.57%** (+2.26pt), 46 rescues / **0 reversals**, adversarial line untouched (78.9%, 0 flips). Structured date-table (`--date-table`, session dates + weekday anchors in context) refuted by smoke: -2.0pt — the mechanism pushes answers toward precise absolute dates while 27 gold phrases are relational, confirming the temporal gap is judge-protocol, not generation-side. Gated self-refine shipped in v6.8.3 (`--refine-gate`, question-shape gating: enumeration-shaped questions only, temporal excluded; smoke 71.4→72.4% with multi-hop +9.4pt and the temporal damage zone gated to zero; full-suite confirmed in v6.8.5: +0.30pt under judge-v2 (71.60%) and +1.0pt under judge-v3 (74.57% — gated refine's real full-suite effect, matching smoke)). Repo-wide bug-grade lint now zero: 12 real defects removed (a degradation warning that never silenced due to from-import shadowing, closure late-binding, dead loop bodies). 15 new contracts; full suite 1,707. Defaults unchanged.
- **v6.8.2 — LoCoMo 58.4% → 64.6%: generation prompt + retrieval k-grid** (2026-12-05). Six prompt versions, two context-selection strategies and two verification-pass designs, all measured on the full 1,986-question suite; three of four directions refuted and recorded honestly. v5 prompt (forced absolute-date conversion for temporal + strict answer scope) is the first net gain: 60.5% at k=10 (temporal 40.2%→52.6%). k-grid: 63.0% at k=20, **64.6% at k=30** (+6.2pt vs the 58.4% release protocol; multi-hop 12.1%→30.5%, temporal 40.2%→59.2%, single-hop 66.3%→74.3%, open-domain 13.5%→24.0%; adversarial 95.3%→80.5% — the standing cost of eager answering). Evidence-recall harness gains `--strategy` (topk/groupdiv/hybrid): same-k diversity selection is net-zero — refuted; all-evidence containment ceiling reaches **85.7% at k=30** (real categories 91-98%), so the remaining gap is generation/judge-side (near-miss pool, adversarial protocol tension, date arithmetic). `--verify` pass refuted in two designs (traps and derived answers are inseparable at fragment level). Semantic-equivalence judge (`--judge-prompt v2`, separately reported protocol) recovers the near-miss pool: **71.3%** on the same pipeline (single-hop 83.2%, multi-hop 42.9%, temporal 67.3%); ungated self-refine pass refuted (temporal -8.1pt). 12 new contracts; full suite 1,692. Defaults unchanged (v1 + k=5 keeps the 58.4% protocol reproducible).
- **v6.8.1 — evaluation correctness: category-map fix + reproducible evidence-recall harness** (2026-12-04). Fixed the LoCoMo category map 1↔2 swap (`1→multihop(282), 2→temporal(321)`, verified two ways: 95% of cat-1 gold evidence spans ≥2 sessions; 82% of cat-2 questions are "When did/How long" — totals unchanged, categories now truthful). Closed the `MindForge-bench` reproducibility gap: the generic harness previously shipped no coordinate tags and no time anchor, so it could not reproduce the 58.4% full-pipeline score — LoCoMo items now carry `turn_metas`, backends write the same `day:/dia:/ctxgrp:/ctxseq:/ctxdate:` tags, and the runner passes `expand_context`/`time_anchor` (new `--expand-context` flag; legacy third-party backends fall back automatically). New zero-LLM deterministic evidence-recall harness (`benchmarks/locomo_evidence_recall.py`): shows the judged-score hard ceiling rises from 71.9% (k=5) to 78.7% (k=10) — 75% is theoretically reachable, with the biggest gaps on the generation side (327 false refusals, relative-date arithmetic). `locomo_ctxwin_eval.py` gains `--gen-prompt v2` (anti-false-refusal + forced enumeration + two-step date math; default v1 keeps the 58.4% protocol reproducible). 8 new contracts; full suite 1,680. Defaults unchanged.

- **v6.8.0 — see your memory: local dashboard + one-command integration** (2026-12-04). New `MindForge dashboard`: a local, read-only web console served by the REST API — stat cards, layer/privacy/category distributions, top tags, recent memories, and search, in a self-contained zero-dependency page (no CDN, no build step). Security in depth: data/shell split (the shell holds no memory data; all data sits behind `_check_auth`), `textContent`-only rendering plus a strict CSP (`default-src 'none'`), actor privacy filtering identical to list/search, encrypted previews decrypted in-process only. New `MindForge integrate` prints copy-paste snippets for MCP / LangGraph / CrewAI / Python / REST / CLI with entry-point names verified against the real package. Security sweep: 6 world-readable plaintext-export paths tightened to 0600 (agent/Excel/CSV/Markdown/Obsidian/CLI JSON·HTML·XML). 30 new contracts; full suite 1,672. Defaults unchanged.

- **v6.7.11 — security-audit close-out + least-privilege read-only mode** (2026-12-02). Re-verified every external-audit finding against current source (the lone "high" SSRF item is a false positive — `metadata.google.internal` sits in the webhook *reject* blacklist; hardcoded "secrets" are test fixtures; base64/Δimp are serialization/CLI symbols, not obfuscation). Closed the two real low-severity leftovers: new `MINDFORGE_READONLY=1` read-only mode (REST rejects all writes; MCP whitelists read-only tools, fail-closed) so untrusted agents can be issued least-privilege tokens, and exact-pinned dsh plugin dependencies synced with the committed lockfile. 5 new contracts; full suite 1,642. Defaults unchanged.

- **v6.7.10 — the 60-second proof** (2026-12-02). New `MindForge demo`: one command teaches a fact in one process, exits, and recalls it in a brand-new process against a throwaway temp db (~2 s, zero-dependency mode, never touches your real library). The README first screen now leads with `pip install mindforge-memory && MindForge demo` plus a hard-numbers strip (2,401 tests · 100k-entry p50 3.0 ms · one 98 MB file) instead of download counts. 4 new contracts; full suite 1,637.

- **v6.7.9 — plain-words promise + the bug the promise audit found** (2026-12-02). The value proposition is now one repeatable sentence: *your agent remembers what you told it last month — and won't feed you facts that expired three months ago.* Auditing that promise against the code found a real bug: superseded / expired facts (closed `valid_to` windows) were still recalled as current by `search`. Fixed with a `_fact_current` filter at both result-build points; as-of history (`valid_at`), versions and audits untouched. 7 new contracts; full suite 1,633. Deep scan (ruff F/E9/B/PLE) cleared to zero: 8 `zip(strict=True)` hardenings, 2 constant-getattr and 13 unused-loop-variable cleanups.

- **v6.7.8 — the "get seen" release** (2026-12-02). Zero functional code changes: hook-first bilingual README, a real-CLI demo GIF (`docs/assets/demo.gif`, regenerable via `scripts/make_demo_gif.py`), a reproducible contract-ID lookup case (**50/50 top-1 hits, p50 2.52 ms**, `examples/contract_lookup_demo.py`), an English launch kit ([LAUNCH.md](LAUNCH.md)), and a single-protocol benchmarks page with an honest limits list ([docs/BENCHMARKS.md](docs/BENCHMARKS.md)).

v6.1.3 – v6.6.3 shipped in two weeks (2026-11-01 → 11-17), guarded by **1,400+ tests**.

- **v6.6.3 — ultimate bug-fix pack + retrieval enhancement for the named v6.6 targets** (2026-11-17). Three externally-found must-fix stability bugs closed (daemon dies on any invalid-UTF-8 input line — strict→replace decoding; REST double HTTP response after 413; lone-surrogate crash in the encrypted write path), plus rekey race honest-error and daemon error-dict forwarding. Temporal parsing overhauled: year-month queries (2024年5月 / 2024-05) no longer parse to None (full-month window now), English month-name dates (17 July 2023 / May 2023) parsed and matched on the evidence side, N-quantity windows actually multiply (two weeks ago had a 2-day window since v6.5.7), weekday expressions (last Wednesday / 上周三) resolved precisely, and Chinese phrases now flow through assembly-layer normalization. New retrieval layer (zero LLM, all rule-based): `search_chain` (hop1 evidence → entity extraction → hop2, the structural fix behind the multi-hop 25.2% bucket), path-aware graph retrieval (A-B shortest-path bridge evidence at 0.65), `decompose_two_hop` rule split, and `search_broad` open-domain entry. 40 new contract tests (`tests/test_v663_fixes.py`, `test_v663_bench_header.py`); full suite 1,481 green. LoCoMo re-judge pending an external API key.

- **v6.6.0 — security fix pack from dual-judge external review** (2026-11-14). Qwen4-Max (Doubao) and Kimi K3.1 independently reviewed the codebase; their overlapping findings became this release. (1) **GDPR erasure completed**: `gdpr_erase_all` now cascades to 17 tables — added `knowledge_graph` entities, `memory_snapshots`, `memory_templates`, and the four drama_* creation-content tables that previously survived erasure (the "right to be forgotten" had a real gap). (2) **Legacy key-file verification fixed**: v5.5-era key files (no `verify_blob`) previously accepted *any* password during `rekey` — a wrong old password could rewrite the key file and orphan all data. Rekey now probe-decrypts a real ciphertext from the store; empty stores fall back to the old behavior. (3) **KDF cost floor**: `KDFParams.from_dict` rejects tampered parameters (PBKDF2 < 60k, scrypt N < 4096) that would downgrade brute-force cost — key files and ciphertext headers are attacker-visible input. (4) **Compression × encryption unblocked**: `compress_memories` previously raised `SecurityError` on encrypted stores, making the two flagship features mutually exclusive by default. Compression now hydrates its TF-IDF index via the same in-memory decryption path as `fuzzy_search` (`_plaintext_for_index`) — plaintext never touches disk or FTS5. (5) **Interface matrix completed**: REST gains `/api/gdpr/report`, `/api/gdpr/export`, `/api/gdpr/erase` (confirm=true required), `/api/compress`, `/api/compressions`; MCP gains `gdpr_report`, `gdpr_erase` (confirm required), `memory_compress` — 87→90 tools, all three interfaces now expose the full governance surface. (6) **Honesty fixes**: README previously claimed "six-way hybrid search"; the actual retrieval count is four (vector/FTS5/TF-IDF/fuzzy) — wording corrected, and the cross-encoder/heuristic distinction is now explicit. LoCoMo full-suite results (51.5%, dual-judge) added to the benchmarks section. 7+ new contract tests (`tests/test_v656_security.py`).

- **v6.4.9 — ten-million-char library at millisecond latency: FTS5 high-frequency-phrase scoring pruned** (2026-11-11). The last honest bottleneck from v6.4.8's ledger. Root cause (30k per-path timing): under the trigram tokenizer, corpus-wide phrases (template data's "陈述性记忆") match every row — bm25 full-match scoring cost 50.5ms/query, the dominant remainder of 100k mixed latency. Fix, query-side df pre-pruning symmetric to TF-IDF max_df: a phrase's df upper bound = min df of its trigrams (phrase matches ⊆ every trigram's row set); prune at 5% of corpus size; keep the lowest-ub phrase if all pruned. df is served from an in-process cache keyed by `max(rowid)` (add/update invalidate; hard-delete leaves df slightly stale = prunes more conservatively) — **two real pitfalls found en route: fts5vocab is a *streaming virtual table* — per-term probes AND `IN` batches trigger full scans (combined regressed 17→45ms before the cache)**. Plus: FTS5 path skipped on pathological fallback (no discriminating signal). Clean-environment 100k re-bench: pathological 122→**0.4ms** (−99.7%), mixed 134.9→**3.0ms** (−98%), all query types millisecond-class at ~10M chars. AI-flavored comment cleanup (essay-style docstrings → engineer-speak, info preserved). 5 new guards.

- **v6.4.8 — pathological query path & index-blindness fix: O(N) fallback eliminated, TF-IDF actually indexing** (2026-11-11). Two deeper findings beyond the v6.4.6 stress test: (1) the all-common-word fallback traversed *all* inverted chains at full length (O(N×dims), 209ms p50 at 100k), and the 0.5×N max_df threshold still let half-corpus chains into the active set; (2) **the TF-IDF vocabulary had been locked to the first 5 documents** — every incremental add after that indexed as an empty vector (the TF-IDF path was effectively half-dead since v6.4.6; published numbers were carried by FTS5/fuzzy). Fix, six cuts: max_df tightened 0.5×N→**0.05×N**; fallback semantics → **shortest-chain-first** (≤3 dims, per-chain cap 5,000, islice); fuzzy candidate budget (SQL cap 2,000 with exact-substring-first ordering); fuzzy gating (runs only on zero TF-IDF hits — the true typo-correction scenario; encrypted mode unaffected); `incremental_fit()` vocabulary growth for adds after fit (old vectors not recomputed — new tokens contribute zero on old docs mathematically); empty-query fallback-signal reset. 30k repro: pathological steady-state 3825→**4.0ms** (−99.9%), mixed pipeline 1607→1.2ms, fuzzy single-path −93%. 100k re-bench: pathological −44%, all numbers now true full-pipeline. Remaining bottleneck honestly documented: FTS5 high-frequency-phrase scoring (v6.5). New observable `_last_traversed` + deterministic budget contracts. 9 new guards.

- **v6.4.6 — scale validation & retrieval benchmarks** (2026-11-10). First 100,000-entry stress test: add throughput ~600/s (linear), ~98MB db, memory peak ~700MB (TF-IDF degraded mode), search p50 7.4ms (rare token, −92% vs pre-fix) / 143ms (realistic mixed); pathological all-common query 421→218ms (−48%). Fixed a real bottleneck found by the stress test: Chinese long-query p50 was 421ms — profile showed low-IDF common words degenerating the inverted index into full-corpus scans. Fix: two-tier pruning (relative-eps + standard IR max_df stop-wording for df > 0.5×N) + heapq.nlargest; pathological all-common-word queries (synthetic-template data only) honestly documented as known O(N) characteristic, realistic queries verified unaffected (8k A/B, 30k side-by-side: 43ms mixed vs 86ms pathological). Shipped reproducible benchmarks (`benchmarks/scale_bench.py`, `benchmarks/quality_bench.py`): needle Recall@1 = 1.0 / MRR = 1.0, zero noise false-recall. Full LLM-judged benchmarks (LoCoMo/LongMemEval) deferred — needs external LLM API key. 7 new guards.
- **v6.4.5 — audit-driven fixes** (2026-11-10; v6.4.4 skipped by maintainer decision). Two inverse doc-code inconsistencies (v6.4.3 fixed "claimed but not done"; this one fixes "done but not tracked"): `connectors.py` outgoing HTTP User-Agent was hardcoded `MindForge-Connector/5.8.9` — lying about the version to every target site since the 5.8.9 era (`event_bus.py` fixed the same disease in v5.6.8; this one slipped through). Now dynamic from the single version truth. Website "core modules" count was stale (17 in prose, 15 in stat card, 31 measured) — both fixed to the measured 31; MCP tool count 87 verified exact, untouched. Audit archive (not a defect): WAL auto-checkpoint verified healthy under daemon-like load — 4 rounds × 400 mixed ops, WAL converged at ~4.1MB (default 1000-page threshold), TRUNCATE resets to zero. 5 new guards in `tests/test_v645_fixes.py`.
- **v6.4.3 — documentation-code consistency fix** (2026-11-10). Pre-release audit found that v6.4.2's claimed first cut — WAL + `synchronous=NORMAL` — **never landed in code**: `_get_conn()` set only `journal_mode=WAL`, leaving `synchronous` at SQLite's default FULL. The 2.1× search gain was real, but carried entirely by the other four cuts — real numbers, misattributed cause. This release adds `PRAGMA synchronous=NORMAL` on the WAL branch (per-connection, cross-thread; network-FS DELETE fallback stays FULL by design). Same-machine A/B on SSD shows no statistically significant latency delta (search p50 1.8 → 1.8ms — fsync is ~0.1ms-scale here); the benefit targets slow disks and IO-saturated containers, and more importantly makes the documented power-loss semantics (un-checkpointed access counts / search audits may be lost; compliance audits still commit immediately) actually hold. 4 new guard tests in `tests/test_v643_fixes.py`.
- **v6.4.2 — tens-of-thousands-chars latency: another 2×** (2026-11-09). Same-machine A/B benchmark (400 memories / ~47k chars, 3 runs each): **search p50 6.3→3.0ms (2.1×), p95 11.7→4.2ms (2.8×)**; 24k-char library p50 2.5ms; fast machine state 1.8ms. Five surgical cuts: WAL + `synchronous=NORMAL` (commits skip per-write fsync), enum-downgrade memo, `row.keys()` set reuse, first-visit access-count batching merged into one `flush_access()` transaction per search, and search-audit INSERT folded into the same commit. The v5.6.3 throttle contract and v5.5.4 `recently_accessed` semantics are pinned by 23 contract tests — all green. Compliance-grade audits still commit immediately. *(Note: the `synchronous=NORMAL` cut landed in v6.4.3 — see above.)*
- **v6.4.1 — million-character millisecond search** (2026-11-09). Scale benchmark (8,000 memories / ~990k chars) exposed a fuzzy-fallback long tail: search p95 881ms. Root causes: SequenceMatcher wasted on mathematically-impossible matches (ratio = 2M/(m+n), M ≤ m, so n ≥ 4m can never pass 0.4) + a ~50μs/entry Python full-scan tax. Fixed with a math-capped prune + SQLite-level candidate pre-filtering: **search p95 881→30.7ms (28×)**, add p50 2.6ms flat at 10k-scale. New `scripts/bench_scale.py` + CI scale guard (3000 memories, millisecond contract) + 4 behavior-level regression tests pin the semantics.

- **v6.4.0 — resident daemon & performance guards** (2026-11-08). New `MindForge daemon` subcommand: line-JSON over stdio, engine resident in a long-lived process — per-request p50 2.5ms vs 400–700ms for CLI subprocess spawning (two orders of magnitude; 2026-11-09 quiet-machine re-bench: 2.5ms vs 401ms p50, ~160×). CI now guards latency (engine in-process thresholds) and daemon 13-step E2E alongside the 16-step CLI E2E guard.
- **v6.3.6 — E2E-verified fixes** (2026-11-07). Found by real-bridge E2E testing of dsh-mindforge v3.0: compression TF-IDF index was never hydrated on real stores (`compress` always reported 0 clusters — now hydrated from storage), four v6.3.5 commands ignored `--json` (fixed), `adaptive_search` leaked `session_id` into privacy access control (INTERNAL memories always rejected — permanently empty results, now separated), and `key_file=""` misdetected as encryption. Tests 1210 → 1219.
- **v6.3.5 — Memory compression & adaptive context** (2026-11-07). Two new capabilities: MemoryCompressor clusters near-duplicate memories (TF-IDF cosine), replaces them with a searchable summary, and restores originals on `decompress` — compressed sources stop appearing in every retrieval path; STRICT memories never participate. AdaptiveContextEngine tracks per-session query patterns and dynamically adjusts the relevance threshold (exploration mode lowers it, focus mode raises it, always bounded). Facade methods + four new CLI commands (`compress`, `compress-list`, `decompress`, `adaptive-search`). Also fixes a P0-class integration issue in the draft compression write path (raw SQL bypassing FTS/embedding/audit — including a plaintext-into-encrypted-store flaw) and a ZeroDivisionError in keyword search.
- **v6.3.2 — Explain everywhere** (2026-11-06). Retrieval explainability, previously CLI/Python-only, is now aligned across all three interfaces: MCP `memory_search` gains an `explain` parameter and REST `/api/search` accepts `?explain=1` — per-result score breakdowns (per-path scores, winner, fusion details) everywhere, zero overhead and byte-identical responses when not requested.
- **v6.3.1 — Encryption upgrade: scrypt KDF** (2026-11-06). The default key-derivation function moves from PBKDF2 to scrypt (N=2^16, r=8, p=1 — a 64 MiB memory wall): GPU/ASIC rigs can no longer parallelize offline brute-force; per-derivation cost ~0.3 s. New key files and encrypted exports use scrypt; every historical key file (PBKDF2 600k / 60k / legacy) still decrypts unchanged, and `rekey` migrates an existing store in one step. Also fixes a P0: facade `rekey()` had been broken since v5.8.13 (dead import path), and bumps cryptography to ≥50.0.2.
- **v6.3.0 — Retrieval explainability** (`search --explain`). Hybrid search used to be a black box: you saw the ranking, not the reasoning. Every result can now carry its full score breakdown — per-path scores (TF-IDF / FTS5 / fuzzy / vector), the winning path, and text+vector fusion weights when both hit. Debug why a memory ranked first — or why another was never recalled at all. Zero overhead when disabled.
- **v6.2.0 — Growth governance & reproducible benchmarks.** Audit logs get a brake: search-audit debouncing (one row per unique query per 60 s, compliance events never sampled or pruned), `audit-prune` for trimming, and a 7th doctor check that flags runaway growth. Also ships `benchmarks/repro_benchmark.py` — the methodology that killed the "encrypted writes are faster" benchmark artifact: same-N alternating rounds, P50/P95 latency over 50 samples per query type, 8-thread concurrency runs, orphan-repair verification.
- **v6.1.3 — Self-healing data integrity.** GDPR erasure now removes derived data too — embeddings, notes, review schedules, evolution history, and graph relations (five tables previously survived "the right to be forgotten"). `doctor` gained orphan detection with one-command repair (`--fix`): dangling graph references, orphaned versions, and stray embeddings left behind by older cascade deletes are found and cleaned, with `dry_run` for impact assessment.
- **v6.1.1 — Follow-up closed loop.** Memories don't just wait to be queried — they nudge. Follow-up items can now trigger proactive reminders when their time comes (90 MCP tools total).

## Features

*Version tags in parentheses below mark when a capability first shipped — the current release is the badge at the top of this page.*

**v6.0.0 — multi-agent spaces & 6G preview (2026-10-31)**

- **Multi-agent memory spaces** — shared spaces with three-tier roles (owner / editor / reader), last-write-wins conflict resolution, and PRIVATE / STRICT privacy guardrails. Promoted from experimental to a supported capability; available through the `multi_agent` facade, CLI `space-*`, MCP `space_*`, and the v6 port registry (status `AVAILABLE`).
- **6G AI memory preview** — four capabilities on the preview port, each replacing a former stub: parallel Preview Channels (isolated SQLite stores that never touch the stable database), context distillation (`distill_context` ranks memories HIGH / MEDIUM / LOW under a token budget), incremental index statistics (write-time indexing with near-real-time recall metrics), and per-memory timelines (versions, evolutions, and audit trail). Available through CLI `preview-*`, REST `/api/preview/*`, and MCP `preview_*`.
- **Agent workflow toolkit** — eight features covering the full memory lifecycle: chat-history import for cold start, timeline visualization, shareable skill packs, memory evolution, outcome-based learning, memory passports for cross-model migration, explainable principled forgetting, and follow-up tracking. Each is exposed consistently across CLI, REST, and MCP.
- **v6 port registry** — `v6_status()` reports capability readiness; `v6_port(capability)` injects a ready-to-use instance (multi-agent adapter or memory preview), so callers can depend on ports instead of concrete modules.

**Retrieval**

- **Six-way hybrid retrieval (real, as of v6.6.0)** — six recall paths fused into one ranked result set: vector, FTS5, TF-IDF, fuzzy (the four core paths, using uncalibrated per-path max-score fusion rather than standard RRF; per-path breakdown via `search --explain`), **temporal anchoring** (query absolute dates / anchored relative phrases → windowed recall; v6.6.0) and **knowledge-graph adjacency** (entity match → 2-hop relation walk → memory back-references; v6.6.0). Single-query `mf.search` keeps this per-path fusion unchanged; for multi-perspective expansion, **`search_broad` and `search_enhanced` default to standard RRF since v6.9.28** (`fusion_strategy='rrf'`, `rrf_k=60.0`, configurable via parameter / `MINDFORGE_FUSION_STRATEGY` / `MemoryConfig`; note `relevance_score` in RRF mode is RRF-scale ~0.016–0.05). **Paths 5 and 6 behave differently (`mindforge/core/query.py`):** path 5 **temporal mixes into the main ranking** (window-matched evidence enters `score_map` and overrides only when its score is higher), whereas path 6 **graph adjacency only tail-fills** (appended after the four core paths only when they return fewer than `max_results` items, never evicting existing core hits). Degradation is per-path and safe: **encrypted stores skip temporal** (ciphertext is not SQL-matchable; KG entities are plaintext so graph can still run on them, and empty KG or unmatched entities simply yield no graph candidates), missing time anchor degrades to absolute-date-only. On encrypted stores, fuzzy candidate selection prefers newest memories (`created_at DESC`) and surfaces an explicit notice when the candidate cap is exceeded — and since v6.9.28 a DEK-derived HMAC blind index (`memory_blind_index`) can recall older memories beyond a truncated candidate window (`MINDFORGE_BLIND_INDEX=0` disables); encrypted vector brute-force scan is deterministic and now streams in blocks with a bounded O(top_k) heap instead of a default 100k cap.
- **Knowledge graph** — automatic entity and relation extraction, path finding, and associative recall.
- **Weighted recall** — multi-factor scoring (coverage, importance, access frequency, time decay) instead of similarity alone.

**Memory lifecycle**

- **Four-tier memory** — sensory buffer, short-term, long-term, and permanent tiers with Ebbinghaus-based decay and consolidation. Consolidation is **explicit, not scheduled**: MindForge has no background consolidation scheduler, and `MemoryConfig.auto_consolidate` / `consolidate_interval_hours` are currently unwired legacy knobs (deprecated for config-driven scheduling; do not rely on them). Call `m.consolidate()` explicitly (or via CLI/MCP) to run consolidation.
- **Conflict detection** — antonym pairs, attribute inconsistencies, and timeline conflicts, with automatic decay.
- **Procedural memory (Cases → Skills)** — `record_experience()` stores agent success cases, `distill_skills()` turns them into reusable skill templates (persisted, restart-safe), `skill_match()`/`skill_render()` reuse them on new tasks with parameterized steps (v5.8.0).
- **Knowledge-graph pipeline** — `auto_extract_graph` hooks into `add()`; `extract_graph()` draws entities/relations into a persisted graph (survives restarts), `graph_related`/`graph_path` query it, STRICT-privacy memories are never extracted (v5.7.9).
- **Reproducible embedding eval** — `benchmarks/embedding_eval.py` compares hybrid / vector / FTS5 / TF-IDF on a fixed multilingual set with fixed seeds (Recall@5 / MRR@10 / NDCG@10); deterministic `fake` backend runs without any model for CI baselines (v5.7.8).
- **Agent memory governance** — `agent_pin` freezes decay and pins key memories, `agent_forget` soft-deletes with a reason, `agent_decay_boost` accelerates forgetting, and `expire_memory` closes a fact's validity window (v5.7.7).
- **Conflict auto-reconcile** — `reconcile_conflicts` closes the stale side of `keep_newer` / `keep_higher_importance` conflicts (Bi-temporal expiry, never deletes), and routes `merge` / `review_needed` to human review (v5.7.7).
- **Connector framework** — pluggable `json` / `csv` / `markdown` / `file` / `url` connectors with a registry and SSRF guard; extensible via `register_connector` (v5.7.7).
- **Bi-temporal facts** — `valid_from` / `valid_to` windows with as-of queries (`valid_at`) and `supersede` fact replacement that expires the old fact instead of deleting it, keeping full version history (v5.7.6).
- **Skill extraction** — clusters memories into reusable slots, steps, and trigger words.

**Privacy and security**

- **Privacy engine** — four isolation levels (PUBLIC / INTERNAL / PRIVATE / STRICT) with fine-grained access control.
- **At-rest encryption** — AES-256-GCM with scrypt as the default KDF (PBKDF2-SHA256 retained for historical keys and ciphertexts).
- **Encrypted export / import** — `export-json --password` and `import-json --password` produce encrypted backups that remain unreadable even if the file leaks (v5.7.3).
- **GDPR toolkit** — `gdpr-report` / `gdpr-export-all` / `gdpr-erase` for data portability and the right to be forgotten, with automatic backup before erasure (v5.7.6).
- **Memory health report** — `memory_report()` aggregates four-tier counts, TTL expirations, trash, conflict events, FTS consistency, database health, and encryption status, without exposing any plaintext memory content (v5.9.0).
- **Audit export** — `export_audit()` returns machine-readable audit entries (limit / since / actor filters) for GDPR and forensics; exposed as `GET /api/audit` (v5.9.0).
- **Privacy health check** — `privacy_report()` aggregates privacy-tier distribution, STRICT count, trash, audit events, encryption / key-file state, and the federated sharing surface, without exposing any plaintext memory content (v5.9.2).
- **Knowledge-graph export** — `export_graph()` exports entities and relations as structured JSON (schema `mindforge-knowledge-graph/1.0`, memory IDs attached, no plaintext) for external visualization, audit, and migration (v5.9.2).
- **Privacy-filtered graph export** — `export_graph(max_privacy="INTERNAL")` drops edges sourced from STRICT/PRIVATE memories (fail-closed, isolated nodes pruned); CLI `--privacy` and REST `GET /api/meta/graph?max_privacy=` support the same filter (v5.9.3).
- **Unknown-privacy grouping** — `privacy_report()` buckets unknown/malformed privacy levels into `unknown_privacy_count` instead of leaking raw level names into the distribution (v5.9.3).

**Integration**

- **Local dashboard (new in v6.8.0; fixed in pip wheels in v6.9.4)** — `MindForge dashboard` opens a read-only web console: stat cards, distributions, tags, recent memories, search. Self-contained single page, no dependencies, no build step. Since v6.9.3 it also serves `/dashboard/3d` — a zero-dependency 3D live view of your memory store (stars = memories, lines = links, ripples = audit events).
- **One-command integration (new in v6.8.0)** — `MindForge integrate --target mcp` prints copy-paste snippets for MCP / LangGraph / CrewAI / Python / REST / CLI.
- **MCP server** — 90 tools, drop into Claude Code, OpenClaw, or any MCP client.
- **Federated memory** — federated protocol and local queue with trust levels, ACLs, and conflict resolution; transport is provided by the host application.
- **REST API** — standard HTTP endpoints for non-Python applications.
- **CLI** — 200+ commands with bash / zsh / fish completion.
- **Embedding backends** — sentence-transformers, OpenAI, Ollama, or a custom HTTP endpoint.

## Architecture

![MindForge Architecture](docs/architecture.png)

```
┌──────────────────────────────────────────────────────┐
│           MindForge v6.9.30            │
│  Cognitive Layer  Personality · KnowledgeGraph       │
│                   MemoryEvolution · FederatedMemory  │
├──────────────────────────────────────────────────────┤
│  Function Layer   RecallEngine · HybridSearch        │
│                   IntentRouter · ConflictDetector    │
│                   SkillExtractor · SessionFocus       │
├──────────────────────────────────────────────────────┤
│  Core Layer       Storage (SQLite+FTS5) · Index     │
│                   Encryption (AES-256-GCM) · Query  │
├──────────────────────────────────────────────────────┤
│  Adapter Layer    OpenClaw · Claude Code · MCP       │
│                   REST API · CLI · Python SDK        │
└──────────────────────────────────────────────────────┘
```

### Four-Tier Memory Model

| Tier | Retention | Capacity | Purpose |
|------|-----------|----------|---------|
| Sensory | sec ~ min | ~50 | Input buffer, noise filtering |
| Short-term | hrs ~ days | ~100 | Working memory, active session |
| Long-term | wks ~ months | unlimited | Consolidated semantic memory |
| Permanent | forever | unlimited | Core knowledge, preferences, key experience |

High-value entries strengthen over time through consolidation; low-value entries decay naturally.

## Performance

Benchmarked on i7-12700H / 32GB RAM / NVMe SSD / Python 3.12 / SQLite WAL.

| Operation | 1K | 10K | 100K |
|-----------|-----|------|------|
| Write (plaintext) | 0.3 ms | 0.5 ms | 0.9 ms |
| Write (encrypted) | 0.8 ms | 1.2 ms | 2.1 ms |
| TF-IDF Search P50 | 4 ms | 12 ms | 38 ms |
| FTS5 Search P50 | 0.4 ms | 0.9 ms | 3.2 ms |
| Cross-Encoder–style heuristic rerank P50 | 5 ms | 15 ms | 45 ms |
| Consolidate (100 entries) | 45 ms | 120 ms | 580 ms |

Retrieval quality (500 multi-domain memories, 50 annotated queries):

| Metric | TF-IDF | +FTS5+Fuzzy | +Heuristic Rerank | +Query Expansion + Vector |
|--------|--------|-------------|----------------|---------------------------|
| MRR@10 | 0.62 | 0.71 | **0.82** | **0.85** |
| NDCG@10 | 0.60 | 0.69 | **0.80** | **0.84** |
| Recall@10 | 0.70 | 0.80 | **0.88** | **0.92** |

*Reranking here is a dependency-free multi-feature heuristic (token overlap, phrase/ngram hits, proximity, category/importance priors) — it does **not** load a neural cross-encoder. The 5 ms is the cost of that heuristic, not of a transformer model; a neural reranker belongs to the optional `[embedding]` path and is not measured in this table.*

## Integration

**Claude Code**

```python
from mindforge.adapters import ClaudeCodeAdapter

adapter = ClaudeCodeAdapter.from_env()
adapter.remember("User prefers concise code style", ["preferences"])
context = adapter.get_context("database optimization")
```

**MCP Server**

```bash
MindForge-mcp --db-path ./data/memory.db
```

**REST API**

```bash
MindForge serve --api --port 9000
# GET  /api/memories
# POST /api/memories
# GET  /api/search?q=...
# GET  /api/stats
```

**OpenClaw**

```yaml
memory:
  adapter: MindForge
  adapter_config:
    db_path: ~/.MindForge/data/store/memory.db
    encrypted: true
# Note: auto_consolidate is an unwired legacy knob (no background scheduler);
# call consolidate() explicitly instead.
```

## Security

- **Encrypted databases**: when a key file is present, set `MINDFORGE_PASSWORD` so the process can unlock the store. This is required for the dsh-mindforge bridge and any non-interactive integration (MCP / daemon / REST API / scripts) accessing an encrypted store. Since v6.9.27, **MCP** (`MindForge-mcp`, optional `--password` flag — env `MINDFORGE_PASSWORD` takes precedence) and **`MindForge daemon`** also accept `MINDFORGE_PASSWORD` for encrypted stores and **fail closed** (non-zero exit) when an encrypted database has no password instead of opening it as plaintext. Never pass passwords on CLI flags in shared environments where `ps` is visible; prefer environment variables or a secret manager. Key rekey/crash recovery: [docs/RUNBOOK_KEY_RECOVERY.md](docs/RUNBOOK_KEY_RECOVERY.md). Optional forgotten-password recovery via key-escrow recovery keys (off by default; `key-recovery` CLI, added in v6.9.28): [docs/RUNBOOK_RECOVERY_KEY.md](docs/RUNBOOK_RECOVERY_KEY.md).
- **API authentication**: authentication uses `MINDFORGE_API_KEY` with `Authorization: Bearer <token>` (`hmac.compare_digest`). **`MINDFORGE_ALLOW_NOAUTH` defaults to `0`**: if no API key is configured, requests are rejected with **HTTP 401** (fail-closed), even on `127.0.0.1`, unless you explicitly set `MINDFORGE_ALLOW_NOAUTH=1` for a single-user local host. `anonymous` is **not** an unauthenticated bypass of 401 — it is a restricted identity produced by `_extract_actor()` only for requests that have already passed the auth gate (or explicit local noauth mode), and it can only reach PUBLIC memories. All read/write paths carry actor identity for authorization and audit. Since v6.9.27 the API also checks `Host`/`Origin` (anti DNS-rebinding/CSRF), returns **415** for non-JSON `Content-Type` on unauthenticated writes, and protects `/api/meta/report` and `/api/meta/privacy` with `MINDFORGE_ADMIN_KEY` (while `/api/stats` and `/api/gdpr/*` remain restricted to local no-key administrator context). Full reference: [docs/REST_API.md](docs/REST_API.md) and [docs/DEPLOYMENT_SECURITY.md](docs/DEPLOYMENT_SECURITY.md).
- **Access logs are sanitized**: search terms and memory IDs are stripped from logs.
- **Upgrade note**: v5.5.7 removed the experimental HMAC-XOR downgrade path (config flag `EXPERIMENTAL_HMAC_XOR`, the 「降级加密」 experiment). Blobs created under that flag can no longer be decrypted — back up your database before upgrading if you enabled it.

See [SECURITY.md](SECURITY.md) for the full security policy and threat model.

## Roadmap

- [x] **v6.0** — multi-agent memory spaces and the 6G AI memory preview, both promoted from experimental ports to supported capabilities, alongside an eight-feature agent workflow toolkit (released 2026-10-31)
- [x] **v6.1 – v6.3** — trust & quality: retrieval explainability (`search --explain`), data-integrity self-repair in `doctor`, GDPR-complete erasure, audit-log growth governance, reproducible benchmarks (released 2026-11-05)
- [x] **v6.4 – v6.9** — measurement & release engineering: search p50 down to 3.0 ms (v6.4.9), six-way retrieval plus the GDPR/security pack (v6.6.0), the standardized `mindforge.bench` suite (v6.7.0), local dashboard and one-command integration (v6.8.0), the LoCoMo judge ladder 58.4% → 75.83% differential best including refusal rescue (v6.8.2–v6.8.8; latest full rerun 75.78%), and the v6.9.0 eval assembly layer with `locomo-refined` export (released 2026-12-08)
- [ ] **v7.0** — judged-LoCoMo 90% push, staged honestly: v6.10 retrieval ceiling (embedding path in bench, chain second-hop, k/budget sweep — all verifiable without an LLM key), v6.11 answer quality (relative-time prompts, abstractive open-domain answerer, adversarial gate calibration), v7.0 full judged rerun; feasibility math and per-bucket error budget in [docs/V7_ROADMAP.md](docs/V7_ROADMAP.md)
- [ ] Vector database backend (Qdrant / Chroma)
- [x] Web UI dashboard (shipped in v6.8.0; 3D live view in v6.9.3)
- [x] Plugin ecosystem (initial v1 plugin SDK & registry shipped in v6.9.25 — see [docs/PLUGIN_SDK.md](docs/PLUGIN_SDK.md))

## Documentation

- [Full documentation](docs/) · [Changelog](CHANGELOG.md) (authoritative latest release notes)
- [REST API reference (67 dispatch points)](docs/REST_API.md) · [MCP tools reference (90 tools)](docs/MCP_TOOLS.md)
- [Key recovery runbook](docs/RUNBOOK_KEY_RECOVERY.md) · [Backup & restore](docs/BACKUP_AND_RESTORE.md) · [Upgrade & migration](docs/UPGRADE_AND_MIGRATION.md) · [Troubleshooting](docs/TROUBLESHOOTING.md)
- [Security policy & threat model](SECURITY.md) · [Deployment security](docs/DEPLOYMENT_SECURITY.md) · [GDPR toolkit](docs/GDPR.md)
- [Release notes v6.9.28](docs/RELEASE_NOTES_v6.9.28.md) · [Release notes v6.9.27](docs/RELEASE_NOTES_v6.9.27.md) · [Architecture ADR-002: layering & ports](docs/ADR-002-layering-and-ports.md) · [Memory portability](docs/MEMORY_PORTABILITY.md) · [Plugin SDK](docs/PLUGIN_SDK.md)
- [Benchmarks & comparisons — honest edition](docs/BENCHMARKS.md)
- [Launch kit (EN-first copy & checklist)](LAUNCH.md)
- [Contributing guide](CONTRIBUTING.md)

## About the Author

Solo maintainer building **open-source memory infrastructure for AI agents** — systems that remember, forget, and retrieve knowledge the way humans do.

Focus areas: agent memory architecture · local-first AI infrastructure (no cloud lock-in) · privacy-preserving AI (encryption, access control, on-device data) · hybrid retrieval (vector + lexical + graph + fuzzy).

Tech stack: `Python core` · `TypeScript client plugin` · `SQLite` · `Python stdlib http.server (local REST)` · `MCP` · `Embeddings` · `Knowledge Graphs`

Official plugin: [dsh-mindforge](https://github.com/opok-ops/dsh-mindforge) — encrypted memory bridge for DeepSeek Harness.

## License

[MIT](LICENSE) — Copyright (c) 2026 MindForge Project. If MindForge is useful to you, consider starring it on GitHub — it helps the project stay active and visible.
