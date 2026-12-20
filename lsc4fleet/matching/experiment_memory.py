"""Bounded cross-visit experiment memory and safe identical failed-source deduplication (M08).

Opt-in only (LSC4_EXPERIMENT_MEMORY=1, agent/args opt-in, or moonshot branch defaults).
Persists a bounded per-target ledger of (edit_family, listing_fingerprint, score_delta)
to feed a short list of fruitless edits to the next visit, and separately deduplicates
identical failed sources only when target, source bytes, flags, symbol, toolchain, headers,
and policy pins all agree. Fails open to compiling when any pin or input is uncertain,
never caches transient errors, and never caches or accepts cached EXACT wins.
"""
from contextlib import contextmanager
from contextvars import ContextVar
import hashlib
import json
import os
import re
import sys
import tempfile
import threading
import time

from lsc4fleet.batches import tools_hold
from lsc4fleet.core import config, pinning, runner, source_rules
from lsc4fleet.matching import compile_compare, harness, harness_feedback, moonshot, stall_ladder


SCHEMA_VERSION = 1
MAX_LEDGER_ENTRIES = 64
MAX_FAILED_ENTRIES = 48
MAX_FEED_ITEMS = 6
MAX_FEED_CHARS = 900
MAX_WHY_CHARS = 120
MAX_FAMILY_CHARS = 80
MAX_ERROR_CHARS = 2000
MAX_LISTING_CHARS = 12 * 1024
MAX_PERSISTED_BYTES = 128 * 1024
MAX_TARGETS = 2048
LOCK_SECS = 5.0

_ROW_MEMORY = ContextVar('matching_row_memory', default=None)
_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS = {}

_ADDR_RE = re.compile(r'^[0-9A-Fa-f]{8}$')
_PACKET_WORD_RE = re.compile(r'^[0-9A-F]{8}  [0-9a-f]{8} [^\n]*', re.M)
_EXACT_LINE_RE = re.compile(r'->\s*EXACT(?:\s*\([^\r\n]*\))?\s*$')

_TRANSIENT_SUBSTRINGS = (
    'cannot open compiler intermediate file',
    'no space left on device',
    'read-only file system',
    'permission denied',
    'traceback (most recent call last)',
    'it ran too long',
    'timed out',
    'error: not compiled:',
    'error: refused',
    'error: cpu preflight',
    'error: sibling comparison',
    'is a link: not compiled',
    'another fleet process kept it busy',
    'cannot connect to the docker daemon',
    'the process cannot access the file',
    'access is denied',
    'cannot allocate memory',
    'fatal error c1902',
    'broken pipe',
    'segmentation fault',
)

_SPECIAL_FAMILIES = (
    ('cpu preflight', 'fleet rewording'),
    ('a rewording of', 'fleet rewording'),
    ('rewording', 'fleet rewording'),
    ('your best source from before', 'prior seed'),
    ('stack.py', 'stack search'),
    ('_readwritebarrier', 'compiler barrier'),
    ('_writebarrier', 'compiler barrier'),
    ('_readbarrier', 'compiler barrier'),
    ('unsigned-add-shift', 'types and signedness of locals, fields or a callee'),
    ('register-lifetime', 'named temporaries, an expression split into steps'),
    ('lifetime', 'named temporaries, an expression split into steps'),
    ('typed-init', 'statement or declaration order'),
    ('declaration-order', 'statement or declaration order'),
)


class LockBusy(RuntimeError):
    """Another writer held the experiment memory lock past the timeout."""


@contextmanager
def row_scope(enabled_for_row):
    """Keep nested helpers on this row's experiment-memory opt-in setting."""
    token = _ROW_MEMORY.set(enabled_for_row)
    try:
        yield
    finally:
        _ROW_MEMORY.reset(token)


