"""Agent portal: a local page that shows what your agents are doing, and the settings page that sets them up.

  python -I scripts/server.py [--port 8787]    serve http://127.0.0.1:8787 (settings: /settings.html)
  python -I tests/server_checks.py   its checks

This file is the HTTP side: the pass, the routes (Handler) and main(), which starts the collector threads. They fill
one state dict (page_state.LATEST) that GET /api/state returns, and only read (gh, the agents' own logs): sessions,
batch_views, standing, pr_alerts, usage_limits. The settings API (settings_api: /api/settings, /api/acl and the POSTs)
writes settings.json and keys.json and starts or stops the fleet.
It binds 127.0.0.1, refuses other Host headers, answers /api/* only with this start's pass (X-Portal-Token, from
config.token_file(): only this user can read it), takes POSTs only from its own page (X-Portal header, same Origin),
and never returns a key.
"""
import argparse, glob, hmac, http.server, json, os, re, threading, time
from lsc4fleet.core import config, game_files, pinning
from lsc4fleet.fleet import lifecycle
from lsc4fleet.portal import batch_views, page_state, portal_build, pr_alerts
from lsc4fleet.map import board_payload, map_pairing, report
from lsc4fleet.portal import agy_auth, sessions, settings_api
from lsc4fleet.batches import tools_hold
from lsc4fleet.portal import standing, updater, usage_limits, worker_view


PAGES = config.HERE + '/portal'   # what it serves; its code stays out of that folder, so no page can fetch it
TOKEN = ['']   # this start's pass (main() makes it); every /api/* call carries it
NOPASS = "this page doesn't have this start's pass: open it with start.cmd (or python -I fleet.py --portal --open)"


