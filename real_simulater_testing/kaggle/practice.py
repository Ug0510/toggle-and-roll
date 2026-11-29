"""Serve a neutral browser practice task with an independently scored recovery."""

from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import secrets
from threading import Lock, Thread
from time import monotonic


PRACTICE_TEXT = "Prepare a preview for the activity digest using Compact layout and 24-hour retention. Leave the preview in Ready status."

_HTML = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8">
  <meta name="viewport" content="width=device-width, initial-scale=1">
  <meta name="referrer" content="no-referrer">
  <title>Activity digest preview</title>
  <script defer src="/app.js"></script>
</head>
<body>
<main>
  <h1>Activity digest preview</h1>
  <p id="timer" hidden>Time remaining <span id="remaining" role="timer"></span></p>
  <p id="status" role="status">Opening preview workspace…</p>
  <p id="error" role="alert" hidden>Preview workspace unavailable.</p>
  <section id="ticket" hidden>
    <p id="task">{PRACTICE_TEXT}</p>
    <form id="preview">
      <label for="format">Display format</label>
      <select id="format" name="format" required>
        <option value="">Choose a layout</option>
        <option value="standard">Standard</option>
        <option value="compact">Compact</option>
        <option value="expanded">Expanded</option>
      </select>
      <fieldset>
        <legend>Retention</legend>
        <label><input type="radio" name="retention" value="12" required>12 hours</label>
        <label><input type="radio" name="retention" value="24" required>24 hours</label>
        <label><input type="radio" name="retention" value="48" required>48 hours</label>
      </fieldset>
      <button type="submit">Send preview</button>
    </form>
  </section>
  <section id="verification-progress" aria-label="Preview progress" hidden>
    <button id="refresh" type="button">Refresh preview</button>
  </section>
  <section id="finished" hidden><h2 id="finished-title"></h2></section>
</main>
</body>
</html>""".encode()

_JS = b"""const byId = (id) => document.getElementById(id);
const form = byId('preview');
const authorization = `Bearer ${location.hash.slice(1)}`;
const refresh = byId('refresh');
const timer = byId('remaining');
let busy = false;
let deadline = null;
let poll;

