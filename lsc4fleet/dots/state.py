"""Small, validated per-publisher snapshots. Only known status fields reach the portal."""
import json
import os
import re
import stat
import tempfile
from collections import defaultdict
from datetime import datetime, timezone
from fractions import Fraction
from pathlib import Path

SCHEMA = 1
MAX_FILE = 256 * 1024
MAX_FILES = 128
MAX_ROWS = 1000
AGENT = re.compile(r'[a-z0-9][a-z0-9_-]{0,31}\Z')
ADDRESS = re.compile(r'[0-9A-F]{8}\Z')
FILE = re.compile(r'agent-([a-z0-9][a-z0-9_-]{0,31})\.json\Z')
MODES = {'matching', 'idle', 'dashboard', 'blocked'}
ROLES = {'agent', 'coordinator'}
RESULTS = {'exact', 'improved_miss', 'unchanged_miss'}
PHASES = RESULTS | {'queued', 'claimed', 'working'}
CLAIMS = {'unclaimed', 'claimed', 'pending_release', 'released'}
PR_STAGES = {'none': 0, 'staged': 1, 'open': 2, 'merged': 3}
FIELDS = {
    'address', 'status', 'claim', 'verified', 'before', 'after', 'words', 'runs', 'bytes',
    'retry_candidate', 'pr_state', 'pr_number',
}


class InvalidStatus(ValueError):
    """A status payload is unsafe, invalid, or internally inconsistent."""


def default_directory():
    local = os.environ.get('LOCALAPPDATA')
    if local:
        return Path(local) / 'LSC4-Fleet-Dots' / 'status'
    state_home = os.environ.get('XDG_STATE_HOME')
    start = Path(state_home) if state_home else Path.home() / '.local' / 'state'
    return start / 'lsc4-fleet-dots' / 'status'


def status_directory(path, create=False):
    folder = Path(path).expanduser().resolve()
    if any((p / '.git').exists() for p in (folder, *folder.parents)):
        raise InvalidStatus('Status storage must be outside a Git worktree.')
    if create:
        folder.mkdir(parents=True, exist_ok=True)
    return folder


def utc_now():
    return datetime.now(timezone.utc)


def timestamp(when):
    return when.astimezone(timezone.utc).isoformat(timespec='microseconds').replace('+00:00', 'Z')


def parse_timestamp(value):
    if not isinstance(value, str) or not value.endswith('Z') or len(value) > 29:
        raise InvalidStatus('Invalid snapshot timestamp.')
    try:
        result = datetime.fromisoformat(value[:-1] + '+00:00')
    except ValueError as exc:
        raise InvalidStatus('Invalid snapshot timestamp.') from exc
    # All stored dates have one fixed UTC shape, so lexical order is chronological.
    if timestamp(result) != value:
        raise InvalidStatus('Invalid snapshot timestamp.')
    return result


def valid_object(value, keys):
    if not isinstance(value, dict) or any(key not in keys for key in value):
        raise InvalidStatus('Unexpected status fields.')
    return value


def choice(value, choices, label):
    if not isinstance(value, str) or value not in choices:
        raise InvalidStatus('Invalid ' + label + '.')
    return value


def address(value):
    if not isinstance(value, str) or not ADDRESS.fullmatch(value.upper()):
        raise InvalidStatus('Targets need an eight-digit hexadecimal address.')
    return value.upper()


def boolean(value, label):
    if type(value) is not bool:
        raise InvalidStatus('Invalid ' + label + '.')
    return value


def number(value, label, minimum=0):
    if type(value) is not int or not minimum <= value <= 10_000_000:
        raise InvalidStatus('Invalid ' + label + '.')
    return value