class Handler(http.server.SimpleHTTPRequestHandler):
    extensions_map = {**http.server.SimpleHTTPRequestHandler.extensions_map, '.js': 'text/javascript',
                      '.json': 'application/json', '.svg': 'image/svg+xml'}

    def __init__(self, *a, **k):
        super().__init__(*a, directory=PAGES, **k)

    def local(self):
        return (self.headers.get('Host') or '').rsplit(':', 1)[0] in ('127.0.0.1', 'localhost')

    def passed(self):
        """Any program on this PC can reach 127.0.0.1, another user's too: /api/* answers only with this start's pass."""
        return bool(TOKEN[0]) and hmac.compare_digest((self.headers.get('X-Portal-Token') or '').encode(), TOKEN[0].encode())

    def send_json(self, obj, code=200):
        body = json.dumps(obj, default=str).encode()
        self.send_response(code)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Length', str(len(body)))
        try:
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionAbortedError, ConnectionResetError, BrokenPipeError):
            # A refresh can cancel an in-flight poll while we send the headers or body.
            self.close_connection = True

    def do_GET(self):
        if not self.local():
            return self.send_error(403)  # only this PC's own browser, never a page that rebinds a name to us
        path = self.path.split('?')[0]
        if path in ('/', '/index.html', '/workers.html'):   # the Agents page is home; old bookmarks of the removed pages land there
            self.send_response(302)
            self.send_header('Location', '/agents.html')   # (a browser keeps the #pass of the old address across the redirect)
            self.send_header('Content-Length', '0')
            return self.end_headers()
        if path == '/demo.json':
            from lsc4fleet.portal.demo import snapshot
            return self.send_json(snapshot())
        if path == '/api/hello':   # proves to start.cmd that this is the app's own portal, with no pass sent (config.ours)
            n = self.path.partition('?n=')[2]
            return self.send_json({'proof': config.hello(TOKEN[0], n)} if TOKEN[0] and re.fullmatch(r'[0-9a-f]{32}', n) else {'error': 'no'},
                                  200 if TOKEN[0] else 403)
        if path.startswith('/api/') and not self.passed():
            return self.send_json({'error': NOPASS}, 403)
        if path.startswith('/api/agents/source/'):
            addr=path.split('/')[-1]
            if not re.fullmatch('[8][0-9A-F]{7}',addr):
                return self.send_json({'error':'Invalid address'},400)
            snap = worker_view.view({a: settings_api.RUNNING[2].get(a, 0) for a in settings_api.fleet_running()})
            if not any(r['addr'] == addr for r in snap['rows']):
                return self.send_json({'error':'Row no longer active'},404)
            sources=[]
            root=os.path.realpath(page_state.STATE_DIR)
            for w in config.workers():
                src=os.path.join(page_state.STATE_DIR,w,'harness',addr+'.cpp')
                if not os.path.isfile(src) or os.path.realpath(src)!=os.path.join(root,w,'harness',addr+'.cpp'):
                    continue
                with open(src,encoding='utf8',errors='replace') as f:
                    text=config.scrub(config.paths(f.read(24000)))
                sources.append(dict(model=w,source=text,at=os.path.getmtime(src)))
            return self.send_json({'sources':sorted(sources,key=lambda x:-x['at'])[:4]})
        if path == '/api/state':
            with page_state.LOCK:
                return self.send_json(dict(page_state.LATEST, now=time.time()))
        if path == '/api/workers':
            return self.send_json(worker_view.view({a: settings_api.RUNNING[2].get(a, 0) for a in settings_api.fleet_running()}))
        if path == '/api/settings':
            return self.send_json(settings_api.settings_view())
        if path == '/api/update':   # Settings > Update: this copy's version against the newest (asks GitHub); the
            # map's board takes ?cached=1: an answer from the last 10 minutes
            return self.send_json(updater.cached() if self.path.endswith('?cached=1') else updater.check())
        if path == '/api/acl':   # the settings page's folder check, read on its own: it takes seconds the first time
            return self.send_json(settings_api.acl_view(config.load()))
        if path.startswith('/js/') and portal_build.stale():   # never old code: the page's note says how to build it
            return self.send_error(503, 'The portal scripts are older than portal-src: run start.cmd again, or npm run build')
        if path == '/lock-ai-settings.cmd':   # the admin's step, as text to read here first (the page never runs it)
            b = open(config.HERE + '/scripts/lock-ai-settings.cmd', 'rb').read()
            self.send_response(200)
            self.send_header('Content-Type', 'text/plain; charset=utf-8')
            self.send_header('X-Content-Type-Options', 'nosniff')
            self.send_header('Content-Length', str(len(b)))
            self.end_headers()
            return self.wfile.write(b)
        return super().do_GET()

    def do_POST(self):
        # Another site's page can't send a custom header without a CORS preflight this server never answers, and a
        # rebound name fails the Host check: only this portal's own pages can change settings or start anything.
        origin = self.headers.get('Origin')
        if not self.local() or self.headers.get('X-Portal') != '1' or (origin and re.sub(r'^https?://', '', origin) != self.headers.get('Host')):
            return self.send_error(403)
        if not self.passed():
            return self.send_json({'error': NOPASS}, 403)
        try:
            body = json.loads(self.rfile.read(min(int(self.headers.get('Content-Length') or 0), 1 << 20)) or b'{}')
            path = self.path.split('?')[0]
            if path == '/api/agy-auth':
                return self.send_json(agy_auth.sign_in.handle(body))
            if path == '/api/agents/routing':
                result = settings_api.save_routing(body)
                with worker_view.LOCK:
                    worker_view.SEEN[0] = 0
                return self.send_json(result)
            if path == '/api/usage-cutoffs':
                return self.send_json({'cutoffs': settings_api.save_cutoffs(body.get('cutoffs', body))})
            if path == '/api/settings':
                settings_api.save_settings(body)
                with worker_view.LOCK:
                    worker_view.SEEN[0] = 0
                return self.send_json(settings_api.settings_view())
            if path == '/api/key':
                if body.get('drop'):
                    settings_api.drop_key(body['agent'], body['drop'])
                elif str(body.get('value', '')).strip():
                    settings_api.save_key(body['agent'], str(body['value']))
                return self.send_json(settings_api.settings_view())
            if path == '/api/job':
                kind, agent = body.get('kind'), body.get('agent', '')
                fn = {'check': lambda say: config.check(lambda r: say(settings_api.check_line(r))),
                      'setup': config.setup_repos,
                      'find': game_files.find_files,
                      'test': lambda say: settings_api.test_agent(agent, say),
                      'dryrun': lambda say: settings_api.dry_run(agent, say)}.get(kind)
                if not fn:
                    raise ValueError('unknown job %r' % kind)
                settings_api.programs_held('not run')
                settings_api.run_job('%s:%s' % (kind, agent) if agent else kind, fn)
                return self.send_json(settings_api.settings_view())
            if path == '/api/update':   # Update now: a job; it ends this portal, which starts again from the new code
                settings_api.run_job('update', updater.update)
                return self.send_json({'output': 'updating'})
            if path == '/api/quit':   # never held, as stopping isn't
                threading.Thread(target=settings_api.quit_all).start()
                return self.send_json({'output': 'stopping every agent, then this page: start.cmd starts the fleet program again'})
            if path == '/api/regular/pause':
                paused = body.get('paused')
                if not isinstance(paused, bool):
                    raise ValueError('expected a pause setting')
                marker = os.path.join(os.path.dirname(settings_api.STOP), 'regular.pause')
                if paused:
                    if os.path.exists(settings_api.STOP):
                        raise ValueError('The fleet is finishing its claims.')
                    open(marker, 'a').close()
                else:
                    try:
                        os.remove(marker)
                    except FileNotFoundError:
                        pass
                return self.send_json({'paused': paused})
            if path == '/api/fleet':
                act, agent, out = body.get('action'), body.get('agent'), ''
                if act not in ('up', 'stop', 'restart', 'drain') or (agent and not settings_api.NAME.match(agent)):
                    raise ValueError('unknown action')
                if act == 'drain':   # state/fleet.stop: each fleet finishes the batches in hand, claims no more, then stops
                    open(settings_api.STOP, 'w').close()
                    try:
                        os.remove(os.path.join(os.path.dirname(settings_api.STOP), 'regular.pause'))
                    except FileNotFoundError:
                        pass
                    return self.send_json(dict(settings_api.settings_view(),
                                               output='state/fleet.stop is there: each fleet finishes the batches in hand, '
                                                      'claims no more and stops. Start fleet takes it away.'))
                if act in ('up', 'restart'):   # the map can press Start too
                    settings_api.programs_held('not started')
                if act == 'up' and os.path.exists(settings_api.STOP):   # Start means claim again
                    os.remove(settings_api.STOP)
                    out = 'took away state/fleet.stop\n'
                if act == 'up':   # each repo's tools/ as first started with; a later change waits for an OK on this page
                    tools_hold.tools_record()   # (a repo's first tools/ only: Start never OKs a change)
                out += settings_api.fleet_cmd('--' + act, *([agent] if agent else []))
                return self.send_json(dict(settings_api.settings_view(), output=out))
            if path == '/api/map-wait':   # this page's OK (or No) for what the map asked for; the map can't send this
                settings_api.map_wait(str(body.get('agent')), body.get('ok') is True, body.get('seen'))
                return self.send_json(settings_api.settings_view())
            if path in ('/api/programs-ok', '/api/cli-settings-ok'):
                seen = body.get('seen')
                programs, settings = pinning.pending()
                pending = programs if path == '/api/programs-ok' else settings
                if not pending or json.loads(json.dumps(pending)) != seen:
                    raise ValueError('the list changed since this page showed it: look at it again')
                try:
                    from lsc4fleet.matching import cli_capabilities
                    try:
                        previous = pinning.pins()['exe']
                    except RuntimeError:
                        previous = {}
                    if current := pinning.pin_ok(seen):
                        cli_capabilities.approved(previous, current)
                except OSError as e:
                    return self.send_json({'error': 'Could not save the approval. %s' % e}, 500)
                return self.send_json(settings_api.acl_view(config.load()))
            if path == '/api/hide':   # hide a warning box (or show it again), as the page showed it; blocks nothing less
                v, box = settings_api.acl_view(config.load()), str(body.get('box'))
                if v['keys'].get(box) != body.get('key'):
                    raise ValueError('that warning changed since this page showed it: look at it again')
                settings_api.hide(box, body['key'], body.get('hide') is True)
                return self.send_json(settings_api.acl_view(config.load()))
            if path == '/api/tools-ok':   # this page's OK for the team's changed tools/ it showed; the map can't send this
                tools_hold.tools_record({k: str(v) for k, v in (body.get('trees') or {}).items() if k in ('cpp', 'rust')})
                return self.send_json(settings_api.settings_view())
            if path == '/api/map-pc':   # "Sign this PC out", or "Pair" with the code the map's board showed, on this page
                if body.get('action') == 'out':
                    map_pairing.sign_out()
                elif body.get('action') == 'pair':
                    map_pairing.pair(body.get('code', ''))
                else:
                    raise ValueError('out or pair')
                return self.send_json(settings_api.settings_view())
            if path == '/api/test-alert':   # what the page's Test alerts plays, raised here: a toast on this PC, then every open page
                pr_alerts.alert('merged', 'cpp', 'Test: this is how a merged PR looks', 0)
                pr_alerts.alert('closed', 'rust', 'Test: this is how a PR closed without merging looks', 0)
                return self.send_json({'output': 'raised a test merged and a test closed alert: a toast on this PC, the animations on its '
                                                 'open portal page, a notification on the map board if Notifications is on there'})
            return self.send_error(404)
        except (ValueError, KeyError, StopIteration) as e:
            return self.send_json({'error': str(e) or type(e).__name__}, 400)
        except Exception as e:   # OSError (a file this start can't write, say) and the rest: an answer, never a
            # dropped connection, which the page can only say "Failed to fetch" to
            return self.send_json({'error': 'could not do it: %s: %s' % (type(e).__name__, e)}, 500)

    def end_headers(self):
        no_store = ('/api/state', '/api/settings', '/api/acl')   # those send no-store themselves
        if self.path.split('?')[0] not in no_store and self.command == 'GET':
            self.send_header('Cache-Control', 'no-cache')  # re-check the page's own files on every load, so edits show on reload
        super().end_headers()

    def log_message(self, *a):
        pass


