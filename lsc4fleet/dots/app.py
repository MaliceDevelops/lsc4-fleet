"""A localhost-only portal that never imports the Fleet runner or reads its settings."""
import argparse
import json
import socket
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

from lsc4fleet.dots import state

HTML = Path(__file__).resolve().parents[2] / 'portal'
ASSETS = {
    '/': ('dots.html', 'text/html; charset=utf-8'),
    '/dots.js': ('dots.js', 'text/javascript; charset=utf-8'),
    '/css/base.css': ('css/base.css', 'text/css; charset=utf-8'),
    '/css/dots.css': ('css/dots.css', 'text/css; charset=utf-8'),
}
CSP = ("default-src 'self'; object-src 'none'; base-uri 'none'; "
       "frame-ancestors 'none'; form-action 'none'; script-src 'self'; connect-src 'self'; style-src 'self'")


def encoded(data):
    return json.dumps(data, separators=(',', ':'), ensure_ascii=True).encode('ascii')


class StatusHandler(BaseHTTPRequestHandler):
    server_version = 'LSC4-Dots'
    sys_version = ''

    def log_message(self, message, *args):
        pass

    def reply(self, status, content_type, data, head=False, more_headers=()):
        self.send_response(status)
        self.send_header('Content-Type', content_type)
        self.send_header('Content-Length', str(len(data)))
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Content-Security-Policy', CSP)
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')
        for name, value in more_headers:
            self.send_header(name, value)
        self.end_headers()
        if not head:
            self.wfile.write(data)

    def error(self, status, text, head=False, headers=()):
        self.reply(status, 'application/json; charset=utf-8', encoded({'error': text}), head, headers)

    def serve(self, head=False):
        port = self.server.server_port
        if self.headers.get('Host') not in {f'127.0.0.1:{port}', f'localhost:{port}'}:
            self.error(403, 'Only the local dashboard host is allowed.', head)
            return
        try:
            target = urlsplit(self.path)
        except ValueError:
            self.error(404, 'Not found.', head)
            return
        if target.scheme or target.netloc:
            self.error(404, 'Not found.', head)
            return
        if target.path == '/api/status':
            try:
                body = encoded(state.aggregate(self.server.status_dir, self.server.stale_after))
            except (OSError, state.InvalidStatus):
                self.error(503, 'Status storage is unavailable.', head)
                return
            self.reply(200, 'application/json; charset=utf-8', body, head)
        elif target.path in ASSETS:
            filename, content_type = ASSETS[target.path]
            try:
                data = (HTML / filename).read_bytes()
            except OSError:
                self.error(503, 'Dashboard assets are unavailable.', head)
                return
            self.reply(200, content_type, data, head)
        else:
            self.error(404, 'Not found.', head)

    def do_GET(self):
        self.serve()

    def do_HEAD(self):
        self.serve(head=True)

    def do_POST(self):
        self.error(405, 'This portal is read-only.', headers=(('Allow', 'GET, HEAD'),))

    do_PUT = do_PATCH = do_DELETE = do_POST


class StatusServer(ThreadingHTTPServer):
    allow_reuse_address = False

    def server_bind(self):
        exclusive = getattr(socket, 'SO_EXCLUSIVEADDRUSE', None)
        if exclusive is not None:
            self.socket.setsockopt(socket.SOL_SOCKET, exclusive, True)
        super().server_bind()

    # Never accept a user-configurable host; the writer is an offline CLI, not a portal endpoint.
    def __init__(self, folder, port, stale_after):
        self.status_dir = state.status_directory(folder)
        self.stale_after = stale_after
        super().__init__(('127.0.0.1', port), StatusHandler)


def cli(argv=None):
    parser = argparse.ArgumentParser(prog='fleet.py --dots', description=__doc__)
    commands = parser.add_subparsers(dest='command')
    serve = commands.add_parser('serve', help='start the read-only server on localhost')
    serve.add_argument('--port', type=int, default=8791, help='localhost port (0 picks an available port)')
    write = commands.add_parser('write', help='upsert one publisher snapshot from JSON on stdin')
    write.add_argument('--agent', required=True, metavar='ID')
    write.add_argument('--replace', action='store_true', help='replace this publisher snapshot rather than upserting')
    summary = commands.add_parser('summary', help='print the same safe status data served by the dashboard')
    for sub in (serve, write, summary):
        sub.add_argument('--state-dir', type=Path, default=state.default_directory())
    for sub in (serve, summary):
        sub.add_argument('--stale-after', type=int, default=900, metavar='SECONDS')
    args = parser.parse_args(['serve'] if not argv else argv)
    if not args.command:
        parser.error('choose serve, write or summary')
    if hasattr(args, 'port') and not 0 <= args.port <= 65535:
        parser.error('--port must be between 0 and 65535')
    if hasattr(args, 'stale_after') and args.stale_after < 1:
        parser.error('--stale-after must be positive')
    try:
        if args.command == 'write':
            raw = sys.stdin.buffer.read(state.MAX_FILE + 1)
            if len(raw) > state.MAX_FILE:
                raise state.InvalidStatus('Status payload is too large.')
            snap = state.publish(args.state_dir, args.agent, json.loads(raw), replace=args.replace)
            print(f"Saved {snap['agent']} ({len(snap['targets'])} targets).")
        elif args.command == 'summary':
            print(encoded(state.aggregate(args.state_dir, args.stale_after)).decode('ascii'))
        else:
            with StatusServer(args.state_dir, args.port, args.stale_after) as server:
                print(f'Dots dashboard: http://127.0.0.1:{server.server_port}/', flush=True)
                try:
                    server.serve_forever()
                except KeyboardInterrupt:
                    pass
    except (OSError, UnicodeError, state.InvalidStatus, json.JSONDecodeError) as exc:
        parser.exit(2, f'Dots: {exc}\n')
    return 0
