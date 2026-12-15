"""Sends your fleet board to the LSC4 map's sign-in mailbox, so the live map shows it to you, and only you, once you
sign in with GitHub there; and runs the commands you send from that board, which can do all this PC's settings page does.

On for a new install; an older settings.json without "report_to_map" keeps it off. Then the portal (server.py) calls
tick() every 3 s while it runs. How often it talks to the mailbox depends on the board (the mailbox's "next"):
  closed       asks for commands every 30 s; posts the board only when it changed, at most every 5 minutes, and at least
               every 15 (a new PR alert goes at once)
  open         posts every 15 s
  just pressed asks every 3 s for a minute after a button press, and posts each change
`python -I report.py` posts once now, flag or not, and prints the mailbox's answer (it runs no commands); with any
argument but --pick it posts nothing.

This file is the loop (tick) and the command line. Its parts, each with its rules: board_payload (what goes on the
board), map_pairing (this PC's mailbox token), map_keylock (keys typed on the map, locked to this PC), map_commands
(what the board may ask this PC to do).
"""
import json, sys, threading, time
from lsc4fleet.core import config
from lsc4fleet.map import board_payload, map_commands, map_pairing


FAST, OPEN, SLOW = 3, 15, 30   # seconds between asks: just after a button press on the board, while it is open, otherwise
GAP = {FAST: 3, OPEN: 15, SLOW: 300}   # the shortest time between two posts of a changed board
BEAT = {FAST: 15, OPEN: 15, SLOW: 900}   # the longest it goes without posting, changed or not
LAST = {'post': 0.0, 'ask': 0.0, 'next': SLOW, 'digest': '', 'alert': None}


def tick():
    """The portal calls this every 3 s; with "report_to_map": true it asks the mailbox for commands, or posts the board,
    as often as the board's state says (LAST['next']), and runs what it is handed."""
    if not config.load().get('report_to_map'):
        return 'off'
    if map_pairing.unpaired(map_pairing.paired()):
        return map_pairing.unpaired(map_pairing.paired())
    t, nx = time.time(), LAST['next']
    if t - LAST['ask'] < nx - 1:
        return 'waiting'
    LAST['ask'] = t   # a failed call tries again at the next ask, never sooner
    st, r = board_payload.portal('/api/state'), None
    alert = max([x.get('id', 0) for x in st.get('alerts') or []] or [0])
    if t - LAST['post'] >= GAP[nx] - 1 or alert != LAST['alert']:   # building the board reads the process list: only when it may go
        body, dg = board_payload.payload(st, board_payload.setup(), board_payload.read_workers())
        if dg != LAST['digest'] or alert != LAST['alert'] or t - LAST['post'] >= BEAT[nx] - 1:
            r = map_pairing.post(body)
            LAST.update(post=t, digest=dg, alert=alert)
    r = r or map_pairing.call('/pending')
    map_pairing.polled(r)
    LAST['next'] = r.get('next') if r.get('next') in GAP else SLOW
    if LAST['next'] < nx:   # the board just opened, or a button was pressed: a fresh board at the next tick
        LAST['ask'] = LAST['post'] = 0
    handle(r.get('cmds'))
    return '%s, every %d s' % (r['login'], LAST['next'])


CMDS_PER_POLL = 10   # the map hands out at most this many at once: more in one poll is not the map's doing
CMDS_PER_10MIN = 30   # the map takes at most this many in 10 minutes (worker.js): this PC holds to it too, whatever the map says
RAN = []   # when this PC ran the map's commands, the last 10 minutes


def handle(cmds):
    """Runs the commands one poll brought, CMDS_PER_POLL at most (the rest are dropped unanswered) and CMDS_PER_10MIN in
    any 10 minutes (the rest are answered as refused)."""
    def refuse():
        raise ValueError('over %d commands in 10 minutes on this PC: wait a little' % CMDS_PER_10MIN)
    for c in (cmds if isinstance(cmds, list) else [])[:CMDS_PER_POLL]:
        t = time.time()
        RAN[:] = [x for x in RAN if x > t - 600]
        if len(RAN) >= CMDS_PER_10MIN:
            answer(c['id'], refuse)
            continue
        RAN.append(t)
        answer(c['id'], lambda c=c: map_commands.run(c.get('command'), c.get('args')))


def answer(cid, fn):
    """Runs one command and posts its answer, scrubbed of paths and keys; one that waits for you (Browse) answers from its
    own thread when done."""
    try:
        ok, out = True, fn()
        if callable(out):
            return threading.Thread(target=answer, args=(cid, out), daemon=True).start()
    except Exception as e:
        ok, out = False, str(e) or type(e).__name__
    map_pairing.call('/done', json.dumps({'id': cid, 'ok': ok, 'result': config.scrub(board_payload.clean(out))[:1400]}))
    LAST['ask'] = LAST['post'] = 0   # the board sees what changed at the next tick, 3 s on


USAGE = '''usage: python -I report.py                 post this portal's board to the map once, and print the answer
       python -I report.py --pick xdk|image   a file picker (the settings page's Browse runs it)
Its checks: python -I tests/report_checks.py'''


def cli():
    """The command line: the launcher report.py in the app's folder runs this. Only a bare `report.py` posts: posting
    is what it does, so an argument it doesn't know (--help, say) must not."""
    # --pick: browse() runs it in its own process, so a picker nobody answers can be closed
    if sys.argv[1:2] == ['--pick'] and len(sys.argv) == 3:
        print(map_commands.pick(sys.argv[2]))
    elif sys.argv[1:]:
        sys.exit(USAGE)
    else:
        body = board_payload.payload(board_payload.portal('/api/state'), board_payload.setup(), board_payload.read_workers())[0]
        print('posting %d bytes (cap %d)' % (len(body.encode()), board_payload.MAX))
        print(map_pairing.post(body))
