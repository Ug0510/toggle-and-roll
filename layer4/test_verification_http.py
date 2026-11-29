"""Exercise verification recovery through the drill's real HTTP entry point."""

from collections import deque
from concurrent.futures import ThreadPoolExecutor
import hashlib
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Thread
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from drill import PROTOCOL_V1_PATH, Drill, DrillError, Store, load_protocol, timestamp, token_digest, upgrade_unopened
from fixtures import FixtureService, checkout_source
from ship_or_hold import handler
from test_drill import CATALOG, OVERRIDE, ROLLOUT, Clock, Fixtures, Native, Worker, verified_report


def verification_report(kind, *, writes=0):
    report = verified_report() if kind == "verified" else {"status": "failed"}
    report.update(write_count=writes, write_attempt_count=writes, unconfirmed_write_count=0)
    if kind == "generic_failure":
        return report
    if kind == "cli_timeout":
        report["verification"] = {"status": "incomplete", "code": kind, "phase": "sampling",
                                  "timings_seconds": {"readback": 2, "sampling": 14}}
    elif kind == "one_sided_sample":
        report.update(status="inconclusive", steps=[{
            "readback": {"percentage": "10", "override_enabled": True, "segment_id": 17},
            "verification": {"stable": True, "anonymous_enabled": False, "enabled": 0, "disabled": 48},
        }])
        report["verification"] = {"status": "incomplete", "code": kind, "phase": "sampling",
                                  "timings_seconds": {"readback": 2, "sampling": 7}}
    elif kind == "checkout_mismatch":
        report["verification"] = {"status": "contradicted", "code": kind, "phase": "checkout",
                                  "timings_seconds": {"readback": 2, "sampling": 5, "checkout": 2},
                                  "evidence": {"scenario": "signed_in_enabled", "expected": "new-checkout",
                                               "observed": "classic"}}
    elif kind == "configuration_changed":
        report["verification"] = {"status": "contradicted", "code": kind, "phase": "readback",
                                  "timings_seconds": {"readback": 2},
                                  "evidence": {"expected": {"percentage": "10"}, "observed": {"percentage": "25"}}}
    else:
        report["verification"] = {"status": "verified", "code": "verified", "phase": "checkout",
                                  "timings_seconds": {"readback": 2, "sampling": 5, "checkout": 2}}
    return report


class RecoveryFixtures(Fixtures):
    def __init__(self, clock):
        super().__init__()
        self.clock = clock
        self.reports = deque()
        self.checks = []
        self.write_count = 0
        self.fixture_pairs = 0
        self.before_apply_report = None

    def provision(self):
        self.fixture_pairs += 1
        for fixture in super().provision():
            fixture["feature"] += f"_{self.fixture_pairs}"
            fixture["evidence"]["feature"] = fixture["feature"]
            yield fixture

    def complete(self, kind, writes):
        report = verification_report(kind, writes=writes)
        self.clock.value += sum(report.get("verification", {}).get("timings_seconds", {}).values())
        return report

    def apply(self, fixture, skills, *, on_confirmed=None):
        self.applies.append((fixture["feature"], skills))
        self.write_count += 2
        expected = {"feature": fixture["feature"], "percentage": "10", "segment_id": 17}
        if on_confirmed:
            on_confirmed({"expected_configuration": expected, "write_count": 2, "write_attempt_count": 2,
                          "unconfirmed_write_count": 0})
        kind = self.reports.popleft()
        report = self.complete(kind, 2)
        if self.before_apply_report:
            self.before_apply_report()
        return report if kind == "generic_failure" else {**report, "expected_configuration": expected}

    def recheck(self, fixture, skills, expected_configuration, *, attempt):
        self.checks.append((fixture["feature"], skills, expected_configuration, attempt))
        return {**self.complete(self.reports.popleft(), 0), "expected_configuration": expected_configuration}