def enabled(info=None, args=None):
    """Whether opt-in cross-visit experiment memory is enabled for the current row."""
    env = os.environ.get('LSC4_EXPERIMENT_MEMORY')
    if env in ('0', '1'):
        return env == '1'
    if args is not None and getattr(args, 'experiment_memory', None) is not None:
        return bool(args.experiment_memory)
    if info and 'experiment_memory' in info:
        return info['experiment_memory'] is True
    active = _ROW_MEMORY.get()
    return moonshot.enabled('LSC4_EXPERIMENT_MEMORY') if active is None else bool(active)


def _sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def _sha256_json(obj):
    raw = json.dumps(obj, sort_keys=True, separators=(',', ':')).encode('utf-8')
    return _sha256_bytes(raw)


def _scrub_text(text, limit):
    cleaned = ' '.join(str(text or '').split())
    if not cleaned:
        return ''
    scrubbed = config.scrub(config.paths(cleaned))
    if config.local(scrubbed):
        scrubbed = '[local path omitted]'
    return scrubbed[:limit].strip()


def classify_edit(why, base_src=None, new_src=None):
    """Map an edit reason (and optional source diff) to a bounded canonical edit family."""
    why_low = ' '.join(str(why or '').split()).lower()
    for prefix, family in _SPECIAL_FAMILIES:
        if prefix in why_low:
            return family[:MAX_FAMILY_CHARS]
    for name, pattern in stall_ladder.FAMILIES:
        if re.search(pattern, why_low):
            return name[:MAX_FAMILY_CHARS]
    if base_src is not None and new_src is not None:
        diff_summary = harness_feedback.edit(base_src, new_src)
        if diff_summary == 'first source':
            return 'initial source'
        if diff_summary == 'same source':
            return 'unchanged source'
        diff_low = diff_summary.lower()
        for name, pattern in stall_ladder.FAMILIES:
            if re.search(pattern, diff_low):
                return name[:MAX_FAMILY_CHARS]
    elif why_low in ('', 'no reason given', 'first'):
        return 'initial source' if why_low == 'first' else 'other'
    return 'other'


def is_win_output(out, addr=''):
    """True if out looks like an EXACT match or complete match; never cache or accept wins."""
    if not isinstance(out, str) or not out:
        return False
    eq, tot, exact = compile_compare.score(out)
    if exact or (tot > 0 and eq == tot):
        return True
    lines = [l.strip() for l in out.splitlines() if l.strip()]
    if lines and _EXACT_LINE_RE.search(lines[-1]) and 'NOT EXACT' not in lines[-1]:
        return True
    if addr and _ADDR_RE.fullmatch(addr):
        _, _, parsed_exact = compile_compare.verdict(addr, 0, out)
        if parsed_exact:
            return True
    return False


def is_transient_error(out):
    """True if out indicates an infrastructure, timeout, lock, or environment failure."""
    if not isinstance(out, str) or not out.strip():
        return True
    low = out.lower()
    if any(marker in low for marker in _TRANSIENT_SUBSTRINGS):
        return True
    if 'stopped after ' in low and 's:' in low:
        return True
    if 'fatal error c1083' in low and any(tok in low for tok in ('_cl_', 'cltmp', 'intermediate')):
        return True
    return False


def is_cacheable_failure(out, addr='', sym='', flags=''):
    """True only for deterministic compile errors or verified NOT EXACT listings."""
    if is_transient_error(out) or is_win_output(out, addr):
        return False
    eq, tot, exact = compile_compare.score(out)
    if exact:
        return False
    if tot > 0:
        last = (out.strip().splitlines() or [''])[-1]
        if not compile_compare.SUMMARY.search(last):
            return False
        if sym and f' {sym} ' not in last:
            return False
        if flags and f' {flags}:' not in last:
            return False
        if addr and _ADDR_RE.fullmatch(addr):
            veq, vtot, vexact = compile_compare.verdict(addr, 1, out)
            if vexact or (veq, vtot) != (eq, tot):
                return False
        return eq < tot or 'NOT EXACT' in last
    low = out.lower()
    if compile_compare.CLERR.search(out) or 'no function' in low:
        return True
    return False


