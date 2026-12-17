"""Read-only local Fleet monitor, without starting any jobs or online collectors."""
import argparse
import http.server
import os
import re
import sys
import threading
import webbrowser
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from lsc4fleet.core import config
from lsc4fleet.portal import astra_feed, server


class Monitor(server.Handler):
    def do_GET(self):
        path = self.path.split('?')[0]
        if not self.local():
            return self.send_error(403)
        if path == '/api/astra':
            if not self.passed():
                return self.send_json({'error': server.NOPASS}, 403)
            return self.send_json(astra_feed.snapshot(config.STATE))
        if path in ('/', '/index.html'):
            self.send_response(302)
            self.send_header('Location', '/astra.html')
            self.send_header('Content-Length', '0')
            return self.end_headers()
        if path in ('/api/hello', '/astra.html', '/css/astra.css', '/css/base.css', '/css/agents.css', '/logos/lsc4.svg') or re.fullmatch(
                r'/js/(?:agents/(?:astra(?:-page|-structure)?|matched-so-far)|shared/(?:text|dom|portal-api|demo|routing|help|loading))\.js', path):
            return super().do_GET()
        self.send_error(404)

    def do_POST(self):
        self.send_error(405)

    do_HEAD = do_POST


def open_monitor(port):
    if not config.ours(port):
        raise RuntimeError('This port is not an authenticated Fleet portal.')
    # Reuse the same pass-in-fragment flow as Fleet. Never print or log it.
    webbrowser.open('http://127.0.0.1:%d/astra.html#%s' % (port, config.portal_token(port)))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=8788)
    parser.add_argument('--open', action='store_true', help='open the authenticated page on this computer')
    args = parser.parse_args()
    if args.open and config.ours(args.port):
        return open_monitor(args.port)
    with http.server.ThreadingHTTPServer(('127.0.0.1', args.port), Monitor) as httpd:
        port = httpd.server_port
        server.TOKEN[0] = config.portal_pass(port)
        print('Read-only Astra monitor: http://127.0.0.1:%d/astra.html' % port, flush=True)
        if args.open:
            threading.Timer(0.4, open_monitor, args=(port,)).start()
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == '__main__':
    main()
