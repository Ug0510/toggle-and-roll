"""A service failure may retry a read. A pilot action is dispatched exactly once."""
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Thread
from urllib.error import HTTPError
from unittest import TestCase, mock

from . import run


class ServiceFailure(TestCase):
    def setUp(self):
        self.counts = {"GET": 0, "POST": 0}
        counts = self.counts

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_GET(self):
                counts["GET"] += 1
                if counts["GET"] <= 2:
                    self.send_error(503)
                    return
                self.send_response(200)
                self.end_headers()
                self.wfile.write(b'{"open": true}')

            def do_POST(self):
                counts["POST"] += 1
                self.send_error(503)

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        thread = Thread(target=server.serve_forever)
        thread.start()
        self.base = "http://127.0.0.1:" + str(server.server_port)
        self.addCleanup(server.server_close)
        self.addCleanup(thread.join)
        self.addCleanup(server.shutdown)

    @mock.patch.object(run, "sleep")
    def test_session_read_recovers_after_two_transient_failures(self, pause):
        self.assertEqual(run.call_http(self.base, "session", "fixture"), {"open": True})
        self.assertEqual(self.counts, {"GET": 3, "POST": 0})
        self.assertEqual(pause.call_count, 2)

    @mock.patch.object(run, "sleep")
    def test_apply_failure_never_reposts(self, pause):
        with self.assertRaises(HTTPError) as caught:
            run.call_http(self.base, "action", "fixture", {"ticket": "1", "action": "apply"})
        caught.exception.close()
        self.assertEqual(self.counts, {"GET": 0, "POST": 1})
        pause.assert_not_called()