def _thread_lock(path):
    key = os.path.normcase(os.path.abspath(path))
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[key] = lock
        return lock


@contextmanager
def _locked(path, secs=LOCK_SECS):
    """Serialize both threads in this process and separate processes on path."""
    parent = os.path.dirname(path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tlock = _thread_lock(path)
    deadline = time.monotonic() + secs
    if not tlock.acquire(timeout=secs):
        raise LockBusy(f'{path}: thread lock busy for {secs}s')
    try:
        lock_path = path + '.lock'
        with open(lock_path, 'a+b') as f:
            if os.name == 'nt':
                import msvcrt
                def try_lock():
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
                def do_unlock():
                    f.seek(0)
                    msvcrt.locking(f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                def try_lock():
                    fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
                def do_unlock():
                    fcntl.flock(f.fileno(), fcntl.LOCK_UN)
            while True:
                try:
                    try_lock()
                    break
                except OSError:
                    if time.monotonic() >= deadline:
                        raise LockBusy(f'{path}: file lock busy for {secs}s') from None
                    time.sleep(0.02)
            try:
                yield
            finally:
                try:
                    do_unlock()
                except OSError:
                    pass
    finally:
        tlock.release()


def _atomic_write_json(path, data):
    parent = os.path.dirname(path) or '.'
    os.makedirs(parent, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=os.path.basename(path) + '.', suffix='.tmp', dir=parent)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as f:
            json.dump(data, f, separators=(',', ':'), sort_keys=True)
        for i in range(50):
            try:
                os.replace(tmp, path)
                break
            except PermissionError:
                if i == 49:
                    raise
                time.sleep(0.02)
    finally:
        if os.path.exists(tmp):
            try:
                os.remove(tmp)
            except OSError:
                pass


def _target_pin(addr, size, packet_text='', row_pin=None):
    if not isinstance(addr, str) or not _ADDR_RE.fullmatch(addr) or type(size) is not int or size <= 0:
        return None, 'invalid target addr or size'
    addr_up = addr.upper()
    words = _PACKET_WORD_RE.findall(packet_text or '')
    packet_words_sha = _sha256_bytes('\n'.join(words).encode('utf-8')) if words else ''
    image_slice_sha = ''
    try:
        image_path = runner.image()
    except Exception:
        return None, 'unreadable image config'
    if image_path:
        va = int(addr_up, 16)
        if va < 0x82000000:
            return None, 'target address below image base'
        try:
            with open(image_path, 'rb') as f:
                f.seek(va - 0x82000000)
                raw = f.read(size)
            if len(raw) != size:
                return None, 'incomplete image slice'
            image_slice_sha = _sha256_bytes(raw)
        except OSError:
            return None, 'unreadable game image'
    row_pin_list = [str(x) for x in row_pin] if row_pin else []
    if not (image_slice_sha or packet_words_sha or row_pin_list):
        return None, 'no target content anchor'
    return {
        'addr': addr_up,
        'size': size,
        'image_slice_sha': image_slice_sha,
        'packet_words_sha': packet_words_sha,
        'row_pin': row_pin_list,
    }, ''


def _tools_dir_hash(wt):
    tools_dir = os.path.join(wt, 'tools')
    match_py = os.path.join(tools_dir, 'match.py')
    if not os.path.isdir(tools_dir) or not os.path.isfile(match_py):
        return None, 'missing tools/match.py'
    items = []
    try:
        for root, dirs, files in os.walk(tools_dir):
            dirs[:] = sorted(d for d in dirs if d != '__pycache__')
            for name in sorted(files):
                if name.endswith(('.pyc', '.pyo')):
                    continue
                full = os.path.join(root, name)
                if os.path.islink(full):
                    return None, 'symlink in tools/'
                rel = os.path.relpath(full, tools_dir).replace('\\', '/')
                with open(full, 'rb') as f:
                    items.append((rel, _sha256_bytes(f.read())))
    except OSError:
        return None, 'unreadable tools/'
    return _sha256_json(items), ''


def _toolchain_pin(wt):
    if not wt or not os.path.isdir(wt):
        return None, 'missing worktree'
    tools_sha, reason = _tools_dir_hash(wt)
    if not tools_sha:
        return None, reason
    try:
        sandbox = runner.boxed()
    except Exception:
        return None, 'unreadable sandbox config'
    if sandbox:
        try:
            vol = str(config.load().get('sandbox_volume') or '')
        except Exception:
            return None, 'unreadable sandbox volume'
        return {
            'mode': 'sandbox',
            'sandbox': str(sandbox),
            'sandbox_volume': vol,
            'tools_sha': tools_sha,
            'xdk_headers_pin': f'sandbox:{sandbox}:{vol}',
        }, ''
    try:
        pins = pinning.pins()
        changed = pinning.compiler_changed()
    except Exception:
        return None, 'unreadable compiler pins'
    cl_set = (pins.get('set') or {}).get('cl') or ''
    if not pins.get('ok') or not pins.get('cl') or not cl_set or changed:
        return None, changed or 'compiler not pinned/approved'
    wine_pin = (os.environ.get('LSC4_WINE', ''), sys.platform) if os.name != 'nt' else ('native', sys.platform)
    return {
        'mode': 'native',
        'cl': str(pins.get('cl') or ''),
        'xdk': str(pins.get('xdk') or ''),
        'cl_set': str(cl_set),
        'wine': list(wine_pin),
        'tools_sha': tools_sha,
        'xdk_headers_pin': str(cl_set),
    }, ''


def _policy_pin(wt):
    try:
        seen = tools_hold.tools_seen()
        cpp_seen = seen.get('cpp') or {}
        tree = str(cpp_seen.get('tree') or '').strip()
        if not tree:
            return None, 'unapproved cpp tools_seen'
        held = tools_hold.flags_held(wt)
        if held:
            return None, held
    except Exception:
        return None, 'unreadable policy pins'
    matches_path = os.path.join(wt, 'matches.csv')
    try:
        with open(matches_path, 'rb') as f:
            matches_sha = _sha256_bytes(f.read())
    except FileNotFoundError:
        matches_sha = 'missing'
    except OSError:
        return None, 'unreadable matches.csv'
    guide_path = os.path.join(wt, 'HOW-TO-MATCH.md')
    try:
        with open(guide_path, 'rb') as f:
            guide_sha = _sha256_bytes(f.read())
    except FileNotFoundError:
        guide_sha = 'missing'
    except OSError:
        return None, 'unreadable HOW-TO-MATCH.md'
    rules_digest = _sha256_json({
        'banned': source_rules.BANNED.pattern,
        'odd': source_rules.ODD.pattern,
        'directive': source_rules.DIRECTIVE.pattern,
        'include': source_rules.INCLUDE.pattern,
        'pastes': sorted(source_rules.PASTES),
    })
    return {
        'tools_tree': tree,
        'tools_commit': str(cpp_seen.get('commit') or ''),
        'matches_sha': matches_sha,
        'guide_sha': guide_sha,
        'source_rules': rules_digest,
    }, ''


class PinContext:
    """Verified environment pins for one visit to a target row."""

    def __init__(self, *, wt, addr, size, target_pin, toolchain_pin, policy_pin, uncertain_reasons):
        self.wt = wt
        self.addr = addr
        self.size = size
        self.target_pin = target_pin
        self.toolchain_pin = toolchain_pin
        self.policy_pin = policy_pin
        self.uncertain_reasons = tuple(uncertain_reasons)
        if target_pin and toolchain_pin and policy_pin:
            self.env_pin = _sha256_json({
                'target': target_pin,
                'toolchain': toolchain_pin,
                'policy': policy_pin,
            })
        else:
            self.env_pin = None

    @property
    def certain(self):
        return self.env_pin is not None


def build_pin_context(wt, addr, size, *, packet_text='', row_pin=None):
    """Collect and verify target, toolchain, and policy pins; env_pin is None if anything is uncertain."""
    reasons = []
    t_pin, t_err = _target_pin(addr, size, packet_text=packet_text, row_pin=row_pin)
    if t_err:
        reasons.append(f'target:{t_err}')
    tc_pin, tc_err = _toolchain_pin(wt)
    if tc_err:
        reasons.append(f'toolchain:{tc_err}')
    p_pin, p_err = _policy_pin(wt)
    if p_err:
        reasons.append(f'policy:{p_err}')
    return PinContext(
        wt=wt,
        addr=str(addr or '').upper(),
        size=size,
        target_pin=t_pin,
        toolchain_pin=tc_pin,
        policy_pin=p_pin,
        uncertain_reasons=reasons,
    )


def source_dedup_key(pin_ctx, src, sym, flags):
    """Compute strict 7-way dedup key if every pin and source input agrees, else (None, reason)."""
    if pin_ctx is None or not pin_ctx.certain:
        return None, ', '.join(pin_ctx.uncertain_reasons) if pin_ctx else 'missing pin context'
    if not isinstance(src, str) or not src or not isinstance(sym, str) or not sym or not isinstance(flags, str) or not flags:
        return None, 'missing source, symbol, or flags'
    try:
        raw = src.encode('utf-8')
    except UnicodeEncodeError:
        return None, 'non-utf8 source'
    if source_rules.plain(raw) is None or source_rules.banned(src) or not source_rules.includes_ok(src):
        return None, 'source rules check failed'
    staged = {}
    try:
        bad = source_rules.repo_reach(pin_ctx.wt, src, files=staged)
    except OSError:
        return None, 'header read failed'
    if bad:
        return None, f'headers uncertain:{bad}'
    repo_headers = sorted((rel.lower(), _sha256_bytes(data)) for rel, data in staged.items())
    headers_pin = _sha256_json({
        'repo': repo_headers,
        'xdk': pin_ctx.toolchain_pin['xdk_headers_pin'],
    })
    key = _sha256_json({
        'env_pin': pin_ctx.env_pin,
        'source_sha': _sha256_bytes(raw),
        'flags': flags,
        'symbol': sym,
        'headers_pin': headers_pin,
    })
    return key, ''


def _empty_store():
    return {'v': SCHEMA_VERSION, 'ledger': [], 'failed': {}}


def _validate_store(data):
    if not isinstance(data, dict) or data.get('v') != SCHEMA_VERSION:
        return None
    ledger = data.get('ledger')
    failed = data.get('failed')
    if not isinstance(ledger, list) or not isinstance(failed, dict):
        return None
    clean_ledger = [e for e in ledger if isinstance(e, dict) and isinstance(e.get('edit_family'), str)]
    clean_failed = {k: v for k, v in failed.items()
                    if isinstance(k, str) and isinstance(v, dict) and isinstance(v.get('out'), str)}
    return {'v': SCHEMA_VERSION, 'ledger': clean_ledger, 'failed': clean_failed}


def _bound_store(store, *, max_ledger=MAX_LEDGER_ENTRIES, max_failed=MAX_FAILED_ENTRIES, max_bytes=MAX_PERSISTED_BYTES):
    store['ledger'] = store['ledger'][-max_ledger:] if max_ledger > 0 else []
    failed = store['failed']
    if len(failed) > max_failed:
        ordered = sorted(failed.items(), key=lambda kv: kv[1].get('last_used', kv[1].get('ts', 0.0)))
        for k, _ in ordered[:len(failed) - max_failed]:
            failed.pop(k, None)
    while len(json.dumps(store, separators=(',', ':'), sort_keys=True).encode('utf-8')) > max_bytes:
        if store['failed']:
            oldest = min(store['failed'].items(), key=lambda kv: kv[1].get('last_used', kv[1].get('ts', 0.0)))[0]
            store['failed'].pop(oldest, None)
        elif store['ledger']:
            store['ledger'].pop(0)
        else:
            break
    return store


def _prune_old_targets(directory, max_targets=MAX_TARGETS):
    try:
        entries = []
        for entry in os.scandir(directory):
            if entry.is_file() and entry.name.endswith('.json'):
                try:
                    entries.append((entry.stat().st_mtime, entry.path))
                except OSError:
                    pass
        if len(entries) > max_targets:
            entries.sort()
            for _, old_path in entries[:len(entries) - max_targets]:
                try:
                    os.remove(old_path)
                except OSError:
                    pass
    except OSError:
        pass


class RowMemory:
    """Bounded cross-visit experiment memory and failed-source dedup handle for one target row."""

    def __init__(self, state_dir, wt, addr, size, *, packet_text='', row_pin=None,
                 max_ledger=MAX_LEDGER_ENTRIES, max_failed=MAX_FAILED_ENTRIES, max_bytes=MAX_PERSISTED_BYTES):
        self.state_dir = state_dir
        self.wt = wt
        self.addr = str(addr or '').upper()
        self.size = size
        self.safe_addr = re.sub(r'[^0-9A-Za-z_-]', '_', self.addr) or 'UNKNOWN'
        self.dir = os.path.join(state_dir, 'experiment_memory')
        self.path = os.path.join(self.dir, self.safe_addr + '.json')
        self.max_ledger = max_ledger
        self.max_failed = max_failed
        self.max_bytes = max_bytes
        self.pin_ctx = build_pin_context(wt, addr, size, packet_text=packet_text, row_pin=row_pin)

        self.prior_fps = set()
        self.prior_ledger = []
        self.avoided_builds = 0
        self.failed_cache_hits = 0
        self.failed_cache_misses = 0
        self.pin_uncertain_skips = 0
        self.pin_invalidations = 0
        self.transient_skips = 0
        self.win_cache_rejects = 0
        self.cross_visit_duplicate_listings = 0
        self.new_source_builds = 0
        self.persisted_bytes = 0
        self.ledger_entries = 0
        self.failed_entries = 0

        self._load_initial()

    def _read_locked_store(self):
        if not os.path.exists(self.path):
            return _empty_store(), 0
        try:
            with open(self.path, 'rb') as f:
                raw = f.read()
            size = len(raw)
            parsed = _validate_store(json.loads(raw.decode('utf-8')))
            if parsed is None:
                return _empty_store(), size
            return parsed, size
        except (OSError, UnicodeDecodeError, ValueError, TypeError):
            return _empty_store(), 0

    def _env_matches(self, entry):
        """Ledger entries require matching env_pin when present, or both unpinned."""
        return entry.get('env_pin') == self.pin_ctx.env_pin

    def _load_initial(self):
        try:
            with _locked(self.path):
                store, size = self._read_locked_store()
        except (LockBusy, OSError):
            return
        self.persisted_bytes = size
        valid_ledger = []
        invalidated = 0
        for e in store['ledger']:
            if self._env_matches(e):
                valid_ledger.append(e)
            else:
                invalidated += 1
        if self.pin_ctx.certain:
            for e in store['failed'].values():
                if e.get('env_pin') != self.pin_ctx.env_pin:
                    invalidated += 1
        else:
            invalidated += len(store['failed'])
        self.pin_invalidations += invalidated
        self.prior_ledger = valid_ledger
        self.prior_fps = {e.get('listing_fp') for e in valid_ledger if e.get('listing_fp')}
        self.ledger_entries = len(valid_ledger)
        self.failed_entries = sum(1 for e in store['failed'].values() if self.pin_ctx.certain and e.get('env_pin') == self.pin_ctx.env_pin)

    def fruitless_note(self):
        """Format a short, scrubbed list of prior-visit fruitless edits for the next visit."""
        if not self.prior_ledger:
            return ''
        improved_pairs = {
            (e.get('edit_family'), e.get('listing_fp') or '')
            for e in self.prior_ledger
            if (e.get('score_delta') or 0.0) > 0.0 or e.get('outcome') == 'exact'
        }
        grouped = {}
        for idx, e in enumerate(self.prior_ledger):
            delta = float(e.get('score_delta') or 0.0)
            outcome = e.get('outcome') or ''
            fp = e.get('listing_fp') or ''
            fam = e.get('edit_family') or 'other'
            if delta > 0.0 or outcome == 'exact':
                continue
            if (fam, fp) in improved_pairs:
                continue
            why = _scrub_text(e.get('why') or '', 60)
            key = (fam, why, fp)
            rec = grouped.get(key)
            if rec is None:
                grouped[key] = {'count': 1, 'delta': delta, 'last': idx, 'outcome': outcome}
            else:
                rec['count'] += 1
                rec['delta'] = min(rec['delta'], delta)
                rec['last'] = idx
        if not grouped:
            return ''
        ranked = sorted(grouped.items(), key=lambda kv: (-kv[1]['count'], -kv[1]['last']))
        lines = []
        used = len('\n\nPrior-visit fruitless edits (avoid repeating these without a new reason):\n')
        for (fam, why, fp), info in ranked[:MAX_FEED_ITEMS]:
            label = f'{fam} ({why})' if why and why.lower() not in fam.lower() else fam
            fp_note = f'listing {fp}' if fp else 'no listing'
            count_note = f' (x{info["count"]})' if info['count'] > 1 else ''
            line = f'- {label}: {fp_note}, delta {info["delta"]:+.3f}{count_note}'
            line = _scrub_text(line, 180)
            if used + len(line) + 1 > MAX_FEED_CHARS:
                break
            lines.append(line)
            used += len(line) + 1
        if not lines:
            return ''
        return '\n\nPrior-visit fruitless edits (avoid repeating these without a new reason):\n' + '\n'.join(lines)

    def lookup_failed(self, src, sym, flags):
        """Return a cached deterministic failure Run iff all 7 pins agree, else None (fail open)."""
        dedup_key, _reason = source_dedup_key(self.pin_ctx, src, sym, flags)
        if dedup_key is None:
            self.pin_uncertain_skips += 1
            return None
        try:
            with _locked(self.path):
                store, size = self._read_locked_store()
                self.persisted_bytes = size
                entry = store['failed'].get(dedup_key)
                if entry is None:
                    self.failed_cache_misses += 1
                    return None
                if entry.get('env_pin') != self.pin_ctx.env_pin or entry.get('flags') != flags or entry.get('sym') != sym:
                    self.pin_invalidations += 1
                    self.failed_cache_misses += 1
                    return None
                out_text = entry.get('out', '')
                if entry.get('exact') is True or is_win_output(out_text, self.addr) or is_transient_error(out_text):
                    self.win_cache_rejects += 1
                    self.failed_cache_misses += 1
                    return None
                v = compile_compare.verdict(self.addr, 1, out_text)
                if v[2] or (v[0], v[1]) != (entry.get('eq', 0), entry.get('tot', 0)):
                    self.win_cache_rejects += 1
                    self.failed_cache_misses += 1
                    return None
                run = compile_compare.Run(out_text)
                run.verdict = (v[0], v[1], False)
                if not is_cacheable_failure(run, self.addr, sym, flags):
                    self.failed_cache_misses += 1
                    return None
                entry['last_used'] = time.time()
                _atomic_write_json(self.path, store)
        except (LockBusy, OSError, ValueError, TypeError):
            self.pin_uncertain_skips += 1
            return None
        self.failed_cache_hits += 1
        self.avoided_builds += 1
        return run

    def record(self, *, src, sym, flags, why, out, rank, score_delta, best_delta, listing_fp,
               same_in_visit=False, base_src=None):
        """Record a real compile into the bounded ledger and (if safe) failed-source dedup store."""
        self.new_source_builds += 1
        if listing_fp and (same_in_visit or listing_fp in self.prior_fps):
            self.cross_visit_duplicate_listings += 1

        eq, tot, exact = compile_compare.score(out)
        if exact or is_win_output(out, self.addr):
            outcome = 'exact'
        elif is_transient_error(out):
            outcome = 'transient_error'
            self.transient_skips += 1
        elif not listing_fp or tot == 0:
            outcome = 'compile_error'
        elif same_in_visit or listing_fp in self.prior_fps:
            outcome = 'improved' if score_delta > 0 else 'duplicate_listing'
        elif score_delta > 0:
            outcome = 'improved'
        elif score_delta < 0:
            outcome = 'regressed'
        else:
            outcome = 'flat'

        ledger_entry = {
            'edit_family': classify_edit(why, base_src, src),
            'why': _scrub_text(why, MAX_WHY_CHARS),
            'listing_fp': str(listing_fp or '')[:16],
            'score_delta': round(float(score_delta), 6),
            'best_delta': round(float(best_delta), 6),
            'rank': round(float(rank), 6),
            'flags': str(flags or '')[:24],
            'outcome': outcome,
            'env_pin': self.pin_ctx.env_pin,
            'ts': round(time.time(), 3),
        }

        dedup_key = None
        failed_entry = None
        if not exact and outcome != 'transient_error' and is_cacheable_failure(out, self.addr, sym, flags):
            dedup_key, _ = source_dedup_key(self.pin_ctx, src, sym, flags)
            if dedup_key is not None:
                if tot > 0:
                    if len(out) > MAX_LISTING_CHARS:
                        dedup_key = None
                    trimmed_out = out
                else:
                    trimmed_out = out if len(out) <= MAX_ERROR_CHARS else '\n'.join(out.splitlines()[-40:])[-MAX_ERROR_CHARS:]
                if dedup_key is not None:
                    failed_entry = {
                        'env_pin': self.pin_ctx.env_pin,
                        'sym': sym,
                        'flags': flags,
                        'eq': eq,
                        'tot': tot,
                        'exact': False,
                        'out': trimmed_out,
                        'ts': round(time.time(), 3),
                        'last_used': round(time.time(), 3),
                    }

        try:
            is_new_file = not os.path.exists(self.path)
            with _locked(self.path):
                store, _ = self._read_locked_store()
                # Prune invalidated entries when current pins are certain; never delete pinned entries on transient uncertainty.
                if self.pin_ctx.certain:
                    store['ledger'] = [e for e in store['ledger'] if e.get('env_pin') == self.pin_ctx.env_pin]
                    store['failed'] = {k: v for k, v in store['failed'].items()
                                       if v.get('env_pin') == self.pin_ctx.env_pin and not v.get('exact')}
                store['ledger'].append(ledger_entry)
                if dedup_key is not None and failed_entry is not None:
                    store['failed'][dedup_key] = failed_entry
                _bound_store(store, max_ledger=self.max_ledger, max_failed=self.max_failed, max_bytes=self.max_bytes)
                _atomic_write_json(self.path, store)
                try:
                    self.persisted_bytes = os.path.getsize(self.path)
                except OSError:
                    pass
                self.ledger_entries = len(store['ledger'])
                self.failed_entries = len(store['failed'])
            if is_new_file:
                _prune_old_targets(self.dir)
        except (LockBusy, OSError, ValueError, TypeError):
            pass

    def metrics(self):
        return {
            'experiment_memory': True,
            'avoided_builds': self.avoided_builds,
            'failed_cache_hits': self.failed_cache_hits,
            'failed_cache_misses': self.failed_cache_misses,
            'pin_uncertain_skips': self.pin_uncertain_skips,
            'pin_invalidations': self.pin_invalidations,
            'transient_skips': self.transient_skips,
            'win_cache_rejects': self.win_cache_rejects,
            'cross_visit_duplicate_listings': self.cross_visit_duplicate_listings,
            'new_source_builds': self.new_source_builds,
            'memory_overhead_bytes': self.persisted_bytes,
            'memory_ledger_entries': self.ledger_entries,
            'memory_failed_entries': self.failed_entries,
        }