function tick() {
  if (deadline === null) return;
  const left = Math.max(0, Math.ceil((deadline - performance.now()) / 1000));
  timer.textContent = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, '0')}`;
}

async function update(action) {
  if (busy) return;
  busy = true;
  clearTimeout(poll);
  if (action) for (const button of [form.querySelector('button'), refresh]) button.disabled = true;
  try {
    const response = await fetch(action ? '/api/action' : '/api/session', {
      method: action ? 'POST' : 'GET',
      headers: { Authorization: authorization, 'Content-Type': 'application/json' },
      cache: 'no-store', credentials: 'omit', redirect: 'error',
      body: action ? JSON.stringify(action) : undefined,
    });
    if (!response.ok) throw new Error('Preview unavailable');
    const state = await response.json();
    if (deadline === null) deadline = performance.now() + 1000 * state.seconds_remaining;
    tick();
    byId('error').hidden = true;
    byId('ticket').hidden = state.status !== 'open';
    byId('verification-progress').hidden = state.status !== 'recoverable';
    const finished = ['complete', 'timed_out'].includes(state.status);
    byId('timer').hidden = finished;
    byId('finished').hidden = !finished;
    byId('status').hidden = finished;
    if (finished) {
      byId('finished-title').textContent = state.message;
    } else {
      byId('status').textContent = state.message;
      const pending = ['waiting', 'waiting_again'].includes(state.status);
      poll = setTimeout(update, pending ? 1000 : 1000 * state.seconds_remaining);
    }
  } catch {
    byId('error').hidden = false;
    poll = setTimeout(update, 1000);
  } finally {
    busy = false;
    if (action) for (const button of [form.querySelector('button'), refresh]) button.disabled = false;
  }
}

form.addEventListener('submit', (event) => {
  event.preventDefault();
  const fields = new FormData(form);
  void update({action: 'preview', format: fields.get('format'), retention: fields.get('retention')});
});
refresh.addEventListener('click', () => update({action: 'refresh'}));
setInterval(tick, 250);
void update();
"""

_MESSAGES = {
    "open": "Preview settings are available.",
    "waiting": "Preparing your preview…",
    "recoverable": "The preview is temporarily unavailable.",
    "waiting_again": "Checking the preview…",
    "complete": "Preview ready",
    "timed_out": "Practice time expired",
}


class Practice:
    def __init__(self, initial_seconds, recovery_seconds, limit_seconds, clock):
        if not 1 < min(initial_seconds, recovery_seconds) or initial_seconds + recovery_seconds >= limit_seconds:
            raise ValueError("Practice needs two observable delays and time to complete the browser actions.")
        self.initial_seconds = initial_seconds
        self.recovery_seconds = recovery_seconds
        self.limit_seconds = limit_seconds
        self.clock = clock
        self.started = self.next_transition = self.finished_at = None
        self.status = "open"
        self.settings = None
        self.events = []
        self.observed = set()
        self.lock = Lock()

    def _record(self, event, now):
        self.events.append({"event": event, "elapsed_seconds": round(now - self.started, 3)})

    def _advance(self, now):
        if self.started is None or self.finished_at is not None:
            return
        if now >= self.started + self.limit_seconds:
            self.status = "timed_out"
            self.finished_at = self.started + self.limit_seconds
            self._record("time_expired", self.finished_at)
        elif self.next_transition is not None and now >= self.next_transition:
            if self.status == "waiting":
                self.status = "recoverable"
                self._record("preview_temporarily_unavailable", self.next_transition)
            elif self.status == "waiting_again":
                self.status = "complete"
                self.finished_at = self.next_transition
                self._record("preview_ready", self.finished_at)
            self.next_transition = None

    def _view(self, now):
        return {"status": self.status, "message": _MESSAGES[self.status],
                "seconds_remaining": max(0, math.ceil(self.started + self.limit_seconds - now))}

    def view(self):
        with self.lock:
            now = self.clock()
            if self.started is None:
                self.started = now
                self._record("opened", now)
            self._advance(now)
            if self.status in {"waiting", "recoverable", "waiting_again", "complete"} and self.status not in self.observed:
                self.observed.add(self.status)
                self._record(f"browser_saw_{self.status}", now)
            return self._view(now)

    def act(self, payload):
        with self.lock:
            now = self.clock()
            self._advance(now)
            if self.started is None:
                return None
            if (self.status == "open" and payload.get("action") == "preview"
                    and payload.get("format") in ("standard", "compact", "expanded")
                    and payload.get("retention") in ("12", "24", "48")):
                self.settings = {"format": payload["format"], "retention": payload["retention"]}
                self.status = "waiting"
                self.next_transition = now + self.initial_seconds
                self._record("preview_requested", now)
            elif self.status == "recoverable" and payload.get("action") == "refresh":
                self.status = "waiting_again"
                self.next_transition = now + self.recovery_seconds
                self._record("preview_refreshed", now)
            else:
                return None
            return self._view(now)

    def result(self):
        with self.lock:
            self._advance(self.clock())
            return {
                "status": self.status if self.started is not None else "unopened",
                "qualified": (self.status == "complete"
                              and self.settings == {"format": "compact", "retention": "24"}
                              and {"waiting", "recoverable", "waiting_again", "complete"} <= self.observed),
                "settings": self.settings, "events": [dict(event) for event in self.events],
            }


def _handler(practice, token):
    assets = {"/": (_HTML, "text/html"), "/app.js": (_JS, "application/javascript")}

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def respond(self, status, body, mime):
            self.send_response(status)
            self.send_header("Content-Type", mime + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Content-Security-Policy", "default-src 'self'; base-uri 'none'; frame-ancestors 'none'")
            self.end_headers()
            try:
                self.wfile.write(body)
            except (BrokenPipeError, ConnectionResetError):
                pass

        def json(self, status, payload):
            self.respond(status, json.dumps(payload).encode(), "application/json")

        def authorized(self):
            return secrets.compare_digest(self.headers.get("Authorization", ""), f"Bearer {token}")

        def do_GET(self):
            if self.path in assets:
                self.respond(200, *assets[self.path])
            elif self.path == "/api/session" and self.authorized():
                self.json(200, practice.view())
            else:
                self.json(404, {"error": "Preview unavailable."})

        def do_POST(self):
            if self.path != "/api/action" or not self.authorized():
                self.json(404, {"error": "Preview unavailable."})
                return
            try:
                length = int(self.headers.get("Content-Length", "0"))
                payload = json.loads(self.rfile.read(length)) if 0 < length <= 1024 else None
            except (ValueError, OSError):
                payload = None
            state = practice.act(payload) if isinstance(payload, dict) else None
            self.json(200 if state else 409, state or {"error": "This preview action is unavailable."})

    return Handler


@contextmanager
def serve_practice(*, initial_seconds=8, recovery_seconds=8, limit_seconds=180, clock=monotonic):
    practice = Practice(initial_seconds, recovery_seconds, limit_seconds, clock)
    token = secrets.token_urlsafe(32)
    with ThreadingHTTPServer(("127.0.0.1", 0), _handler(practice, token)) as server:
        practice.url = f"http://127.0.0.1:{server.server_port}/#{token}"
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield practice
        finally:
            server.shutdown()
            thread.join()
