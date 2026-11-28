"""Run the frozen Ship or Hold UI and scorer against a local-only fixture adapter."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from http.server import ThreadingHTTPServer
import os
from pathlib import Path
import secrets
import sys
from tempfile import TemporaryDirectory
from threading import Lock, Thread
import time
from datetime import datetime


# Import the reviewed implementation without writing cache files into its directories.
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "layer4"))
from drill import Drill, Store, load_protocol, timestamp
from fixtures import FixtureService, PILOT_RULE, REPOSITORY_SUMMARY, checkout_source, workflow_for
from ship_or_hold import catalog, handler
from toggle_roll.core import SkillError


ARMS = {"manual", "assisted"}
VERIFICATION_MODES = {"verified", "recover_once", "timeout"}


@dataclass(frozen=True)
class Invitation:
    url: str
    identity: str


class LocalExperiment:
    """Synthetic assignment and event receipts. This adapter cannot contact Flagsmith."""

    cohort = "local_smoke"

    def __init__(self, now):
        self.now = now
        self._assignments = {}
        self._events = []
        self._lock = Lock()

    def register(self, identity, arm):
        with self._lock:
            self._assignments[identity] = arm

    def assignment(self, identity):
        with self._lock:
            return self._assignments[identity]

    def expose(self, identity, arm):
        if self.assignment(identity) != arm:
            raise ValueError("The local exposure does not match its assignment.")
        self.emit("experiment_exposure", identity, arm)

    def pass_event(self, identity):
        self.emit("release_drill_passed", identity, self.assignment(identity))

    def emit(self, event, identity, arm):
        with self._lock:
            self._events.append({"event": event, "identity": identity, "arm": arm,
                                 "observed_at": timestamp(self.now()), "source": "synthetic_local"})

    def events(self):
        with self._lock:
            return [dict(event) for event in self._events]


class LocalFixtures:
    """Replace remote setup and execution with disposable, delayed local outcomes."""

    def __init__(self, verification_seconds, recovery_seconds):
        self.verification_seconds = verification_seconds
        self.recovery_seconds = recovery_seconds
        self.conflict_first = False
        self.verification = "verified"
        self._next_id = 1000

    def draw(self, count):
        if count != 2:
            raise ValueError("The local fixture supports exactly two ticket orders.")
        return int(self.conflict_first)

    def provision(self):
        fixtures = []
        for kind in ("ready", "conflict"):
            feature = "l4d_" + secrets.token_hex(12)
            self._next_id += 1
            feature_id = self._next_id
            overrides = []
            if kind == "conflict":
                overrides.append({"id": feature_id + 10000, "name": feature + "_pilot", "enabled": True,
                                  "priority": 0, "rule": PILOT_RULE, "precedence_review": None})
            evidence = {"feature": feature, "environment": "staging", "feature_id": feature_id,
                        "flag_default_enabled": False, "repo_summary": REPOSITORY_SUMMARY,
                        "repo_source": checkout_source(feature), "overrides": overrides}
            fixtures.append({"kind": kind, "feature": feature, "evidence": evidence,
                             "local_verification": self.verification})
        return fixtures

    def proposal(self, fixture):
        # This method only reads fixture evidence and computes the standard router proposal.
        return FixtureService.proposal(self, fixture)

    @staticmethod
    def configuration(fixture):
        feature_id = fixture["evidence"]["feature_id"]
        return {"target": {"origin": "http://127.0.0.1", "environment": {"id": 1, "name": "staging"}},
                "feature": {"id": feature_id, "name": fixture["feature"]},
                "segment": {"id": feature_id + 20000, "name": f"rollout-f{feature_id}-e1"},
                "percentage": "10", "override_enabled": True, "hide_disabled_flags": False}

    @staticmethod
    def receipt(writes, configuration=None):
        return {"write_count": writes, "write_attempt_count": writes, "unconfirmed_write_count": 0,
                "expected_configuration": configuration}

    @staticmethod
    def blocked(message):
        return {"status": "failed", "steps": [], "error": message, **LocalFixtures.receipt(0)}

    def apply(self, fixture, skill_ids, *, on_confirmed):
        try:
            workflow_for(fixture["feature"], skill_ids)
        except SkillError as error:
            return self.blocked(str(error))
        overrides = fixture["evidence"]["overrides"]
        if overrides:
            return {**self.blocked("Existing segment overrides need an explicit priority and audience review."),
                    "verification": {"status": "contradicted", "code": "configuration_changed",
                                     "phase": "configuration_readback",
                                     "evidence": {"observed_override_segment_ids": [row["id"] for row in overrides]}}}
        configuration = self.configuration(fixture)
        receipt = self.receipt(2, configuration)
        on_confirmed(receipt)
        return self.verify(fixture["local_verification"], receipt, self.verification_seconds)

    def recheck(self, fixture, skill_ids, expected_configuration, *, attempt):
        try:
            workflow_for(fixture["feature"], skill_ids)
        except SkillError as error:
            return self.blocked(str(error))
        if expected_configuration != self.configuration(fixture):
            return {**self.blocked("The saved rollout target could not be confirmed."),
                    "verification": {"status": "contradicted", "code": "configuration_changed",
                                     "phase": "configuration_readback"}}
        mode = "timeout" if fixture["local_verification"] == "timeout" else "verified"
        return self.verify(mode, self.receipt(0, expected_configuration), self.recovery_seconds, offset=48 * attempt)

    @staticmethod
    def verify(mode, receipt, delay, *, offset=0):
        started = time.monotonic()
        time.sleep(delay)
        elapsed = round(time.monotonic() - started, 3)
        if mode != "verified":
            return {**receipt, "status": "failed", "steps": [], "error": "CLI timed out during verification.",
                    "verification": {"status": "incomplete", "code": "cli_timeout", "phase": "signed_in_sampling",
                                     "timings_seconds": {"signed_in_sampling": elapsed, "total": elapsed},
                                     "evidence": {}}}
        readback = {"segment_id": receipt["expected_configuration"]["segment"]["id"],
                    "percentage": "10", "override_enabled": True}
        sample = {"anonymous_enabled": False, "enabled": 5, "disabled": 43, "stable": True,
                  "enabled_sample_indices": [3, 12, 25, 29, 40]}
        if offset:
            sample["sample_offset"] = offset
        checkout = {"signed_in_enabled": "new-checkout", "signed_in_enabled_repeat": "new-checkout",
                    "signed_in_disabled": "classic", "signed_in_disabled_repeat": "classic",
                    "anonymous": "classic", "unavailable": "classic"}
        return {**receipt, "status": "verified", "steps": [{"readback": readback, "verification": sample}],
                "checkout": {"passed": True, "observed": checkout},
                "verification": {"status": "verified", "code": "verified", "phase": "checkout_behavior",
                                 "timings_seconds": {"signed_in_sampling": elapsed, "total": elapsed},
                                 "evidence": {}}}


class LocalSandbox:
    def __init__(self, base_url, db_path, drill, native, fixtures):
        self.base_url = base_url
        self.db_path = db_path
        self._drill = drill
        self._native = native
        self._fixtures = fixtures
        self._invite_lock = Lock()

    def invite(self, arm, *, conflict_first=False, verification="verified"):
        if arm not in ARMS or verification not in VERIFICATION_MODES or type(conflict_first) is not bool:
            raise ValueError("Set an allowed arm, ticket order, and verification mode.")
        with self._invite_lock:
            self._fixtures.conflict_first = conflict_first
            self._fixtures.verification = verification
            token, identity = self._drill.invite()
            self._native.register(identity, arm)
        return Invitation(f"{self.base_url}/#{token}", identity)

    def export(self):
        return self._drill.export()

    def native_events(self):
        return self._native.events()


@contextmanager
def sandbox(db_path=None, *, verification_seconds=3.0, recovery_seconds=3.0):
    """Serve an isolated instance on loopback. Use an unused path to retain SQLite."""
    if not 0 <= verification_seconds <= 720 or not 0 <= recovery_seconds <= 720:
        raise ValueError("Verification delays must be within the protocol window.")
    protocol, digest = load_protocol()
    cutoff = datetime.fromisoformat(protocol["collection_cutoff_utc"].replace("Z", "+00:00")).timestamp()
    clock_start = time.monotonic()
    # Relative time is real. This anchor makes archived smoke tests repeatable after the frozen cutoff.
    def now():
        return cutoff - 86400 + time.monotonic() - clock_start

    with ExitStack() as stack:
        if db_path is None:
            folder = stack.enter_context(TemporaryDirectory(prefix="ship-or-hold-local-"))
            db_path = Path(folder) / "local.sqlite"
        else:
            db_path = Path(db_path)
        db_path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with os.fdopen(os.open(db_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"):
            pass
        workers = stack.enter_context(ThreadPoolExecutor(max_workers=4))
        native = LocalExperiment(now)
        fixtures = LocalFixtures(verification_seconds, recovery_seconds)
        meta = {"cohort": native.cohort, "source": "synthetic_local", "protocol_sha256": digest}
        drill = Drill(Store(db_path, meta), native, fixtures, catalog(), protocol, workers, now=now, draw=fixtures.draw)
        server = stack.enter_context(ThreadingHTTPServer(("127.0.0.1", 0), handler(drill)))
        thread = Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            yield LocalSandbox(f"http://127.0.0.1:{server.server_port}", db_path, drill, native, fixtures)
        finally:
            server.shutdown()
            thread.join()
