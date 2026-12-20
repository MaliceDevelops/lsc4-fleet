# M11: alignment on repeated instructions — benchmark and decision

**Decision: skip caching.** No `lsc4fleet/` runtime code changed. Ship the offline benchmark, its
differential checks, and these results. Existing `compile_compare.aligned` already caches alignment facts
within a trial via `@lru_cache(maxsize=32)`; an additional per-trial memo removes no work in the measured
trial (0 duplicate misses, 0% reusable calls, below the 2% threshold).

## Reproduce

```text
python -I scripts/benchmark_alignment.py --iterations 20 --json
```

Offline only: no compiler, model, keys, settings, network or game image. Default run took ~27 s on
Windows 11 AMD64, CPython 3.15.2.

## Method

- **Fixtures**: synthetic match.py listings for 64 B, 256 B, 1024 B, 4096 B and 8192 B of instruction
  words (16–2048 words; 1,067–120,201 listing characters), each from a repeated 8-instruction opcode cycle
  (`nop` dominating, `li`, `mr`, `lwz`) with one extra differing word at the midpoint so the listing is
  NOT EXACT and alignment runs.
- **`aligned` column**: `compile_compare.aligned` cold, cache cleared before each fresh listing.
- **`worker` column**: the in-process post-compile path that consumes one listing:
  `compile_compare.rank`, `search.gap`, `compile_compare.feedback`, `Search.add`, `Search.short`,
  `Search.summary`. Cache cleared before each fresh listing, as for a new compile.
- **Batching / statistics**: 20 iterations per size, alternating aligned and worker samples to reduce drift;
  fast calls batched so Windows `process_time` ticks (15.625 ms) are measurable. Nearest-rank p95.
- **Reuse trial**: one synthetic Search-like row trial at 1024 B with 80 fresh listings, folds every 7
  replies (28 listings), comparing current `lru_cache(maxsize=32)` with an unbounded per-trial memo keyed
  by listing text. Counts aligned calls, unique keys and misses; timing alternates the two modes over 5
  iterations each. Effective saving is capped by the share of duplicate misses that a per-trial memo can
  actually eliminate, so timing noise cannot be reported as savings.

## Results

CPU and wall are per listing, ms (median / p95). Share is aligned median / worker median.

| Bytes | Words | aligned CPU | aligned wall | worker CPU | worker wall | share CPU | share wall |
|---:|---:|---:|---:|---:|---:|---:|---:|
| 64 | 16 | 0.144 / 0.216 | 0.129 / 0.182 | 0.700 / 0.933 | 0.689 / 0.859 | 20.6% | 18.7% |
| 256 | 64 | 0.460 / 0.689 | 0.513 / 0.763 | 1.616 / 2.155 | 1.570 / 2.359 | 28.4% | 32.7% |
| 1024 | 256 | 4.167 / 5.208 | 4.108 / 4.711 | 7.813 / 9.766 | 7.479 / 8.408 | 53.3% | 54.9% |
| 4096 | 1024 | 46.875 / 62.500 | 52.500 / 59.583 | 62.500 / 78.125 | 64.603 / 74.313 | 75.0% | 81.3% |
| 8192 | 2048 | 234.375 / 296.875 | 232.887 / 300.200 | 257.813 / 390.625 | 258.790 / 400.072 | 90.9% | 90.0% |

- **Existing worker cache reuse**: every fixture's worker path makes 7 `aligned` calls for one fresh
  listing — 6 lru-cache hits, 1 miss. The single unavoidable miss is the cold alignment already measured
  above; repeated calls in `rank`, `gap`, `feedback`, `add`, `short` and `summary` are cache hits.
- **Reuse trial (1024 B, 80 listings)**: 490 aligned calls, 80 unique keys, 80 misses in both modes
  (`duplicate_misses = 0`). Current `lru_cache`: CPU 515.625 / 593.750 ms, wall 521.785 / 594.698 ms.
  Per-trial memo: CPU 484.375 / 578.125 ms, wall 486.272 / 584.508 ms. Measured timing deltas (+6.1% CPU,
  +6.8% wall) are run-to-run noise between identical call/miss counts, not eliminated work. Reusable-call
  share and effective savings: **0.0%** — below the 2% threshold. `cache_warranted: false`.
- A one-off `cProfile` of `aligned` on the 8 KiB fixture put 0.681 s of 0.719 s (95%) inside
  `difflib.find_longest_match` (`autojunk=False`), not in `branch_key`/`global_keys` parsing. That is the
  cost of repeated-opcode alignment itself, which result memoization cannot avoid for a first sight of a
  listing.

## Differential checks (tests/test_alignment_benchmark.py)

All pass offline (`python -I tests/test_alignment_benchmark.py`, 9 tests). These compare the cached path
with `aligned.__wrapped__` (uncached) and pin current behavior without modifying it:

- relocation notes out of the alignment key, loaded-value and call/reason notes preserved on the pair line;
- malformed output (empty, no rows, error text, garbage rows, missing side, malformed branch operand) stable
  with cached and uncached paths;
- branch target relocation, local branch mismatch reporting, shifted-block mapping, and marked-row
  fallback;
- decoder context kept in the cache key: `.long` raw alignment and decoded VMX alignment remain distinct
  and stable across cached and uncached calls;
- benchmark fixtures, schema, CLI JSON, cache hit/miss accounting and skip-caching decision.

## Limitations

- Offline synthetic fixtures and an in-process post-compile worker path; `cl.exe`/match.py subprocess time
  and model call time are excluded. They can only lower alignment's share of full end-to-end worker time,
  so the skip-caching conclusion is conservative.
- Timings are machine/OS/Python specific. CPU numbers are quantized by Windows' 15.625 ms timer resolution,
  especially visible at 64–1024 B; wall medians/p95 and the cache accounting are the more stable signals.
- The reuse trial covers one 1024 B, 80-listing, 7-reply-fold pattern; the cache accounting (7 calls, 6 hits,
  1 miss per listing; 490 calls, 80 unique, 80 misses per trial) is the deterministic basis for the
  decision.

## Rollback

Revert the single commit adding `scripts/benchmark_alignment.py`,
`tests/test_alignment_benchmark.py` and this document. No runtime, settings, claims, workers or live state
were changed.
