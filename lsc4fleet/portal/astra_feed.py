"""Local, read-only view of explicitly reported Codex/Astra progress.

Never read Codex transcripts or discover workers by scanning processes. The feed
is not part of worker_view (also used by map reporting), claims or PR state.
"""
import itertools
import json
import math
import os
from pathlib import Path
import re
import stat
import time

from lsc4fleet.core.function_sizes import SIZES

STATUSES = ('running', 'blocked', 'parked', 'done', 'idle')
PHASES = ('reading', 'writing', 'compiling', 'comparing', 'verifying', 'exact', 'paused')
STALE = 300
MAX_FILES, MAX_BYTES, MAX_LINES, MAX_LINE = 64, 128 * 1024, 512, 4096
WORKER = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_-]{0,47}')
IDENTIFIER = re.compile(r'[a-zA-Z0-9][a-zA-Z0-9_.+-]{0,95}')
LABEL = re.compile(r"(?:[\w .,:;()+#'@%&=!?-]|(?<=\d)/(?=\d)){1,144}")
ADDRESS = re.compile(r'8[0-9a-fA-F]{7}')


def valid_worker(name):
    return isinstance(name, str) and WORKER.fullmatch(name) and not re.fullmatch(
        r'(?i)con|prn|aux|nul|com[0-9]|lpt[0-9]', name)


def event(data, worker, now):
    """Allow-list small display fields. No file references from reports are followed."""
    if not isinstance(data, dict) or data.get('worker') != worker or data.get('status') not in STATUSES:
        return None
    at = data.get('at')
    if type(at) not in (int, float) or not (0 < at <= now + 60) or not math.isfinite(at):
        return None
    row = dict(worker=worker, at=at, status=data['status'])
    for field, pattern in (('activity', LABEL), ('variant', IDENTIFIER), ('audit', IDENTIFIER)):
        value = data.get(field)
        if isinstance(value, str) and pattern.fullmatch(value) and '..' not in value:
            row[field] = value
    phase = data.get('phase')
    if phase in PHASES and phase != 'exact':
        row['phase'] = phase
    target = data.get('target')
    if target is None:
        return row
    if not isinstance(target, str) or not ADDRESS.fullmatch(target) or int(target, 16) % 4:
        return None
    row['target'] = target.upper()
    for field in ('equal', 'mine', 'words'):
        value = data.get(field)
        if type(value) is int and (0 if field == 'equal' else 1) <= value <= 1_000_000:
            row[field] = value
    if row.get('equal', 0) > min(row.get('mine', 1_000_000), row.get('words', 0)):
        row.pop('equal', None)
    row['relocs'] = data.get('relocs') is True
    # A score of N/N is not an EXACT verdict. Require explicit evidence of both checks.
    audit = row.get('audit', '').lower()
    row['exact'] = (data.get('exact') is True and row['relocs']
                    and audit not in ('', 'none', 'no', 'false', 'pending', 'na', 'unknown')
                    and row.get('words', 0) > 0 and row.get('equal') == row.get('words') == row.get('mine'))
    if phase == 'exact' and row['exact']:
        row['phase'] = phase
    verified_at = data.get('verifiedAt')
    if (row['exact'] and type(verified_at) in (float, int) and 0 < verified_at <= at):
        row['verifiedAt'] = verified_at
    return row


def _regular(path):
    info = os.stat(path, follow_symlinks=False)
    return stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and not getattr(info, 'st_reparse_tag', 0)


def folder(state, create=False, exacts=False):
    path = Path(state) / ('astra-exact' if exacts else 'astra')
    if create:
        path.mkdir(exist_ok=True, parents=True)
    info = path.lstat()
    if not stat.S_ISDIR(info.st_mode) or getattr(info, 'st_reparse_tag', 0):
        raise OSError('Not a local Astra feed directory')
    return path


def append(state, data):
    """The local CLI is the only writer. One append to the worker's own file."""
    worker = data.get('worker')
    if not valid_worker(worker):
        raise ValueError('Use a short worker ID with letters, digits, underscore or hyphen.')
    now = time.time()
    row = event(dict(data, at=now), worker, now)
    if not row or any(row.get(k) != v for k, v in data.items() if v is not None and v is not False):
        raise ValueError('Invalid report. Check the address, counts, short labels and audit evidence.')
    path = folder(state, create=True) / (worker + '.jsonl')
    if os.path.lexists(path) and not _regular(path):
        raise OSError('Refusing to write through a link or special file.')
    record = (json.dumps(row, separators=(',', ':')) + '\n').encode()
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    fd = os.open(path, flags, 0o600)
    try:
        if os.write(fd, record) != len(record):
            raise OSError('Incomplete status update')
    finally:
        os.close(fd)
    if row.get('exact'):
        remember_exact(state, row)
    return row