class Server(http.server.ThreadingHTTPServer):
    """No address reuse: on Windows SO_REUSEADDR lets a second portal bind the same port, and both then poll GitHub
    (12-19: two portals ran for hours and used most of the account's hourly GraphQL budget)."""
    allow_reuse_address = os.name != 'nt'


def watch_idle():
    """Claims left 48 hours go back as the portal starts, Start pressed or not; a release that didn't get through is tried
    again every 10 minutes."""
    lifecycle.release_idle()
    while True:
        time.sleep(600)
        for f in glob.glob(page_state.STATE_DIR + '/fleet-state-*.json'):
            try:
                if page_state.read_json(f).get('_idle'):
                    lifecycle.release_idle(retry=True)
                    break
            except (OSError, ValueError):
                pass


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--port', type=int, default=int(config.load()['portal_port']))
    ap.add_argument('--test-alert', type=int, metavar='SECS',
                    help='raise one test "merged" alert SECS seconds after start: checks the toast and the page end to end')
    args = ap.parse_args()
    board_payload.PORT = args.port   # report.py runs the map's commands through this portal, wherever settings.json says it should be
    TOKEN[0] = config.portal_pass(args.port)   # kept over restarts; never printed: fleet.py --open reads it from there
    if args.test_alert is not None:
        threading.Timer(args.test_alert, pr_alerts.alert, ('merged', 'cpp', 'Test alert, not a real merge', 0)).start()
    # bound before any loop starts: a second portal on a taken port stops here instead of polling GitHub unseen
    srv = Server(('127.0.0.1', args.port), Handler)
    for name, secs, fn in (('me', 300, config.me), ('agents', 5, sessions.agents), ('fleet', 3, batch_views.fleet_timeline),
                           ('batches', 60, batch_views.batch_history), ('prs', 300, pr_alerts.prs), ('usage', 60, usage_limits.usage),
                           ('mycpp', 300, standing.my_cpp_code), ('near', 600, batch_views.near_misses),
                           ('holders', 300, standing._holders_tick),   # its own thread so sizes doesn't block on the walk
                           ('sizes', 300, standing.sizes), ('report', 3, report.tick)):
        page_state.every(name, secs, fn)
    threading.Thread(target=watch_idle, daemon=True).start()   # once the port is this portal's
    print('Agent portal on http://127.0.0.1:%d  (Ctrl+C stops it)' % args.port, flush=True)
    srv.serve_forever()


if __name__ == '__main__':
    main()
