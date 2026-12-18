"""Synthetic Agents and Settings pages. No calls to the fleet, repository, settings or providers."""
import time
from lsc4fleet.core.config import PRESETS
from lsc4fleet.core.function_sizes import BANDS, band, suggested


def snapshot():
    now = int(time.time())
    start = now - now % 1800 - 1200
    sizes = list(BANDS)
    definitions = [
        ('opus', 'Standard', 'claude-opus-5-5', 48, 6, sizes[6:8],
         {'513-1024': {'miss': 'fable'}, '1025-2048': {'first': 'fable'}},
         'Sent a 768 B miss to fable', 18, 6, 5, 2, 1),
        ('deepseek', 'Rolling', 'DeepSeek V4.1 Flash', 37, 8, sizes[1:6], {'257-512': {'miss': 'opus'}},
         'Refilled 4 slots in the current draft', 12, 7, 2, 4, 0),
        ('fable', 'Standard', 'claude-fable-5-2', 16, 5, sizes[8:], {},
         'Trying a 1,536 B function before opus', 5, 3, 7, 1, 1),
    ]
    rows, agents, batches = [], [], {}
    for i, (name, mode, model, num, slots, selected, routes, message, exact, active, queued, returned, missed) in enumerate(definitions):
        rolling = mode == 'Rolling'
        rules = dict(size_bands=selected, routes=routes, min_bytes=None, max_bytes=None)
        stats = dict(replies=80 - i * 28, rpm=round(16 - i * 5.6, 1), median=14 + i * 9, compiles=126 - i * 40,
                     out_tpm=18300 - i * 4720, empty=0, codes={}, known=True)
        agents.append(dict(name=name, model=model, connect='direct' if rolling else 'claude-cli', mode=mode, up=True,
                           slots=slots, batch=num, rules=rules, provider=stats,
                           activity=[message, now - 24 - i * 43], prRows=20 if rolling else None))
        states = ['running'] * active + ['queued'] * queued + ['exact'] * exact + ['released'] * returned + ['missed'] * missed
        for j, state in enumerate(states):
            addr = '%08X' % (0x82101000 + i * 0x100000 + j * 0x2000)
            size = [[768, 1536, 640, 1280, 884, 1616], [48, 132, 240, 332], [3072, 4608, 6144]][i][j % (6, 4, 3)[i]]
            route = routes.get(band(size), {})
            path = [route.get('first', name)]
            if route.get('first') and (j % 3 == 0 or state in ('released', 'missed')):
                path.append(name)
            if route.get('miss') and path[-1] == name and (j % 3 == 0 or state in ('released', 'missed')):
                path.append(route['miss'])
            running, waiting = state == 'running', state == 'queued'
            total = size // 4
            duration = 46 + 13 * j
            end = now - 1 - j * 4 if running else start + 700 + j * 12
            rows.append(dict(agent=name, addr=addr, batch=num, bytes=size, state=state, started=start - i * 175,
                             route=route, path=[] if waiting else path, worker=None if waiting else path[-1],
                             best=None if waiting else [total if state == 'exact' else total - 1 - j % 5, total],
                             phase=('ask' if j % 2 else 'reply') if running else '', since=end,
                             start=None if waiting else start + 840 - j * 35 if running else end - duration,
                             secs=None if waiting or running else duration, last=None if waiting else end,
                             compiles=0 if waiting else 4 + j % 12,
                             failed=None if waiting else int(j % 4 == 2),
                             tok=None if waiting else [18200 + j * 240, 3100 + j * 81], replies=0 if waiting else 2 + j % 7,
                             pushed=rolling and state == 'exact', pr=6124 if rolling else None, draft=rolling,
                             returned=state == 'released', settled=False, final=False))
        batches[name] = dict(repo='', done=[dict(num=num - 1, pr=None, rows=32, exact=22 - i * 5, bytes=4608, exact_bytes=2880 - i * 512,
                                                released=10 + i * 5, started=start - 2600 - 1400 * i)],
                             near=[dict(addr=rows[-1]['addr'], bytes=rows[-1]['bytes'], score='%d/%d' % tuple(rows[-1]['best']), before=None)])
    groups = []
    for i, (lo, hi, label) in enumerate(BANDS.values()):
        total = (4350, 6430, 9220, 4950, 3860, 6120, 4280, 2630, 1740, 910)[i]
        matched, sdk = int(total * (.76 - i * .069)), int(total * .07)
        if i == 0:   # show one completed range in the chart and editors
            matched = total - sdk
        width, left = (lo + (hi or 8192)) // 2, total - matched - sdk
        held = dict(yours=min(5 + i, left), handout=left // 4, claimed=left // 9)
        held['open'] = left - sum(held.values())
        groups.append(dict(label=label, hi=hi, total=total, bytes=total * width, matched=matched, matched_bytes=matched * width,
                           sdk=sdk, sdk_bytes=sdk * width, held=held, muse=None))
    workers = dict(now=now, repo='', agents=agents, rows=rows, targets=[a['name'] for a in agents], bands=BANDS,
                   paused=False, draining=False, span=300, machine=dict(cpu=43, free=18, total=64))
    cutoffs = {'claude-cli': {'five': 15, 'week': 0}, 'codex-cli': {'five': 0, 'week': 0},
               'agy-cli': {'five': 0, 'week': 0}, 'opencode-cli': {'five': 0, 'week': 0, 'month': 5}}
    def win(key, label, left, resets, cutoff):
        return {'id': key, 'label': label, 'left': left, 'resets': resets, 'limited': False,
                'cutoff': cutoff, 'stale': False}
    subs = [
        {'id': 'claude-cli', 'name': 'Claude', 'plan': 'Pro', 'src': 'status line', 'at': now - 20,
         'cutoffs': cutoffs['claude-cli'], 'paused': '', 'error': '',
         'windows': [win('five', '5-hour session', 62, now + 10800, 15), win('week', 'Weekly', 71, now + 320000, 0)]},
        {'id': 'codex-cli', 'name': 'Codex', 'plan': 'Plus', 'src': 'Codex CLI', 'at': now - 40,
         'cutoffs': cutoffs['codex-cli'], 'paused': '', 'error': '',
         'windows': [win('week', 'Weekly', 44, now + 280000, 0)]},
        {'id': 'agy-cli', 'name': 'Antigravity', 'plan': 'Google AI', 'src': 'agy usage', 'at': now - 55,
         'cutoffs': cutoffs['agy-cli'], 'paused': '', 'error': '',
         'windows': [win('five', '5-hour session', 83, now + 9000, 0), win('week', 'Weekly', 58, now + 300000, 0)]},
        {'id': 'opencode-cli', 'name': 'OpenCode', 'plan': 'Go', 'src': 'OpenCode CLI', 'at': now - 30,
         'cutoffs': cutoffs['opencode-cli'], 'paused': '', 'error': '',
         'windows': [win('five', '5-hour session', 91, now + 7200, 0), win('week', 'Weekly', 66, now + 260000, 0),
                     win('month', 'Monthly', 38, now + 1800000, 5)]},
    ]
    state = dict(now=now, at=dict(sizes=now - 32, mycpp=now - 41), err={}, sizes=groups, batches=batches,
                 mycpp=dict(fns=1843, bytes=217528, unsized=0),
                 usage=dict(subscriptions=subs, cutoffs=cutoffs, agents=[]))
    cards = []
    for a in agents:
        direct = a['connect'] == 'direct'
        a['suggested'] = suggested(dict(connect=a['connect'], api_model=a['model']))
        cards.append(dict(name=a['name'], demoId=a['name'], enabled=True, connect=a['connect'],
                          preset='deepseek' if direct else 'claude-cli', api_model=a['model'], jobs=a['slots'],
                          batch=40 if direct else 20, ramp=5, loop='search', rolling=a['mode'] == 'Rolling',
                          base_url='https://api.example.test/v1' if direct else '', pr_rows=a['prRows'],
                          keys=[dict(name='sample', set=True)] if direct else [], **a['rules']))
    settings = dict(agents=cards, files='D:/Demo/files', xdk='D:/Demo/XDK', image='D:/Demo/image.bin',
                    cpp_repo='example/cpp', rust_repo='example/rust', portal_port=8787, max_prs=3, report_to_map=False,
                    held_popups=True, usage_cutoffs={'claude-cli': {'five': 15}, 'opencode-cli': {'month': 5}})
    check = dict(started=now - 300, running=False, log=[
        'ok GitHub  demo-user', 'ok Repositories  Both clones ready', 'ok Compiler  XDK 6274',
        'ok Game image  TU8', 'ok Agents  Three models configured'])
    view = dict(settings=settings, bands=BANDS, sizes=groups, presets=PRESETS, me='demo-user', push='', running=workers['targets'],
                jobs=dict(check=check), tools={}, wait={}, map=dict(login=None, paired=False, waiting=False, out=None, fp='DEMO ONLY'))
    view['browsers'] = [dict(name='firefox', label='Firefox'), dict(name='edge', label='Microsoft Edge')]
    return {'/api/workers': workers, '/api/state': state, '/api/settings': view}