def remember_exact(state, row):
    # The writer retains the first independently audited report, separate from
    # the visible worker tail. The reader never creates or modifies this ledger.
    target = row.get('target')
    worker = row.get('worker')
    checked = event(row, worker, time.time()) if valid_worker(worker) else None
    if not checked or not checked.get('exact') or checked['target'] != target:
        raise ValueError('Only validated exact results may be retained.')
    path = folder(state, create=True, exacts=True) / (target + '.jsonl')
    record = (json.dumps(checked, separators=(',', ':')) + '\n').encode()
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    try:
        fd = os.open(path, flags, 0o600)
    except FileExistsError:
        if not _regular(path):
            raise OSError('Refusing to write through a link or special file.')
        return False
    try:
        if os.write(fd, record) != len(record):
            raise OSError('Incomplete exact record')
    finally:
        os.close(fd)
    return True


def saved_exacts(state, now):
    def verified(data, address, when):
        w = data.get('worker') if isinstance(data, dict) else None
        row = event(data, w, when) if valid_worker(w) else None
        return row if row and row.get('exact') and row['target'] == address else None

    rows = []
    try:
        with os.scandir(folder(state, exacts=True)) as entries:
            for j, item in enumerate(itertools.islice(entries, 513)):
                if j == 512:
                    return rows, True
                name, ext = os.path.splitext(item.name)
                if ext != '.jsonl' or not ADDRESS.fullmatch(name) or name.upper() != name:
                    continue
                try:
                    results, _ = _read(item.path, name, now, verified)
                    rows.extend(results[:1])
                except OSError:
                    pass
    except OSError:
        pass
    return rows, False


def _read(path, name, now, project=event):
    if not _regular(path):
        return [], False
    with open(path, 'rb') as src:
        offset = max(0, os.fstat(src.fileno()).st_size - MAX_BYTES)
        src.seek(offset)
        lines = src.read(MAX_BYTES).split(b'\n')[:-1]  # wait for any in-progress write
    if offset:
        lines = lines[1:]
    rows = []
    for line in lines[-MAX_LINES:]:
        if not line or len(line) > MAX_LINE:
            continue
        try:
            row = project(json.loads(line.decode('utf-8-sig')), name, now)
        except (ValueError, RecursionError, OverflowError):
            continue
        if row:
            rows.append(row)
    return rows, bool(offset or len(lines) > MAX_LINES)



SIZE_FIELDS = ('total', 'matched', 'sdk', 'bytes', 'matched_bytes', 'sdk_bytes')


def size_bands(data, totals):
    """Allow only Fleet's canonical bands, with optional separate unknown size."""
    ranges = [(hi, label) for _, hi, label in SIZES]
    if not isinstance(data, list) or len(data) not in (len(ranges), len(ranges) + 1):
        return None
    if len(data) > len(ranges):
        ranges.append(('unknown', 'Unknown size'))
    sizes = []
    for row, (hi, label) in zip(data, ranges):
        if not isinstance(row, dict) or row.get('hi', False) != hi:
            return None
        if not all(type(row.get(f)) is int and 0 <= row[f] <= 100_000_000 for f in SIZE_FIELDS):
            return None
        if (row['matched'] + row['sdk'] > row['total'] or row['matched_bytes'] + row['sdk_bytes'] > row['bytes']
                or (hi == 'unknown' and row['bytes'] != 0)):
            return None
        sizes.append(dict(label=label, hi=None if hi == 'unknown' else hi, held=None, muse=None,
                          **{f: row[f] for f in SIZE_FIELDS}))
    if any(sum(row[col] for row in sizes) != totals[overall] for col, overall in (
            ('total', 'total'), ('matched', 'count'), ('bytes', 'totalBytes'), ('matched_bytes', 'bytes'))):
        return None
    return sizes