def normalize_row(payload, stamp, stored=False):
    valid_object(payload, FIELDS | {'updated_at'} if stored else FIELDS)
    phase = choice(payload.get('status'), PHASES, 'target status')
    claim = 'claimed' if phase in {'working', 'claimed'} else 'unclaimed'
    verified = boolean(payload.get('verified', False), 'verification')
    retry = boolean(payload.get('retry_candidate', False), 'retry marker')
    pr_state = choice(payload.get('pr_state', 'none'), PR_STAGES, 'PR state')
    row = {
        'address': address(payload.get('address')),
        'status': phase,
        'claim': choice(payload.get('claim', claim), CLAIMS, 'claim state'),
        'verified': verified,
        'retry_candidate': retry,
        'pr_state': pr_state,
        'updated_at': stamp,
    }
    for key in ('before', 'after', 'words', 'runs', 'bytes', 'pr_number'):
        if key in payload:
            row[key] = number(payload[key], key, minimum=int(key in {'words', 'bytes', 'pr_number'}))
    words = row.get('words')
    before = row.get('before')
    after = row.get('after')
    if phase not in RESULTS:
        if verified or retry or pr_state != 'none':
            raise InvalidStatus('An unfinished target cannot have verification, a retry marker, or PR state.')
    else:
        if words is None or after is None or after > words or (before is not None and before > words):
            raise InvalidStatus('A result needs valid equal-word and total-word counts.')
        if phase == 'exact' and after != words:
            raise InvalidStatus('An exact result requires every word to match.')
        if phase != 'exact' and (before is None or after == words or (after > before) != (phase == 'improved_miss')):
            raise InvalidStatus('The near-miss status and scores do not agree.')
        if retry and (not verified or phase == 'exact'):
            raise InvalidStatus('Retry markers are for verified misses only.')
        if words is not None and row.get('bytes', words * 4) != words * 4:
            raise InvalidStatus('A compiled result must have four bytes per word.')
        row['bytes'] = words * 4
    if pr_state in {'open', 'merged'} and 'pr_number' not in row:
        raise InvalidStatus('Open and merged PRs need a PR number.')
    if pr_state == 'merged' and not verified:
        raise InvalidStatus('A merged outcome must be verified.')
    if 'pr_number' in row and pr_state not in {'open', 'merged'}:
        raise InvalidStatus('Only open and merged PRs can have a PR number.')
    return row


def simple_file(path):
    info = path.lstat()
    reparse = getattr(stat, 'FILE_ATTRIBUTE_REPARSE_POINT', 0)
    return (stat.S_ISREG(info.st_mode) and info.st_size <= MAX_FILE
            and not getattr(info, 'st_file_attributes', 0) & reparse)


def read_snapshot(path, agent_id):
    if not simple_file(path):
        raise InvalidStatus('Status snapshot is not a small regular file.')
    with path.open('rb') as handle:
        data = handle.read(MAX_FILE + 1)
    if len(data) > MAX_FILE:
        raise InvalidStatus('Status snapshot is too large.')
    payload = json.loads(data)
    valid_object(payload, {'schema', 'agent', 'role', 'mode', 'updated_at', 'current', 'targets'})
    if type(payload.get('schema')) is not int or payload['schema'] != SCHEMA or payload.get('agent') != agent_id:
        raise InvalidStatus('Invalid snapshot version or publisher.')
    stamp = timestamp(parse_timestamp(payload.get('updated_at')))
    rows = payload.get('targets')
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise InvalidStatus('Invalid snapshot target list.')
    checked = []
    for row in rows:
        if not isinstance(row, dict):
            raise InvalidStatus('Invalid snapshot target.')
        row_stamp = timestamp(parse_timestamp(row.get('updated_at')))
        if row_stamp > stamp:
            raise InvalidStatus('Target timestamp is newer than its snapshot.')
        checked.append(normalize_row(row, row_stamp, stored=True))
    if len({r['address'] for r in checked}) != len(checked):
        raise InvalidStatus('A publisher has duplicate targets.')
    current = payload.get('current')
    if current is not None:
        current = address(current)
    if current is not None and not any(r['address'] == current for r in checked):
        raise InvalidStatus('Current target must appear in the snapshot.')
    return {
        'agent': agent_id,
        'role': choice(payload.get('role'), ROLES, 'publisher role'),
        'mode': choice(payload.get('mode'), MODES, 'agent mode'),
        'updated_at': stamp,
        'current': current,
        'targets': checked,
    }


def publish(path, agent_id, payload, *, replace=False, now=None):
    """Upsert only one publisher's file, with a temporary sibling and atomic replacement."""
    if not isinstance(agent_id, str) or not AGENT.fullmatch(agent_id):
        raise InvalidStatus('Invalid status publisher ID.')
    valid_object(payload, {'role', 'mode', 'current', 'targets'})
    rows = payload.get('targets', [])
    if not isinstance(rows, list) or len(rows) > MAX_ROWS:
        raise InvalidStatus('Invalid target list.')
    now = utc_now() if now is None else now
    stamp = timestamp(now)
    targets = [normalize_row(row, stamp) for row in rows]
    if len({r['address'] for r in targets}) != len(targets):
        raise InvalidStatus('A publisher has duplicate targets.')

    folder = status_directory(path, create=True)
    dest = folder / f'agent-{agent_id}.json'
    previous = {}
    if not replace:
        try:
            previous = read_snapshot(dest, agent_id)
        except FileNotFoundError:
            pass
    old_rows = {r['address']: r for r in previous.get('targets', [])}
    old_rows.update((r['address'], r) for r in targets)
    if len(old_rows) > MAX_ROWS:
        raise InvalidStatus('Too many targets for one publisher.')
    role = choice(payload.get('role', previous.get('role', 'agent')), ROLES, 'publisher role')
    mode = choice(payload.get('mode', previous.get('mode', 'idle')), MODES, 'agent mode')
    current = payload.get('current', previous.get('current'))
    if current is not None:
        current = address(current)
        if current not in old_rows:
            raise InvalidStatus('Current target must appear in the snapshot.')
    if previous and previous['updated_at'] > stamp:
        raise InvalidStatus('Snapshot time would go backwards.')
    record = {
        'schema': SCHEMA, 'agent': agent_id, 'role': role, 'mode': mode, 'updated_at': stamp,
        'current': current, 'targets': sorted(old_rows.values(), key=lambda item: item['address']),
    }
    data = json.dumps(record, separators=(',', ':'), ensure_ascii=True).encode('ascii')
    if len(data) > MAX_FILE:
        raise InvalidStatus('Snapshot is too large.')
    tmp_name = None
    try:
        with tempfile.NamedTemporaryFile(dir=folder, prefix=f'.agent-{agent_id}-', suffix='.tmp', delete=False) as f:
            tmp_name = f.name
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, dest)
    finally:
        if tmp_name:
            Path(tmp_name).unlink(missing_ok=True)
    return record


