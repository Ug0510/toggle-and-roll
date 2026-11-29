"""Serve the credential-free public planner over bundled example repositories."""
import argparse
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from threading import BoundedSemaphore
from urllib.parse import urlsplit

BASE = Path(__file__).resolve().parent
SOURCE = BASE.parent
if (SOURCE / 'integration/skill-templates.json').is_file():
    sys.path.insert(0, str(SOURCE / 'integration'))
    from materialize import materialize
    # Keep native skill files in a server-lifetime temporary directory when running
    # directly from the public JSON template layout.
    _runtime = TemporaryDirectory(prefix='toggle-roll-site-')
    SOURCE = materialize(Path(_runtime.name))
sys.path.insert(0, str(SOURCE / 'layer2/skills/toggle-roll-master/scripts'))
from route import plan_request

FIXTURES = {
    name: SOURCE / 'layer2/eval/fixtures' / name
    for name in ('missing-checkout', 'existing-checkout', 'checkout-and-search', 'ready-checkout', 'conflicting-checkout')
}
slots = BoundedSemaphore(4)


def router(payload):
    if not isinstance(payload, dict) or set(payload) != {'fixture', 'request'}:
        raise ValueError('Send a project example and a release request.')
    fixture, prompt = payload['fixture'], payload['request']
    if not isinstance(fixture, str) or fixture not in FIXTURES:
        raise ValueError('Choose one of the example projects.')
    if not isinstance(prompt, str) or not 1 <= len(prompt.strip()) <= 480:
        raise ValueError('Use between 1 and 480 characters for the request.')
    plan = plan_request(prompt.strip(), FIXTURES[fixture])
    plan['target']['repository'] = fixture
    return plan


class Handler(SimpleHTTPRequestHandler):
    server_version = 'ToggleRoll'

    def list_directory(self, path):
        self.send_error(404)

    def log_message(self, format, *args):
        # Requests may contain project descriptions. This service needs no request log.
        pass

    def respond(self, status, data):
        body = json.dumps(data, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_POST(self):
        if self.path != '/api/plan':
            return self.respond(404, {'error': 'Unknown route.'})
        if self.headers.get_content_type() != 'application/json':
            return self.respond(415, {'error': 'Send JSON.'})
        try:
            origin = self.headers.get('Origin')
            if origin and urlsplit(origin).netloc != self.headers.get('Host'):
                return self.respond(403, {'error': 'Submit from the product website.'})
            size = int(self.headers.get('Content-Length', '0'))
        except ValueError:
            return self.respond(400, {'error': 'Invalid request headers.'})
        if not 0 < size <= 4096:
            return self.respond(413, {'error': 'Request body is too large or missing.'})
        if not slots.acquire(blocking=False):
            return self.respond(429, {'error': 'Planner is busy. Try again shortly.'})
        try:
            self.connection.settimeout(8)
            try:
                payload = json.loads(self.rfile.read(size))
            except (UnicodeDecodeError, json.JSONDecodeError, RecursionError):
                return self.respond(400, {'error': 'Send a valid JSON object.'})
            return self.respond(200, router(payload))
        except ValueError as exc:
            return self.respond(400, {'error': str(exc)[:200]})
        except TimeoutError:
            return self.respond(408, {'error': 'Request timed out.'})
        finally:
            slots.release()


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--port', type=int, default=9063)
    args = parser.parse_args()
    server = ThreadingHTTPServer(
        ('127.0.0.1', args.port), partial(Handler, directory=str(BASE / 'public'))
    )
    server.serve_forever()
