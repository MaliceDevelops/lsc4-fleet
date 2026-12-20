"""M11 offline benchmark: profile alignment (compile_compare.aligned / search.gap) on repeated opcodes.

Run from the fleet root: python -I scripts/benchmark_alignment.py [--iterations 20] [--json]

Fixtures are synthetic match.py listings from 64 B to 8 KiB of repeated opcodes (16 to 2048 words),
each with one extra instruction so the listing is NOT EXACT and alignment runs. No compiler, model,
settings, network or game image is used. Worker time is the in-process post-compile path:
rank(), gap(), feedback(), Search.add(), Search.short(), Search.summary().
"""
import argparse
import json
import math
import platform
import statistics
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
from lsc4fleet.matching import compile_compare, search

SIZES = (64, 256, 1024, 4096, 8192)
ADDR = 0x82000004
# An 8-instruction cycle with many repeated opcodes: SequenceMatcher's repeated-key path.
REPEATED = ('nop', 'nop', 'nop', 'nop', 'li r3, 1', 'mr r4, r3', 'lwz r5, 8(r4)', 'nop')
CACHE_THRESHOLD_PCT = 2.0


def fixture(size_bytes, variant=0):
    """A Run carrying a NOT EXACT listing of size_bytes bytes of repeated opcodes with one extra word."""
    if size_bytes <= 0 or size_bytes % 4:
        raise ValueError('size_bytes must be a positive multiple of 4')
    n = size_bytes // 4
    game = [REPEATED[i % len(REPEATED)] for i in range(n)]
    mid = n // 2
    mine = game[:mid] + ['li r4, %d' % variant] + game[mid:]
    rows = []
    for i in range(max(len(mine), len(game))):
        a = mine[i] if i < len(mine) else ''
        b = game[i] if i < len(game) else ''
        rows.append('%s %08x  %-36s | %s' % ('  ' if a == b else '**', ADDR + 4 * i, a, b))
    eq = sum(a == b for a, b in zip(mine, game))   # match.py's by-position count
    text = '\n'.join(rows + ['%08X f /O2: %d/%d equal, mine %d, theirs %d, same order 90%% -> NOT EXACT'
                             % (ADDR, eq, n + 1, len(mine), len(game))])
    out = compile_compare.Run(text)
    out.verdict = (eq, max(len(mine), len(game)), False)
    return out


def worker_path(out):
    """The in-process worker operations that consume one fresh compile listing."""
    compile_compare.rank(out)
    search.gap(out)
    compile_compare.feedback(out)
    s = search.Search({})
    s.add('int x;', 'f', '/O2', 'benchmark', out)
    s.short(s.best)
    s.summary()


def percentile(values, q=.95):
    ordered = sorted(values)
    if not ordered:
        return 0.0
    return ordered[max(0, math.ceil(q * len(ordered)) - 1)]


def _stats(cpu, wall):
    return {
        'cpu_median_ms': statistics.median(cpu),
        'cpu_p95_ms': percentile(cpu),
        'wall_median_ms': statistics.median(wall),
        'wall_p95_ms': percentile(wall),
    }


def _plan(call, factory, iterations, sample_seconds):
    """Batch fast calls so Windows CPU ticks are measurable, and pre-generate unique outputs."""
    probe = factory(0)
    compile_compare.aligned.cache_clear()
    t0 = time.perf_counter()
    call(probe)
    single = max(time.perf_counter() - t0, 1e-6)
    batch = max(1, min(2000, int(sample_seconds / single)))
    return batch, [factory(k + 1) for k in range(iterations * batch)]


def _sample(call, outputs, batch, pos):
    """One timed batch of fresh listings; returns (cpu_ms, wall_ms) per listing."""
    compile_compare.aligned.cache_clear()
    c0, w0 = time.process_time(), time.perf_counter()
    for out in outputs[pos:pos + batch]:
        compile_compare.aligned.cache_clear()
        call(out)
    c1, w1 = time.process_time(), time.perf_counter()
    return (c1 - c0) / batch * 1000, (w1 - w0) / batch * 1000


def _worker_cache_counts(out):
    compile_compare.aligned.cache_clear()
    before = compile_compare.aligned.cache_info()
    worker_path(out)
    after = compile_compare.aligned.cache_info()
    return {'aligned_calls': (after.hits - before.hits) + (after.misses - before.misses),
            'hits': after.hits - before.hits, 'misses': after.misses - before.misses}