def project_event(data, _, now):
    """Only numeric counts, upstream revisions and verified PR states; no file paths or URLs."""
    if not isinstance(data, dict) or data.get('kind') not in ('pr', 'project', 'queue'):
        return None
    at = data.get('at')
    if type(at) not in (float, int) or not 0 < at <= now + 60:
        return None
    kind = data['kind']
    out = {'kind': kind, 'at': at}

    def numbers(*names):
        if not all(type(data.get(k)) is int and 0 <= data[k] <= 100_000_000 for k in names):
            return False
        out.update({k: data[k] for k in names})
        return True

    if not numbers('count', 'bytes') or out['bytes'] % 4:
        return None
    if kind == 'pr':
        if not numbers('number') or not data['number'] or data.get('state') not in ('draft', 'opened', 'merged', 'closed'):
            return None
        out.update(state=data['state'])
    elif kind == 'queue':
        if not numbers('goal') or not 0 < out['goal'] <= 1000 or out['count'] > out['goal']:
            return None
    else:
        if (not numbers('total', 'totalBytes') or not 0 < out['total'] or not 0 < out['totalBytes']
                or out['count'] > out['total'] or out['bytes'] > out['totalBytes']):
            return None
        for field in ('head', 'index'):
            revision = data.get(field)
            if not isinstance(revision, str) or not re.fullmatch('[0-9a-f]{40}', revision):
                return None
            out[field] = revision
        numbers('raw')
        if numbers('userCount', 'userBytes', 'unsized'):
            observed, source = data.get('userAt'), data.get('userHead')
            if (isinstance(source, str) and re.fullmatch('[0-9a-f]{40}', source) and
                    type(observed) in (int, float) and 0 < observed <= at):
                out.update(userAt=observed, userHead=source)
        if bands := size_bands(data.get('bands'), out):
            out['bands'] = bands
    return out



UPSTREAM_STATEFILE = 'astra-upstream-check.json'


def upstream_status(state, now):
    """A successful ref check can be newer than the unchanged project's snapshot."""
    path = Path(state) / UPSTREAM_STATEFILE
    try:
        if not _regular(path):
            return None
        with path.open('rb') as fp:
            raw = json.loads(fp.read(MAX_LINE + 1))
    except (OSError, ValueError, RecursionError):
        return None
    if not isinstance(raw, dict) or raw.get('state') not in ('updated', 'unchanged', 'retrying'):
        return None
    stamp = raw.get('attemptAt')
    if type(stamp) not in (int, float) or not 0 < stamp <= now + 60:
        return None
    out = dict(state=raw['state'], attemptAt=stamp)
    next_at = raw.get('nextAt')
    if type(next_at) in (int, float) and stamp < next_at <= stamp + 7200:
        out['nextAt'] = next_at
    check = raw.get('checkedAt')
    if (type(check) in (int, float) and 0 < check <= stamp and
            all(isinstance(raw.get(k), str) and re.fullmatch('[0-9a-f]{40}', raw[k]) for k in ('head', 'index'))):
        out.update(checkedAt=check, head=raw['head'], index=raw['index'])
    if out['state'] != 'retrying' and 'checkedAt' not in out:
        return None
    return out


def project_history(state, now):
    try:
        events, clipped = _read(Path(state) / 'astra-project.jsonl', '', now, project_event)
    except OSError:
        return {}, False
    latest, prs = {}, {}
    for row in sorted(events, key=lambda r: r['at']):
        if row['kind'] == 'pr':
            prs[row['number']] = row
        else:
            latest[row['kind']] = row
    latest['prs'] = sorted(prs.values(), key=lambda r: -r['at'])[:32]
    return latest, clipped or len(prs) > 32


NOTE_FILE = 'astra-structure.jsonl'
NOTE_STEPS = ('map', 'input', 'rebuild', 'compare', 'verify')
NOTE_STATES = ('checked', 'working', 'unchecked')
NOTE_STATUSES = ('active', 'parked', 'handoff')
NOTE_LIMIT = 32
NOTE_TEXT = re.compile(r"[a-zA-Z0-9 .,:;()+#'%&=!?-]+")


def structure_event(data, _, now):
    # Fixed schema: plain labels only; no commands, file locations or raw notes.
    if (not isinstance(data, dict) or type(data.get('v')) is not int or data['v'] != 1
            or data.get('status') not in NOTE_STATUSES):
        return None
    at, target = data.get('at'), data.get('target')
    if not (type(at) in (float, int) and 0 < at <= now + 60
            and isinstance(target, str) and ADDRESS.fullmatch(target)
            and target == target.upper() and int(target, 16) % 4 == 0):
        return None

    def phrase(key, maximum, required=True):
        value = data.get(key)
        if value is None and not required:
            return ''
        if (not isinstance(value, str) or not 1 <= len(value) <= maximum
                or not NOTE_TEXT.fullmatch(value) or '..' in value or not value.strip()):
            raise ValueError('Invalid plain-text structure entry')
        return value.strip()

    steps = data.get('steps')
    if (not isinstance(steps, dict) or set(steps) != set(NOTE_STEPS)
            or any(steps[key] not in NOTE_STATES for key in NOTE_STEPS)
            or steps['verify'] == 'checked'):  # only audited worker results verify the target
        return None
    out = dict(v=1, at=at, target=target, status=data['status'],
               label=phrase('label', 56), next=phrase('next', 160),
               steps={key: steps[key] for key in NOTE_STEPS})
    if evidence := phrase('evidence', 160, required=False):
        out['evidence'] = evidence
    if score := data.get('score'):
        if (not isinstance(score, dict) or score.get('kind') not in ('positional', 'rebound')
                or type(score.get('equal')) is not int or type(score.get('words')) is not int
                or not 0 <= score['equal'] < score['words'] <= 1_000_000):
            return None
        out['score'] = {key: score[key] for key in ('equal', 'words', 'kind')}
    return out