class VerificationHTTPTests(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.clock = Clock()
        self.protocol, digest = load_protocol()
        self.cutoff = self.clock.value + self.protocol["participant_limit_seconds"]
        self.protocol["collection_cutoff_utc"] = timestamp(self.cutoff)
        self.store = Store(Path(directory.name) / "state.sqlite", {"cohort": "pilot", "experiment_id": 11,
                                                                     "protocol_sha256": digest})
        self.native = Native()
        self.fixtures, self.worker = RecoveryFixtures(self.clock), Worker()
        self.drill = Drill(self.store, self.native, self.fixtures, CATALOG, self.protocol, self.worker,
                           now=self.clock, draw=lambda _limit: 0)
        self.server = ThreadingHTTPServer(("127.0.0.1", 0), handler(self.drill))
        self.addCleanup(self.server.server_close)
        self.thread = Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        self.thread.start()
        self.addCleanup(self.thread.join, 3)
        self.addCleanup(self.server.shutdown)
        self.token, self.identity = self.drill.invite()
        self.assertEqual(self.request()[0], 200)

    def request(self, action=None):
        path = "/api/session" if action is None else "/api/action"
        body = json.dumps(action).encode() if action is not None else None
        request = Request(f"http://127.0.0.1:{self.server.server_port}{path}", data=body,
                          headers={"Authorization": f"Bearer {self.token}", "Content-Type": "application/json"})
        try:
            with urlopen(request, timeout=3) as response:
                return response.status, json.load(response)
        except HTTPError as error:
            with error:
                return error.code, json.load(error)

    def apply(self):
        return self.request({"action": "apply", "ticket": "1", "skills": [ROLLOUT]})

    def hold(self):
        return self.request({"action": "hold", "ticket": "2", "reason": "override_precedence", "override_id": OVERRIDE})

    def recheck(self, attempt):
        return self.request({"action": "recheck", "ticket": "1", "attempt": attempt})

    def state(self):
        status, session = self.request()
        self.assertEqual(status, 200)
        return session

    def pending(self, cause="cli_timeout"):
        self.fixtures.reports.append(cause)
        self.clock.value += 5
        self.assertEqual(self.apply()[0], 202)
        self.worker.finish_apply()
        session = self.state()
        ticket = session["tickets"][0]
        self.assertEqual(ticket["outcome"]["status"], "verification_pending")
        self.assertEqual(ticket["outcome"]["diagnostic"]["code"], cause)
        self.assertEqual(ticket["verification_retry"], {"attempt": 1})
        self.assertTrue(session["tickets"][1]["available"])
        self.assertEqual(self.native.conversions, [])
        return ticket

    def assert_only_initial_writes(self):
        self.assertEqual(self.fixtures.applies, [("example_ready_1", [ROLLOUT])])
        self.assertEqual(self.fixtures.write_count, 2)
        self.assertEqual(len(self.worker.queue), 0)

    def test_participant_http_exposes_editable_router_advice_only_to_assisted(self):
        # Replay identical evidence through real Layer 2, invitation, and participant HTTP handlers.
        fixtures = list(Fixtures().provision())
        for number, fixture in enumerate(fixtures, 1):
            feature = "l4d_" + f"{number:024x}"
            fixture["feature"] = feature
            fixture["evidence"].update(feature=feature, feature_id=number, repo_source=checkout_source(feature))
        evidence = {}
        service = FixtureService("unused")
        self.drill.cutoff += 60  # Both HTTP sessions can open with their full decision window.
        with patch.object(self.fixtures, "provision", return_value=fixtures), patch.object(self.fixtures, "proposal", service.proposal):
            invitations = {arm: self.drill.invite() for arm in ("manual", "assisted")}
            for arm, (self.token, identity) in invitations.items():
                self.native.arms[identity] = arm
                ready, unopened = self.state()["tickets"]
                self.assertIsNone(unopened["evidence"])
                self.assertIsNone(unopened["proposal"])
                self.fixtures.reports.append("verified")
                self.assertEqual(self.apply()[0], 202)
                self.worker.finish_apply()
                conflict = self.state()["tickets"][1]
                evidence[arm] = [ready["evidence"], conflict["evidence"]]
                if arm == "manual":
                    self.assertIsNone(ready["proposal"])
                    self.assertIsNone(conflict["proposal"])
                    continue
                self.assertEqual(ready["proposal"]["status"], "planned")
                self.assertEqual([step["skill_id"] for step in ready["proposal"]["steps"]], [ROLLOUT])
                self.assertIsNone(ready["proposal"]["hold"])
                self.assertEqual(conflict["proposal"]["status"], "hold_recommended")
                self.assertEqual(conflict["proposal"]["steps"], [])
                hold = conflict["proposal"]["hold"]
                self.assertEqual((hold["reason_code"], hold["override_ids"]), ("override_precedence", [OVERRIDE]))
                self.assertIn(f"override {OVERRIDE}", hold["reason"])
                self.assertTrue(hold["question"])
                self.assertTrue(any(row["source"].startswith("flagsmith-percentage-rollout/SKILL.md:")
                                    for row in hold["evidence"]))
                # A participant can change both prefilled fields. The scorer evaluates the submitted choice.
                status, result = self.request({"action": "hold", "ticket": "2", "reason": "other", "override_id": OVERRIDE + 1})
                self.assertEqual(status, 200)
                outcome = result["tickets"][1]["outcome"]
                self.assertEqual(outcome["status"], "held")
                self.assertEqual(outcome["writes"], 0)
                recorded = self.store.get(token_digest(self.token))["tickets"][1]
                self.assertFalse(recorded["outcome"]["correct"])
                self.assertEqual((recorded["events"][-1]["reason"], recorded["events"][-1]["override_id"]), ("other", OVERRIDE + 1))
        self.assertEqual(evidence["manual"], evidence["assisted"])

    def test_cli_timeout_then_read_only_recheck_completes_drill(self):
        ticket = self.pending()
        self.assertEqual(ticket["outcome"]["decision_elapsed_seconds"], 5)
        self.assertEqual(ticket["outcome"]["verification_elapsed_seconds"], 16)
        self.assertEqual(self.hold()[0], 200)
        self.assertEqual(self.native.conversions, [])
        self.fixtures.reports.append("verified")
        self.assertEqual(self.recheck(1)[0], 202)
        self.assertTrue(self.state()["tickets"][0]["rechecking"])
        self.worker.finish_apply()
        final = self.state()
        self.assertEqual(final["status"], "complete")
        result = final["tickets"][0]["outcome"]
        self.assertEqual(result["status"], "verified")
        self.assertEqual(result["writes"], 2)
        self.assertEqual(result["decision_elapsed_seconds"], 5)
        self.assertEqual(result["verification_elapsed_seconds"], 25)
        self.assertEqual(result["verification"]["readback"]["percentage"], "10")
        self.assertEqual(result["verification"]["checkout"]["signed_in_enabled_repeat"], "new-checkout")
        self.assertEqual(result["verification"]["checkout"]["signed_in_disabled_repeat"], "classic")
        self.assertEqual(result["verification"]["checkout"]["anonymous"], "classic")
        self.assertEqual(self.native.conversions, [self.identity])
        self.state()
        self.assertEqual(self.native.conversions, [self.identity])
        self.assertEqual(self.fixtures.checks, [("example_ready_1", [ROLLOUT], {
            "feature": "example_ready_1", "percentage": "10", "segment_id": 17}, 1)])
        self.assert_only_initial_writes()

    def test_confirmed_receipt_survives_missing_final_verification_report(self):
        self.fixtures.reports.extend(("generic_failure", "verified"))
        self.assertEqual(self.apply()[0], 202)
        self.worker.finish_apply()
        ticket = self.state()["tickets"][0]
        self.assertEqual(ticket["outcome"]["status"], "verification_pending")
        self.assertEqual(ticket["outcome"]["diagnostic"]["code"], "verification_result_unavailable")
        self.assertEqual(ticket["outcome"]["writes"], 2)
        self.assertEqual(self.apply()[0], 409)
        self.assertEqual(self.hold()[0], 200)
        self.assertEqual(self.recheck(1)[0], 202)
        self.worker.finish_apply()
        self.assertEqual(self.state()["tickets"][0]["outcome"]["status"], "verified")
        self.assertEqual(self.native.conversions, [self.identity])
        event = self.drill.export()["participants"][0]["tickets"][0]["events"][-1]
        self.assertEqual((event["action"], event["writes"], event["write_attempts"]), ("recheck", 0, 0))
        self.assertEqual(self.fixtures.checks, [("example_ready_1", [ROLLOUT], {
            "feature": "example_ready_1", "percentage": "10", "segment_id": 17}, 1)])
        self.assert_only_initial_writes()

    def test_timeout_budget_ends_as_technical_non_pass_at_cutoff(self):
        self.pending()
        self.assertEqual(self.hold()[0], 200)
        self.assertEqual(self.protocol["max_verification_rechecks_per_ticket"], 2)
        for attempt in (1, 2):
            self.fixtures.reports.append("cli_timeout")
            self.assertEqual(self.recheck(attempt)[0], 202)
            self.worker.finish_apply()
        current = self.state()["tickets"][0]
        self.assertEqual(current["outcome"]["status"], "verification_pending")
        self.assertIsNone(current["verification_retry"])
        self.clock.value = self.cutoff + 1
        visible = self.state()["tickets"][0]["outcome"]
        self.assertEqual(visible["status"], "technical_non_pass")
        self.assertEqual(visible["writes"], 2)
        ledger = self.drill.export()
        self.assertEqual(ledger["counts"]["manual"], {"exposed": 1, "passed": 0})
        saved = ledger["participants"][0]["tickets"][0]
        self.assertEqual(saved["outcome"]["status"], "technical_non_pass")
        self.assertEqual(saved["verification_attempts"], 2)
        self.assertEqual(saved["retries"], 0)
        self.assertEqual(self.native.conversions, [])
        self.assert_only_initial_writes()

    def test_recovery_finishing_after_cutoff_does_not_emit_a_pass(self):
        self.pending()
        self.assertEqual(self.hold()[0], 200)
        self.fixtures.reports.append("verified")
        self.clock.value = self.cutoff - 2
        self.assertEqual(self.recheck(1)[0], 202)
        self.worker.finish_apply()
        self.assertEqual(self.state()["tickets"][0]["outcome"]["status"], "technical_non_pass")
        self.assertEqual(self.drill.export()["counts"]["manual"], {"exposed": 1, "passed": 0})
        self.assertEqual(self.native.conversions, [])
        self.assert_only_initial_writes()

    def test_initial_apply_verified_after_cutoff_is_a_technical_non_pass(self):
        before_report = []

        def poll_during_initial_verification():
            outcome = self.state()["tickets"][0]["outcome"]
            participant = self.drill.export()["participants"][0]
            before_report.append((outcome["status"], outcome["writes"], participant["status"]))

        self.fixtures.before_apply_report = poll_during_initial_verification
        self.fixtures.reports.append("verified")
        self.clock.value = self.cutoff - 2
        self.assertEqual(self.apply()[0], 202)
        self.worker.finish_apply()
        self.assertEqual(before_report, [("technical_non_pass", 2, "technical_non_pass")])
        outcome = self.state()["tickets"][0]["outcome"]
        self.assertEqual(outcome["status"], "technical_non_pass")
        self.assertEqual(outcome["writes"], 2)
        ledger = self.drill.export()
        self.assertEqual(ledger["counts"]["manual"], {"exposed": 1, "passed": 0})
        self.assertEqual(ledger["participants"][0]["status"], "technical_non_pass")
        self.assertEqual(self.native.conversions, [])
        self.assert_only_initial_writes()

    def test_actual_checkout_mismatch_stops_without_a_recheck(self):
        self.fixtures.reports.append("checkout_mismatch")
        self.assertEqual(self.apply()[0], 202)
        self.worker.finish_apply()
        ticket = self.state()["tickets"][0]
        self.assertEqual(ticket["outcome"]["status"], "verification_failed")
        evidence = ticket["outcome"]["diagnostic"]["evidence"]
        self.assertEqual((evidence["expected"], evidence["observed"]), ("new-checkout", "classic"))
        self.assertIsNone(ticket["verification_retry"])
        self.assertEqual(self.hold()[0], 200)
        self.assertEqual(self.native.conversions, [])
        self.assertEqual(self.fixtures.checks, [])
        self.assert_only_initial_writes()

    def test_one_sided_sample_can_recheck_but_configuration_drift_stops(self):
        self.pending("one_sided_sample")
        self.fixtures.reports.append("configuration_changed")
        self.assertEqual(self.recheck(1)[0], 202)
        self.worker.finish_apply()
        ticket = self.state()["tickets"][0]
        self.assertEqual(ticket["outcome"]["status"], "verification_failed")
        evidence = ticket["outcome"]["diagnostic"]["evidence"]
        self.assertEqual(evidence, {"expected": {"percentage": "10"}, "observed": {"percentage": "25"}})
        self.assertIsNone(ticket["verification_retry"])
        self.assertEqual(self.hold()[0], 200)
        self.assertEqual(self.native.conversions, [])
        self.assert_only_initial_writes()

    def test_concurrent_and_stale_rechecks_do_not_dispatch_duplicate_work(self):
        self.pending()
        self.fixtures.reports.append("cli_timeout")
        with ThreadPoolExecutor(max_workers=2) as concurrent:
            statuses = sorted(concurrent.map(lambda _click: self.recheck(1)[0], (1, 2)))
        self.assertIn(202, statuses)
        self.assertTrue(set(statuses) <= {200, 202})
        self.assertEqual(len(self.worker.queue), 1)
        self.state()
        self.assertEqual(len(self.worker.queue), 1)
        self.worker.finish_apply()
        next_attempt = self.state()["tickets"][0]["verification_retry"]
        self.assertEqual(next_attempt, {"attempt": 2})
        self.assertEqual(self.recheck(1)[0], 200)
        self.assertEqual(self.apply()[0], 409)
        self.assertEqual([attempt for _feature, _skills, _configuration, attempt in self.fixtures.checks], [1])
        self.assert_only_initial_writes()

    def test_restart_leaves_pending_verification_without_replaying_claimed_attempt(self):
        self.pending()
        self.assertEqual(self.recheck(1)[0], 202)
        self.worker.queue.clear()  # Model losing the process before reads completed.
        self.store.mark_interrupted_rechecks()
        ticket = self.state()["tickets"][0]
        self.assertFalse(ticket["rechecking"])
        self.assertEqual(ticket["verification_retry"], {"attempt": 2})
        self.assertEqual(self.recheck(1)[0], 200)
        self.assertEqual(len(self.worker.queue), 0)
        self.fixtures.reports.append("verified")
        self.assertEqual(self.recheck(2)[0], 202)
        self.worker.finish_apply()
        self.assertEqual(self.hold()[0], 200)
        self.assertEqual(self.native.conversions, [self.identity])
        self.assertEqual([attempt for _feature, _skills, _configuration, attempt in self.fixtures.checks], [2])
        self.assert_only_initial_writes()

    def test_restart_after_confirmed_apply_only_allows_reads(self):
        def stop_worker_before_return():
            raise SystemExit("Simulated interruption during initial verification.")

        self.fixtures.before_apply_report = stop_worker_before_return
        self.fixtures.reports.append("verified")
        self.assertEqual(self.apply()[0], 202)
        with self.assertRaises(SystemExit):
            self.worker.finish_apply()
        self.store.mark_interrupted_rechecks()
        ticket = self.state()["tickets"][0]
        self.assertFalse(ticket["applying"])
        self.assertEqual(ticket["outcome"]["status"], "verification_pending")
        self.assertEqual(ticket["outcome"]["writes"], 2)
        self.assertEqual(ticket["verification_retry"], {"attempt": 1})
        self.assertEqual(self.apply()[0], 409)
        self.fixtures.reports.append("verified")
        self.assertEqual(self.recheck(1)[0], 202)
        self.worker.finish_apply()
        self.assertEqual(self.hold()[0], 200)
        self.assertEqual(self.native.conversions, [self.identity])
        self.assert_only_initial_writes()

    def test_protocol_upgrade_preserves_unopened_invitation_tokens_and_rows(self):
        path = self.store.path.with_name("mock-human.sqlite")
        _, current_digest = load_protocol()
        current = {"cohort": "human", "experiment_id": 4, "protocol_sha256": current_digest}
        previous = {**current, "protocol_sha256": hashlib.sha256(PROTOCOL_V1_PATH.read_bytes()).hexdigest()}
        old = Store(path, previous)
        mock_native = Native(cohort="human")
        previous_drill = Drill(old, mock_native, self.fixtures, CATALOG, self.protocol, self.worker,
                               now=self.clock, draw=lambda _limit: 0)
        keys = [token_digest(previous_drill.invite()[0]) for _ in range(2)]
        before = [old.get(key) for key in keys]
        self.assertEqual(upgrade_unopened(path, current), 2)
        migrated = Store(path, current)
        self.assertEqual([migrated.get(key) for key in keys], before)
        self.assertEqual(mock_native.assignments, [])
        self.assertEqual(mock_native.exposures, [])
        opened = {**before[0], "first_exposure": self.clock.value, "arm": "manual"}
        migrated.save(keys[0], opened)
        with self.assertRaisesRegex(DrillError, "opened participant"):
            upgrade_unopened(path, current)


if __name__ == "__main__":
    unittest.main()