def benchmark_size(size_bytes, iterations=20, sample_seconds=.06):
    factory = lambda k: fixture(size_bytes, k)
    aligned_batch, aligned_outputs = _plan(compile_compare.aligned, factory, iterations, sample_seconds)
    worker_batch, worker_outputs = _plan(worker_path, factory, iterations, sample_seconds)
    aligned_cpu, aligned_wall, worker_cpu, worker_wall = [], [], [], []
    for i in range(iterations):
        pos = i * aligned_batch
        wpos = i * worker_batch
        # Alternate order each iteration so drift does not bias aligned vs worker.
        if i % 2 == 0:
            c, w = _sample(compile_compare.aligned, aligned_outputs, aligned_batch, pos)
            aligned_cpu.append(c)
            aligned_wall.append(w)
            c, w = _sample(worker_path, worker_outputs, worker_batch, wpos)
            worker_cpu.append(c)
            worker_wall.append(w)
        else:
            c, w = _sample(worker_path, worker_outputs, worker_batch, wpos)
            worker_cpu.append(c)
            worker_wall.append(w)
            c, w = _sample(compile_compare.aligned, aligned_outputs, aligned_batch, pos)
            aligned_cpu.append(c)
            aligned_wall.append(w)
    aligned, worker = _stats(aligned_cpu, aligned_wall), _stats(worker_cpu, worker_wall)
    counts = _worker_cache_counts(fixture(size_bytes, 10_000))
    share_cpu = aligned['cpu_median_ms'] / worker['cpu_median_ms'] if worker['cpu_median_ms'] else 0.0
    share_wall = aligned['wall_median_ms'] / worker['wall_median_ms'] if worker['wall_median_ms'] else 0.0
    return {
        'bytes': size_bytes,
        'instructions': size_bytes // 4,
        'listing_bytes': len(fixture(size_bytes, 0).encode('utf-8')),
        'aligned_batch': aligned_batch,
        'worker_batch': worker_batch,
        'aligned': aligned,
        'worker': worker,
        'alignment_share_cpu': min(1.0, share_cpu),
        'alignment_share_wall': min(1.0, share_wall),
        'worker_aligned_cache': counts,
    }