def structure_notes(state, now):
    try:
        rows, clipped = _read(Path(state) / NOTE_FILE, '', now, structure_event)
    except OSError:
        return [], False
    notes = {}
    for row in rows:
        if row['target'] not in notes or row['at'] >= notes[row['target']]['at']:
            notes[row['target']] = row
    ranked = sorted(notes.values(), key=lambda row: (-row['at'], row['target']))
    return ranked[:NOTE_LIMIT], clipped or len(ranked) > NOTE_LIMIT


def append_structure(state, data, now=None):
    now = time.time() if now is None else now
    row = structure_event(data, '', now)
    if row is None:
        raise ValueError('Invalid structure note; use valid target, steps and partial checkpoint.')
    path = Path(state) / NOTE_FILE
    if os.path.lexists(path) and not _regular(path):
        raise OSError('Refusing to append structure notes through a link or special file.')
    record = (json.dumps(row, separators=(',', ':')) + '\n').encode()
    flags = os.O_WRONLY | os.O_CREAT | os.O_APPEND | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_BINARY', 0)
    fd = os.open(path, flags, 0o600)
    try:
        if os.write(fd, record) != len(record):
            raise OSError('Incomplete structure update')
    finally:
        os.close(fd)
    return row


def proof_time(row):
    return row.get('verifiedAt', row['at'])


def recent(rows):
    """Show the newest milestone first. Keep a single audited result per address."""
    seen, items = set(), []
    for row in sorted(reversed(rows), key=lambda r: -r['at']):
        key = ('verified', row['target']) if row.get('exact') else tuple(
            row.get(f) for f in ('worker', 'target', 'status', 'phase', 'variant', 'equal', 'mine', 'words', 'activity'))
        if key in seen:
            continue
        seen.add(key)
        items.append(row)
        if len(items) == 64:
            break
    return items

def snapshot(state, now=None):
    """Latest report per worker and per target; a verified target survives a change of job."""
    now = time.time() if now is None else now
    workers, targets, activity = [], {}, []
    project, partial = project_history(state, now)
    if status := upstream_status(state, now):
        project['upstream'] = status
    try:
        with os.scandir(folder(state)) as entries:
            for index, item in enumerate(itertools.islice(entries, MAX_FILES + 1)):
                if index >= MAX_FILES:
                    partial = True
                    break
                name, suffix = os.path.splitext(item.name)
                if suffix != '.jsonl' or not valid_worker(name):
                    continue
                try:
                    rows, clipped = _read(item.path, name, now)
                except OSError:
                    continue
                partial |= clipped
                if not rows:
                    continue
                activity.extend(rows)
                latest = max(enumerate(rows), key=lambda pair: (pair[1]['at'], pair[0]))[1]
                workers.append(dict(latest, stale=now - latest['at'] >= STALE))
                for row in rows:
                    addr = row.get('target')
                    if not addr:
                        continue
                    previous = targets.get(addr)
                    if not previous or (row['exact'], row['at']) >= (previous['exact'], previous['at']):
                        targets[addr] = row
    except OSError:
        pass
    workers.sort(key=lambda r: (r['stale'], r['status'] != 'running', r['worker']))
    ledger, archived_clipped = saved_exacts(state, now)
    proofs = {}
    for row in itertools.chain(ledger, activity):
        if not row.get('exact'):
            continue
        address = row['target']
        previous = proofs.get(address)
        order = lambda r: (proof_time(r), 'verifiedAt' not in r)
        if previous is None or order(row) < order(previous):
            proofs[address] = row
    targets.update(proofs)
    ranked = sorted(targets.values(), key=lambda r: (not r['exact'], -proof_time(r), r['target']))
    verified = [r for r in ranked if r['exact']]
    # Rereports don't appear as fresh exacts; let actual matcher times place
    # exact results on the same chronological axis as other milestone reports.
    milestones = [row for row in activity if not row.get('exact')] + [dict(r, at=proof_time(r)) for r in verified]
    notes, notes_clipped = structure_notes(state, now)
    return dict(**project, activity=recent(milestones), workers=workers, targets=ranked[:256], exacts=verified[:32],
                notes=notes, notesClipped=notes_clipped,
                count=len(ranked), exact=len(verified), verifiedBytes=sum(4 * r['words'] for r in verified),
                staleAfter=STALE, clipped=partial or archived_clipped or len(ranked) > 256, now=now)