def result_order(row):
    return (row['status'] == 'exact', Fraction(row['after'], row['words']),
            PR_STAGES[row['pr_state']], row['updated_at'])


def completed_group(rows):
    results = [r for r in rows if r['status'] in RESULTS and r['verified']]
    return max(results, key=result_order) if results else None


def aggregate(path, stale_after=900, *, now=None):
    """Deduplicate target addresses while keeping working state and verified outcomes separate."""
    now = utc_now() if now is None else now
    folder = status_directory(path)
    skipped = 0
    reports = []
    if folder.is_dir():
        files = sorted((file for file in folder.iterdir() if FILE.fullmatch(file.name)), key=lambda f: f.name)
        skipped = max(0, len(files) - MAX_FILES)
        for file in files[:MAX_FILES]:
            try:
                agent_id = FILE.fullmatch(file.name)[1]
                reports.append(read_snapshot(file, agent_id))
            except (InvalidStatus, OSError, UnicodeError, ValueError):
                skipped += 1
    grouped = defaultdict(list)
    agents = []
    for snapshot in reports:
        updated = parse_timestamp(snapshot['updated_at'])
        age = max(0, int((now - updated).total_seconds()))
        stale = snapshot['role'] == 'agent' and snapshot['mode'] == 'matching' and age >= stale_after
        if snapshot['role'] == 'agent':
            agents.append({
                'agent': snapshot['agent'], 'mode': snapshot['mode'], 'current': snapshot['current'],
                'updated_at': snapshot['updated_at'], 'age_seconds': age, 'stale': stale,
            })
        for row in snapshot['targets']:
            grouped[row['address']].append({**row, 'publisher': snapshot['agent'], 'stale': stale})

    targets = []
    for key, rows in sorted(grouped.items()):
        latest = max(rows, key=lambda row: (row['updated_at'], row['publisher']))
        result = completed_group(rows)
        current = latest
        if result is not None and result['status'] == 'exact':
            current = result
        targets.append({
            'address': key, 'status': current['status'], 'claim': current['claim'],
            'verified': current['verified'], 'publisher': current['publisher'], 'updated_at': current['updated_at'],
            'stale': current['stale'], 'pending': current['status'] in RESULTS and not current['verified'],
            'result': result, 'submission': current if current['status'] in RESULTS and not current['verified'] else None,
            'retry_candidate': bool(result and result['retry_candidate']),
        })

    finals = [r['result'] for r in targets if r['result'] is not None]
    exact = [r for r in finals if r['status'] == 'exact']
    merged = [r for r in exact if r['pr_state'] == 'merged']
    summary = {
        'targets': len(targets),
        'queued': sum(r['status'] == 'queued' for r in targets),
        'claimed': sum(
            r['claim'] == 'claimed' and r['status'] not in RESULTS for r in targets
        ),
        'working': sum(r['status'] == 'working' for r in targets),
        'stale_agents': sum(a['stale'] for a in agents),
        'exact': len(exact),
        'exact_bytes': sum(r['bytes'] for r in exact),
        'merged_exact': len(merged),
        'merged_exact_bytes': sum(r['bytes'] for r in merged),
        'improved_miss': sum(r['status'] == 'improved_miss' for r in finals),
        'unchanged_miss': sum(r['status'] == 'unchanged_miss' for r in finals),
        'pending': sum(r['pending'] for r in targets),
        'retry_candidates': sum(r['retry_candidate'] for r in targets),
    }
    return {
        'schema': SCHEMA, 'as_of': timestamp(now), 'stale_after': stale_after,
        'summaries_read': len(reports), 'summaries_skipped': skipped, 'summary': summary,
        'agents': agents, 'targets': targets,
    }