def _trial_workload(outputs, cache_clear):
    """One Search-like row trial: 80 fresh listings, folds at 7 replies (4 listings per reply)."""
    if cache_clear is not None:
        cache_clear()
    s = search.Search({})
    for i, out in enumerate(outputs):
        compile_compare.rank(out)
        search.gap(out)
        compile_compare.feedback(out)
        s.add('int x%d;' % (i % 4), 'f', '/O2', 'benchmark', out)
        s.short(s.best)
        if i % 4 == 3 and (i // 4 + 1) % 7 == 0:
            s.summary()
            search.brief(s.best)


def _run_trial(outputs, mode):
    """Run one trial with the current lru_cache ('lru') or an unbounded per-trial memo ('memo')."""
    orig = compile_compare.aligned
    calls = []
    memo = {}

    if mode == 'lru':
        def wrapped(x):
            calls.append(x)
            return orig(x)
        clear = orig.cache_clear
    else:
        def wrapped(x):
            calls.append(x)
            if x not in memo:
                memo[x] = orig.__wrapped__(x)
            return memo[x]
        clear = None

    compile_compare.aligned = wrapped
    try:
        if clear is not None:
            clear()
        before = orig.cache_info() if mode == 'lru' else None
        c0, w0 = time.process_time(), time.perf_counter()
        _trial_workload(outputs, clear)
        c1, w1 = time.process_time(), time.perf_counter()
        after = orig.cache_info() if mode == 'lru' else None
        misses = (after.misses - before.misses) if before is not None else len(memo)
        return {
            'cpu_ms': (c1 - c0) * 1000,
            'wall_ms': (w1 - w0) * 1000,
            'aligned_calls': len(calls),
            'unique_keys': len(set(calls)),
            'misses': misses,
        }
    finally:
        compile_compare.aligned = orig


def reuse_trial(size_bytes=1024, listings=80, iterations=5, sample_seconds=.06):
    """Compare current lru_cache(maxsize=32) with an unbounded per-trial memo over one synthetic row trial."""
    outputs = [fixture(size_bytes, k) for k in range(listings)]
    runs = {'lru': [], 'memo': []}
    for i in range(iterations):
        for mode in (('lru', 'memo') if i % 2 == 0 else ('memo', 'lru')):
            runs[mode].append(_run_trial(outputs, mode))
    summary = {}
    for mode, rows in runs.items():
        summary[mode] = {
            'cpu_median_ms': statistics.median(r['cpu_ms'] for r in rows),
            'cpu_p95_ms': percentile([r['cpu_ms'] for r in rows]),
            'wall_median_ms': statistics.median(r['wall_ms'] for r in rows),
            'wall_p95_ms': percentile([r['wall_ms'] for r in rows]),
            'aligned_calls': rows[0]['aligned_calls'],
            'unique_keys': rows[0]['unique_keys'],
            'misses': rows[0]['misses'],
        }
    lru, memo = summary['lru'], summary['memo']
    duplicate_misses = max(0, lru['misses'] - lru['unique_keys'])
    removable_pct = 100.0 * duplicate_misses / lru['aligned_calls'] if lru['aligned_calls'] else 0.0
    timing_cpu = 100.0 * (1.0 - memo['cpu_median_ms'] / lru['cpu_median_ms']) if lru['cpu_median_ms'] else 0.0
    timing_wall = 100.0 * (1.0 - memo['wall_median_ms'] / lru['wall_median_ms']) if lru['wall_median_ms'] else 0.0
    # A per-trial memo can only save duplicate alignment misses; timing noise never creates savings.
    saving_cpu = min(removable_pct, max(0.0, timing_cpu))
    saving_wall = min(removable_pct, max(0.0, timing_wall))
    return {
        'bytes': size_bytes,
        'listings': listings,
        'iterations': iterations,
        'fold_replies': 7,
        'lru': lru,
        'per_trial_memo': memo,
        'duplicate_misses': duplicate_misses,
        'reusable_call_share_pct': removable_pct,
        'timing_delta_cpu_pct': timing_cpu,
        'timing_delta_wall_pct': timing_wall,
        'saving_cpu_pct': saving_cpu,
        'saving_wall_pct': saving_wall,
    }


def run_benchmark(sizes=SIZES, iterations=20, sample_seconds=.06,
                  reuse_size=1024, reuse_listings=80, reuse_iterations=5):
    results = [benchmark_size(size, iterations, sample_seconds) for size in sizes]
    reuse = reuse_trial(reuse_size, reuse_listings, reuse_iterations, sample_seconds)
    saving = max(reuse['saving_cpu_pct'], reuse['saving_wall_pct'])
    cache_warranted = reuse['duplicate_misses'] > 0 and saving >= CACHE_THRESHOLD_PCT
    return {
        'task': 'M11',
        'python': sys.version.split()[0],
        'system': '%s %s %s' % (platform.system(), platform.release(), platform.machine()),
        'sizes_bytes': list(sizes),
        'iterations': iterations,
        'sizes': results,
        'reuse_trial': reuse,
        'cache_threshold_pct': CACHE_THRESHOLD_PCT,
        'cache_warranted': cache_warranted,
        'decision': 'implement per-trial reuse' if cache_warranted else 'skip caching; benchmark and results alone',
    }


def format_table(result):
    lines = []
    header = 'size  n     aligned CPU med/p95  worker CPU med/p95  aligned wall med/p95  worker wall med/p95  share'
    lines.append(header)
    for row in result['sizes']:
        a, w = row['aligned'], row['worker']
        lines.append('%5d %5d  %7.3f/%7.3f ms  %7.3f/%7.3f ms  %7.3f/%7.3f ms  %7.3f/%7.3f ms  cpu %.1f%% wall %.1f%%'
                     % (row['bytes'], row['instructions'], a['cpu_median_ms'], a['cpu_p95_ms'],
                        w['cpu_median_ms'], w['cpu_p95_ms'], a['wall_median_ms'], a['wall_p95_ms'],
                        w['wall_median_ms'], w['wall_p95_ms'],
                        100 * row['alignment_share_cpu'], 100 * row['alignment_share_wall']))
    r = result['reuse_trial']
    lines.append('')
    lines.append('reuse trial: %d B, %d listings, lru calls=%d unique=%d misses=%d duplicate=%d'
                 % (r['bytes'], r['listings'], r['lru']['aligned_calls'], r['lru']['unique_keys'],
                    r['lru']['misses'], r['duplicate_misses']))
    lines.append('reuse saving: cpu %.2f%% wall %.2f%%; threshold %.1f%%; %s'
                 % (r['saving_cpu_pct'], r['saving_wall_pct'], result['cache_threshold_pct'], result['decision']))
    return '\n'.join(lines)


def main(argv=None):
    ap = argparse.ArgumentParser(description='M11 offline alignment benchmark (no compiler or network).')
    ap.add_argument('--sizes', nargs='+', type=int, default=list(SIZES))
    ap.add_argument('--iterations', type=int, default=20)
    ap.add_argument('--sample-seconds', type=float, default=.06)
    ap.add_argument('--reuse-size', type=int, default=1024)
    ap.add_argument('--reuse-listings', type=int, default=80)
    ap.add_argument('--reuse-iterations', type=int, default=5)
    ap.add_argument('--json', action='store_true')
    args = ap.parse_args(argv)
    result = run_benchmark(tuple(args.sizes), args.iterations, args.sample_seconds,
                           args.reuse_size, args.reuse_listings, args.reuse_iterations)
    if args.json:
        print(json.dumps(result, indent=2, sort_keys=True))
    else:
        print(format_table(result))


if __name__ == '__main__':
    main()
