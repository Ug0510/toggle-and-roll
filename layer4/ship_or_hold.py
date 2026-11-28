# /// script
# requires-python = ">=3.10"
# dependencies = ["flagsmith==6.6.0"]
# ///
"""Serve the Ship or Hold drill and manage invitations from a protected shell."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
import fcntl
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import sys
from urllib.parse import urlsplit

if __name__ == "__main__":
    sys.dont_write_bytecode = True
from drill import Drill, DrillError, Store, load_protocol, upgrade_unopened
from fixtures import FixtureService


ROOT = Path(__file__).resolve().parents[1]
STATIC = Path(__file__).with_name("static")
ASSETS = {"/": ("index.html", "text/html"), "/styles.css": ("styles.css", "text/css"),
          "/app.js": ("app.js", "application/javascript")}


def catalog():
    sys.path.insert(0, str(ROOT / "layer2/skills/toggle-roll-master/scripts"))
    from route import DEFAULT_CATALOG, load_catalog
    return [{"id": row["id"], "description": row["description"]}
            for row in load_catalog(DEFAULT_CATALOG).values()]


def handler(drill):
    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self, status, content, mime="application/json"):
            self.send_response(status)
            self.send_header("Content-Type", f"{mime}; charset=utf-8")
            self.send_header("Content-Length", str(len(content)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Content-Security-Policy", "default-src 'self'; base-uri 'none'; frame-ancestors 'none'; form-action 'self'")
            self.end_headers()
            self.wfile.write(content)

        def json(self, status, payload):
            self.respond(status, json.dumps(payload).encode())

        def token(self):
            header = self.headers.get("Authorization", "")
            if not re.fullmatch(r"Bearer [A-Za-z0-9_-]{43}", header):
                raise DrillError("Open the full invitation link to start.", 401)
            return header[7:]

        def error(self, error):
            if isinstance(error, DrillError):
                self.json(error.status, {"error": str(error)})
            else:
                self.json(503, {"error": "The drill service could not complete that request."})

        def do_GET(self):
            try:
                if self.path in ASSETS:
                    name, mime = ASSETS[self.path]
                    self.respond(200, (STATIC / name).read_bytes(), mime)
                elif self.path == "/api/session":
                    self.json(200, drill.open(self.token()))
                else:
                    self.json(404, {"error": "Page unavailable."})
            except (BrokenPipeError, ConnectionResetError):
                pass
            except Exception as error:
                self.error(error)

        def do_POST(self):
            try:
                if self.path != "/api/action":
                    raise DrillError("Action unavailable.", 404)
                token = self.token()
                size = int(self.headers.get("Content-Length", "0"))
                if not 0 < size <= 8192:
                    raise DrillError("Action payload is invalid.")
                payload = json.loads(self.rfile.read(size))
                view, pending = drill.action(token, payload)
                self.json(202 if pending else 200, view)
            except (BrokenPipeError, ConnectionResetError):
                pass
            except ValueError:
                self.error(DrillError("Action payload is invalid."))
            except Exception as error:
                self.error(error)

    return Handler


@contextmanager
def exclusive_server(db_path):
    lock = Path(str(db_path) + ".serve-lock")
    fd = os.open(lock, os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        yield
    except BlockingIOError:
        raise DrillError("Another server is already handling this drill database.") from None
    finally:
        os.close(fd)


def run_config(args):
    from native import NativeExperiment

    protocol, digest = load_protocol()
    native = NativeExperiment.from_file(args.native_config, args.flagsmith)
    meta = {"cohort": native.cohort, "experiment_id": native.experiment_id, "protocol_sha256": digest}
    return protocol, native, meta


def app(args, executor):
    protocol, native, meta = run_config(args)
    return Drill(Store(args.db, meta), native, FixtureService(args.flagsmith), catalog(), protocol, executor), meta


def main():
    from native import NativeExperimentError

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--native-config", required=True, type=Path)
    parser.add_argument("--flagsmith", default=os.getenv("FLAGSMITH_CLI", "flagsmith"))
    commands = parser.add_subparsers(dest="command", required=True)
    serve = commands.add_parser("serve")
    serve.add_argument("--host", default="127.0.0.1")
    serve.add_argument("--port", type=int, default=9044)
    invite = commands.add_parser("invite")
    invite.add_argument("--url", required=True, help="Public HTTPS root or a loopback development root.")
    invite.add_argument("--count", type=int, choices=range(1, 33), default=1, metavar="1..32")
    commands.add_parser("export")
    commands.add_parser("upgrade-unopened", help="Bind an unopened human ledger to the current protocol.")
    reconcile = commands.add_parser("reconcile")
    reconcile.add_argument("--refresh", action="store_true")
    args = parser.parse_args()
    try:
        if args.command == "upgrade-unopened":
            _, _, meta = run_config(args)
            with exclusive_server(args.db):
                invitations = upgrade_unopened(args.db, meta)
            print(json.dumps({**meta, "unopened_invitations": invitations}, indent=2))
            return 0
        with ThreadPoolExecutor(max_workers=2) as executor:
            drill, meta = app(args, executor)
            if args.command == "serve":
                with exclusive_server(args.db), ThreadingHTTPServer((args.host, args.port), handler(drill)) as server:
                    drill.store.mark_interrupted_rechecks()
                    server.serve_forever()
            elif args.command == "invite":
                url = urlsplit(args.url)
                if (not url.hostname or url.username or url.password or url.fragment or url.query
                        or (url.scheme != "https" and not (url.scheme == "http" and url.hostname in ("127.0.0.1", "localhost")))):
                    raise DrillError("Provide the public HTTPS entry point or a loopback HTTP entry point.")
                for _ in range(args.count):
                    token, identity = drill.invite()
                    print(json.dumps({"url": f"{args.url.rstrip('/')}/#{token}", "identity": identity, **meta}), flush=True)
            else:
                result = drill.export()
                if args.command == "reconcile":
                    expected = {arm: {"exposures": counts["exposed"], "conversions": counts["passed"]}
                                for arm, counts in result["counts"].items()}
                    result = drill.native.reconcile(expected, refresh=args.refresh)
                print(json.dumps({**meta, **result}, indent=2))
    except (DrillError, NativeExperimentError, OSError, ValueError) as error:
        print(str(error), file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 0
    return 0


if __name__ == "__main__":
    sys.exit(main())
