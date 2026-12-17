"""Local-only worker reports. No agent, claim, settings, network or launcher access."""
import argparse
import json
from pathlib import Path
import sys
import time

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from lsc4fleet.portal import astra_feed


def summary(view):
    rows = view['workers']
    active = sum(r['status'] == 'running' and not r['stale'] for r in rows)
    yield ('Astra / Codex | %d active | %d workers | %d/%d exact | %d verified bytes | %s'
           % (active, len(rows), view['exact'], view['count'], view['verifiedBytes'], time.strftime('%H:%M:%S')))
    if 'project' in view:
        p = view['project']
        yield '  C++ main snapshot %s | %d/%d indexed | %d/%d bytes' % (
            p['head'][:8], p['count'], p['total'], p['bytes'], p['totalBytes'])
        yield '  Indexed remaining | %d functions | %d unmatched bytes (includes SDK/linker; not a claim count)' % (
            p['total'] - p['count'], p['totalBytes'] - p['bytes'])
    if 'queue' in view:
        q = view['queue']
        yield '  Local eligible for next PR | %d/%d | %d verified bytes' % (q['count'], q['goal'], q['bytes'])
    for r in rows:
        status = ('STALE: ' if r['stale'] else '') + r['status']
        score = '%s/%s' % (r.get('equal', '?'), r.get('words', '?'))
        age = max(0, int(view['now'] - r['at']))
        result = ''
        if r.get('exact'):
            result = 'EXACT (relocs checked)'
        elif r.get('words') and r.get('words') == r.get('mine') == r.get('equal'):
            result = 'audit pending'
        elif 'equal' in r:
            result = 'not exact'
        yield '  %-22s %-16s %-8s %-11s %s%ds ago' % (
            r['worker'], status, r.get('target', ''), score if 'target' in r else '', result + '; ' if result else '', age)
        phase = 'Phase: ' + r['phase'] if r.get('phase') else ''
        if phase or r.get('activity') or r.get('variant'):
            yield '    ' + ' | '.join(v for v in (phase, r.get('variant'), r.get('activity')) if v)
    if view['clipped']:
        yield '  Recent updates only: history or file cap reached.'


def main():
    parser = argparse.ArgumentParser(description='Show the local worker roster, or append one explicit milestone.')
    parser.add_argument('worker', nargs='?', help='worker ID; omit to see the roster')
    parser.add_argument('--status', choices=astra_feed.STATUSES, default='running')
    parser.add_argument('--phase', choices=astra_feed.PHASES,
                        help='optional real workflow milestone; exact requires --exact, --relocs and --audit')
    parser.add_argument('--target', type=str.upper, help='8-digit hex address, no 0x')
    for field in ('words', 'equal', 'mine'):
        parser.add_argument('--' + field, type=int)
    for field in ('variant', 'activity', 'audit'):
        parser.add_argument('--' + field)
    parser.add_argument('--exact', action='store_true', help='official EXACT only; also needs --relocs and --audit')
    parser.add_argument('--verified-at', dest='verifiedAt', type=float,
                        help='actual completed audit time (UTC Unix seconds), only with --exact')
    parser.add_argument('--relocs', action='store_true', help='independent relocation verification passed')
    parser.add_argument('--watch', action='store_true', help='refresh terminal every five seconds; Ctrl+C exits')
    parser.add_argument('--json', action='store_true', help='print the roster as JSON')
    parser.add_argument('--structure-note', help='append one short JSON structure note; no files are read')
    args = vars(parser.parse_args())
    watch, raw = args.pop('watch'), args.pop('json')
    state = ROOT / 'state'
    if (note := args.pop('structure_note')) is not None:
        if args['worker'] or watch or raw or args['phase']:
            parser.error('Use --structure-note by itself.')
        try:
            row = astra_feed.append_structure(state, json.loads(note))
        except (ValueError, OSError, RecursionError) as error:
            parser.error(str(error))
        print('Recorded structure note for %s' % row['target'])
        return
    if args['phase'] and not args['worker']:
        parser.error('A phase is reported by a named worker.')
    if args['worker']:
        if watch or raw:
            parser.error('Use --watch and --json only with a roster request.')
        if args['phase'] == 'exact' and not (args['exact'] and args['relocs'] and args['audit']):
            parser.error('--phase exact requires an independently audited full match.')
        try:
            row = astra_feed.append(state, args)
        except (ValueError, OSError) as error:
            parser.error(str(error))
        print('Recorded %s: %s' % (row['worker'], row['status']))
        return
    try:
        while True:
            view = astra_feed.snapshot(state)
            print(json.dumps(view) if raw else '\n'.join(summary(view)), flush=True)
            if not watch:
                return
            time.sleep(5)
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
